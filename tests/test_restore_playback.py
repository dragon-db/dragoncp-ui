#!/usr/bin/env python3
"""
A restore and someone watching (2.4.5).

A restore replaces library files, so it asks Jellyfin first, about exactly the
files it takes away or writes over. Until this was fixed a restore was recorded
as copying and its worker started with nobody asked.

The real `BackupsService.restore`, the real planner and runner, the real
`PlaybackGuard`; Jellyfin and the queue are stood in for.

- watched: refused, with the file and the viewer named, before the folder is
  reserved and before anything is written or kept;
- "Restore anyway" goes ahead and says who was watching;
- Jellyfin off, the switch off, or no answer: the restore goes ahead and says so;
- a restore that replaces nothing asks nobody;
- someone who presses play after it was accepted: asked again for each file,
  at the last moment before the library file is replaced, and that file stays.
"""

import os
import sys
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from services.backups.service import BackupsService  # noqa: E402
from services.jellyfin.playback import PlaybackGuard  # noqa: E402
from tests.test_backups import (  # noqa: E402
    SHOW, BackupsTestCase, FakeCoordinator, FakeQueue, _TransferSpy, touch)
from tests.test_playback_guard import FakeJellyfin, playing  # noqa: E402

OLD = f"{SHOW} - S01E01 - Alpha [HDTV-720p].mkv"
NEW = f"{SHOW} - S01E01 - Alpha [Bluray-2160p].mkv"
OTHER = f"{SHOW} - S01E02 - Bravo [Bluray-2160p].mkv"
IN_JELLYFIN = f"/data/tvshows/{SHOW}/Season 01"


class FakeEngine:
    """The sync engine, as far as a restore uses it."""

    def __init__(self, guard):
        self.playback_guard = guard
        self.restores = []

    def begin_restore(self, transfer_id, title, dest_path, source_path, media_type,
                      preview, capture_id, actor=None):
        self.restores.append({'transfer_id': transfer_id, 'preview': preview})
        return 'run_1'


class RestorePlaybackCase(BackupsTestCase):

    def setUp(self):
        super().setUp()
        self.queue = FakeQueue()
        self.jellyfin = FakeJellyfin()
        self.transfers = _TransferSpy()
        coordinator = FakeCoordinator(self.queue)
        self.engine = FakeEngine(PlaybackGuard(
            lambda: self.jellyfin, self.config.get_destination_paths))
        coordinator.sync_engine = self.engine
        self.service = BackupsService(
            self.config, self.db, self.captures, self.transfers,
            socketio=None, coordinator=coordinator)
        self.season_dir = os.path.join(self.tv_root, SHOW, 'Season 01')
        os.makedirs(self.season_dir)
        # An older version in Backups, and the newer one that took its place.
        self.stage('transfer_1', OLD)
        self.sort('transfer_1', 'tvshows', self.season_dir)
        self.indexer.rebuild()
        self.capture = self.captures.recent()[0]
        self.current = self.library_file(NEW)

    def library_file(self, filename, size=2048):
        return touch(os.path.join(self.season_dir, filename), size)

    def watch(self, name=NEW, **who):
        self.jellyfin.now_playing = [playing(f"{IN_JELLYFIN}/{name}", **who)]

    def restore(self, **options):
        return self.service.restore(self.capture['capture_id'], **options)

    def logged(self):
        return [message for _id, message in self.transfers.logs]

    def restored(self):
        return os.path.isfile(os.path.join(self.season_dir, OLD))

    def _settle(self, timeout=5.0):
        """Wait for the restore thread to finish."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self.service._lock:
                if not self.service._restores_running:
                    return
            time.sleep(0.02)
        self.fail('restore did not finish in time')


class WatchedTests(RestorePlaybackCase):

    def test_a_restore_is_refused_while_the_file_it_replaces_is_being_watched(self):
        self.watch(user='alex', device='Living room TV')
        before = self.tree()
        ok, message, detail = self.restore()
        self.assertFalse(ok)
        self.assertIn('Not restored', message)
        self.assertIn(NEW, message)
        self.assertIn('by alex on Living room TV', message)
        self.assertIn('Restore anyway', message)
        self.assertEqual(detail['playback'], 'watched')
        self.assertEqual(detail['watching'][0]['path'], self.current)
        # No slot, no transfer, no sync recorded, nothing kept, nothing written.
        self.assertEqual(self.queue.registered, [])
        self.assertEqual(self.transfers.rows, {})
        self.assertEqual(self.engine.restores, [])
        self.assertEqual(self.service._restores_running, {})
        self.assertTrue(os.path.isfile(self.current))
        self.assertFalse(self.restored())
        self.assertEqual(self.tree(), before)

    def test_a_paused_viewer_holds_it_too(self):
        self.watch(paused=True)
        ok, message, _detail = self.restore()
        self.assertFalse(ok)
        self.assertIn('(paused)', message)

    def test_a_file_of_the_same_name_that_would_be_written_over_counts(self):
        same_name = self.library_file(OLD)
        os.remove(self.current)
        self.watch(OLD)
        ok, _message, detail = self.restore()
        self.assertFalse(ok)
        self.assertEqual(detail['watching'][0]['path'], same_name)

    def test_once_playback_has_ended_the_same_restore_goes_ahead(self):
        self.watch()
        self.assertFalse(self.restore()[0])
        self.jellyfin.now_playing = []
        ok, _message, _detail = self.restore()
        self.assertTrue(ok)
        self._settle()
        self.assertTrue(self.restored())
        self.assertFalse(os.path.isfile(self.current))
        self.assertTrue(any('nobody is watching the 1 file(s)' in line for line in self.logged()))

    def test_restore_anyway_goes_ahead_and_says_who_was_watching(self):
        self.watch(user='alex')
        ok, _message, _detail = self.restore(ignore_playback=True)
        self.assertTrue(ok)
        self._settle()
        self.assertTrue(self.restored())
        said = [line for line in self.logged() if 'Restored anyway' in line]
        self.assertEqual(len(said), 1)
        self.assertIn('by alex', said[0])
        self.assertIn('Restored anyway', self.engine.restores[0]['preview'])

    def test_someone_watching_another_episode_does_not_hold_it(self):
        self.library_file(OTHER)
        self.watch(OTHER)
        ok, _message, _detail = self.restore()
        self.assertTrue(ok)
        self._settle()
        self.assertTrue(self.restored())


class StartedDuringTheRestoreTests(RestorePlaybackCase):
    """Writing a large file back takes minutes. Someone can press play meanwhile."""

    def play_after_it_is_accepted(self, name=NEW, **who):
        """Nobody is watching when the restore is asked for; then someone is."""
        jellyfin = self.jellyfin
        answer = jellyfin.sessions

        def sessions():
            result = answer()
            if jellyfin.asked == 1:
                jellyfin.now_playing = [playing(f"{IN_JELLYFIN}/{name}", **who)]
            return result

        jellyfin.sessions = sessions

    def test_the_file_someone_started_watching_is_left_as_it_is(self):
        with open(self.current, 'rb') as handle:
            playing_bytes = handle.read()
        before = self.tree()
        self.play_after_it_is_accepted(user='alex', device='Living room TV')
        ok, _message, _detail = self.restore()
        self.assertTrue(ok, 'nobody was watching when it was asked for')
        self._settle()
        with open(self.current, 'rb') as handle:
            self.assertEqual(handle.read(), playing_bytes, 'the file being played is untouched')
        self.assertFalse(self.restored())
        self.assertEqual(sorted(os.listdir(self.season_dir)), [NEW],
                         'and nothing half-written is left beside it')
        self.assertEqual(self.tree(), before,
                         'the second name kept for it in Backups is dropped again')
        row = next(iter(self.transfers.rows.values()))
        self.assertEqual(row['status'], 'failed')
        said = ' '.join(self.logged())
        self.assertIn('Left as it is, someone started watching it', said)
        self.assertIn('by alex on Living room TV', said)
        self.assertIn('started being watched during the restore. Nothing was replaced.',
                      row['progress'], 'what the transfer ends on')
        self.assertTrue(row['progress'].startswith('Not restored: '), row['progress'])
        self.assertEqual(self.jellyfin.asked, 2, 'once when asked for, once before replacing')

    def test_the_same_restore_works_once_playback_has_ended(self):
        self.play_after_it_is_accepted()
        self.restore()
        self._settle()
        self.jellyfin.now_playing = []
        ok, _message, _detail = self.restore()
        self.assertTrue(ok)
        self._settle()
        self.assertTrue(self.restored())
        self.assertFalse(os.path.isfile(self.current))

    def test_restore_anyway_is_not_asked_a_second_time(self):
        self.watch(user='alex')
        ok, _message, _detail = self.restore(ignore_playback=True)
        self.assertTrue(ok)
        self._settle()
        self.assertTrue(self.restored())
        self.assertEqual(self.jellyfin.asked, 1)

    def test_jellyfin_falling_silent_meanwhile_does_not_stop_it(self):
        jellyfin = self.jellyfin
        answer = jellyfin.sessions

        def sessions():
            result = answer()
            jellyfin.error = 'connection refused'
            return result

        jellyfin.sessions = sessions
        ok, _message, _detail = self.restore()
        self.assertTrue(ok)
        self._settle()
        self.assertTrue(self.restored())

    def test_someone_starting_another_episode_meanwhile_does_not_stop_it(self):
        self.library_file(OTHER)
        self.play_after_it_is_accepted(OTHER)
        ok, _message, _detail = self.restore()
        self.assertTrue(ok)
        self._settle()
        self.assertTrue(self.restored())


class NotAskedTests(RestorePlaybackCase):

    def test_a_restore_that_replaces_nothing_asks_nobody(self):
        os.remove(self.current)
        self.watch()
        ok, _message, _detail = self.restore()
        self.assertTrue(ok)
        self._settle()
        self.assertEqual(self.jellyfin.asked, 0)

    def test_the_switch_off_lets_it_through_and_says_so(self):
        self.watch()
        self.jellyfin.hold = False
        ok, _message, _detail = self.restore()
        self.assertTrue(ok)
        self._settle()
        self.assertTrue(any('Not asked who is watching' in line for line in self.logged()))

    def test_jellyfin_not_answering_lets_it_through_and_says_so(self):
        self.jellyfin.error = 'connection refused'
        ok, _message, _detail = self.restore()
        self.assertTrue(ok)
        self._settle()
        self.assertTrue(any('Could not ask Jellyfin who is watching (connection refused)' in line
                            for line in self.logged()))

    def test_a_guard_that_breaks_never_stops_a_restore(self):
        self.jellyfin.raises = None
        self.engine.playback_guard.watching = lambda **_kw: (_ for _ in ()).throw(RuntimeError('x'))
        ok, _message, _detail = self.restore()
        self.assertTrue(ok)
        self._settle()
        self.assertTrue(self.restored())

    def test_without_an_engine_a_restore_still_runs(self):
        self.service.coordinator = FakeCoordinator(self.queue)
        ok, _message, _detail = self.restore()
        self.assertTrue(ok)
        self._settle()
        self.assertTrue(self.restored())


if __name__ == '__main__':
    unittest.main()
