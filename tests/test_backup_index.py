#!/usr/bin/env python3
"""
The Backups index: the check against the folder, the restore link of every
version, the review list, and the leftovers that are no version at all.

Real folders and a real database, like the engine's own tests.

Media names are synthetic.
"""

import os
import shutil
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from services.backup_engine import index as I  # noqa: E402
from services.backup_engine import stages as S  # noqa: E402
from services.backups import files as file_facts  # noqa: E402
from services.backups.files import MANIFEST_NAME  # noqa: E402
from tests.test_backup_engine import SEASON, EngineCase, episode  # noqa: E402
from tests.test_backups import FILM, SHOW, touch  # noqa: E402


def age(path, seconds=3600):
    """Make a file or folder (and everything in it) look `seconds` old."""
    then = time.time() - seconds
    for root, dirs, names in os.walk(path):
        for name in names + dirs:
            os.utime(os.path.join(root, name), (then, then))
    os.utime(path, (then, then))


class IndexCase(EngineCase):

    def setUp(self):
        super().setUp()
        # A library with nothing in it is what an unmounted disk looks like,
        # and is treated as offline. These keep each one readable when a test
        # removes the title it is about.
        touch(os.path.join(self.tv_root, 'Other Show (2020)', 'Season 01',
                           'Other Show (2020) - S01E01 - One.mkv'))
        touch(os.path.join(self.movie_root, 'Another Film (2020)', 'Another Film (2020).mkv'))

    def kept(self, number=1, tag='old', **more):
        """A kept version whose folder is old enough to be read by a check."""
        row = self.keep_version(number, tag, **more)
        age(self.version_dir(row['capture_id']), 600)
        return row

    def forget_row(self, capture_id):
        """Drop a version from the index only: its folder stays on disk."""
        self.captures.delete(capture_id)

    def disk(self):
        """Every path under the Backups folder with its size and time."""
        seen = {}
        for root, dirs, names in os.walk(self.backup_root):
            for name in names + dirs:
                full = os.path.join(root, name)
                st = os.lstat(full)
                seen[os.path.relpath(full, self.backup_root)] = (st.st_size, st.st_mtime_ns)
        return seen

    def link(self, capture_id):
        self.engine.forget_links()
        return self.engine.link_of(self.captures.get(capture_id))


# ===========================================================================
# The check: the folder is the truth, the index follows it
# ===========================================================================

class CheckTests(IndexCase):

    def test_a_folder_the_index_does_not_list_is_added(self):
        row = self.kept(1)
        self.forget_row(row['capture_id'])
        self.assertEqual(self.captures.recent(), [])

        out = self.engine.check()
        self.assertTrue(out['ok'])
        self.assertEqual([line['version'] for line in out['added']], [row['capture_id']])
        back = self.captures.get(row['capture_id'])
        self.assertEqual((back['title'], back['season_number'], back['episode_number']),
                         (SHOW, 1, 1))
        kept = self.captures.files(row['capture_id'])[0]
        self.assertEqual(kept['library_path'], f"{SHOW}/{SEASON}/{episode(1, 'old')}")

    def test_an_entry_with_no_folder_is_dropped_and_named(self):
        gone = self.kept(1)
        stays = self.kept(2)
        shutil.rmtree(self.version_dir(gone['capture_id']))

        out = self.engine.check()
        self.assertEqual([line['version'] for line in out['dropped']], [gone['capture_id']])
        self.assertIsNone(self.captures.get(gone['capture_id']))
        self.assertIsNotNone(self.captures.get(stays['capture_id']))
        # It changed something, so it is on record, with the version it dropped.
        run = self.runs(S.CHECK)[0]
        self.assertEqual(run['run_id'], out['run_id'])
        facts = self.event(run['run_id'], 'check.folder')['data']
        self.assertEqual(facts['dropped'][0]['version'], gone['capture_id'])
        self.assertIn('S01E01', facts['dropped'][0]['what'])

    def test_a_backups_folder_that_is_gone_leaves_the_index_alone(self):
        row = self.kept(1, pin=True)
        parked = self.backup_root + '.offline'
        os.rename(self.backup_root, parked)
        try:
            out = self.engine.check()
        finally:
            os.rename(parked, self.backup_root)
        self.assertFalse(out['ok'])
        self.assertEqual(out['dropped'], [])
        self.assertTrue(self.captures.get(row['capture_id'])['pinned'])

    def test_a_folder_with_no_version_at_all_is_treated_as_offline(self):
        row = self.kept(1)
        shutil.rmtree(os.path.join(self.backup_root, 'shows'))
        out = self.engine.check()
        self.assertFalse(out['ok'])
        self.assertIn('offline', out['why'])
        self.assertIsNotNone(self.captures.get(row['capture_id']))

    def test_a_quiet_check_that_finds_nothing_leaves_no_run(self):
        self.kept(1)
        self.engine.check()                    # fills in the fingerprint once
        before = len(self.runs(S.CHECK))
        out = self.engine.check()
        self.assertFalse(out['changed'])
        self.assertIsNone(out['run_id'])
        self.assertEqual(len(self.runs(S.CHECK)), before)
        self.assertIn('matches the Backups folder', out['summary'])

    def test_a_check_an_admin_asked_for_is_always_on_record(self):
        self.kept(1)
        self.engine.check()
        out = self.engine.check(asked=True)
        run = self.store.get(out['run_id'])
        self.assertEqual((run['kind'], run['state']), (S.CHECK, S.COMPLETED))
        self.assertEveryRunIsClosed()

    def test_the_page_checks_at_most_once_a_minute(self):
        self.kept(1)
        self.engine.check()
        with patch.object(self.engine, '_check', wraps=self.engine._check) as real:
            self.engine.check_quietly()
            self.engine.check_quietly()
            self.assertEqual(real.call_count, 0)
            self.engine._checked_monotonic = 0.0
            self.engine.check_quietly()
            self.assertEqual(real.call_count, 1)

    def test_a_pin_survives_the_folder_being_read_again(self):
        row = self.kept(1, pin=True)
        extra = touch(os.path.join(self.version_dir(row['capture_id']),
                                   episode(1, 'old', 'srt')), text='subs')
        age(os.path.dirname(extra), 600)
        out = self.engine.check()
        self.assertEqual([line['version'] for line in out['reread']], [row['capture_id']])
        back = self.captures.get(row['capture_id'])
        self.assertTrue(back['pinned'])
        self.assertEqual(back['file_count'], 2)

    def test_a_folder_written_this_minute_is_left_for_the_next_check(self):
        row = self.keep_version(1)                         # not aged: brand new
        folder = self.version_dir(row['capture_id'])
        self.forget_row(row['capture_id'])
        self.assertEqual(self.engine.check()['added'], [])
        age(folder, 600)
        self.assertEqual(len(self.engine.check()['added']), 1)

    def test_a_version_with_no_manifest_gets_one(self):
        row = self.kept(1)
        folder = self.version_dir(row['capture_id'])
        os.remove(os.path.join(folder, MANIFEST_NAME))
        out = self.engine.check()
        self.assertEqual(out['manifests'], 1)
        manifest = file_facts.read_manifest(folder)
        self.assertEqual(manifest['version_id'], row['capture_id'])
        self.assertEqual(manifest['files'][0]['library_path'],
                         f"{SHOW}/{SEASON}/{episode(1, 'old')}")
        self.assertEqual(manifest['files'][0]['path_source'], 'recorded')

    def test_a_worked_out_path_says_so_in_the_index_and_the_manifest(self):
        row = self.kept(1)
        folder = self.version_dir(row['capture_id'])
        os.remove(os.path.join(folder, MANIFEST_NAME))
        age(folder, 600)
        self.forget_row(row['capture_id'])                 # as the other DragonCP sees it
        self.engine.check()
        kept = self.captures.files(row['capture_id'])[0]
        self.assertEqual(kept['path_source'], 'derived')
        self.assertEqual(file_facts.read_manifest(folder)['files'][0]['path_source'], 'derived')
        flags = [flag['id'] for flag in self.link(row['capture_id'])['flags']]
        self.assertIn(I.FLAG_PATH_GUESSED, flags)

    def test_each_video_gets_its_fingerprint_once(self):
        row = self.kept(1)
        self.assertEqual(self.engine.check()['links']['fingerprints'], 1)
        self.assertTrue(self.captures.files(row['capture_id'])[0]['quick_hash'])
        self.assertEqual(self.engine.check()['links']['fingerprints'], 0)

    def test_the_fingerprint_is_dropped_when_the_file_changes(self):
        row = self.kept(1)
        self.engine.check()
        first = self.captures.files(row['capture_id'])[0]['quick_hash']
        path = os.path.join(self.version_dir(row['capture_id']), episode(1, 'old'))
        touch(path, text='something else entirely')
        age(self.version_dir(row['capture_id']), 600)
        self.engine.check()
        self.assertNotEqual(self.captures.files(row['capture_id'])[0]['quick_hash'], first)


class CheckInTestModeTests(IndexCase):
    """The beta shares the Backups folder with the live server: it only reads it."""

    test_mode = True

    def make_version(self, number=1):
        """A version folder as the live server would have left it."""
        folder = os.path.join(self.backup_root, 'shows', SHOW, SEASON, f"S01E{number:02d}",
                              f"20260101T00000{number}.000Z__tlive")
        touch(os.path.join(folder, episode(number, 'old')), text=f"old {number}")
        age(os.path.join(self.backup_root, 'shows'), 600)
        return os.path.basename(folder)

    def test_the_index_follows_the_folder_and_the_disk_is_untouched(self):
        capture_id = self.make_version(1)
        before = self.disk()
        out = self.engine.check(asked=True)
        self.assertEqual([line['version'] for line in out['added']], [capture_id])
        self.assertEqual(out['manifests'], 0)
        self.assertTrue(out['test_mode'])
        self.assertEqual(self.disk(), before)
        self.assertEqual(self.captures.get(capture_id)['episode_number'], 1)

    def test_a_rebuild_never_renames_a_folder(self):
        capture_id = self.make_version(1)
        twin = os.path.join(self.backup_root, 'shows', SHOW, SEASON, 'S01E02', capture_id)
        touch(os.path.join(twin, episode(2, 'old')), text='old 2')
        age(os.path.join(self.backup_root, 'shows'), 3600)
        before = self.disk()
        result = self.engine.rebuild_index()
        self.assertEqual(self.disk(), before)
        self.assertEqual(result['repaired'], 0)
        self.assertTrue(any('shares a backup id' in error for error in result['errors']))

    def test_removing_a_leftover_is_only_rehearsed(self):
        stray = touch(os.path.join(self.backup_root, '.rsync-partial', 'piece.tmp'))
        age(os.path.dirname(stray), 3600)
        before = self.disk()
        out = self.engine.remove_leftovers(['.rsync-partial'])
        self.assertTrue(out['rehearsed'])
        self.assertEqual(out['removed'], [])
        self.assertEqual(self.disk(), before)
        self.assertEqual(self.store.get(out['run_id'])['state'], S.REHEARSED)


# ===========================================================================
# The restore link: can it go back, and where to
# ===========================================================================

class LinkTests(IndexCase):

    def test_a_version_whose_episode_has_a_file_swaps_with_it(self):
        row = self.kept(1, keep_new=True)
        link = self.link(row['capture_id'])
        self.assertEqual((link['state'], link['group'], link['restorable']),
                         (I.LINK_REPLACES, I.GROUP_OK, True))
        self.assertEqual(link['current']['name'], episode(1, 'old new'))
        self.assertEqual(link['target'], f"{SHOW}/{SEASON}/{episode(1, 'old')}")

    def test_a_version_whose_episode_has_no_file_goes_back_into_the_gap(self):
        row = self.kept(1)                       # the new file was removed again
        link = self.link(row['capture_id'])
        self.assertEqual((link['state'], link['group']), (I.LINK_EMPTY, I.GROUP_OK))
        self.assertIsNone(link['current'])

    def test_a_title_that_left_the_library_is_for_review(self):
        row = self.kept(1)
        shutil.rmtree(os.path.join(self.tv_root, SHOW))
        link = self.link(row['capture_id'])
        self.assertEqual((link['state'], link['group']), (I.LINK_TITLE_GONE, I.GROUP_REVIEW))
        self.assertEqual(link['target'], f"{SHOW}/{SEASON}/{episode(1, 'old')}")

    def test_a_library_that_cannot_be_read_is_not_judged(self):
        row = self.kept(1)
        parked = self.tv_root + '.offline'
        os.rename(self.tv_root, parked)
        try:
            link = self.link(row['capture_id'])
        finally:
            os.rename(parked, self.tv_root)
        self.assertEqual((link['state'], link['group'], link['restorable']),
                         (I.LINK_OFFLINE, I.GROUP_UNKNOWN, None))

    def test_the_very_file_the_library_holds_is_worth_nothing_kept(self):
        row = self.keep_version(1)
        kept = os.path.join(self.version_dir(row['capture_id']), episode(1, 'old'))
        shutil.copy2(kept, os.path.join(self.season_dir, episode(1, 'old')))
        link = self.link(row['capture_id'])
        self.assertEqual((link['state'], link['group']), (I.LINK_SAME, I.GROUP_RECLAIM))
        self.assertEqual(self.engine.review()['groups'][0]['id'], I.LINK_SAME)

    def test_same_size_but_another_file_is_not_the_same(self):
        row = self.kept(1)
        kept = os.path.join(self.version_dir(row['capture_id']), episode(1, 'old'))
        size = os.path.getsize(kept)
        other = touch(os.path.join(self.season_dir, episode(1, 'other')), size=size)
        os.utime(other, (1_700_000_000, 1_700_000_000))
        self.assertEqual(self.link(row['capture_id'])['state'], I.LINK_REPLACES)

    def test_a_version_with_no_video_is_for_review(self):
        subs = self.lib(episode(1, 'old', 'srt'), text='subtitles')
        result = self.engine.displace([subs], S.FILE_DELETE, label='test delete')
        self.assertTrue(result['ok'], result)
        row = self.captures.recent()[0]
        link = self.link(row['capture_id'])
        self.assertIn(I.FLAG_NO_VIDEO, [flag['id'] for flag in link['flags']])
        self.assertEqual(link['group'], I.GROUP_REVIEW)
        self.assertTrue(link['restorable'])

    def test_unidentified_files_have_no_place_to_go_back_to(self):
        folder = os.path.join(self.backup_root, '_unsorted', '20260101T000001.000Z__tlive')
        touch(os.path.join(folder, 'mystery.mkv'))
        age(os.path.join(self.backup_root, '_unsorted'), 600)
        self.engine.check()
        row = self.captures.recent()[0]
        link = self.link(row['capture_id'])
        self.assertEqual((link['state'], link['group'], link['restorable']),
                         (I.LINK_UNIDENTIFIED, I.GROUP_REVIEW, False))

    def test_title_files_belong_to_a_title_that_is_there(self):
        folder = os.path.join(self.backup_root, 'shows', SHOW, '_extras',
                              '20260101T000001.000Z__tlive')
        touch(os.path.join(folder, 'poster.jpg'))
        age(os.path.join(self.backup_root, 'shows'), 600)
        self.engine.check()
        row = self.captures.recent()[0]
        self.assertEqual(self.link(row['capture_id'])['state'], I.LINK_TITLE_FILES)

    def test_a_movie_is_linked_like_an_episode(self):
        folder = os.path.join(self.backup_root, 'movies', FILM, '20260101T000001.000Z__tlive')
        touch(os.path.join(folder, f"{FILM} [720p].mkv"), text='old film')
        age(os.path.join(self.backup_root, 'movies'), 600)
        self.engine.check()
        row = self.captures.recent()[0]
        self.assertEqual(self.link(row['capture_id'])['state'], I.LINK_TITLE_GONE)
        touch(os.path.join(self.movie_root, FILM, f"{FILM} [1080p].mkv"), text='new film')
        link = self.link(row['capture_id'])
        self.assertEqual(link['state'], I.LINK_REPLACES)
        self.assertEqual(link['target'], f"{FILM}/{FILM} [720p].mkv")


class IndexViewTests(IndexCase):

    def test_every_file_says_what_it_is_and_where_it_goes_back(self):
        row = self.kept(1, keep_new=True)
        view = self.engine.index_view()
        self.assertEqual((view['total'], view['counts']['versions']), (1, 1))
        version = view['versions'][0]
        self.assertEqual((version['library'], version['title'], version['season_number'],
                          version['episode_number']), ('shows', SHOW, 1, 1))
        self.assertEqual(version['link']['state'], I.LINK_REPLACES)
        kept = version['files'][0]
        self.assertEqual(kept['library_path'], f"{SHOW}/{SEASON}/{episode(1, 'old')}")
        self.assertEqual((kept['role'], kept['season_number'], kept['episode_number'],
                          kept['path_source']), ('video', 1, 1, 'recorded'))
        self.assertEqual(version['capture_id'], row['capture_id'])

    def test_the_counts_cover_everything_and_the_filters_narrow_the_list(self):
        self.kept(1, keep_new=True)
        self.kept(2)
        view = self.engine.index_view(state=I.LINK_EMPTY)
        self.assertEqual(view['counts']['versions'], 2)
        self.assertEqual(view['counts']['by_state'][I.LINK_REPLACES]['versions'], 1)
        self.assertEqual(view['counts']['by_state'][I.LINK_EMPTY]['versions'], 1)
        self.assertEqual([v['episode_number'] for v in view['versions']], [2])
        self.assertEqual(self.engine.index_view(search='S01E01')['total'], 1)
        self.assertEqual(self.engine.index_view(library='movies')['total'], 0)
        self.assertEqual(self.engine.index_view(group=I.GROUP_OK)['total'], 2)

    def test_the_pinned_filter_lists_only_pinned_versions(self):
        first = self.kept(1, keep_new=True)
        self.kept(2)
        self.assertEqual(self.engine.index_view(pinned=True)['total'], 0)
        self.assertEqual(self.engine.index_view()['counts']['pinned']['versions'], 0)

        self.captures.update(first['capture_id'], {'pinned': 1})
        self.engine.forget_links()
        view = self.engine.index_view(pinned=True)
        self.assertEqual([v['capture_id'] for v in view['versions']], [first['capture_id']])
        self.assertEqual(view['counts']['versions'], 2, 'the counts cover everything')
        self.assertEqual(view['counts']['pinned']['versions'], 1)
        self.assertEqual(view['counts']['pinned']['size'], view['versions'][0]['total_size'])

    def test_a_run_that_ends_makes_the_links_fresh(self):
        row = self.kept(1, keep_new=True)
        self.assertEqual(self.engine.index_view()['versions'][0]['link']['state'],
                         I.LINK_REPLACES)
        os.remove(os.path.join(self.season_dir, episode(1, 'old new')))
        # Still the answer of a moment ago...
        self.assertEqual(self.engine.index_view()['versions'][0]['link']['state'],
                         I.LINK_REPLACES)
        # ...until anything the engine does ends.
        self.engine.check(asked=True)
        self.assertEqual(self.engine.index_view()['versions'][0]['link']['state'],
                         I.LINK_EMPTY)
        self.assertEqual(row['capture_id'], self.engine.index_view()['versions'][0]['capture_id'])

    def test_the_review_lists_only_what_needs_a_look(self):
        fine = self.kept(1, keep_new=True)
        gone = self.kept(2)
        os.makedirs(os.path.join(self.anime_root, 'Other'))
        with self.db.get_connection() as conn:           # as if its title were another one
            conn.execute("UPDATE backup_capture SET library = 'anime', title = 'Not Here' "
                         'WHERE capture_id = ?', (gone['capture_id'],))
            conn.commit()
        self.engine.forget_links()
        review = self.engine.review()
        self.assertEqual([g['id'] for g in review['groups']], [I.LINK_TITLE_GONE])
        self.assertEqual([v['capture_id'] for v in review['groups'][0]['versions']],
                         [gone['capture_id']])
        self.assertEqual(review['totals']['versions'], 1)
        self.assertNotIn(fine['capture_id'],
                         [v['capture_id'] for g in review['groups'] for v in g['versions']])


# ===========================================================================
# Leftovers: in the Backups folder, but no kept version
# ===========================================================================

class LeftoverTests(IndexCase):

    def leftovers(self):
        return {item['path']: item for item in self.engine.leftovers()}

    def test_a_kept_version_is_never_a_leftover(self):
        row = self.kept(1)
        self.assertEqual(self.leftovers(), {})
        out = self.engine.remove_leftovers([row['capture_path']])
        self.assertEqual(out['removed'], [])
        self.assertEqual(len(out['refused']), 1)
        self.assertTrue(os.path.isdir(self.version_dir(row['capture_id'])))
        self.assertEqual(self.runs(S.LEFTOVERS), [])

    def test_what_is_listed(self):
        self.kept(1)
        touch(os.path.join(self.backup_root, '.rsync-partial', 'piece.tmp'), size=10)
        os.makedirs(os.path.join(self.backup_root, '.partials'))
        os.makedirs(os.path.join(self.backup_root, 'shows', SHOW, 'Season 02', 'S02E01'))
        touch(os.path.join(self.backup_root, 'shows', SHOW, 'stray.txt'), size=5)
        os.makedirs(os.path.join(self.backup_root, 'shows', SHOW, SEASON, 'S01E09',
                                 '20260101T000009.000Z__tlive'))
        self.transfer('tr_empty', status='completed')
        os.makedirs(os.path.join(self.backup_root, '.staging', 'tr_empty'))
        touch(os.path.join(self.backup_root, 'notes.txt'), size=3)
        age(self.backup_root, 3600)

        found = self.leftovers()
        kinds = {path: item['kind'] for path, item in found.items()}
        self.assertEqual(kinds, {
            '.rsync-partial': I.LEFT_OLD_PIECES,
            '.partials': I.LEFT_OLD_PIECES,
            f"shows/{SHOW}/Season 02": I.LEFT_EMPTY_FOLDER,
            f"shows/{SHOW}/stray.txt": I.LEFT_LOOSE,
            f"shows/{SHOW}/{SEASON}/S01E09": I.LEFT_EMPTY_FOLDER,
            '.staging/tr_empty': I.LEFT_EMPTY_TRAY,
            'notes.txt': I.LEFT_LOOSE,
        })
        self.assertTrue(all(item['removable'] for item in found.values()), found)

    def test_a_version_folder_the_index_does_not_list_is_shown_not_offered(self):
        row = self.kept(1)
        self.forget_row(row['capture_id'])
        found = self.leftovers()
        self.assertEqual([item['kind'] for item in found.values()], [I.LEFT_UNLISTED])
        # Its files are kept media: a check lists it; this door never deletes it.
        out = self.engine.remove_leftovers(list(found))
        self.assertEqual(out['removed'], [])
        self.assertTrue(os.path.isdir(os.path.join(self.backup_root, row['capture_path'])))

    def test_an_empty_tray_of_a_copy_nobody_here_knows_is_not_offered(self):
        os.makedirs(os.path.join(self.backup_root, '.staging', 'tr_theirs'))
        age(self.backup_root, 3600)
        item = self.leftovers()['.staging/tr_theirs']
        self.assertEqual((item['kind'], item['removable']), (I.LEFT_EMPTY_TRAY, False))

    def test_a_tray_with_files_is_never_offered(self):
        touch(os.path.join(self.backup_root, '.staging', 'tr_unknown', episode(1, 'old')))
        age(self.backup_root, 3600)
        item = self.leftovers()['.staging/tr_unknown']
        self.assertEqual((item['kind'], item['removable']), (I.LEFT_TRAY, False))
        self.assertIn('does not know', item['why_not'])
        out = self.engine.remove_leftovers(['.staging/tr_unknown'])
        self.assertEqual(out['removed'], [])
        self.assertTrue(os.path.isfile(os.path.join(
            self.backup_root, '.staging', 'tr_unknown', episode(1, 'old'))))

    def test_plan_files_of_a_download_nobody_here_knows_are_not_offered(self):
        touch(os.path.join(self.backup_root, '.explore-plans', 'tr_theirs', 'files.txt'))
        touch(os.path.join(self.backup_root, '.explore-plans', 'dryrun', 'work.txt'))
        age(self.backup_root, 30 * 86400)
        found = self.leftovers()
        self.assertEqual(list(found), ['.explore-plans/tr_theirs'])
        self.assertFalse(found['.explore-plans/tr_theirs']['removable'])

    def test_plan_files_of_an_old_finished_download_are_offered(self):
        self.transfer('tr_done', status='completed')
        self.transfer('tr_running', status='running')
        self.transfer('tr_fresh', status='completed')
        for name in ('tr_done', 'tr_running', 'tr_fresh'):
            touch(os.path.join(self.backup_root, '.explore-plans', name, 'files.txt'))
        age(self.backup_root, 30 * 86400)
        age(os.path.join(self.backup_root, '.explore-plans', 'tr_fresh'), 3600)
        found = self.leftovers()
        self.assertTrue(found['.explore-plans/tr_done']['removable'])
        self.assertFalse(found['.explore-plans/tr_running']['removable'])
        self.assertFalse(found['.explore-plans/tr_fresh']['removable'])

    def test_something_written_a_moment_ago_is_not_offered(self):
        touch(os.path.join(self.backup_root, '.rsync-partial', 'piece.tmp'))
        item = self.leftovers()['.rsync-partial']
        self.assertFalse(item['removable'])
        self.assertIn('15 minutes', item['why_not'])

    def test_the_work_folder_of_edit_tracks_is_never_offered(self):
        work = os.path.join(self.backup_root, '.track-edits')
        os.makedirs(work)
        age(self.backup_root, 3600)
        self.assertEqual(self.leftovers(), {}, 'an empty one is there to be used again')
        rewrite = touch(os.path.join(work, 'a-job', episode(1, 'new')))
        age(self.backup_root, 3600)
        item = self.leftovers()['.track-edits']
        self.assertFalse(item['removable'])
        self.assertIn('Edit tracks', item['why_not'])
        self.assertEqual(self.engine.remove_leftovers(['.track-edits'])['removed'], [])
        self.assertTrue(os.path.isfile(rewrite))

    def test_removing_leftovers_is_a_run_and_touches_nothing_else(self):
        row = self.kept(1)
        touch(os.path.join(self.backup_root, '.rsync-partial', 'piece.tmp'), size=10)
        touch(os.path.join(self.backup_root, 'shows', SHOW, 'stray.txt'), size=5)
        age(self.backup_root, 3600)
        library_before = self.library()

        out = self.engine.remove_leftovers(
            ['.rsync-partial', f"shows/{SHOW}/stray.txt", '../outside', 'not-there'])
        self.assertEqual(sorted(out['removed']), ['.rsync-partial', f"shows/{SHOW}/stray.txt"])
        self.assertEqual(len(out['refused']), 2)
        self.assertEqual(out['reclaimed'], 15)
        self.assertFalse(os.path.exists(os.path.join(self.backup_root, '.rsync-partial')))
        self.assertTrue(os.path.isdir(self.version_dir(row['capture_id'])))
        self.assertEqual(self.library(), library_before)

        run = self.store.get(out['run_id'])
        self.assertEqual((run['kind'], run['state']), (S.LEFTOVERS, S.COMPLETED))
        self.assertIn('move.leftover', self.events(run['run_id']))
        self.assertEveryRunIsClosed()

    def test_a_symlink_is_removed_as_a_link_not_followed(self):
        outside = touch(os.path.join(self.tmp.name, 'precious', 'keep.mkv'))
        link = os.path.join(self.backup_root, 'shortcut')
        os.symlink(os.path.dirname(outside), link)
        then = time.time() - 3600
        os.utime(link, (then, then), follow_symlinks=False)
        self.assertEqual(self.leftovers()['shortcut']['kind'], I.LEFT_LOOSE)
        out = self.engine.remove_leftovers(['shortcut'])
        self.assertEqual(out['removed'], ['shortcut'])
        self.assertTrue(os.path.isfile(outside))


# ===========================================================================
# The HTTP layer
# ===========================================================================

# ===========================================================================
# What an independent review broke, and now cannot
# ===========================================================================

class HandMadeCase(IndexCase):
    """Version folders written straight to disk, the way 2.4.5 left them."""

    def make(self, number, stamp='1', library='shows', title=SHOW, names=None, text=None):
        parts = ((library, title) if library == 'movies'
                 else (library, title, SEASON, f"S01E{number:02d}"))
        folder = os.path.join(self.backup_root, *parts,
                              f"2026010{stamp}T000000.{number:03d}Z__tlive")
        for name in names or [episode(number, 'old')]:
            touch(os.path.join(folder, name), text=text or f"old {number} {stamp}")
        age(self.backup_root, 3600)
        return folder, os.path.basename(folder)

    def leftover(self, path):
        return {item['path']: item for item in self.engine.leftovers()}.get(path)


class UnreadableFolderTests(HandMadeCase):
    """ "Could not look" is never "not there". """

    def closed(self, path, mode=0):
        os.chmod(path, mode)
        self.addCleanup(lambda: os.path.lexists(path) and os.chmod(path, 0o755))

    def test_a_version_folder_that_cannot_be_read_keeps_its_entry_and_its_pin(self):
        row = self.kept(1, pin=True)
        self.kept(2)
        self.engine.check()
        self.closed(self.version_dir(row['capture_id']))
        out = self.engine.check()
        still = self.captures.get(row['capture_id'])
        self.assertIsNotNone(still, out['dropped'])
        self.assertTrue(still['pinned'])
        self.assertFalse(out['in_step'])

    def test_a_folder_above_it_that_lists_but_cannot_be_entered_drops_nothing(self):
        row = self.kept(1, pin=True)
        self.kept(2)
        self.engine.check()
        self.closed(os.path.dirname(self.version_dir(row['capture_id'])), 0o444)
        out = self.engine.check()
        self.assertIsNotNone(self.captures.get(row['capture_id']), out['dropped'])

    def test_a_folder_above_it_that_cannot_be_listed_drops_nothing(self):
        row = self.kept(1, pin=True)
        self.kept(2)
        self.engine.check()
        self.closed(os.path.dirname(self.version_dir(row['capture_id'])))
        self.engine.check()
        self.assertIsNotNone(self.captures.get(row['capture_id']))

    def test_a_disk_error_on_one_folder_drops_nothing(self):
        row = self.kept(1, pin=True)
        self.kept(2)
        self.engine.check()
        folder = self.version_dir(row['capture_id'])
        real = os.lstat

        def failing(path, *args, **kwargs):
            if isinstance(path, str) and (path == folder or path.startswith(folder + os.sep)):
                raise OSError(5, 'Input/output error', path)
            return real(path, *args, **kwargs)

        with patch('os.lstat', failing):
            self.assertEqual(self.indexer.folder_state(row['capture_path']), 'unknown')

    def test_the_folder_state_tells_gone_from_empty_from_unreadable(self):
        row = self.kept(1)
        folder = self.version_dir(row['capture_id'])
        self.kept(2)
        self.assertEqual(self.indexer.folder_state(row['capture_path']), 'holds')
        for name in os.listdir(folder):
            os.remove(os.path.join(folder, name))
        self.assertEqual(self.indexer.folder_state(row['capture_path']), 'gone')
        self.assertEqual(self.indexer.folder_state(row['capture_path'], settle_seconds=60),
                         'unknown', 'emptied this minute: a restore may be moving it')
        os.rmdir(folder)
        self.assertEqual(self.indexer.folder_state(row['capture_path']), 'gone')

    def test_an_empty_backups_mount_point_is_offline_not_empty(self):
        row = self.kept(1)
        parked = self.backup_root + '.off'
        os.rename(self.backup_root, parked)
        os.makedirs(self.backup_root)
        self.addCleanup(shutil.rmtree, parked, True)
        self.assertEqual(self.indexer.folder_state(row['capture_path']), 'unknown')
        out = self.engine.delete(capture_ids=[row['capture_id']])
        self.assertEqual(out['deleted'], [], 'said deleted while its disk was away')
        self.assertIsNotNone(self.captures.get(row['capture_id']))

    def test_an_unreadable_title_is_never_an_empty_folder(self):
        self.kept(1)
        age(self.backup_root, 3600)
        self.closed(os.path.join(self.backup_root, 'shows', SHOW, SEASON))
        item = self.leftover(f"shows/{SHOW}")
        self.assertFalse(item and item['removable'], item)
        out = self.engine.remove_leftovers([f"shows/{SHOW}"])
        self.assertEqual(out['removed'], [])

    def test_an_unreadable_version_folder_the_index_does_not_list_is_not_offered(self):
        folder, _ = self.make(1)
        self.closed(folder)
        offered = [item['path'] for item in self.engine.leftovers() if item['removable']]
        self.assertEqual(offered, [])

    def test_auto_delete_takes_nothing_of_an_episode_it_cannot_fully_read(self):
        # Five, so that three can still be read: without the guard the
        # oldest of those three would fall out of "the 2 newest" and go.
        made = [self.make(1, stamp) for stamp in '12345']
        self.engine.check()
        # The two newest cannot be read. They may be the only good ones.
        for folder, _ in made[3:]:
            self.closed(folder)
        out = self.engine.auto_delete(by_hand=True)
        self.assertEqual(out['deleted'], [])
        self.assertTrue(all(os.path.isdir(folder) for folder, _ in made))

    def test_auto_delete_does_not_count_a_version_whose_files_cannot_be_looked_at(self):
        made = [self.make(1, stamp) for stamp in '1234']
        self.engine.check()
        # The two newest list their names but cannot be entered: no file in
        # them can be looked at. They are not two good versions.
        for folder, _ in made[2:]:
            self.closed(folder, 0o444)
        self.assertEqual(self.indexer.folder_state(
            os.path.relpath(made[3][0], self.backup_root)), 'unknown')
        out = self.engine.auto_delete(by_hand=True)
        self.assertEqual(out['deleted'], [])
        self.assertTrue(all(os.path.isdir(folder) for folder, _ in made[:2]),
                        'the only versions that can be read were deleted')

    def test_a_restore_does_not_remove_a_version_folder_it_could_not_read(self):
        row = self.kept(1)
        folder = self.version_dir(row['capture_id'])
        self.closed(folder)
        self.engine._refresh_version(row['capture_id'])
        self.assertIsNotNone(self.captures.get(row['capture_id']))
        os.chmod(folder, 0o755)
        self.assertTrue(file_facts.version_files(folder), 'its files were deleted')
        # Read in full and empty: that one does go.
        for _name, full in file_facts.version_files(folder):
            os.remove(full)
        self.engine._refresh_version(row['capture_id'])
        self.assertIsNone(self.captures.get(row['capture_id']))
        self.assertFalse(os.path.exists(folder))

    def test_a_version_read_only_in_part_keeps_its_whole_entry(self):
        names = [f"{FILM}.mkv", 'Extras/Second Cut.mkv']
        folder, version = self.make(1, library='movies', title=FILM, names=names)
        touch(os.path.join(folder, names[0]), size=5000)
        age(self.backup_root, 3600)
        self.engine.check()
        self.assertEqual(len(self.captures.files(version)), 2)
        # The library holds the main video, the very same file.
        os.makedirs(os.path.join(self.movie_root, FILM))
        shutil.copy2(os.path.join(folder, names[0]), os.path.join(self.movie_root, FILM, names[0]))
        self.closed(os.path.join(folder, 'Extras'))
        os.utime(folder)                               # it changed: the check reads it again
        age(folder, 600)
        self.engine.forget_links()
        out = self.engine.check()
        self.assertEqual(len(self.captures.files(version)), 2, 'the entry lost a file')
        self.assertFalse(out['in_step'])
        self.assertNotEqual(self.link(version)['state'], I.LINK_SAME)
        held = self.engine.delete(capture_ids=[version])
        self.assertEqual(held['deleted'], [])
        self.assertIn('cannot be read', held['held_back'][0]['reason'])


class EmptiedVersionTests(HandMadeCase):

    def test_an_emptied_version_does_not_take_one_of_the_keep_places(self):
        made = [self.make(1, stamp) for stamp in '1234']
        self.engine.check()
        for folder, _ in made[2:]:                     # the two newest, emptied by hand
            for name in os.listdir(folder):
                if name != MANIFEST_NAME:
                    os.remove(os.path.join(folder, name))
        self.engine.auto_delete(by_hand=True)
        real = [folder for folder, _ in made
                if os.path.isdir(folder) and file_facts.version_files(folder)]
        self.assertEqual(len(real), 2, 'the rule keeps 2 versions that exist')

    def test_a_pin_set_during_the_sweep_is_respected(self):
        made = [self.make(1, stamp) for stamp in '1234']
        self.engine.check()
        target_folder, target = made[1]
        real = self.service._remove_capture_files
        calls = []

        def pin_then_remove(row):
            calls.append(row['capture_id'])
            if len(calls) == 1:
                self.engine.set_pinned(target, True)
            return real(row)

        with patch.object(self.service, '_remove_capture_files', pin_then_remove):
            out = self.engine.auto_delete(by_hand=True)
        self.assertTrue(os.path.isdir(target_folder), 'answered "Pinned", then deleted it')
        self.assertIn('pinned', ' '.join(e['reason'] for e in out['held_back']).lower())


class SameAsLibraryTests(HandMadeCase):
    """ "Saves nothing" must be true of every file in the version. """

    def test_a_second_cut_and_a_subtitle_only_in_backups_are_not_the_same(self):
        names = [f"{FILM} [Long Cut].mkv", f"{FILM} [Short Cut].mkv", f"{FILM}.en.srt"]
        folder, version = self.make(1, library='movies', title=FILM, names=names)
        touch(os.path.join(folder, names[0]), size=5000)
        age(self.backup_root, 3600)
        os.makedirs(os.path.join(self.movie_root, FILM))
        shutil.copy2(os.path.join(folder, names[0]), os.path.join(self.movie_root, FILM, names[0]))
        self.engine.check()
        self.assertEqual(self.link(version)['state'], I.LINK_REPLACES)

    def test_a_subtitle_only_in_backups_is_not_the_same(self):
        folder, version = self.make(1, names=[episode(1, 'old'), episode(1, 'old', 'en.srt')])
        shutil.copy2(os.path.join(folder, episode(1, 'old')),
                     os.path.join(self.season_dir, episode(1, 'old')))
        self.engine.check()
        self.assertEqual(self.link(version)['state'], I.LINK_REPLACES)

    def test_every_file_in_the_library_too_is_the_same(self):
        names = [episode(1, 'old'), episode(1, 'old', 'en.srt')]
        folder, version = self.make(1, names=names)
        for name in names:
            shutil.copy2(os.path.join(folder, name), os.path.join(self.season_dir, name))
        self.engine.check()
        self.assertEqual(self.link(version)['state'], I.LINK_SAME)

    def test_a_delete_from_the_review_list_is_held_back_when_the_link_changed(self):
        row = self.keep_version(1)
        kept = os.path.join(self.version_dir(row['capture_id']), episode(1, 'old'))
        in_library = os.path.join(self.season_dir, episode(1, 'old'))
        shutil.copy2(kept, in_library)
        group = self.engine.review()['groups'][0]
        self.assertEqual(group['id'], I.LINK_SAME)
        os.remove(in_library)                          # it leaves while the list is open
        out = self.engine.delete(capture_ids=[row['capture_id']],
                                 seen_links={row['capture_id']: I.LINK_SAME})
        self.assertEqual(out['deleted'], [])
        self.assertTrue(os.path.exists(kept), 'the last copy was deleted without a word')
        self.assertIn('changed since', out['held_back'][0]['reason'])

    def test_a_delete_from_the_review_list_goes_through_when_nothing_changed(self):
        row = self.keep_version(1)
        kept = os.path.join(self.version_dir(row['capture_id']), episode(1, 'old'))
        shutil.copy2(kept, os.path.join(self.season_dir, episode(1, 'old')))
        out = self.engine.delete(capture_ids=[row['capture_id']],
                                 seen_links={row['capture_id']: I.LINK_SAME})
        self.assertEqual(out['deleted'], [row['capture_id']])


class OfflineLibraryTests(HandMadeCase):

    def test_an_empty_library_mount_point_is_offline_not_title_gone(self):
        versions = [self.kept(number)['capture_id'] for number in (1, 2)]
        shutil.rmtree(self.tv_root)
        os.makedirs(self.tv_root)
        self.assertEqual({self.link(version)['state'] for version in versions},
                         {I.LINK_OFFLINE})
        review = self.engine.review()
        self.assertEqual([g['group'] for g in review['groups']], [I.GROUP_UNKNOWN])

    def test_a_library_that_lists_but_cannot_be_entered_is_offline(self):
        row = self.kept(1)
        os.chmod(self.tv_root, 0o444)
        self.addCleanup(os.chmod, self.tv_root, 0o755)
        self.assertEqual(self.link(row['capture_id'])['state'], I.LINK_OFFLINE)

    def test_no_path_is_worked_out_while_the_library_is_offline(self):
        folder = os.path.join(self.backup_root, 'shows', SHOW, '_extras',
                              '20260101T000000.900Z__tlive')
        touch(os.path.join(folder, 'season.nfo'))
        age(self.backup_root, 3600)
        touch(os.path.join(self.season_dir, 'season.nfo'))
        parked = self.tv_root + '.off'
        os.rename(self.tv_root, parked)
        self.engine.check()
        version = os.path.basename(folder)
        self.assertIsNone(self.captures.files(version)[0]['library_path'])
        os.rename(parked, self.tv_root)
        self.engine.forget_links()
        self.engine.check()
        self.assertEqual(self.captures.files(version)[0]['library_path'],
                         f"{SHOW}/{SEASON}/season.nfo")


class WorkedOutPathTests(HandMadeCase):

    def test_a_file_two_seasons_hold_gets_no_path(self):
        folder = os.path.join(self.backup_root, 'shows', SHOW, '_extras',
                              '20260101T000000.900Z__tlive')
        touch(os.path.join(folder, 'season.nfo'))
        age(self.backup_root, 3600)
        for season in ('Season 01', 'Season 02'):
            touch(os.path.join(self.tv_root, SHOW, season, 'season.nfo'))
        self.engine.check()
        self.assertIsNone(self.captures.files(os.path.basename(folder))[0]['library_path'])

    def test_a_show_with_no_season_folders_is_followed(self):
        _, version = self.make(1)
        os.rmdir(self.season_dir)
        touch(os.path.join(self.tv_root, SHOW, episode(1, 'new')))
        self.engine.check()
        link = self.link(version)
        self.assertEqual((link['state'], link['target']),
                         (I.LINK_REPLACES, f"{SHOW}/{episode(1, 'old')}"))

    def test_a_season_folder_named_its_own_way_is_followed(self):
        _, version = self.make(1)
        os.rename(self.season_dir, os.path.join(self.tv_root, SHOW, 'S01'))
        touch(os.path.join(self.tv_root, SHOW, 'S01', episode(1, 'new')))
        self.engine.check()
        link = self.link(version)
        self.assertEqual((link['state'], link['target']),
                         (I.LINK_REPLACES, f"{SHOW}/S01/{episode(1, 'old')}"))

    def test_a_recorded_path_is_used_even_after_a_rebuild(self):
        folder, version = self.make(1)
        self.indexer.index_path(os.path.relpath(folder, self.backup_root))
        recorded = os.path.join(self.tv_root, SHOW, SEASON, 'Original Name - S01E01.mkv')
        with self.db.get_connection() as conn:
            conn.execute("UPDATE backup_capture_file SET role = NULL, library_path = NULL, "
                         "path_source = NULL, original_path = ?", (recorded,))
            conn.commit()
        self.engine.rebuild_index()
        row = self.captures.files(version)[0]
        self.assertEqual((row['library_path'], row['path_source']),
                         (f"{SHOW}/{SEASON}/Original Name - S01E01.mkv", 'recorded'))


class LeftoverSafetyTests(HandMadeCase):

    def test_a_link_standing_where_a_library_folder_should_be_is_never_offered(self):
        self.kept(1)
        shows = os.path.join(self.backup_root, 'shows')
        elsewhere = os.path.join(self.tmp.name, 'disk2')
        os.rename(shows, elsewhere)
        os.symlink(elsewhere, shows)
        then = time.time() - 3600
        os.utime(shows, (then, then), follow_symlinks=False)
        self.engine.check()
        self.engine.remove_leftovers(['shows'])
        self.assertTrue(os.path.lexists(shows), 'every kept show left the Backups folder')

    def test_a_file_kept_between_the_look_and_the_delete_survives(self):
        slot = os.path.join(self.backup_root, 'shows', SHOW, 'Season 02', 'S02E01')
        os.makedirs(slot)
        age(self.backup_root, 3600)
        arrived = os.path.join(slot, '20260101T000000.000Z__tnew', 'x.mkv')
        real = I.recently_touched

        def then_a_keep(path, *args):
            answer = real(path, *args)
            touch(arrived)
            # Made to look old, so the "written in the last 15 minutes" test
            # does not save it: only removing folder by folder does.
            age(slot, 3600)
            return answer

        # Nothing else is kept for this show, so its whole folder is the leftover.
        self.assertTrue(self.leftover(f"shows/{SHOW}")['removable'])
        with patch.object(I, 'recently_touched', then_a_keep):
            out = self.engine.remove_leftovers([f"shows/{SHOW}"])
        self.assertTrue(os.path.exists(arrived), 'a file kept in that instant was deleted')
        self.assertEqual(out['removed'], [])
        self.assertEqual(len(out['errors']), 1, 'it was not even tried')

    def test_only_a_real_leftover_inside_the_folder_can_be_named(self):
        row = self.kept(1)
        self.transfer('tr_run', status='running')
        os.makedirs(os.path.join(self.backup_root, '.staging', 'tr_run'))
        outside = touch(os.path.join(self.tmp.name, 'precious', 'a.mkv'))
        pieces = os.path.join(self.backup_root, '.rsync-partial')
        os.makedirs(pieces)
        os.symlink(os.path.dirname(outside), os.path.join(pieces, 'link'))
        age(self.backup_root, 3600)
        then = time.time() - 3600
        os.utime(os.path.join(pieces, 'link'), (then, then), follow_symlinks=False)
        tries = ['.', '..', '/', '', self.backup_root, '/' + row['capture_path'],
                 row['capture_path'].upper(), row['capture_path'] + '/' + episode(1, 'old'),
                 'shows', 'SHOWS', 'shows/..', '.staging', '.staging/tr_run',
                 '.staging/../shows', '.explore-plans', '_unsorted', '../tvshows',
                 './.rsync-partial/../shows']
        self.assertEqual(self.engine.remove_leftovers(tries)['removed'], [])
        out = self.engine.remove_leftovers(['.rsync-partial'])
        self.assertEqual(out['removed'], ['.rsync-partial'])
        self.assertTrue(os.path.exists(outside), 'followed a link out of the Backups folder')
        self.assertTrue(os.path.isdir(self.version_dir(row['capture_id'])))

    def test_what_is_offered_is_what_can_be_removed(self):
        slot = os.path.join(self.backup_root, 'shows', SHOW, SEASON, 'S01E09')
        os.makedirs(os.path.join(slot, '20260101T000000.000Z__tgone'))
        age(self.backup_root, 3600)
        os.utime(os.path.join(slot, '20260101T000000.000Z__tgone'))   # touched just now
        # Nothing else is kept for this show, so the whole title is the leftover.
        item = self.leftover(f"shows/{SHOW}")
        self.assertFalse(item['removable'])
        self.assertIn('15 minutes', item['why_not'])

    def test_the_review_reads_every_version_not_the_newest_few(self):
        rows = [self.kept(number) for number in (1, 2, 3)]
        for row in rows:
            for name in os.listdir(self.season_dir):
                os.remove(os.path.join(self.season_dir, name))
        shutil.rmtree(os.path.join(self.tv_root, SHOW))
        with patch.object(self.engine, 'index_view',
                          side_effect=AssertionError('the review must not page')):
            review = self.engine.review()
        self.assertEqual(review['totals']['versions'], 3)


class SecondLookTests(HandMadeCase):
    """What the re-check of the fixes found."""

    def test_rebuild_asks_before_it_believes_an_empty_backups_folder(self):
        rows = [self.kept(number, pin=number == 1)['capture_id'] for number in (1, 2)]
        parked = self.backup_root + '.off'
        os.rename(self.backup_root, parked)
        os.makedirs(self.backup_root)
        self.addCleanup(shutil.rmtree, parked, True)
        out = self.engine.rebuild_index()
        self.assertEqual(out['needs_confirm'], 2)
        self.assertEqual([bool(self.captures.get(row)) for row in rows], [True, True])
        self.assertTrue(self.captures.get(rows[0])['pinned'])
        out = self.engine.rebuild_index(accept_empty=True)
        self.assertEqual((out['needs_confirm'], out['removed']), (0, 2))

    def test_a_rebuild_keeps_the_entry_on_the_folder_the_index_lists(self):
        _, version = self.make(1)
        twin = os.path.join(self.backup_root, 'shows', SHOW, SEASON, 'S01E02', version)
        touch(os.path.join(twin, episode(2, 'old')))
        age(self.backup_root, 3600)
        self.indexer.index_path(os.path.relpath(twin, self.backup_root))
        self.captures.update(version, {'pinned': 1})
        self.engine.rebuild_index()
        row = self.captures.get(version)
        self.assertEqual((row['episode_number'], row['pinned']), (2, 1))

    def test_the_rule_counts_again_when_its_turn_to_remove_comes(self):
        made = [self.make(1, stamp) for stamp in '12345']
        self.engine.check()
        real = self.engine._select_by_rule

        def then_an_admin_deletes_the_newest(rule, **more):
            chosen = real(rule, **more)
            self.engine.delete(capture_ids=[made[3][1], made[4][1]])
            return chosen

        with patch.object(self.engine, '_select_by_rule', then_an_admin_deletes_the_newest):
            out = self.engine.auto_delete(by_hand=True)
        left = [folder for folder, _ in made if os.path.isdir(folder)]
        self.assertEqual(len(left), 2, 'the sweep and the admin together left too few')
        self.assertEqual(len(out['deleted']), 1)
        self.assertIn('newer version', out['held_back'][0]['reason'])

    def test_a_folder_moved_aside_with_versions_in_it_is_not_a_loose_file(self):
        folder, _ = self.make(1)
        aside = os.path.join(self.backup_root, 'shows.bak')
        os.rename(os.path.join(self.backup_root, 'shows'), aside)
        os.makedirs(os.path.join(self.backup_root, 'shows'))
        age(self.backup_root, 3600)
        item = self.leftover('shows.bak')
        self.assertFalse(item['removable'], item)
        self.assertEqual(self.engine.remove_leftovers(['shows.bak'])['removed'], [])
        self.assertTrue(os.path.isdir(aside))

    def test_a_version_folder_with_a_half_copied_piece_is_not_called_empty(self):
        slot = os.path.join(self.backup_root, 'shows', SHOW, SEASON, 'S01E07',
                            '20260101T000000.007Z__tpart')
        touch(os.path.join(slot, episode(7, 'old') + file_facts.PART_SUFFIX))
        self.make(1)                                    # the title is not empty
        age(self.backup_root, 3600)
        offered = [item['path'] for item in self.engine.leftovers() if item['removable']]
        self.assertEqual(offered, [])

    def test_a_tray_that_cannot_be_looked_at_is_never_a_loose_file(self):
        self.transfer('tr_done', status='completed')
        tray = os.path.join(self.backup_root, '.staging', 'tr_done')
        touch(os.path.join(tray, 'kept.mkv'))
        self.make(1)
        age(self.backup_root, 3600)
        real = os.lstat

        def failing(path, *args, **kwargs):
            if path == tray:
                raise OSError(5, 'Input/output error', path)
            return real(path, *args, **kwargs)

        with patch('os.lstat', failing):
            item = self.leftover('.staging/tr_done')
        self.assertFalse(item['removable'], item)

    def test_a_season_folder_that_cannot_be_listed_is_not_an_empty_place(self):
        row = self.kept(1)
        for name in os.listdir(self.season_dir):
            os.remove(os.path.join(self.season_dir, name))
        self.assertEqual(self.link(row['capture_id'])['state'], I.LINK_EMPTY)
        os.chmod(self.season_dir, 0)
        self.addCleanup(os.chmod, self.season_dir, 0o755)
        self.engine.forget_links()
        self.assertEqual(self.link(row['capture_id'])['state'], I.LINK_OFFLINE)

    def test_a_dangling_link_in_the_library_root_is_not_an_offline_library(self):
        row = self.kept(1)
        for name in os.listdir(self.tv_root):
            if name != SHOW:
                shutil.rmtree(os.path.join(self.tv_root, name))
        os.symlink(os.path.join(self.tmp.name, 'nowhere'), os.path.join(self.tv_root, 'A link'))
        with patch('os.scandir', lambda root: _LinkFirst(root)):
            self.engine.forget_links()
            self.assertNotEqual(self.link(row['capture_id'])['state'], I.LINK_OFFLINE)

    def test_no_place_is_guessed_for_artwork_while_its_title_is_away(self):
        folder = os.path.join(self.backup_root, 'shows', SHOW, '_extras',
                              '20260101T000000.900Z__tlive')
        touch(os.path.join(folder, 'season.nfo'))
        age(self.backup_root, 3600)
        touch(os.path.join(self.season_dir, 'season.nfo'))
        parked = os.path.join(self.tmp.name, 'title-away')
        os.rename(os.path.join(self.tv_root, SHOW), parked)
        self.engine.check()
        version = os.path.basename(folder)
        self.assertIsNone(self.captures.files(version)[0]['library_path'])
        os.rename(parked, os.path.join(self.tv_root, SHOW))
        self.engine.forget_links()
        self.engine.check()
        self.assertEqual(self.captures.files(version)[0]['library_path'],
                         f"{SHOW}/{SEASON}/season.nfo")

    def test_no_info_file_is_written_while_the_library_is_offline(self):
        folder, _ = self.make(1)
        touch(os.path.join(self.season_dir, episode(1, 'new')))
        parked = self.tv_root + '.off'
        os.rename(self.tv_root, parked)
        self.engine.check()
        self.assertFalse(os.path.exists(os.path.join(folder, MANIFEST_NAME)))
        os.rename(parked, self.tv_root)
        self.engine.forget_links()
        age(self.backup_root, 3600)
        self.engine.check()
        self.assertTrue(os.path.exists(os.path.join(folder, MANIFEST_NAME)))


class _LinkFirst:
    """`os.scandir`, with a dangling link handed out before anything else."""

    def __init__(self, root):
        self._entries = sorted(_REAL_SCANDIR(root), key=lambda entry: not entry.is_symlink())

    def __enter__(self):
        return iter(self._entries)

    def __exit__(self, *_):
        return False

    def __iter__(self):
        return iter(self._entries)


_REAL_SCANDIR = os.scandir


class CheckRaceTests(HandMadeCase):

    def test_two_folders_with_one_id_keep_the_entry_on_the_listed_one(self):
        _, version = self.make(1)
        twin = os.path.join(self.backup_root, 'shows', SHOW, SEASON, 'S01E02', version)
        touch(os.path.join(twin, episode(2, 'old')))
        age(self.backup_root, 3600)
        self.indexer.index_path(os.path.relpath(twin, self.backup_root))
        self.captures.update(version, {'pinned': 1})
        out = self.engine.check()
        row = self.captures.get(version)
        self.assertEqual((row['episode_number'], row['pinned']), (2, 1))
        self.assertEqual(len(out['not_listed']), 1)

    def test_check_now_answers_busy_instead_of_waiting(self):
        import threading
        self.kept(1)
        gate = threading.Event()
        real = self.engine._fill_links

        def slow(deep):
            gate.wait(5)
            return real(deep)

        with patch.object(self.engine, '_fill_links', slow):
            first = threading.Thread(target=self.engine.check)
            first.start()
            time.sleep(0.4)
            answer = self.engine.check(asked=True)
            gate.set()
            first.join()
        self.assertTrue(answer.get('busy'))

    def test_a_version_a_restore_is_working_on_is_left_to_it(self):
        row = self.kept(1)
        self.kept(2)
        folder = self.version_dir(row['capture_id'])
        for name in os.listdir(folder):
            if name != MANIFEST_NAME:
                os.rename(os.path.join(folder, name), os.path.join(self.tmp.name, name))
        age(folder, 600)
        self.assertIsNone(self.engine._claim([row['capture_id']], 'run_x'))
        try:
            self.engine.check()
            self.assertIsNotNone(self.captures.get(row['capture_id']))
        finally:
            self.engine._unclaim('run_x')
        self.engine.check()
        self.assertIsNone(self.captures.get(row['capture_id']), 'really empty: dropped')

    def test_the_clock_checks_the_index(self):
        names = [job.name for job in self.engine.scheduler_jobs()]
        self.assertIn('backup_index_check', names)
        row = self.kept(1)
        self.forget_row(row['capture_id'])
        job = next(job for job in self.engine.scheduler_jobs()
                   if job.name == 'backup_index_check')
        self.assertTrue(job.run()['ok'])
        self.assertIsNotNone(self.captures.get(row['capture_id']))


import tests.test_backup_routes as route_tests  # noqa: E402


class IndexRouteTests(unittest.TestCase):
    """The Index, Review, Check and leftover routes over a real engine."""

    # The route tests' own fixture, borrowed rather than inherited: inheriting
    # would run every one of their tests a second time over this set-up.
    displace = route_tests.BackupRouteTests.displace
    library_file = route_tests.BackupRouteTests.library_file

    def setUp(self):
        route_tests.BackupRouteTests.setUp(self)
        self.row = self.displace('Example Show (2024) - S01E01 - old.mkv')
        self.library_file('Example Show (2024) - S01E01 - new.mkv')
        age(self.backup_root, 3600)

    def test_they_all_need_a_session(self):
        self.token.return_value = None
        for path in ('/api/backups/index', '/api/backups/review'):
            self.assertEqual(self.client.get(path).status_code, 401, path)
        for path in ('/api/backups/check', '/api/backups/leftovers/delete'):
            self.assertEqual(self.client.post(path, json={}).status_code, 401, path)

    def test_the_index_lists_each_file_with_its_place_and_its_link(self):
        body = self.client.get('/api/backups/index').get_json()
        self.assertEqual(body['status'], 'success')
        self.assertEqual(body['total'], 1)
        version = body['versions'][0]
        self.assertEqual(version['capture_id'], self.row['capture_id'])
        self.assertEqual(version['link']['state'], I.LINK_REPLACES)
        self.assertEqual(version['link']['current']['name'],
                         'Example Show (2024) - S01E01 - new.mkv')
        self.assertEqual((version['files'][0]['season_number'],
                          version['files'][0]['episode_number']), (1, 1))
        self.assertTrue(version['files'][0]['library_path'].startswith('Example Show (2024)/'))
        self.assertIn(I.LINK_REPLACES, [state['id'] for state in body['states']['states']])
        self.assertEqual(self.client.get('/api/backups/index?group=review')
                         .get_json()['total'], 0)

    def test_rebuild_asks_first_when_the_backups_folder_looks_unmounted(self):
        parked = self.backup_root + '.off'
        os.rename(self.backup_root, parked)
        os.makedirs(self.backup_root)
        self.addCleanup(shutil.rmtree, parked, True)
        body = self.client.post('/api/backups/rebuild').get_json()
        self.assertEqual((body['status'], body['listed']), ('needs_confirm', 1))
        self.assertIsNotNone(self.captures.get(self.row['capture_id']))
        body = self.client.post('/api/backups/rebuild', json={'accept_empty': True}).get_json()
        self.assertEqual((body['status'], body['removed']), ('success', 1))

    def test_a_leftover_request_that_is_not_a_list_of_paths_is_refused(self):
        for body in ([], 'x', {'paths': 'shows', 'confirm': True},
                     {'paths': [7], 'confirm': True}, {'paths': ['../x'], 'confirm': True},
                     {'paths': ['.rsync-partial']}):
            answer = self.client.post('/api/backups/leftovers/delete', json=body)
            self.assertEqual(answer.status_code, 400, body)
        answer = self.client.post('/api/backups/leftovers/delete', data='not json',
                                  content_type='application/json')
        self.assertEqual(answer.status_code, 400)

    def test_a_delete_sent_with_what_the_screen_showed_is_held_back_when_it_changed(self):
        version = self.row['capture_id']
        answer = self.client.post('/api/backups/delete', json={
            'capture_ids': [version], 'seen_links': [version]})
        self.assertEqual(answer.status_code, 400)
        body = self.client.post('/api/backups/delete', json={
            'capture_ids': [version], 'seen_links': {version: I.LINK_SAME}}).get_json()
        self.assertEqual(body['deleted'], [])
        self.assertEqual(len(body['held_back']), 1)
        self.assertIsNotNone(self.captures.get(version))
        body = self.client.post('/api/backups/delete', json={
            'capture_ids': [version], 'seen_links': {version: I.LINK_REPLACES}}).get_json()
        self.assertEqual(body['deleted'], [version])

    def test_the_overview_counts_the_links_and_checks_first(self):
        self.captures.delete(self.row['capture_id'])       # the index fell behind
        self.engine._checked_monotonic = 0.0
        body = self.client.get('/api/backups/overview').get_json()
        self.assertEqual(body['links']['by_group'][I.GROUP_OK]['versions'], 1)
        self.assertTrue(body['links']['check']['in_step'])
        self.assertIsNotNone(self.captures.get(self.row['capture_id']))

    def test_a_version_says_whether_it_can_go_back(self):
        body = self.client.get(f"/api/backups/captures/{self.row['capture_id']}").get_json()
        self.assertEqual(body['capture']['link']['state'], I.LINK_REPLACES)
        self.assertTrue(body['capture']['link']['restorable'])

    def test_check_now_reports_what_it_found(self):
        self.captures.delete(self.row['capture_id'])
        answer = self.client.post('/api/backups/check')
        body = answer.get_json()
        self.assertEqual((answer.status_code, body['status']), (200, 'success'))
        self.assertEqual([line['version'] for line in body['added']], [self.row['capture_id']])
        self.assertIn('1 version added', body['message'])
        self.assertIsNotNone(body['run_id'])

    def test_check_now_says_so_when_the_folder_is_offline(self):
        parked = self.backup_root + '.offline'
        os.rename(self.backup_root, parked)
        try:
            answer = self.client.post('/api/backups/check')
        finally:
            os.rename(parked, self.backup_root)
        self.assertEqual(answer.status_code, 409)
        self.assertEqual(answer.get_json()['status'], 'error')
        self.assertIsNotNone(self.captures.get(self.row['capture_id']))

    def test_leftovers_are_removed_only_when_confirmed_and_only_if_leftovers(self):
        touch(os.path.join(self.backup_root, '.rsync-partial', 'piece.tmp'), size=10)
        age(self.backup_root, 3600)
        review = self.client.get('/api/backups/review').get_json()
        self.assertEqual([item['path'] for item in review['leftovers']], ['.rsync-partial'])

        refused = self.client.post('/api/backups/leftovers/delete',
                                   json={'paths': ['.rsync-partial']})
        self.assertEqual(refused.status_code, 400)
        traversal = self.client.post('/api/backups/leftovers/delete',
                                     json={'paths': ['../tvshows'], 'confirm': True})
        self.assertEqual(traversal.status_code, 400)

        version = self.client.post('/api/backups/leftovers/delete', json={
            'paths': [self.row['capture_path']], 'confirm': True}).get_json()
        self.assertEqual(version['removed'], [])
        self.assertIn('Nothing was removed', version['message'])
        self.assertTrue(os.path.isdir(os.path.join(self.backup_root, self.row['capture_path'])))

        done = self.client.post('/api/backups/leftovers/delete', json={
            'paths': ['.rsync-partial'], 'confirm': True}).get_json()
        self.assertEqual(done['removed'], ['.rsync-partial'])
        self.assertFalse(os.path.exists(os.path.join(self.backup_root, '.rsync-partial')))
        self.assertTrue(os.path.isdir(os.path.join(self.backup_root, self.row['capture_path'])))


if __name__ == '__main__':
    unittest.main()
