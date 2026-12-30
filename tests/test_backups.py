#!/usr/bin/env python3
"""
Backups: the shelf. Identity, the folder tree, and the index rebuilt from it.

Real directories on disk and a real database throughout. Everything that moves
a file on to the shelf or off it is the Backup Engine's, and is tested in
`test_backup_engine.py`, which borrows this file's fixture.

Media names are synthetic and deliberately awkward: a title containing " - "
(which the previous parser split on and mangled), an unpadded season folder, a
double episode, Specials, and an anime absolute number.
"""

import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from models.backup_capture import BackupCapture
from models.database import DatabaseManager
from services.backups.identity import (
    SlotIdentity,
    identify,
    library_for_media_type,
    new_capture_id,
    parse_capture_id,
    parse_movie_identity,
    season_folder_name,
)
from services.backups.files import MANIFEST_NAME
from services.backups.indexer import BackupIndexer
from services.backups.layout import BackupLayout, BackupPathNotConfigured
from services.backups.service import BackupsService
from services.backups.sorter import BackupSorter

# A series whose own title contains " - ". The previous implementation derived
# the series title by splitting the filename at the first " - ", so this one was
# stored as "Alpha", and its backups became invisible to it.
AWKWARD = 'Alpha - Bravo, Charlie of the Delta (2016)'
SHOW = 'Example Show (2024)'
ANIME = 'Example Anime (2018)'
FILM = 'Example Film (2024)'


class FakeConfig:
    def __init__(self, values):
        self.values = dict(values)

    def get(self, key, default=''):
        return self.values.get(key, default)

    def get_destination_paths(self):
        return [v for k, v in self.values.items() if k.endswith('_DEST_PATH') and v]


class FakeQueue:
    """The two calls BackupsService makes into the queue."""

    def __init__(self, busy=False, full=False):
        self.busy = busy
        self.full = full
        self.registered = []
        self.unregistered = []

    def check_duplicate_destination(self, dest_path, transfer_id=None):
        return (True, 'other-transfer') if self.busy else (False, None)

    def register_transfer(self, transfer_id, dest_path):
        if self.full:
            return (False, 'queued')
        self.registered.append((transfer_id, dest_path))
        return (True, 'running')

    def unregister_transfer(self, transfer_id, dest_path=None):
        self.unregistered.append(transfer_id)


class FakeCoordinator:
    def __init__(self, queue):
        self.queue_manager = queue


def touch(path, size=1024, text=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as handle:
        handle.write((text.encode() if text else b'\0') * (1 if text else size))
    return path


class BackupsTestCase(unittest.TestCase):
    """Shared fixture: a backup root, three library roots, and a database."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

        self.backup_root = os.path.join(self.tmp.name, 'backup')
        self.tv_root = os.path.join(self.tmp.name, 'tvshows')
        self.anime_root = os.path.join(self.tmp.name, 'anime')
        self.movie_root = os.path.join(self.tmp.name, 'movies')
        for path in (self.backup_root, self.tv_root, self.anime_root, self.movie_root):
            os.makedirs(path)

        self.config = FakeConfig({
            'BACKUP_PATH': self.backup_root,
            'TVSHOW_DEST_PATH': self.tv_root,
            'ANIME_DEST_PATH': self.anime_root,
            'MOVIE_DEST_PATH': self.movie_root,
        })

        self.db = DatabaseManager(os.path.join(self.tmp.name, 'backups_test.db'))
        self.captures = BackupCapture(self.db)
        self.layout = BackupLayout(self.config)
        self.indexer = BackupIndexer(self.layout, self.captures)
        self.sorter = BackupSorter(self.config, self.layout)

    def stage(self, transfer_id, relative_path, size=1024):
        """Put a file where rsync's --backup-dir would have left it."""
        return touch(
            os.path.join(self.layout.staging_dir(transfer_id), relative_path), size,
        )

    def sort(self, transfer_id, media_type, dest_path, reason='sync_replace'):
        return self.sorter.sort_transfer({
            'transfer_id': transfer_id,
            'media_type': media_type,
            'dest_path': dest_path,
        }, reason=reason)

    def tree(self):
        """Every file in the backup tree, relative to its root."""
        found = []
        for root, _dirs, files in os.walk(self.backup_root):
            for name in files:
                if name == MANIFEST_NAME:
                    continue            # written beside the files; tested on its own
                found.append(
                    os.path.relpath(os.path.join(root, name), self.backup_root)
                    .replace(os.sep, '/')
                )
        return sorted(found)


# ===========================================================================
# Phase 1 — BACKUP_PATH fails closed
# ===========================================================================

class BackupPathFailsClosedTests(unittest.TestCase):
    """
    Writing must refuse exactly where restore refuses.

    The defect this replaces: writing fell back to /tmp/backup while restore
    refused anything but a configured BACKUP_PATH, so every sync quietly put
    displaced media somewhere the OS may clear and nothing could get it back.
    """

    def setUp(self):
        self.layout = BackupLayout(FakeConfig({'BACKUP_PATH': ''}))

    def test_base_refuses_when_unset(self):
        with self.assertRaises(BackupPathNotConfigured):
            self.layout.base()

    def test_staging_refuses_when_unset(self):
        with self.assertRaises(BackupPathNotConfigured):
            self.layout.staging_dir('transfer_1')

    def test_no_temporary_directory_fallback_anywhere(self):
        self.assertFalse(self.layout.is_configured())
        self.assertIsNone(self.layout.base_or_none())

    def test_whitespace_only_counts_as_unset(self):
        layout = BackupLayout(FakeConfig({'BACKUP_PATH': '   '}))
        self.assertFalse(layout.is_configured())
        with self.assertRaises(BackupPathNotConfigured):
            layout.base()


# ===========================================================================
# Phase 2 — identity
# ===========================================================================

class IdentityTests(unittest.TestCase):
    def test_movie_title_and_year_from_the_folder(self):
        title, year = parse_movie_identity(FILM, 'whatever.mkv')
        self.assertEqual(title, 'Example Film')
        self.assertEqual(year, '2024')

    def test_movie_falls_back_to_the_filename(self):
        title, year = parse_movie_identity('', 'Example Film (2024) [Bluray-1080p].mkv')
        self.assertEqual(title, 'Example Film')
        self.assertEqual(year, '2024')

    def test_movie_without_a_year_still_has_an_identity(self):
        title, year = parse_movie_identity('Example Film', '')
        self.assertEqual(title, 'Example Film')
        self.assertIsNone(year)

    def test_series_title_containing_a_dash_survives(self):
        identity = identify(
            'shows', f"{AWKWARD}/Season 01/{AWKWARD} - S01E01 - An Episode.mkv",
        )
        self.assertIsNotNone(identity)
        # The whole folder name, not everything before the first " - ".
        self.assertEqual(identity.title, AWKWARD)
        self.assertEqual((identity.season, identity.episode), (1, 1))

    def test_unpadded_and_padded_seasons_reach_the_same_slot(self):
        padded = identify('shows', f"{SHOW}/Season 01/{SHOW} - S01E03 - A.mkv")
        unpadded = identify('shows', f"{SHOW}/Season 1/{SHOW} - S01E03 - A.mkv")
        self.assertEqual(padded.slot_key, unpadded.slot_key)
        self.assertEqual(padded.season_folder, 'Season 01')

    def test_specials_are_season_zero(self):
        identity = identify('shows', f"{SHOW}/Specials/{SHOW} - S00E01 - A.mkv")
        self.assertEqual(identity.season, 0)
        self.assertEqual(identity.season_folder, 'Specials')
        self.assertEqual(season_folder_name(0), 'Specials')

    def test_double_episode_belongs_to_both_slots(self):
        identity = identify('shows', f"{SHOW}/Season 01/{SHOW} - S01E01E02 - A.mkv")
        keys = identity.all_slot_keys
        self.assertEqual(len(keys), 2)
        self.assertTrue(any(k.endswith('S01E01') for k in keys))
        self.assertTrue(any(k.endswith('S01E02') for k in keys))

    def test_anime_absolute_number_does_not_become_an_episode(self):
        identity = identify(
            'anime', f"{ANIME}/Season 01/{ANIME} - S01E24 - 024 - A Title.mkv",
        )
        self.assertEqual((identity.season, identity.episode), (1, 24))
        self.assertEqual(len(identity.all_slot_keys), 1)

    def test_unparseable_episode_has_no_identity(self):
        self.assertIsNone(identify('shows', f"{SHOW}/Season 01/poster.jpg"))
        self.assertIsNone(identify('shows', f"{SHOW}/folder.jpg"))

    def test_slot_key_is_stable_across_renames(self):
        first = identify('shows', f"{SHOW}/Season 01/{SHOW} - S01E01 - Old [HDTV-720p].mkv")
        second = identify('shows', f"{SHOW}/Season 01/{SHOW} - S01E01 - New [Bluray-2160p].mkv")
        self.assertEqual(first.slot_key, second.slot_key)

    def test_libraries_map_from_media_types(self):
        self.assertEqual(library_for_media_type('tvshows'), 'shows')
        self.assertEqual(library_for_media_type('anime'), 'anime')
        self.assertEqual(library_for_media_type('movies'), 'movies')
        self.assertIsNone(library_for_media_type('nonsense'))

    def test_capture_ids_round_trip(self):
        moment = datetime(2026, 7, 30, 14, 22, 5, tzinfo=timezone.utc)
        capture_id = str(new_capture_id('explore_ab12cd34', moment))
        self.assertTrue(capture_id.startswith('20260730T142205.000Z__'))
        parsed = parse_capture_id(capture_id)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed[0], moment)

    def test_capture_id_survives_a_collision_suffix(self):
        self.assertIsNotNone(parse_capture_id('20260730T142205.000Z__abc__2'))

    def test_display_reads_as_a_person_would_say_it(self):
        self.assertEqual(
            SlotIdentity(library='shows', title=SHOW, season=1, episode=2).display,
            f"{SHOW} — S01E02",
        )
        self.assertEqual(
            SlotIdentity(library='movies', title=FILM, year='2024').display,
            FILM,
        )

    def test_a_movie_title_does_not_get_its_year_twice(self):
        """
        `title` is the library folder name, and Radarr writes it as
        "Title (2024)" — so the year is already in there. This used to read
        "Example Film (2024) (2024)" in the restore dialog's heading.
        """
        self.assertEqual(
            SlotIdentity(library='movies', title='Example Film (2024)', year='2024').display,
            'Example Film (2024)',
        )

    def test_a_movie_folder_named_without_a_year_still_gets_one(self):
        """The parser falls back to the bare folder name; the year is then the
        only thing distinguishing two films sharing a title, so it is shown."""
        self.assertEqual(
            SlotIdentity(library='movies', title='Example Film', year='2024').display,
            'Example Film (2024)',
        )

    def test_a_movie_with_no_year_at_all_shows_just_its_title(self):
        self.assertEqual(
            SlotIdentity(library='movies', title='Example Film', year=None).display,
            'Example Film',
        )


# ===========================================================================
# Phase 3 — sorting rsync's output into the tree
# ===========================================================================

class SorterTests(BackupsTestCase):
    def index(self, result):
        """Index a sort's output the way a finished transfer does."""
        service = BackupsService(
            self.config, self.db, self.captures, _TransferSpy(), socketio=None,
        )
        for capture in result.captures:
            service.index_sorted(capture)

    def test_season_transfer_lands_in_the_right_slot(self):
        self.stage('transfer_1', f"{SHOW} - S01E01 - An Episode.mkv")
        result = self.sort('transfer_1', 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'))

        self.assertEqual(len(result.captures), 1)
        placed = self.tree()
        self.assertEqual(len(placed), 1)
        self.assertRegex(
            placed[0],
            rf"^shows/{SHOW}/Season 01/S01E01/\d{{8}}T\d{{6}}\.\d{{3}}Z__\w+/"
            rf"{SHOW} - S01E01 - An Episode\.mkv$"
            .replace('(', r'\(').replace(')', r'\)'),
        )

    def test_series_transfer_keeps_each_episode_in_its_own_season(self):
        self.stage('transfer_2', f"Season 01/{SHOW} - S01E01 - A.mkv")
        self.stage('transfer_2', f"Season 02/{SHOW} - S02E05 - B.mkv")
        self.sort('transfer_2', 'tvshows', os.path.join(self.tv_root, SHOW))

        placed = self.tree()
        self.assertTrue(any('/Season 01/S01E01/' in p for p in placed))
        self.assertTrue(any('/Season 02/S02E05/' in p for p in placed))

    def test_sidecars_join_the_episode_they_belong_to(self):
        self.stage('transfer_3', f"{SHOW} - S01E01 - A.mkv")
        self.stage('transfer_3', f"{SHOW} - S01E01 - A.srt")
        result = self.sort('transfer_3', 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'))

        self.assertEqual(len(result.captures), 1, 'one capture, not one per file')
        self.assertEqual(len(result.captures[0].files), 2)
        capture_dirs = {os.path.dirname(p) for p in self.tree()}
        self.assertEqual(len(capture_dirs), 1, 'both files in the same capture folder')

    def test_two_captures_of_one_episode_do_not_collide(self):
        self.stage('transfer_4', f"{SHOW} - S01E01 - Old.mkv")
        self.sort('transfer_4', 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'))
        self.stage('transfer_5', f"{SHOW} - S01E01 - Older.mkv")
        self.sort('transfer_5', 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'))

        placed = self.tree()
        self.assertEqual(len(placed), 2)
        self.assertEqual(len({os.path.dirname(p) for p in placed}), 2,
                         'two independent versions')
        # Both live under the same slot.
        self.assertEqual(len({p.rsplit('/', 2)[0] for p in placed}), 1)

    # ---- capture ids are the index's primary key, so they must be unique ----

    def test_each_episode_of_one_transfer_gets_its_own_id(self):
        """
        The whole point of the id: it identifies ONE stored copy.

        One transfer displacing two episodes writes two capture folders under
        two different slots. Giving them the same id made indexing the second
        replace the first, so one episode's files stayed on disk and became
        impossible to list or restore.
        """
        self.stage('transfer_multi', f"{SHOW} - S01E01 - A.mkv")
        self.stage('transfer_multi', f"{SHOW} - S01E02 - B.mkv")
        result = self.sort(
            'transfer_multi', 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'),
        )

        self.assertEqual(len(result.captures), 2)
        ids = [capture.capture_id for capture in result.captures]
        self.assertEqual(len(set(ids)), 2, f"ids collided: {ids}")

    def test_every_episode_of_one_transfer_is_indexed(self):
        """Both the live path and a rebuild have to see all three."""
        self.stage('transfer_multi2', f"{SHOW} - S01E01 - A.mkv")
        self.stage('transfer_multi2', f"{SHOW} - S01E02 - B.mkv")
        self.stage('transfer_multi2', f"{SHOW} - S01E03 - C.mkv")
        result = self.sort(
            'transfer_multi2', 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'),
        )
        self.index(result)

        self.assertEqual(self.captures.totals()['capture_count'], 3)
        self.assertEqual(self.indexer.rebuild().indexed, 3)
        for episode in (1, 2, 3):
            slot_key = SlotIdentity(
                library='shows', title=SHOW, season=1, episode=episode,
            ).slot_key
            self.assertEqual(
                len(self.captures.captures_for_slot(slot_key)), 1,
                f"S01E{episode:02d} is missing from the index",
            )

    def test_extras_and_unsorted_do_not_share_an_id_with_a_slot(self):
        self.stage('transfer_mixed', f"{SHOW}/Season 01/{SHOW} - S01E01 - A.mkv")
        self.stage('transfer_mixed', f"{SHOW}/poster.jpg")
        self.stage('transfer_mixed', 'stray.mkv')
        result = self.sort('transfer_mixed', 'tvshows', self.tv_root)
        self.index(result)

        ids = [capture.capture_id for capture in result.captures]
        self.assertEqual(len(ids), 3, 'a slot, the title extras, and the unsorted bucket')
        self.assertEqual(len(ids), len(set(ids)), f"ids collided: {ids}")
        self.assertEqual(self.captures.totals()['capture_count'], 3)

    def test_the_source_transfer_survives_a_disambiguated_id(self):
        """
        Reading provenance by splitting on the separator recorded the "2" of a
        "…__2" id as the source instead of the transfer it came from.
        """
        self.stage('transfer_ref', f"{SHOW} - S01E01 - A.mkv")
        self.stage('transfer_ref', f"{SHOW} - S01E02 - B.mkv")
        result = self.sort(
            'transfer_ref', 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'),
        )
        self.index(result)

        for row in self.captures.recent(limit=10):
            self.assertNotEqual(row['source_ref'], '2')
            self.assertTrue(row['source_ref'])

    def test_movies_have_no_season_layer(self):
        self.stage('transfer_6', f"{FILM} [Bluray-1080p].mkv")
        self.sort('transfer_6', 'movies', os.path.join(self.movie_root, FILM))

        placed = self.tree()
        self.assertEqual(len(placed), 1)
        self.assertTrue(placed[0].startswith(f"movies/{FILM}/"))
        self.assertNotIn('/Season ', placed[0])

    def test_title_level_artwork_is_kept_beside_its_title(self):
        """It belongs to the series but to no episode, so it is not a slot."""
        self.stage('transfer_7', 'poster.jpg')
        result = self.sort('transfer_7', 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'))

        placed = self.tree()
        self.assertEqual(len(placed), 1)
        self.assertTrue(placed[0].startswith(f"shows/{SHOW}/_extras/"))
        self.assertTrue(placed[0].endswith('poster.jpg'))
        self.assertEqual(result.unsorted_count, 0)
        self.assertEqual(result.captures[0].kind, 'extras')

    def test_a_file_with_no_title_at_all_goes_to_unsorted(self):
        self.stage('transfer_7b', 'stray.mkv')
        result = self.sort('transfer_7b', 'tvshows', self.tv_root)

        placed = self.tree()
        self.assertEqual(len(placed), 1)
        self.assertTrue(placed[0].startswith('_unsorted/'))
        self.assertEqual(result.unsorted_count, 1)

    def test_unsorted_files_keep_their_original_path(self):
        self.stage('transfer_8', 'Season 01/artwork/poster.jpg')
        self.sort('transfer_8', '', os.path.join(self.tv_root, SHOW))
        placed = self.tree()
        self.assertTrue(placed[0].startswith('_unsorted/'))
        self.assertTrue(placed[0].endswith('Season 01/artwork/poster.jpg'))

    def test_in_flight_fragments_are_not_treated_as_backups(self):
        self.stage('transfer_9', '.rsync-partial/half-a-file.mkv')
        self.stage('transfer_9', f"{SHOW} - S01E01 - A.mkv")
        result = self.sort('transfer_9', 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'))

        self.assertEqual(sum(len(capture.files) for capture in result.captures), 1)
        self.assertFalse(any('half-a-file' in p for p in self.tree()))

    def test_a_transfer_that_displaced_nothing_creates_nothing(self):
        os.makedirs(self.layout.staging_dir('transfer_10'), exist_ok=True)
        result = self.sort('transfer_10', 'tvshows', os.path.join(self.tv_root, SHOW))

        self.assertEqual(result.captures, [])
        self.assertEqual(self.tree(), [])
        self.assertFalse(os.path.exists(self.layout.staging_dir('transfer_10')),
                         'the empty staging folder is cleared away')

    def test_missing_staging_folder_is_not_an_error(self):
        result = self.sort('transfer_never_ran', 'tvshows', self.tv_root)
        self.assertEqual(result.captures, [])
        self.assertEqual(result.errors, [])

    def test_staging_is_removed_once_everything_is_filed(self):
        self.stage('transfer_11', f"{SHOW} - S01E01 - A.mkv")
        self.sort('transfer_11', 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'))
        self.assertFalse(os.path.exists(self.layout.staging_dir('transfer_11')))

    def test_sorting_twice_is_safe(self):
        self.stage('transfer_12', f"{SHOW} - S01E01 - A.mkv")
        self.sort('transfer_12', 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'))
        again = self.sort('transfer_12', 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'))
        self.assertEqual(again.captures, [])
        self.assertEqual(len(self.tree()), 1)

    def test_unknown_media_type_goes_to_unsorted_rather_than_a_guess(self):
        self.stage('transfer_13', 'something.mkv')
        self.sort('transfer_13', '', self.tv_root)
        self.assertTrue(self.tree()[0].startswith('_unsorted/'))

    def test_staging_lives_outside_the_libraries(self):
        staging = self.layout.staging_dir('transfer_14')
        self.assertIn('.staging', staging)


# ===========================================================================
# Phase 4 — the index, rebuilt from the tree
# ===========================================================================

class IndexerTests(BackupsTestCase):
    def _one_capture(self, transfer_id='transfer_1', name=None):
        self.stage(transfer_id, name or f"{SHOW} - S01E01 - A.mkv")
        return self.sort(transfer_id, 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'))

    def test_rebuild_finds_everything_on_disk(self):
        self._one_capture('transfer_1')
        self._one_capture('transfer_2', f"{SHOW} - S01E02 - B.mkv")

        result = self.indexer.rebuild()
        self.assertEqual(result.indexed, 2)
        self.assertEqual(result.files, 2)
        self.assertEqual(self.captures.totals()['capture_count'], 2)

    def test_rebuild_needs_no_transfer_record(self):
        """
        The case the old recovery action could not handle: a backup whose
        transfer id does not resolve. Everything needed is in the path.
        """
        self._one_capture('webhook_12_1732000000')
        result = self.indexer.rebuild()
        self.assertEqual(result.indexed, 1)

        capture = self.captures.recent()[0]
        self.assertEqual(capture['library'], 'shows')
        self.assertEqual(capture['title'], SHOW)
        self.assertEqual(capture['season_number'], 1)
        self.assertEqual(capture['episode_number'], 1)

    def test_rebuild_is_idempotent(self):
        self._one_capture()
        first = self.indexer.rebuild()
        second = self.indexer.rebuild()
        self.assertEqual(first.indexed, second.indexed)
        self.assertEqual(self.captures.totals()['capture_count'], 1)

    def test_rebuild_keeps_a_pin(self):
        self._one_capture()
        self.indexer.rebuild()
        capture_id = self.captures.recent()[0]['capture_id']
        self.captures.update(capture_id, {'pinned': 1})

        self.indexer.rebuild()
        self.assertEqual(self.captures.get(capture_id)['pinned'], 1,
                         'a routine rebuild must not silently unpin')

    def test_rebuild_drops_entries_whose_files_are_gone(self):
        self._one_capture()
        self.indexer.rebuild()
        capture = self.captures.recent()[0]

        import shutil
        shutil.rmtree(self.layout.absolute(capture['capture_path']))

        result = self.indexer.rebuild()
        self.assertEqual(result.removed, 1)
        self.assertIsNone(self.captures.get(capture['capture_id']))

    def test_double_episode_is_indexed_under_both_slots(self):
        self._one_capture('transfer_d', f"{SHOW} - S01E01E02 - A.mkv")
        self.indexer.rebuild()

        capture_id = self.captures.recent()[0]['capture_id']
        keys = self.captures.slot_keys_for(capture_id)
        self.assertEqual(len(keys), 2)
        for key in keys:
            self.assertEqual(len(self.captures.captures_for_slot(key)), 1)

    def test_a_double_episode_lists_under_both_of_its_own_numbers(self):
        """
        The slot key is the authority on which episode a summary row is about.

        A double episode is filed under S01E01 and registered against both
        slots, so reading season/episode off the capture made the S01E02 row
        claim to be S01E01 — the page listed the same episode twice.
        """
        self.stage('transfer_dbl', f"{SHOW} - S01E01E02 - A.mkv")
        self.sort('transfer_dbl', 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'))
        self.indexer.rebuild()

        slots = self.captures.slots()
        self.assertEqual(len(slots), 2)
        self.assertEqual(
            sorted((s['season_number'], s['episode_number']) for s in slots),
            [(1, 1), (1, 2)],
        )

    def test_the_pinned_filter_keeps_only_what_holds_a_pinned_version(self):
        """An item is listed when any of its versions is pinned; a title likewise."""
        self.stage('transfer_one', f"{SHOW} - S01E01 - A.mkv")
        self.sort('transfer_one', 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'))
        self.stage('transfer_two', f"{SHOW} - S01E02 - B.mkv")
        self.sort('transfer_two', 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'))
        self.stage('transfer_mv', f"{FILM} [Bluray-1080p].mkv")
        self.sort('transfer_mv', 'movies', os.path.join(self.movie_root, FILM))
        self.indexer.rebuild()

        self.assertEqual(self.captures.slots(pinned=True), [], 'nothing is pinned yet')
        self.assertEqual(self.captures.count_slots(pinned=True), 0)
        self.assertEqual(self.captures.titles(pinned=True), [])

        second = next(row for row in self.captures.recent() if row['episode_number'] == 2)
        self.captures.update(second['capture_id'], {'pinned': 1})

        pinned = self.captures.slots(pinned=True)
        self.assertEqual([(s['season_number'], s['episode_number']) for s in pinned], [(1, 2)])
        self.assertEqual(self.captures.count_slots(pinned=True), 1)
        self.assertEqual(self.captures.count_slots(), 3, 'the full list is unchanged')
        self.assertEqual([t['title'] for t in self.captures.titles(pinned=True)], [SHOW])
        self.assertEqual(self.captures.titles(pinned=True)[0]['capture_count'], 2,
                         'the count still covers every version of the title')
        self.assertEqual(self.captures.slots(library='movies', pinned=True), [])

    def test_a_movie_slot_keeps_its_null_episode(self):
        """Movies have no episode code in the key, and must not gain one."""
        self.stage('transfer_mv', f"{FILM} [Bluray-1080p].mkv")
        self.sort('transfer_mv', 'movies', os.path.join(self.movie_root, FILM))
        self.indexer.rebuild()

        slots = self.captures.slots()
        self.assertEqual(len(slots), 1)
        self.assertIsNone(slots[0]['season_number'])
        self.assertIsNone(slots[0]['episode_number'])

    def test_unsorted_captures_are_indexed_separately(self):
        self.stage('transfer_u', 'stray.mkv')
        self.sort('transfer_u', '', os.path.join(self.tv_root, SHOW))
        result = self.indexer.rebuild()

        self.assertEqual(result.unsorted, 1)
        self.assertEqual(len(self.captures.by_kind('unsorted')), 1)
        self.assertEqual(self.captures.slots(), [], 'unsorted files are not slots')

    def test_title_extras_are_indexed_but_are_not_slots(self):
        self.stage('transfer_x', 'poster.jpg')
        self.sort('transfer_x', 'tvshows', os.path.join(self.tv_root, SHOW, 'Season 01'))
        self.indexer.rebuild()

        self.assertEqual(len(self.captures.by_kind('extras')), 1)
        self.assertEqual(self.captures.slots(), [])

    def test_slot_listing_counts_versions(self):
        self._one_capture('transfer_1')
        self._one_capture('transfer_2')
        self.indexer.rebuild()

        slots = self.captures.slots()
        self.assertEqual(len(slots), 1)
        self.assertEqual(slots[0]['version_count'], 2)

    def duplicates(self, episodes, aged=True):
        """
        Several capture folders sharing one id — what the earlier sorter left.

        Aged by default, because a real duplicate is one an old sorter wrote:
        the rebuild deliberately leaves anything touched in the last few minutes
        alone, since another instance may be writing into it right now.
        """
        shared = str(new_capture_id('transfer_dup'))
        made = []
        for episode in episodes:
            folder = os.path.join(
                self.backup_root, 'shows', SHOW, 'Season 01',
                f"S01E{episode:02d}", shared,
            )
            touch(os.path.join(folder, f"{SHOW} - S01E{episode:02d} - A.mkv"))
            made.append(folder)

        if aged:
            old = time.time() - 7 * 24 * 3600
            for folder in made:
                for name in os.listdir(folder):
                    os.utime(os.path.join(folder, name), (old, old))
                os.utime(folder, (old, old))
        return shared

    def test_a_duplicate_folder_name_is_repaired_rather_than_lost(self):
        """
        Two folders cannot share a name, because the name is the identity.

        Disks written by the earlier sorter hold pairs like this — one id per
        transfer, reused for every episode it displaced. Indexing one over the
        other would leave the second's files on disk and unreachable, so the
        rebuild renames it and indexes both.
        """
        self.duplicates((1, 2))

        result = self.indexer.rebuild()

        self.assertEqual(result.repaired, 1)
        self.assertEqual(result.indexed, 2, 'both versions are reachable')
        self.assertEqual(len(self.captures.slots()), 2)
        self.assertEqual(len(self.tree()), 2, 'no media was moved out of its slot')

    def test_a_duplicate_being_written_to_right_now_is_left_alone(self):
        """
        The backup disk can be shared, and this one cannot see the other
        instance's transfers. Renaming a folder mid-write would strand whatever
        is still arriving, so it is reported and retried next time instead.
        """
        self.duplicates((1, 2), aged=False)

        result = self.indexer.rebuild()

        self.assertEqual(result.repaired, 0)
        self.assertEqual(result.indexed, 1, 'the untouched one is still indexed')
        self.assertTrue(any('left' in error for error in result.errors), result.errors)
        self.assertEqual(len(self.tree()), 2, 'and nothing was moved or lost')

    def test_an_unreadable_capture_keeps_its_row_and_its_pin(self):
        """
        A transient read error must not cost someone their pin.

        The cleanup pass removes rows whose files are gone. A folder that could
        not be read this time round is not gone — treating it as such deleted
        the pin, the reason and the restore time, none of which the path holds.
        """
        self._one_capture('transfer_1')
        self.indexer.rebuild()
        capture_id = self.captures.recent()[0]['capture_id']
        self.captures.update(capture_id, {'pinned': 1})

        original = self.indexer.index_location

        def explode(location, carried=None):
            raise OSError('permission denied')

        self.indexer.index_location = explode
        try:
            result = self.indexer.rebuild()
        finally:
            self.indexer.index_location = original

        self.assertEqual(result.removed, 0, 'the row was not deleted')
        self.assertTrue(result.errors)
        still_there = self.captures.get(capture_id)
        self.assertIsNotNone(still_there)
        self.assertEqual(still_there['pinned'], 1, 'and the pin survived')

    def test_a_capture_whose_files_are_gone_still_loses_its_row(self):
        """The other half: an empty folder holds nothing to restore."""
        self._one_capture('transfer_1')
        self.indexer.rebuild()
        capture_id = self.captures.recent()[0]['capture_id']

        capture_dir = self.layout.absolute(self.captures.get(capture_id)['capture_path'])
        for name in os.listdir(capture_dir):
            os.remove(os.path.join(capture_dir, name))

        result = self.indexer.rebuild()

        self.assertEqual(result.removed, 1)
        self.assertIsNone(self.captures.get(capture_id))

    def test_repairing_twice_does_not_stack_suffixes(self):
        self.duplicates((1, 2, 3))

        self.indexer.rebuild()
        second = self.indexer.rebuild()

        self.assertEqual(second.repaired, 0, 'the tree is already consistent')
        self.assertEqual(second.indexed, 3)
        for row in self.captures.recent(limit=10):
            self.assertIsNotNone(
                parse_capture_id(row['capture_id']),
                f"{row['capture_id']} is no longer a readable capture id",
            )


# ===========================================================================
# Stand-ins shared with the Backup Engine's tests
# ===========================================================================

class _TransferSpy:
    """The transfer model surface a restore uses."""

    def __init__(self):
        self.rows = {}
        self.logs = []

    def create(self, data):
        self.rows[data['transfer_id']] = dict(data)

    def get(self, transfer_id):
        return self.rows.get(transfer_id)

    def update(self, transfer_id, updates):
        self.rows.setdefault(transfer_id, {}).update(updates)
        return True

    def add_log(self, transfer_id, message):
        self.logs.append((transfer_id, message))


class ActiveTransferDetectionTests(BackupsTestCase):
    """
    What counts as "a transfer is still running".

    `Transfer.get_active()` used to return the entire table behind a docstring
    promising active ones, so ten COMPLETED transfers read as ten running ones.
    """

    def setUp(self):
        super().setUp()
        from models.transfer import Transfer
        self.transfers = Transfer(self.db)
        self.service = BackupsService(
            self.config, self.db, self.captures, self.transfers,
            coordinator=FakeCoordinator(FakeQueue()),
        )

    def add(self, transfer_id, status):
        self.transfers.create({
            'transfer_id': transfer_id, 'media_type': 'tvshows',
            'folder_name': SHOW, 'source_path': '/x', 'dest_path': '/y',
            'operation_type': 'folder', 'status': status,
        })
        self.transfers.update(transfer_id, {'status': status})

    def test_finished_transfers_are_not_active(self):
        for index, status in enumerate(('completed', 'failed', 'cancelled')):
            self.add(f"t{index}", status)
        self.assertEqual(self.transfers.get_active(), [])

    def test_the_four_unfinished_statuses_are_active(self):
        for index, status in enumerate(('running', 'pending', 'queued', 'paused')):
            self.add(f"a{index}", status)
        self.assertEqual(len(self.transfers.get_active()), 4)


def _settings_service(config, db):
    """
    The real resolver over a real settings table.

    Deliberately not a stand-in: an earlier double answered `set_bool`, which
    the resolver does not have, and hid an AttributeError that crashed every
    attempt to save the retention rule.
    """
    from models.settings import AppSettings
    from services.settings_service import SettingsService
    return SettingsService(config, AppSettings(db))


if __name__ == '__main__':
    unittest.main()
