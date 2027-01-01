#!/usr/bin/env python3
"""
Back up now: an admin asks for a copy of a library file.

Real folders and a real database, like `test_backup_engine.py`, whose fixture
this borrows. The one thing stood in for is the free space of the disk.

Media names are synthetic.
"""

import errno
import os
import shutil
import sys
import threading
import unittest
from collections import namedtuple
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from services.backup_engine import index as I  # noqa: E402
from services.backup_engine import manual  # noqa: E402
from services.backup_engine import stages as S  # noqa: E402
from services.backups import files as file_facts  # noqa: E402
from services.backups.layout import MANUAL_COPIES_DIR  # noqa: E402
from services.local_files import disk  # noqa: E402
from tests.test_backup_engine import SEASON, CrashCase, episode  # noqa: E402
from tests.test_backup_routes import BackupRouteTests  # noqa: E402
from tests.test_backups import FILM, SHOW, touch  # noqa: E402

GB = 1024 ** 3
Usage = namedtuple('Usage', 'total used free')


def rel(name):
    return f"{SHOW}/{SEASON}/{name}"


class ManualCase(CrashCase):
    def setUp(self):
        super().setUp()
        self.free = 500 * GB
        self.looked_at = []

        def usage(path):
            self.looked_at.append(path)
            return Usage(1000 * GB, 1000 * GB - self.free, self.free)
        stand_in = patch.object(manual.shutil, 'disk_usage', side_effect=usage)
        stand_in.start()
        self.addCleanup(stand_in.stop)

    def press(self, *names, library='shows', wait=True, **options):
        """Look, then press "Back up now", and wait for the copy to end."""
        paths = [name if '/' in name else rel(name) for name in names]
        options.setdefault('seen', self.engine.plan_backup(library, paths)['seen'])
        ok, message, detail = self.engine.back_up(library, paths, **options)
        if wait and self.engine._copy_thread is not None:
            self.engine._copy_thread.join(30)
        run = self.store.get(detail['run_id'])
        return ok, message, run

    def made(self, run):
        return [self.captures.get(capture_id) for capture_id in self.kept_ids(run['run_id'])]

    def one(self, name=None, **options):
        """One episode backed up by hand. Returns its version."""
        name = name or episode(1, '1080p')
        if not os.path.exists(os.path.join(self.season_dir, name)):
            self.lib(name, text=f"the file {name}")
        _ok, message, run = self.press(name, **options)
        self.assertEqual(run['state'], S.COMPLETED, message)
        return self.made(run)[0]

    def link(self, version):
        return self.engine.link_of(self.captures.get(version['capture_id']))

    def work_folder(self):
        return os.path.join(self.backup_root, MANUAL_COPIES_DIR)

    def during_copy(self, act):
        """Run `act(source, target)` once each time a copy has been made."""
        real = disk.copy_to

        def copying(source, target, progress, stopped):
            real(source, target, progress, stopped)
            act(source, target)
        return patch.object(manual.disk, 'copy_to', side_effect=copying)


class CopyTests(ManualCase):
    def test_the_library_file_is_not_touched_and_the_copy_is_its_own_file(self):
        path = self.lib(episode(1, '1080p'), text='the episode')
        before = os.stat(path)
        version = self.one()
        after = os.stat(path)
        self.assertEqual((before.st_ino, before.st_mtime_ns, before.st_size, after.st_nlink),
                         (after.st_ino, after.st_mtime_ns, after.st_size, 1))
        kept = os.path.join(self.version_dir(version['capture_id']), episode(1, '1080p'))
        self.assertEqual(self.read(kept), b'the episode')
        self.assertNotEqual(os.stat(kept).st_ino, after.st_ino)
        self.assertEqual(int(os.stat(kept).st_mtime), int(after.st_mtime))
        self.assertFalse(os.path.exists(self.work_folder()))

    def test_it_is_pinned_and_says_why_it_exists_everywhere(self):
        version = self.one()
        capture_id = version['capture_id']
        self.assertEqual((version['reason'], version['pinned']), (S.REASON_MANUAL, 1))
        self.assertEqual(version['origin'], S.MANUAL_BACKUP)
        manifest = self.manifest(capture_id)
        self.assertEqual((manifest['reason'], manifest['pinned']), (S.REASON_MANUAL, 1))
        self.assertTrue(capture_id.endswith('__byhand'))

        self.captures.delete(capture_id)
        self.engine.rebuild_index()
        again = self.captures.get(capture_id)
        self.assertEqual((again['reason'], again['pinned']), (S.REASON_MANUAL, 1))
        # Without a manifest, the folder's name still says it.
        os.remove(file_facts.manifest_path(self.version_dir(capture_id)))
        self.captures.delete(capture_id)
        self.engine.rebuild_index()
        self.assertEqual(self.captures.get(capture_id)['reason'], S.REASON_MANUAL)

    def test_the_pin_can_be_left_out(self):
        version = self.one(pin=False)
        self.assertEqual((version['pinned'], self.manifest(version['capture_id'])['pinned']),
                         (0, 0))

    def test_subtitles_and_info_files_go_along_and_others_stay(self):
        name = episode(1, '1080p')
        stem = name[:-4]
        self.lib(f"{stem}.en.srt", text='words')
        self.lib(f"{stem}.nfo", text='facts')
        self.lib(episode(2, '1080p', 'srt'), text='of another')
        version = self.one(name)
        self.assertEqual(sorted(f['relative_path'] for f in
                                self.captures.files(version['capture_id'])),
                         sorted([name, f"{stem}.en.srt", f"{stem}.nfo"]))
        self.assertEqual(len(self.library()), 4)

    def test_a_hard_linked_torrent_file_keeps_its_link_and_the_copy_has_none(self):
        path = self.lib(episode(1), text='seeding')
        seed = os.path.join(self.tmp.name, 'seed.mkv')
        os.link(path, seed)
        version = self.made(self.press(episode(1))[2])[0]
        kept = os.path.join(self.version_dir(version['capture_id']), episode(1))
        self.assertEqual((os.stat(path).st_nlink, os.stat(kept).st_nlink), (2, 1))

    def test_two_videos_that_share_a_subtitle_can_be_restored(self):
        stem = episode(1)[:-4]
        for ending, text in (('mkv', 'one film'), ('mp4', 'the other one'), ('en.srt', 'words')):
            self.lib(f"{stem}.{ending}", text=text)
        names = (f"{stem}.mkv", f"{stem}.mp4")
        plan = self.engine.plan_backup('shows', [rel(name) for name in names])
        self.assertEqual(plan['copy_bytes'], len('one film' 'the other one' 'words'))
        version = self.made(self.press(*names)[2])[0]
        self.assertEqual(sorted(f['relative_path'] for f in
                                self.captures.files(version['capture_id'])),
                         sorted([*names, f"{stem}.en.srt"]))
        self.lib(f"{stem}.mkv", text='changed since')
        ok, message, _detail = self.engine.restore([version['capture_id']])
        self.assertTrue(ok, message)

    def test_one_file_asked_for_in_two_spellings_is_copied_once(self):
        self.lib(episode(1), text='one')
        paths = [rel(episode(1)), rel(episode(1)) + '/']
        plan = self.engine.plan_backup('shows', paths)
        self.assertEqual([row['path'] for row in plan['files']], [rel(episode(1))])
        _ok, _message, run = self.press(*paths)
        self.assertEqual(len(self.captures.files(self.made(run)[0]['capture_id'])), 1)

    def test_the_sum_counts_what_was_refused_and_what_was_there_before(self):
        self.one(episode(1))
        self.lib(episode(2), text='two')
        _ok, message, run = self.press(episode(1), episode(2))
        self.assertEqual((run['state'], run['outcome_message']),
                         (S.COMPLETED, 'Backed up 1 video. Pinned. Already backed up before: '
                                       '1 video.'), message)
        self.lib(episode(3), text='three')
        self.lib(episode(4), size=0)
        _ok, _message, run = self.press(episode(3), episode(4))
        self.assertEqual((run['state'], run['outcome_message']),
                         (S.PARTIAL, 'Backed up 1 of 2 videos. Pinned. The rest: The file is '
                                     'empty.'))

    def test_several_episodes_become_one_version_each_in_one_run(self):
        for number in (1, 2, 3):
            self.lib(episode(number, 'x'), text=f"episode {number}")
        _ok, message, run = self.press(*(episode(n, 'x') for n in (1, 2, 3)))
        self.assertEqual((run['state'], run['actual_files']), (S.COMPLETED, 3), message)
        self.assertEqual([v['episode_number'] for v in self.made(run)], [1, 2, 3])
        self.assertEqual(self.queue.busy, {})
        self.assertEveryRunIsClosed()

    def test_a_double_episode_is_copied_once_and_found_under_both(self):
        name = f"{SHOW} - S01E01E02 - x.mkv"
        version = self.one(name)
        found = self.engine.versions_for('shows', SHOW)['episodes']
        self.assertEqual(sorted(found), ['S01E01', 'S01E02'])
        self.assertEqual(len(self.captures.recent()), 1)
        self.assertEqual(version['file_count'], 1)

    def test_only_the_chosen_video_of_a_film_is_copied(self):
        touch(os.path.join(self.movie_root, FILM, f"{FILM}.mkv"), text='film')
        touch(os.path.join(self.movie_root, FILM, f"{FILM}-trailer.mkv"), text='trailer')
        _ok, _message, run = self.press(f"{FILM}/{FILM}.mkv", library='movies')
        version, = self.made(run)
        self.assertEqual([f['relative_path'] for f in
                          self.captures.files(version['capture_id'])], [f"{FILM}.mkv"])

    def test_the_run_says_what_happened(self):
        version = self.one()
        run, = self.runs(S.MANUAL_BACKUP)
        self.assertEqual((run['title'], run['library'], run['season_number']),
                         (SHOW, 'shows', 1))
        copied = self.event(run['run_id'], 'move.copied')
        self.assertEqual(copied['data']['version'], version['capture_id'])
        for name in ('guard.space', 'guard.folder', 'file.version', 'verify.result',
                     'finish.auto_delete', 'finish.told'):
            self.event(run['run_id'], name)
        entry, = self.activity.query(action='backup.manual', limit=5)['entries']
        self.assertEqual(entry['detail']['versions'], [version['capture_id']])
        self.assertEqual(run['options']['progress']['checking'], True)
        self.assertEqual(run['options']['progress']['copied'], version['total_size'])


class RefusedTests(ManualCase):
    def assertNothingKept(self):
        self.assertEqual(self.captures.recent(), [])
        self.assertFalse(os.path.exists(self.work_folder()))

    def test_too_little_space(self):
        self.lib(episode(1), size=2048)
        self.free = GB + 1000                       # the copy fits, the margin does not
        self.assertFalse(self.engine.plan_backup('shows', [rel(episode(1))])['room'])
        ok, message, run = self.press(episode(1))
        self.assertFalse(ok)
        self.assertIn('Not enough free space', message)
        self.assertEqual(run['state'], S.REFUSED_STATE)
        self.assertEqual(set(self.looked_at), {self.backup_root})
        self.assertNothingKept()

    def test_a_place_for_backups_that_is_no_folder(self):
        self.lib(episode(1), text='one')
        blocker = touch(os.path.join(self.tmp.name, 'a file'), text='x')
        for place in (blocker, os.path.join(blocker, 'backups')):
            self.config.values['BACKUP_PATH'] = place
            plan = self.engine.plan_backup('shows', [rel(episode(1))])
            self.assertIn('not a folder', plan['blocked'] or '', place)
        self.config.values['BACKUP_PATH'] = 'not-made-yet'
        self.assertIsNone(self.engine.plan_backup('shows', [rel(episode(1))])['blocked'])
        self.assertFalse(os.path.exists('not-made-yet'))

    def test_looking_does_not_make_the_backups_folder(self):
        self.lib(episode(1), text='one')
        shutil.rmtree(self.backup_root)
        plan = self.engine.plan_backup('shows', [rel(episode(1))])
        self.assertEqual((plan['blocked'], plan['free_bytes']), (None, self.free))
        self.assertFalse(os.path.exists(self.backup_root))
        self.assertEqual(self.press(episode(1))[2]['state'], S.COMPLETED)

    def test_a_file_that_is_not_the_one_that_was_shown(self):
        self.lib(episode(1), text='as shown')
        seen = self.engine.plan_backup('shows', [rel(episode(1))])['seen']
        self.lib(episode(1), text='as it is now')
        ok, message, run = self.press(episode(1), seen=seen)
        self.assertFalse(ok)
        self.assertIn('Look again', message)
        self.event(run['run_id'], 'guard.unchanged')
        self.assertNothingKept()

    def test_what_is_no_video_of_a_library(self):
        outside = touch(os.path.join(self.tmp.name, 'outside.mkv'), text='secret')
        os.symlink(outside, os.path.join(self.season_dir, episode(1)))
        os.symlink(self.tmp.name, os.path.join(self.tv_root, 'Linked Show'))
        self.lib(episode(2, ext='srt'), text='words')
        self.lib('Notes.mkv', text='no episode in the name')
        paths = [rel(episode(1)), 'Linked Show/outside.mkv', rel(episode(2, ext='srt')),
                 rel('Notes.mkv'), rel(episode(3))]
        plan = self.engine.plan_backup('shows', paths)
        self.assertEqual([f['state'] for f in plan['files']], ['blocked'] * 5, plan['files'])
        ok, _message, run = self.press(*paths)
        self.assertFalse(ok)
        self.assertEqual(run['state'], S.REFUSED_STATE)
        self.assertNothingKept()
        for bad in ('../outside.mkv', '', 'a//b.mkv'):
            with self.assertRaises(manual.CannotCopy):
                self.engine.plan_backup('shows', [bad])

    def test_a_backups_disk_that_is_away(self):
        version = self.one()
        self.lib(episode(2), text='two')
        shutil.move(os.path.join(self.backup_root, 'shows'),
                    os.path.join(self.tmp.name, 'away'))
        plan = self.engine.plan_backup('shows', [rel(episode(2))])
        self.assertIn('not mounted', plan['blocked'])
        ok, _message, _run = self.press(episode(2))
        self.assertFalse(ok)
        self.assertFalse(os.path.exists(os.path.join(self.backup_root, 'shows')))
        self.assertIsNotNone(self.captures.get(version['capture_id']))

    def test_a_busy_folder_is_left_and_the_others_are_copied(self):
        self.lib(episode(1), text='one')
        other = os.path.join(self.tv_root, SHOW, 'Season 02', f"{SHOW} - S02E01.mkv")
        touch(other, text='other season')
        self.queue.busy[self.queue._normalize_path(self.season_dir)] = 'a-sync'
        _ok, _message, run = self.press(episode(1), f"{SHOW}/Season 02/{SHOW} - S02E01.mkv")
        self.assertEqual(run['state'], S.PARTIAL)
        self.assertEqual([v['season_number'] for v in self.made(run)], [2])
        self.assertIn('a-sync', run['outcome_message'])
        self.assertEqual(list(self.queue.busy.values()), ['a-sync'])

    def test_a_second_press_while_one_is_copying(self):
        self.lib(episode(1), text='one')
        self.lib(episode(2), text='two')
        said = []

        def press_again(_source, _target):
            said.append(self.press(episode(2), wait=False))
        with self.during_copy(press_again):
            _ok, _message, run = self.press(episode(1))
        self.assertEqual(run['state'], S.COMPLETED)
        ok, message, second = said[0]
        self.assertFalse(ok)
        self.assertIn('Another backup', message)
        self.assertEqual(second['state'], S.REFUSED_STATE)
        self.assertEqual(len(self.captures.recent()), 1)


class WhileCopyingTests(ManualCase):
    def test_no_sync_writes_there_meanwhile(self):
        self.lib(episode(1), text='one')
        held = []
        with self.during_copy(lambda *_: held.append(
                self.queue.hold_folder('a-sync', self.season_dir))):
            self.press(episode(1))
        self.assertFalse(held[0][0])
        self.assertEqual(self.queue.busy, {})

    def test_a_file_that_changes_while_it_is_copied_is_not_kept(self):
        path = self.lib(episode(1), text='one')
        with self.during_copy(lambda *_: touch(path, text='two, by another program')):
            _ok, _message, run = self.press(episode(1))
        self.assertEqual(run['state'], S.FAILED_STATE)
        self.assertIn('changed while', run['outcome_message'])
        self.assertEqual(self.tree(), [])
        self.assertFalse(os.path.exists(self.work_folder()))
        entry, = self.activity.query(action='backup.manual', limit=5)['entries']
        self.assertEqual(entry['outcome'], 'failed')

    def test_an_info_file_that_changes_does_not_cost_the_video(self):
        self.lib(episode(1), text='one')
        nfo = self.lib(episode(1, ext='nfo'), text='facts')
        with self.during_copy(lambda source, _t: source == nfo and touch(nfo, text='newer')):
            _ok, _message, run = self.press(episode(1))
        self.assertEqual(run['state'], S.COMPLETED)
        version, = self.made(run)
        self.assertEqual(version['file_count'], 1)
        self.event(run['run_id'], 'move.left')

    def test_a_file_swapped_for_a_link_is_not_followed(self):
        path = self.lib(episode(1), text='one')
        seen = self.engine.plan_backup('shows', [rel(episode(1))])['seen']
        real = manual.ManualMixin._copy_group

        def swapped(*args):
            # A link with the size and the time of the file it stands in for.
            seen = os.stat(path)
            os.rename(path, path + '.away')
            os.symlink('x' * seen.st_size, path)
            os.utime(path, ns=(seen.st_atime_ns, seen.st_mtime_ns), follow_symlinks=False)
            return real(*args)
        with patch.object(manual.ManualMixin, '_copy_group', autospec=True, side_effect=swapped):
            _ok, _message, run = self.press(episode(1), seen=seen)
        self.assertEqual((run['state'], self.tree()), (S.FAILED_STATE, []))

    def test_an_error_while_tidying_does_not_block_the_next_one(self):
        self.lib(episode(1), text='one')
        with patch.object(threading, 'excepthook'), \
                patch.object(self.engine, '_drop_copy_work', side_effect=RuntimeError('odd')):
            self.press(episode(1))
        self.assertIsNone(self.engine._copying)

    def test_a_full_disk_ends_the_run_and_leaves_nothing_half(self):
        self.lib(episode(1), text='one')
        self.lib(episode(2), text='two')
        full = OSError(errno.ENOSPC, 'No space left on device')
        with patch.object(manual.disk, 'copy_to', side_effect=full) as copying:
            _ok, _message, run = self.press(episode(1), episode(2))
        self.assertEqual(copying.call_count, 1)
        self.assertEqual(run['state'], S.FAILED_STATE)
        self.assertIn('disk is full', run['outcome_message'])
        self.assertEqual(self.tree(), [])

    def test_stop_keeps_what_was_finished_and_nothing_else(self):
        self.lib(episode(1), text='one')
        self.lib(episode(2), text='two')
        real = disk.copy_to

        def copying(source, target, progress, stopped):
            if source.endswith(episode(2)):
                self.assertTrue(self.engine.stop_backup(self.runs(S.MANUAL_BACKUP)[0]['run_id']))
            real(source, target, progress, stopped)
        with patch.object(manual.disk, 'copy_to', side_effect=copying):
            _ok, _message, run = self.press(episode(1), episode(2))
        self.assertEqual(run['state'], S.PARTIAL)
        self.assertEqual([v['episode_number'] for v in self.made(run)], [1])
        self.assertFalse(os.path.exists(self.work_folder()))
        self.event(run['run_id'], 'move.stopped')
        self.assertFalse(self.engine.stop_backup(run['run_id']))

    def test_stop_before_anything_was_finished(self):
        self.lib(episode(1), text='one')
        with patch.object(manual.disk, 'copy_to', side_effect=disk.Stopped):
            _ok, _message, run = self.press(episode(1))
        self.assertEqual((run['state'], self.tree()), (S.REFUSED_STATE, []))
        self.assertIn('Nothing was backed up', run['outcome_message'])


class RestartTests(ManualCase):
    def killed(self, names, target, name, **more):
        """Press, and kill DragonCP in the middle of the copying thread."""
        with patch.object(threading, 'excepthook'), \
                patch.object(self.engine, '_drop_copy_work'), \
                self.crash_on(target, name, **more):
            return self.press(*names)

    def test_a_half_copy_is_cleared_and_the_run_closed(self):
        self.lib(episode(1), text='one')
        self.killed([episode(1)], disk, 'copy_to')
        self.assertTrue(os.path.isdir(self.work_folder()))
        self.queue.active_destinations.clear()       # held in memory only
        self.restart()
        self.assertFalse(os.path.exists(self.work_folder()))
        run, = self.runs(S.MANUAL_BACKUP)
        self.assertEqual(run['state'], S.INTERRUPTED)
        self.assertEqual((self.tree(), self.library()), ([], [rel(episode(1))]))

    def test_a_copy_that_was_filed_but_not_listed_is_listed(self):
        self.lib(episode(1), text='one')
        self.killed([episode(1)], self.engine.sorter, 'file_entries')
        self.assertEqual(self.captures.recent(), [])
        self.queue.active_destinations.clear()
        # A folder younger than a minute may be one the other DragonCP is writing.
        for folder, _dirs, _names in os.walk(os.path.join(self.backup_root, 'shows')):
            os.utime(folder, (1, 1))
        self.restart()
        version, = self.captures.recent()
        self.assertEqual((version['reason'], version['pinned']), (S.REASON_MANUAL, 1))


class TestModeTests(ManualCase):
    test_mode = True

    def test_nothing_is_copied_and_the_other_ones_work_is_left_alone(self):
        self.lib(episode(1), text='one')
        theirs = touch(os.path.join(self.work_folder(), 'bkr_theirs', '1'), text='half')
        ok, message, run = self.press(episode(1))
        self.assertTrue(ok)
        self.assertIn('nothing was copied', message)
        self.assertEqual((run['state'], run['rehearsal']), (S.REHEARSED, 1))
        self.assertEqual(self.captures.recent(), [])
        self.restart()
        self.assertTrue(os.path.exists(theirs))
        entry, = self.activity.query(action='backup.manual', limit=5)['entries']
        self.assertTrue(entry['detail']['dry_run'])
        self.assertEqual(os.listdir(self.backup_root), [MANUAL_COPIES_DIR])


class AfterwardsTests(ManualCase):
    def test_it_is_never_offered_for_removal_as_the_same_file(self):
        version = self.one()
        link = self.link(version)
        self.assertEqual((link['state'], link['group']), (I.LINK_HAND_COPY, I.GROUP_OK))
        self.assertEqual(self.engine.review()['groups'], [])
        # Once the library file is another one, it is a version like any other.
        self.lib(episode(1, '1080p'), text='edited by another program')
        self.assertEqual(self.link(version)['state'], I.LINK_REPLACES)

    def test_a_second_press_copies_nothing(self):
        version = self.one()
        plan = self.engine.plan_backup('shows', [rel(episode(1, '1080p'))])
        self.assertEqual(plan['files'][0]['state'], 'kept')
        self.assertEqual(plan['files'][0]['kept']['capture_id'], version['capture_id'])
        self.assertEqual(plan['copy_bytes'], 0)
        ok, message, run = self.press(episode(1, '1080p'))
        self.assertFalse(ok)
        self.assertIn('Already backed up', message)
        self.event(run['run_id'], 'guard.already_kept')
        self.assertEqual(len(self.captures.recent()), 1)

    def test_an_empty_subtitle_that_is_gone_from_backups_is_missed(self):
        self.lib(episode(1, '1080p.en', 'srt'), size=0)
        version = self.one()
        os.remove(os.path.join(self.version_dir(version['capture_id']),
                               episode(1, '1080p.en', 'srt')))
        plan = self.engine.plan_backup('shows', [rel(episode(1, '1080p'))])
        self.assertEqual(plan['files'][0]['state'], 'ready')

    def test_another_episode_of_the_same_size_and_time_is_not_taken_for_it(self):
        self.one(episode(1))
        two = self.lib(episode(2), text=f"the file {episode(2)}")
        shutil.copystat(os.path.join(self.season_dir, episode(1)), two)
        plan = self.engine.plan_backup('shows', [rel(episode(2))])
        self.assertEqual(plan['files'][0]['state'], 'ready')

    def test_a_second_press_pins_a_copy_that_was_not_pinned(self):
        version = self.one(pin=False)
        ok, _message, run = self.press(episode(1, '1080p'))
        self.assertTrue(ok)
        self.assertEqual(run['state'], S.COMPLETED)
        self.assertEqual(self.captures.get(version['capture_id'])['pinned'], 1)
        self.assertEqual(len(self.captures.recent()), 1)

    def test_pinning_an_earlier_copy_does_not_speak_for_the_files_left_out(self):
        version = self.one(episode(1), pin=False)
        self.lib(episode(2), size=0)
        ok, message, run = self.press(episode(1), episode(2))
        self.assertTrue(ok)
        self.assertEqual(run['state'], S.PARTIAL)
        self.assertEqual(message, 'Already backed up: 1 video. That copy is pinned now. '
                                  'Not backed up: 1 video. The file is empty.')
        self.assertEqual(self.captures.get(version['capture_id'])['pinned'], 1)

    def test_one_of_two_earlier_copies_that_is_gone_is_told(self):
        first, second = self.one(episode(1), pin=False), self.one(episode(2), pin=False)
        real = self.engine.set_pinned

        def pin(capture_id, pinned):
            return (False, 'gone') if capture_id == second['capture_id'] \
                else real(capture_id, pinned)
        with patch.object(self.engine, 'set_pinned', side_effect=pin):
            _ok, message, run = self.press(episode(1), episode(2))
        self.assertEqual((run['state'], message),
                         (S.PARTIAL, 'Already backed up: 1 video. That copy is pinned now. Not '
                                     'backed up: 1 video. Its earlier copy is not in Backups any '
                                     'more.'))
        self.lib(episode(3), text='three')
        with patch.object(self.engine, 'set_pinned', side_effect=pin):
            _ok, _message, run = self.press(episode(1), episode(2), episode(3))
        self.assertEqual((run['state'], run['outcome_message']),
                         (S.PARTIAL, 'Backed up 1 of 2 videos. Pinned. Already backed up before: '
                                     '1 video. The rest: Its earlier copy is not in Backups any '
                                     'more.'))
        self.assertEqual(self.captures.get(first['capture_id'])['pinned'], 1)

    def test_a_run_that_fails_to_start_leaves_the_next_one_alone(self):
        self.one(pin=False)
        other = ('bkr_other', threading.Event())

        def taken_over(*_args):
            self.engine._copying = other
            raise RuntimeError('the database is locked')
        with patch.object(self.engine, '_only_pinned', side_effect=taken_over):
            self.press(episode(1, '1080p'))
        self.assertEqual(self.engine._copying, other)
        self.engine._copying = None

    def test_nothing_to_do_names_the_file_that_was_left_out(self):
        self.one(episode(1))
        self.lib(episode(2), size=0)
        ok, message, _run = self.press(episode(1), episode(2))
        self.assertFalse(ok)
        self.assertEqual(message, 'Already backed up, and unchanged since. Not backed up: '
                                  '1 video. The file is empty.')

    def test_a_copy_that_left_before_it_was_pinned_is_not_called_pinned(self):
        self.one(pin=False)
        with patch.object(self.engine, 'set_pinned', return_value=(False, 'gone')):
            ok, message, run = self.press(episode(1, '1080p'))
        self.assertFalse(ok)
        self.assertEqual(run['state'], S.REFUSED_STATE)
        self.assertNotIn('pinned', message)
        self.assertIsNone(self.engine._copying)

    def test_a_copy_whose_file_is_gone_or_with_a_new_subtitle_does_not_count(self):
        version = self.one()
        self.lib(episode(1, '1080p.en', 'srt'), text='new words')
        plan = self.engine.plan_backup('shows', [rel(episode(1, '1080p'))])
        self.assertEqual(plan['files'][0]['state'], 'ready')
        os.remove(os.path.join(self.season_dir, episode(1, '1080p.en', 'srt')))
        os.remove(os.path.join(self.version_dir(version['capture_id']), episode(1, '1080p')))
        plan = self.engine.plan_backup('shows', [rel(episode(1, '1080p'))])
        self.assertEqual(plan['files'][0]['state'], 'ready')

    def test_the_plan_names_the_version_it_pushes_out_and_can_pin_that_too(self):
        oldest = self.keep_version(1, 'a', when=self.days_ago(30))
        self.keep_version(1, 'b', when=self.days_ago(20))
        self.keep_version(2, 'other', when=self.days_ago(20))
        self.lib(episode(1), text='one')
        self.assertEqual(self.engine.auto_delete_preview()['candidates'], [])
        plan = self.engine.plan_backup('shows', [rel(episode(1))])
        self.assertEqual([row['capture_id'] for row in plan['pushes_out']],
                         [oldest['capture_id']])
        self.press(episode(1))
        self.assertEqual([row['capture_id'] for row in
                          self.engine.auto_delete_preview()['candidates']],
                         [oldest['capture_id']])
        self.assertEqual(self.captures.get(oldest['capture_id'])['pinned'], 0)

    def test_the_plan_names_what_the_size_limit_takes_because_of_it(self):
        oldest = self.keep_version(1, 'a', when=self.days_ago(30))
        rule = dict(self.engine.auto_delete_rule(), keep=9, max_gb=1)
        with self.db.get_connection() as conn:
            conn.execute('UPDATE backup_capture SET total_size = ?', (GB - 10,))
        self.lib(episode(1), text='larger than ten')
        with patch.object(self.engine, 'auto_delete_rule', return_value=rule):
            plan = self.engine.plan_backup('shows', [rel(episode(1))])
            self.assertEqual([row['capture_id'] for row in plan['pushes_out']],
                             [oldest['capture_id']])
            self.lib(episode(1), text='small')
            plan = self.engine.plan_backup('shows', [rel(episode(1))])
            self.assertEqual(plan['pushes_out'], [])

    def test_the_pushed_out_version_can_be_pinned_and_no_other(self):
        oldest = self.keep_version(1, 'a', when=self.days_ago(30))
        middle = self.keep_version(1, 'b', when=self.days_ago(20))
        self.lib(episode(1), text='one')
        self.press(episode(1), pin_also=[oldest['capture_id'], middle['capture_id']])
        self.assertEqual([self.captures.get(row['capture_id'])['pinned']
                          for row in (oldest, middle)], [1, 0])
        self.assertEqual(self.engine.auto_delete_preview()['candidates'], [])

    def test_auto_delete_never_takes_it_while_pinned_and_does_when_not(self):
        pinned = self.one(episode(1))
        loose = self.one(episode(2), pin=False)
        for number in (1, 2):
            for tag, days in (('a', 20), ('b', 10)):
                self.keep_version(number, tag, when=self.days_ago(days))
        for version in (pinned, loose):
            self.age(version['capture_id'], self.days_ago(40))
        self.assertEqual(self.engine.auto_delete()['deleted'], [loose['capture_id']])

    def test_a_restore_brings_it_back_and_an_undo_returns_it_pinned(self):
        version = self.one()
        name = episode(1, '1080p')
        self.lib(name, text='broken by hand')
        plan = self.engine.plan_restore([version['capture_id']])
        self.assertFalse(plan['versions'][0]['same_as_library'])
        ok, message, detail = self.engine.restore([version['capture_id']])
        self.assertTrue(ok, message)
        self.assertEqual(self.read(os.path.join(self.season_dir, name)),
                         f"the file {name}".encode())
        ok, message, _undone = self.engine.undo(detail['run_id'])
        self.assertTrue(ok, message)
        again = self.captures.get(version['capture_id'])
        self.assertEqual((again['pinned'], again['reason']), (1, S.REASON_MANUAL))

    def test_the_restore_plan_says_when_it_would_change_nothing(self):
        version = self.one()
        plan = self.engine.plan_restore([version['capture_id']])
        self.assertTrue(plan['versions'][0]['same_as_library'])

    def test_a_subtitle_lost_since_is_something_to_restore(self):
        subtitle = self.lib(episode(1, '1080p.en', 'srt'), text='words')
        version = self.one()
        os.remove(subtitle)
        self.assertEqual(self.link(version)['state'], I.LINK_REPLACES)
        plan = self.engine.plan_restore([version['capture_id']])
        self.assertFalse(plan['versions'][0]['same_as_library'])

    def test_a_running_copy_is_named_as_a_leftover_and_never_offered(self):
        touch(os.path.join(self.work_folder(), 'bkr_x', '1'), text='half')
        item, = self.engine.leftovers()
        self.assertEqual((item['path'], item['removable']), (MANUAL_COPIES_DIR, False))


class ManualRouteTests(BackupRouteTests):
    """The three addresses. Runs none of the parent's own tests again."""

    def setUp(self):
        super().setUp()
        self.name = f"{SHOW} - S01E01.mkv"
        self.library_file(self.name)
        self.body = {'library': 'tvshows', 'paths': [rel(self.name)]}

    def plan(self):
        return self.client.post('/api/backups/manual/plan', json=self.body)

    def test_plan_then_back_up(self):
        plan = self.plan().get_json()['plan']
        self.assertEqual((plan['library'], plan['copy_bytes']), ('shows', 2048))
        answer = self.client.post('/api/backups/manual', json=dict(self.body, seen=plan['seen']))
        self.assertEqual(answer.status_code, 202)
        self.engine._copy_thread.join(30)
        run = self.client.get(f"/api/backups/runs/{answer.get_json()['run_id']}").get_json()
        self.assertEqual(run['run']['state'], S.COMPLETED)
        self.assertEqual(self.captures.recent()[0]['pinned'], 1)

    def test_a_press_without_a_look_is_refused(self):
        answer = self.client.post('/api/backups/manual', json=self.body)
        self.assertEqual((answer.status_code, answer.get_json()['code']), (409, 'changed'))
        self.assertEqual(self.captures.recent(), [])

    def test_a_stranger_gets_nothing(self):
        self.token.return_value = None
        for address in ('manual/plan', 'manual', 'runs/bkr_x/stop'):
            answer = self.client.post(f"/api/backups/{address}", json=self.body)
            self.assertEqual(answer.status_code, 401, address)

    def test_bad_requests(self):
        for body in ({}, [], {'library': 'books', 'paths': ['a.mkv']},
                     {'library': 'tvshows', 'paths': []}, {'library': 'tvshows', 'paths': 'a'},
                     {'library': 'tvshows', 'paths': ['../a.mkv']},
                     {'library': 'tvshows', 'paths': ['/etc/passwd']},
                     {'library': 'tvshows', 'paths': [7]}):
            for address in ('/api/backups/manual/plan', '/api/backups/manual'):
                answer = self.client.post(address, json=body)
                self.assertEqual(answer.status_code, 400, (address, body, answer.get_json()))
        self.assertEqual(self.engine.runs()['total'], 0)

    def test_stop_when_nothing_is_copying(self):
        self.assertEqual(self.client.post('/api/backups/runs/bkr_x/stop').status_code, 409)


for _name in dir(BackupRouteTests):
    if _name.startswith('test'):
        setattr(ManualRouteTests, _name, None)
del BackupRouteTests, CrashCase


if __name__ == '__main__':
    unittest.main()
