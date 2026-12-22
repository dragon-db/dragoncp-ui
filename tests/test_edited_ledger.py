#!/usr/bin/env python3
"""
A file whose tracks were edited here reads as the file it was made from (2.4.5).

Sonarr, Radarr and the remote server still hold the file as it was before
Edit tracks changed it. Everything that compares by size therefore saw a
different file: the Library tab said "Out of sync", and the safety check said
the sync "would update" it, while the real copy leaves it alone.

`services/edited_ledger.py` is the one record they read. These tests cover the
record itself, the Library tab's measurements, the comparison they feed, and
the safety check's report.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from services import edited_ledger, library_compare as cmp, local_library
from services.edited_ledger import EditedLedger
from services.local_library import LocalLibrary
from services.sync_engine import stages as S
from services.sync_engine.engine import SETTLE_SECONDS, SyncEngine
from services.transfer_service import SSH, TransferRoute, TransferService
from tests.test_sync_engine import EngineTestCase
from tests.test_transfer_routing import FakeConfig as TransferConfig

SHOW = 'Example Show (2020)'
EP1 = 'Example Show - S01E01 - Alpha [WEBDL-1080p].mkv'
EP2 = 'Example Show - S01E02 - Bravo [WEBDL-1080p].mkv'
FILM = 'Example Film (2021)'
FILM_FILE = 'Example Film (2021) [Bluray-1080p].mkv'


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class _Base(unittest.TestCase):
    """A library on disk and an edit record the test writes by hand."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.roots = {'movies': os.path.join(self.tmp.name, 'movies'),
                      'tvshows': os.path.join(self.tmp.name, 'tv_shows'),
                      'anime': os.path.join(self.tmp.name, 'anime')}
        for root in self.roots.values():
            os.makedirs(root)
        self.rows = []
        self.reads = 0
        self.clock = Clock()
        self.ledger = EditedLedger(self.read, lambda: self.roots, clock=self.clock)
        edited_ledger.configure(self.ledger)
        self.addCleanup(edited_ledger.configure, None)
        self.addCleanup(local_library._SIZES.clear)
        local_library._SIZES.clear()

    def read(self):
        self.reads += 1
        return list(self.rows)

    def put(self, library, rel, size):
        path = os.path.join(self.roots[library], *rel.split('/'))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as handle:
            handle.write(b'x' * size)
        return path

    def edit(self, library, rel, origin_size, now_size=None):
        """Edit tracks rewrote the file: it is `now_size` bytes, it was `origin_size`."""
        path = os.path.join(self.roots[library], *rel.split('/'))
        if now_size is not None:
            with open(path, 'wb') as handle:
                handle.write(b'y' * now_size)
        st = os.stat(path)
        self.rows.insert(0, {'library': library, 'path': rel, 'size_after': st.st_size,
                             'mtime_after': int(st.st_mtime), 'origin_size': origin_size})
        self.ledger.forget()
        return path


class LedgerTests(_Base):
    def test_an_edited_file_is_measured_at_its_size_before_the_edit(self):
        path = self.put('tvshows', f"{SHOW}/Season 01/{EP1}", 1000)
        self.edit('tvshows', f"{SHOW}/Season 01/{EP1}", 1000, now_size=940)
        st = os.stat(path)
        self.assertEqual(st.st_size, 940)
        self.assertEqual(self.ledger.as_arrived(path, st.st_size, st.st_mtime), 1000)
        self.assertTrue(self.ledger.is_edited(path))

    def test_a_file_nobody_edited_keeps_its_size(self):
        path = self.put('tvshows', f"{SHOW}/Season 01/{EP2}", 500)
        st = os.stat(path)
        self.assertEqual(self.ledger.as_arrived(path, st.st_size, st.st_mtime), 500)
        self.assertFalse(self.ledger.is_edited(path))

    def test_a_file_changed_since_the_edit_is_no_longer_the_edited_one(self):
        """A sync replaced it, or something else wrote it: its real size counts."""
        rel = f"{SHOW}/Season 01/{EP1}"
        path = self.put('tvshows', rel, 1000)
        self.edit('tvshows', rel, 1000, now_size=940)
        with open(path, 'wb') as handle:
            handle.write(b'z' * 2000)
        st = os.stat(path)
        self.assertEqual(self.ledger.as_arrived(path, st.st_size, st.st_mtime), 2000)
        self.assertFalse(self.ledger.is_edited(path))

    def test_the_same_size_at_another_time_is_not_the_edited_file(self):
        rel = f"{SHOW}/Season 01/{EP1}"
        path = self.put('tvshows', rel, 1000)
        self.edit('tvshows', rel, 1000, now_size=940)
        st = os.stat(path)
        os.utime(path, (st.st_atime, st.st_mtime + 30))
        self.assertEqual(self.ledger.as_arrived(path, 940, os.stat(path).st_mtime), 940)

    def test_the_last_edit_of_a_file_is_the_one_that_counts(self):
        rel = f"{SHOW}/Season 01/{EP1}"
        path = self.put('tvshows', rel, 1000)
        self.edit('tvshows', rel, 1000, now_size=940)
        self.edit('tvshows', rel, 1000, now_size=900)
        st = os.stat(path)
        self.assertEqual(self.ledger.as_arrived(path, st.st_size, st.st_mtime), 1000)

    def test_a_file_that_is_gone_is_not_edited(self):
        rel = f"{SHOW}/Season 01/{EP1}"
        path = self.put('tvshows', rel, 1000)
        self.edit('tvshows', rel, 1000, now_size=940)
        os.remove(path)
        self.assertFalse(self.ledger.is_edited(path))

    def test_the_record_is_read_once_and_kept_for_a_while(self):
        rel = f"{SHOW}/Season 01/{EP1}"
        path = self.put('tvshows', rel, 1000)
        self.edit('tvshows', rel, 1000, now_size=940)
        for _ in range(50):
            self.ledger.is_edited(path)
        self.assertEqual(self.reads, 1, 'a list redrawn every few seconds must not re-read it')
        self.clock.now += edited_ledger.FRESH_SECONDS + 1
        self.ledger.is_edited(path)
        self.assertEqual(self.reads, 2)

    def test_an_edit_just_made_is_seen_at_once(self):
        rel = f"{SHOW}/Season 01/{EP1}"
        path = self.put('tvshows', rel, 1000)
        self.assertFalse(self.ledger.is_edited(path))
        self.edit('tvshows', rel, 1000, now_size=940)     # calls forget()
        self.assertTrue(self.ledger.is_edited(path))

    def test_the_generation_moves_only_when_something_changed(self):
        rel = f"{SHOW}/Season 01/{EP1}"
        path = self.put('tvshows', rel, 1000)
        self.ledger.is_edited(path)
        first = self.ledger.generation
        self.ledger.forget()
        self.ledger.is_edited(path)
        self.assertEqual(self.ledger.generation, first, 'a re-read that found the same')
        self.edit('tvshows', rel, 1000, now_size=940)
        self.ledger.is_edited(path)
        self.assertEqual(self.ledger.generation, first + 1)

    def test_a_record_that_cannot_be_read_keeps_the_last_answer(self):
        rel = f"{SHOW}/Season 01/{EP1}"
        path = self.put('tvshows', rel, 1000)
        self.edit('tvshows', rel, 1000, now_size=940)
        self.assertTrue(self.ledger.is_edited(path))

        def broken():
            raise RuntimeError('database is locked')
        self.ledger._rows = broken
        self.ledger.forget()
        self.assertTrue(self.ledger.is_edited(path))

    def test_with_no_record_registered_nothing_is_edited(self):
        path = self.put('tvshows', f"{SHOW}/Season 01/{EP1}", 1000)
        edited_ledger.configure(None)
        self.assertEqual(edited_ledger.as_arrived(path, 1000, 5), 1000)
        self.assertEqual(edited_ledger.edited_among(os.path.dirname(path), [EP1]), [])
        self.assertEqual(edited_ledger.generation(), 0)

    def test_which_of_a_folders_files_are_edited(self):
        season = f"{SHOW}/Season 01"
        self.put('tvshows', f"{season}/{EP1}", 1000)
        self.put('tvshows', f"{season}/{EP2}", 800)
        self.edit('tvshows', f"{season}/{EP1}", 1000, now_size=940)
        folder = os.path.join(self.roots['tvshows'], SHOW, 'Season 01')
        self.assertEqual(edited_ledger.edited_among(folder, [EP1, EP2, 'not here.mkv']), [EP1])


class LibraryTabTests(_Base):
    """What the Sonarr and Radarr Library tabs measure and conclude."""

    def library(self):
        class Config:
            def __init__(self, roots):
                self.values = {'MOVIE_DEST_PATH': roots['movies'],
                               'TVSHOW_DEST_PATH': roots['tvshows'],
                               'ANIME_DEST_PATH': roots['anime']}

            def get(self, key, default=''):
                return self.values.get(key, default)
        return LocalLibrary(Config(self.roots))

    def test_a_seasons_sizes_are_the_sizes_the_service_knows(self):
        season = f"{SHOW}/Season 01"
        self.put('tvshows', f"{season}/{EP1}", 1000)
        self.put('tvshows', f"{season}/{EP2}", 800)
        folder = os.path.join(self.roots['tvshows'], SHOW, 'Season 01')
        self.assertEqual(sorted(local_library.media_sizes_in(folder)), [800, 1000])
        self.edit('tvshows', f"{season}/{EP1}", 1000, now_size=940)
        self.ledger.is_edited(os.path.join(folder, EP1))    # the record is re-read
        self.assertEqual(sorted(local_library.media_sizes_in(folder)), [800, 1000],
                         'still 1000: what Sonarr holds for that episode')

    def test_an_edit_in_place_is_seen_though_the_folder_did_not_change(self):
        """mkvpropedit writes into the file: the folder's own time stays as it was."""
        season = f"{SHOW}/Season 01"
        path = self.put('tvshows', f"{season}/{EP1}", 1000)
        folder = os.path.dirname(path)
        stamp = os.stat(folder).st_mtime_ns
        self.assertEqual(local_library.media_sizes_in(folder), [1000])
        with open(path, 'r+b') as handle:           # grows in place, as a header edit can
            handle.seek(0, os.SEEK_END)
            handle.write(b'y' * 12)
        os.utime(folder, ns=(stamp, stamp))
        self.edit('tvshows', f"{season}/{EP1}", 1000)
        self.ledger.is_edited(path)
        self.assertEqual(local_library.media_sizes_in(folder), [1000])

    def test_one_files_size(self):
        path = self.put('movies', f"{FILM}/{FILM_FILE}", 5000)
        self.edit('movies', f"{FILM}/{FILM_FILE}", 5000, now_size=4700)
        self.assertEqual(local_library.size_of_path(path), 5000)
        self.assertEqual(os.path.getsize(path), 4700)

    def test_an_edited_film_reads_in_sync(self):
        self.put('movies', f"{FILM}/{FILM_FILE}", 5000)
        library = self.library()
        record = library.find('Example Film', 2021)
        self.assertIsNotNone(record)
        movie = {'hasFile': True, 'sizeOnDisk': 5000,
                 'movieFile': {'relativePath': FILM_FILE, 'size': 5000}}
        before = cmp.compare_movie(movie, library.files_of(record), service='Radarr')
        self.assertEqual(before['state'], cmp.IN_SYNC)

        self.edit('movies', f"{FILM}/{FILM_FILE}", 5000, now_size=4700)
        after = cmp.compare_movie(movie, library.files_of(record), service='Radarr')
        self.assertEqual(after['state'], cmp.IN_SYNC,
                         'removing subtitle tracks made it smaller; it is still that film')

    def test_a_film_radarr_really_upgraded_still_reads_different(self):
        self.put('movies', f"{FILM}/{FILM_FILE}", 5000)
        self.edit('movies', f"{FILM}/{FILM_FILE}", 5000, now_size=4700)
        library = self.library()
        record = library.find('Example Film', 2021)
        upgraded = {'hasFile': True, 'sizeOnDisk': 9000,
                    'movieFile': {'relativePath': 'Example Film (2021) [Remux-2160p].mkv',
                                  'size': 9000}}
        result = cmp.compare_movie(upgraded, library.files_of(record), service='Radarr')
        self.assertEqual(result['state'], cmp.OUT_OF_SYNC)

    def test_an_edited_episode_reads_in_sync(self):
        season = f"{SHOW}/Season 01"
        self.put('tvshows', f"{season}/{EP1}", 1000)
        self.put('tvshows', f"{season}/{EP2}", 800)
        self.edit('tvshows', f"{season}/{EP1}", 1000, now_size=940)
        library = self.library()
        record = library.find('Example Show', 2020)
        episodes = [
            {'seasonNumber': 1, 'episodeNumber': 1, 'hasFile': True, 'episodeFileId': 11,
             'title': 'Alpha', 'monitored': True},
            {'seasonNumber': 1, 'episodeNumber': 2, 'hasFile': True, 'episodeFileId': 12,
             'title': 'Bravo', 'monitored': True},
        ]
        files = [{'id': 11, 'relativePath': f"Season 01/{EP1}", 'size': 1000},
                 {'id': 12, 'relativePath': f"Season 01/{EP2}", 'size': 800}]
        result = cmp.compare_series(episodes, files, library.files_of(record),
                                    [{'seasonNumber': 1, 'monitored': True}], service='Sonarr')
        self.assertEqual(result['counts'][cmp.DIFFERENT], 0, result['counts'])
        self.assertEqual(result['counts'][cmp.IN_SYNC], 2)


class DryRunTests(_Base):
    """The safety check's own reading of rsync's list."""

    def parse(self, stdout, dest):
        service = TransferService.__new__(TransferService)
        service.config = type('Config', (), {'get': lambda _self, _key, default='': default})()
        return service._parse_dry_run_output(stdout, '', dest, 'tvshows')

    def test_an_edited_file_rsync_lists_is_named_as_edited(self):
        season = f"{SHOW}/Season 01"
        self.put('tvshows', f"{season}/{EP1}", 1000)
        self.edit('tvshows', f"{season}/{EP1}", 1000, now_size=940)
        dest = os.path.join(self.roots['tvshows'], SHOW, 'Season 01')
        result = self.parse(f">f.s....... {EP1}\n>f+++++++++ {EP2}\n", dest)
        self.assertEqual(result['edited_files'], [EP1])
        self.assertEqual(result['edited_count'], 1)
        self.assertEqual(result['incoming_files'], [EP1, EP2],
                         'what rsync said is kept as it is for everything that decides')
        self.assertEqual(result['change_count'], 2,
                         'and it still counts as something to copy: a newer remote '
                         'copy of that name would be fetched')

    def test_nothing_edited_reports_nothing(self):
        dest = os.path.join(self.roots['tvshows'], SHOW, 'Season 01')
        os.makedirs(dest)
        result = self.parse(f">f+++++++++ {EP2}\n", dest)
        self.assertEqual((result['edited_files'], result['edited_count']), ([], 0))


@unittest.skipUnless(shutil.which('rsync'), 'rsync is not installed')
class KeptOrWrittenOverTests(_Base):
    """
    An edited file is kept only when it is the newer one (2.4.5).

    The safety check and the copy are the service's own rsync commands, run
    between two local folders. The check has to say what the copy then does,
    whichever side is newer.
    """

    REMOTE_BYTES = b'r' * 1000
    EDITED_BYTES = b'y' * 940
    EDIT_TIME = 1_700_000_000

    def setUp(self):
        super().setUp()
        root = self.tmp.name
        self.remote = os.path.join(root, 'remote', SHOW, 'Season 01')
        self.dest = os.path.join(self.roots['tvshows'], SHOW, 'Season 01')
        self.staging = os.path.join(root, 'backups', '.staging', 't1')
        os.makedirs(self.remote)
        model = MagicMock()
        model.get.return_value = {'transfer_id': 't1', 'operation_type': 'folder',
                                  'is_simulation': 0}
        self.service = TransferService(
            TransferConfig({'TVSHOW_DEST_PATH': self.roots['tvshows'],
                            'MOVIE_DEST_PATH': self.roots['movies']}),
            MagicMock(), model, None, None)
        # The "remote server" is a local folder, so no SSH is involved.
        self.service.resolve_route = lambda source, trailing_slash=True: TransferRoute(
            SSH, source.rstrip('/') + ('/' if trailing_slash else ''), [])

    def episode(self, name, remote_is):
        """`name` was edited here at EDIT_TIME; the remote file is older or newer."""
        rel = f"{SHOW}/Season 01/{name}"
        self.put('tvshows', rel, 1000)
        path = os.path.join(self.dest, name)
        with open(path, 'wb') as handle:
            handle.write(self.EDITED_BYTES)
        os.utime(path, (self.EDIT_TIME, self.EDIT_TIME))
        self.edit('tvshows', rel, 1000)
        with open(os.path.join(self.remote, name), 'wb') as handle:
            handle.write(self.REMOTE_BYTES)
        when = self.EDIT_TIME + (3600 if remote_is == 'newer' else -3600)
        os.utime(os.path.join(self.remote, name), (when, when))

    def check(self):
        result = self.service.perform_dry_run_rsync(self.remote, self.dest)
        self.assertTrue(result['safe_to_sync'], result['reason'])
        return result

    def copy(self):
        """Run the command the real copy runs, to its end."""
        process = MagicMock()
        process.poll.return_value = None
        process.pid = 4242
        with patch('services.transfer_service.subprocess.Popen', return_value=process) as popen, \
                patch('services.transfer_service.threading.Thread'), \
                patch('services.transfer_service.test_mode_enabled', return_value=False):
            self.assertTrue(self.service.start_rsync_process(
                't1', self.remote, self.dest, 'folder', self.staging))
        command = popen.call_args[0][0]
        self.assertIn('--update', command, 'the copy this check has to agree with')
        done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(done.returncode, 0, done.stderr)

    def here(self, name):
        with open(os.path.join(self.dest, name), 'rb') as handle:
            return handle.read()

    def test_an_edit_newer_than_the_remote_file_is_kept(self):
        self.episode(EP1, remote_is='older')
        result = self.check()
        self.assertEqual(result['edited_files'], [EP1])
        self.assertEqual(result['edited_count'], 1)
        self.assertEqual(result['edited_replaced_files'], [])
        self.assertEqual(result['edited_replaced_count'], 0)
        self.assertTrue(result['edited_replaced_sure'])
        self.copy()
        self.assertEqual(self.here(EP1), self.EDITED_BYTES, 'and the copy did keep it')

    def test_a_remote_file_newer_than_the_edit_is_said_to_write_over_it(self):
        self.episode(EP1, remote_is='newer')
        result = self.check()
        self.assertEqual(result['edited_files'], [], 'not promised as kept')
        self.assertEqual(result['edited_count'], 0)
        self.assertEqual(result['edited_replaced_files'], [EP1])
        self.assertEqual(result['edited_replaced_count'], 1)
        self.assertTrue(result['edited_replaced_sure'])
        self.assertIn(EP1, result['incoming_files'], 'it is a file the copy brings')
        self.copy()
        self.assertEqual(self.here(EP1), self.REMOTE_BYTES, 'and the copy did write over it')
        with open(os.path.join(self.staging, EP1), 'rb') as handle:
            self.assertEqual(handle.read(), self.EDITED_BYTES,
                             'the edited file is the one set aside for Backups')

    def test_each_edited_file_is_sorted_on_its_own(self):
        self.episode(EP1, remote_is='older')
        self.episode(EP2, remote_is='newer')
        result = self.check()
        self.assertEqual(result['edited_files'], [EP1])
        self.assertEqual(result['edited_replaced_files'], [EP2])
        self.copy()
        self.assertEqual(self.here(EP1), self.EDITED_BYTES)
        self.assertEqual(self.here(EP2), self.REMOTE_BYTES)

    def test_the_same_time_on_both_sides_is_written_over(self):
        """rsync skips a file only when the one here is strictly newer."""
        self.episode(EP1, remote_is='older')
        os.utime(os.path.join(self.remote, EP1), (self.EDIT_TIME, self.EDIT_TIME))
        result = self.check()
        self.assertEqual(result['edited_replaced_files'], [EP1])
        self.copy()
        self.assertEqual(self.here(EP1), self.REMOTE_BYTES)

    # -- only what rsync says outright is "kept" -------------------------------

    def second_listing(self, returncode, stdout='', stderr=''):
        """The first dry run is the real one; the one that sorts edited files answers this."""
        real = self.service._dry_run_with_fallback

        def run(label, *args, **kwargs):
            if 'edited files' in label:
                return subprocess.CompletedProcess([], returncode, stdout, stderr)
            return real(label, *args, **kwargs)

        return patch.object(self.service, '_dry_run_with_fallback', side_effect=run)

    def engine_reads(self, result, also_arriving=()):
        """(would the sync close without a copy, the files it asks Jellyfin about)."""
        run = {'options': {}, 'dest_path': self.dest}
        result = dict(result, incoming_files=list(result['incoming_files']) + list(also_arriving))
        return (SyncEngine._nothing_to_copy(run, result, []),
                SyncEngine._files_replaced(run, [], result))

    def assert_not_promised(self, result, name=EP1):
        self.assertEqual(result['rsync_exit_code'], 0, 'the first listing was complete')
        self.assertEqual(result['edited_files'], [], 'not promised as kept')
        self.assertEqual(result['edited_replaced_files'], [name])
        self.assertFalse(result['edited_replaced_sure'])
        skipped, asked_about = self.engine_reads(result)
        self.assertFalse(skipped, 'the copy runs')
        self.assertEqual(asked_about, [os.path.join(self.dest, name)],
                         'and someone watching it still holds the sync')

    def test_a_second_listing_cut_short_by_a_vanishing_file_promises_nothing(self):
        # Exit 24: the remote file was not there for a moment, so it is not
        # listed. That is not rsync saying the copy keeps the edit.
        self.episode(EP1, remote_is='newer')
        with self.second_listing(24, 'sending incremental file list\n', 'file has vanished'):
            result = self.check()
        self.assert_not_promised(result)
        # The file is there again when the copy runs, and it is the newer one.
        self.copy()
        self.assertEqual(self.here(EP1), self.REMOTE_BYTES)

    def test_a_complete_second_listing_that_does_not_name_the_file_promises_nothing(self):
        # Exit 0, and the file is neither arriving nor said to be newer here:
        # gone from the remote server between the two listings.
        self.episode(EP1, remote_is='newer')
        with self.second_listing(0, 'sending incremental file list\n.d          ./\n'):
            result = self.check()
        self.assert_not_promised(result)

    def test_kept_is_what_rsync_calls_newer_here(self):
        self.episode(EP1, remote_is='older')
        self.episode(EP2, remote_is='older')
        listing = f'sending incremental file list\n{EP1} is newer\n.d          ./\n'
        with self.second_listing(0, listing):
            result = self.check()
        self.assertEqual(result['edited_files'], [EP1])
        self.assertEqual(result['edited_replaced_files'], [EP2], 'not named: not promised')
        self.assertFalse(result['edited_replaced_sure'])
        skipped, asked_about = self.engine_reads(result)
        self.assertFalse(skipped)
        self.assertEqual(asked_about, [os.path.join(self.dest, EP2)])

    def test_a_file_both_arriving_and_called_newer_is_not_kept(self):
        # Cannot happen in one listing; if it ever does, arriving wins.
        self.episode(EP1, remote_is='older')
        listing = f'{EP1} is newer\n>f.st...... {EP1}\n'
        with self.second_listing(0, listing):
            result = self.check()
        self.assertEqual(result['edited_files'], [])
        self.assertEqual(result['edited_replaced_files'], [EP1])

    def test_the_real_listing_names_the_kept_file_and_the_sync_closes(self):
        # No stand-in: rsync itself says "is newer", and that is what closes it.
        self.episode(EP1, remote_is='older')
        result = self.check()
        self.assertEqual(result['edited_files'], [EP1])
        self.assertTrue(result['edited_replaced_sure'])
        skipped, asked_about = self.engine_reads(result)
        self.assertTrue(skipped)
        self.assertEqual(asked_about, [])

    def test_a_kept_file_in_a_sub_folder_is_named_with_its_folder(self):
        nested = f'Extras/{EP1}'
        os.makedirs(os.path.join(self.remote, 'Extras'))
        os.makedirs(os.path.join(self.dest, 'Extras'), exist_ok=True)
        self.episode(nested, remote_is='older')
        result = self.check()
        self.assertEqual(result['edited_files'], [nested])
        self.assertTrue(result['edited_replaced_sure'])

    def test_when_rsync_cannot_say_no_file_is_promised_as_kept(self):
        self.episode(EP1, remote_is='older')
        real = subprocess.run

        def run(command, **kwargs):
            if '--update' in command:
                return subprocess.CompletedProcess(command, 12, stdout='', stderr='broken')
            return real(command, **kwargs)

        with patch('services.transfer_service.subprocess.run', side_effect=run):
            result = self.check()
        self.assertEqual(result['edited_files'], [])
        self.assertEqual(result['edited_replaced_files'], [EP1])
        self.assertFalse(result['edited_replaced_sure'])
        self.assertTrue(result['safe_to_sync'], 'the sync is still allowed')

    def test_when_the_second_question_times_out_no_file_is_promised_as_kept(self):
        self.episode(EP1, remote_is='older')
        real = subprocess.run

        def run(command, **kwargs):
            if '--update' in command:
                raise subprocess.TimeoutExpired(command, 300)
            return real(command, **kwargs)

        with patch('services.transfer_service.subprocess.run', side_effect=run):
            result = self.check()
        self.assertEqual(result['edited_replaced_files'], [EP1])
        self.assertFalse(result['edited_replaced_sure'])
        self.assertTrue(result['safe_to_sync'])

    def test_with_nothing_edited_rsync_is_asked_once(self):
        with open(os.path.join(self.remote, EP2), 'wb') as handle:
            handle.write(self.REMOTE_BYTES)
        os.makedirs(self.dest)
        real = subprocess.run
        asked = []

        def run(command, **kwargs):
            asked.append(command)
            return real(command, **kwargs)

        with patch('services.transfer_service.subprocess.run', side_effect=run):
            result = self.check()
        self.assertEqual(len(asked), 1, 'no second login to the remote server')
        self.assertEqual(result['edited_replaced_files'], [])
        self.assertEqual(result['incoming_files'], [EP2])


class SafetyStageTests(EngineTestCase):
    """What the Safety stage tells a person."""

    def checked(self, **result):
        self.coordinator.transfer_service.result.update(result)
        run = self.sonarr(self.series_webhook('e1', 1))
        self.clock.advance(SETTLE_SECONDS)
        self.tick()
        return run.run_id

    def test_an_edited_file_is_kept_not_copied(self):
        run_id = self.checked(incoming_count=2, incoming_files=[EP1, EP2],
                              edited_count=1, edited_files=[EP1])
        stage = self.stage(run_id, S.SAFETY)
        self.assertIn('1 file(s) to copy, 1 edited here and kept,', stage['summary'])
        self.assertEqual(stage['detail']['incoming_count'], 1)
        self.assertEqual(stage['detail']['incoming_files'], [EP2])
        self.assertEqual(stage['detail']['edited_files'], [EP1])
        self.assertEqual(stage['detail']['edited_count'], 1)
        self.assertEqual(self.get_run(run_id)['state'], S.TRANSFERRING)

    def test_an_old_version_that_was_edited_is_named_before_the_copy(self):
        new = 'Example Show - S01E01 - Alpha [Bluray-1080p].mkv'
        plan = {'replaced': [{'old': EP1, 'by': [new], 'sidecars': []},
                             {'old': EP2, 'by': [new], 'sidecars': []}], 'kept': []}
        with patch('services.sync_engine.engine.edited_ledger.edited_among',
                   side_effect=lambda folder, names: [n for n in names if n == EP1]):
            run_id = self.checked(incoming_count=1, incoming_files=[new], replace_plan=plan)
        stage = self.stage(run_id, S.SAFETY)
        self.assertIn('2 old version(s) to replace (kept in Backups; 1 of them edited here),',
                      stage['summary'])
        self.assertEqual(stage['detail']['replaced_edited_files'], [EP1])
        self.assertEqual(stage['detail']['replaced_edited_count'], 1)

    def test_an_edited_file_a_newer_remote_file_writes_over_is_said_so(self):
        run_id = self.checked(incoming_count=2, incoming_files=[EP1, EP2],
                              edited_count=0, edited_files=[],
                              edited_replaced_count=1, edited_replaced_files=[EP1],
                              edited_replaced_sure=True)
        stage = self.stage(run_id, S.SAFETY)
        self.assertIn('2 file(s) to copy, 1 of them over a file edited here (the remote '
                      'file is newer; the edited one is kept in Backups),', stage['summary'])
        self.assertNotIn('edited here and kept', stage['summary'])
        self.assertEqual(stage['detail']['incoming_files'], [EP1, EP2],
                         'it is copied, so it is counted as copied')
        self.assertEqual(stage['detail']['overwritten_edited_files'], [EP1])
        self.assertEqual(stage['detail']['overwritten_edited_count'], 1)
        self.assertTrue(stage['detail']['overwritten_edited_sure'])
        self.assertEqual(stage['detail']['edited_count'], 0)

    def test_kept_and_written_over_are_told_apart_in_one_sync(self):
        run_id = self.checked(incoming_count=2, incoming_files=[EP1, EP2],
                              edited_count=1, edited_files=[EP1],
                              edited_replaced_count=1, edited_replaced_files=[EP2],
                              edited_replaced_sure=True)
        stage = self.stage(run_id, S.SAFETY)
        self.assertIn('1 file(s) to copy, 1 of them over a file edited here (the remote '
                      'file is newer; the edited one is kept in Backups), '
                      '1 edited here and kept,', stage['summary'])
        self.assertEqual(stage['detail']['incoming_files'], [EP2])
        self.assertEqual(stage['detail']['edited_files'], [EP1])
        self.assertEqual(stage['detail']['overwritten_edited_files'], [EP2])

    def test_when_rsync_could_not_say_the_report_does_not_promise(self):
        run_id = self.checked(incoming_count=1, incoming_files=[EP1],
                              edited_count=0, edited_files=[],
                              edited_replaced_count=1, edited_replaced_files=[EP1],
                              edited_replaced_sure=False)
        stage = self.stage(run_id, S.SAFETY)
        self.assertIn('1 of them possibly over a file edited here (rsync could not say '
                      'which side is newer', stage['summary'])
        self.assertFalse(stage['detail']['overwritten_edited_sure'])
        self.assertNotIn('edited here and kept', stage['summary'])

    def test_with_nothing_edited_the_sentence_is_as_before(self):
        run_id = self.checked(incoming_count=2, incoming_files=[EP1, EP2])
        stage = self.stage(run_id, S.SAFETY)
        self.assertIn('Safe to sync: 2 file(s) to copy, 0 old version(s) to replace',
                      stage['summary'])
        self.assertNotIn('edited here', stage['summary'])
        self.assertEqual(stage['detail']['edited_count'], 0)

    def test_a_sync_whose_only_listed_file_is_edited_and_kept_runs_no_copy(self):
        """rsync has said the copy keeps it (`_sort_edited`), so there is nothing
        for a copy to do. Until that was asked the copy had to run to find out."""
        run_id = self.checked(incoming_count=1, incoming_files=[EP1], edited_count=1,
                              edited_files=[EP1], rsync_exit_code=0, change_count=1)
        self.assertEqual(self.get_run(run_id)['state'], S.COMPLETED)
        summary = self.stage(run_id, S.SAFETY)['summary']
        self.assertIn('Nothing to copy: the only difference is 1 file(s) edited here', summary)
        self.assertIn('0 file(s) to copy, 1 edited here and kept', summary)

    def test_a_sync_whose_only_listed_file_is_written_over_still_runs_its_copy(self):
        """The remote file is the newer one: the copy brings it, and closing the
        sync here would skip that."""
        run_id = self.checked(incoming_count=1, incoming_files=[EP1], edited_count=0,
                              edited_files=[], edited_replaced_count=1,
                              edited_replaced_files=[EP1], rsync_exit_code=0,
                              change_count=1)
        self.assertEqual(self.get_run(run_id)['state'], S.TRANSFERRING)

    def test_one_rsync_could_not_place_still_runs_its_copy(self):
        run_id = self.checked(incoming_count=1, incoming_files=[EP1], edited_count=0,
                              edited_files=[], edited_replaced_count=1,
                              edited_replaced_files=[EP1], edited_replaced_sure=False,
                              rsync_exit_code=0, change_count=1)
        self.assertEqual(self.get_run(run_id)['state'], S.TRANSFERRING)


if __name__ == '__main__':
    unittest.main()
