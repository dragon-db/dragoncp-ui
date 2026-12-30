#!/usr/bin/env python3
"""
Asked again as the copy starts (2.4.5).

A sync asks Jellyfin who is watching before it is queued. It can then wait for
a slot, or be paused, for hours, and until this was fixed nobody was asked
again: a file someone had started in the meantime was written over.

The real coordinator, queue and sync engine, with rsync captured (never run)
and Jellyfin stood in for.

- a queued sync the queue promotes, and a paused one that is resumed, is asked
  about the same files once more before rsync starts;
- watched: rsync is not started, the sync waits holding no slot and no folder,
  and the queue passes over it;
- when playback ends, or on Go now, it goes back in line and the queue starts it;
- nobody watching, Jellyfin off or not answering: it starts as before.
"""

import os
import sys
import threading
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from services.jellyfin.playback import PlaybackGuard  # noqa: E402
from services.queue_manager import QueueManager  # noqa: E402
from services.sync_engine import stages as S  # noqa: E402
from services.sync_engine.engine import (  # noqa: E402
    PLAYBACK_RECHECK_SECONDS, PLAYBACK_UNKNOWN_SECONDS, SyncRequest)
from tests.test_pause_resume import wait_for  # noqa: E402
from tests.test_playback_guard import FakeJellyfin, playing  # noqa: E402
from tests.test_test_mode_sync_paths import REMOTE_TV, RealCoordinatorTestCase  # noqa: E402

SHOW = 'Example Show (2020)'
#: The file the dry run lists as arriving. One of the same name is here already.
EPISODE = 'Example Show - S01E01 - Alpha.mkv'
IN_JELLYFIN = f"/data/tvshows/{SHOW}/Season 01"


class LaunchCase(RealCoordinatorTestCase):

    def setUp(self):
        super().setUp()
        self.queue = self.coordinator.queue_manager
        self.queue.MAX_CONCURRENT_TRANSFERS = 1
        self.transfers = self.coordinator.transfer_model
        self.jellyfin = FakeJellyfin()
        self.engine.playback_guard = PlaybackGuard(
            lambda: self.jellyfin, self.config.get_destination_paths)
        self.offset = 0.0
        self.engine.clock = lambda: time.time() + self.offset
        self.dest = self.tv_dest(SHOW, 'Season 01')
        self.here = os.path.join(self.dest, EPISODE)
        os.makedirs(self.dest)
        with open(self.here, 'w', encoding='utf-8') as handle:
            handle.write('the version here now')
        self.elsewhere = self.tv_dest('Another Show (2021)', 'Season 01')
        # The queue starts a promoted transfer on a thread of its own; each is
        # finished before the database goes away with the test.
        self.addCleanup(self.finish_promotions)

    def finish_promotions(self):
        for thread in threading.enumerate():
            if 'start_queued_transfer' in thread.name:
                thread.join(5)

    # -- helpers -------------------------------------------------------------

    def take_the_slot(self, transfer_id='blocker'):
        self.assertEqual(self.queue.register_transfer(transfer_id, self.elsewhere),
                         (True, 'running'))

    def free_the_slot(self, transfer_id='blocker'):
        self.queue.unregister_transfer(transfer_id, self.elsewhere)

    def queued_sync(self):
        """A sync of the season, safety check passed, waiting for a slot."""
        self.take_the_slot()
        self.coordinator.series_webhook_model.create({
            'notification_id': 'e1', 'media_type': 'tvshows', 'series_title': 'Example Show',
            'series_title_slug': 'example-show', 'series_id': 7,
            'series_path': f"{REMOTE_TV}/{SHOW}", 'tvdb_id': 900001,
            'season_number': 1, 'episodes': [{'seasonNumber': 1, 'episodeNumber': 1}],
            'episode_files': [], 'season_path': f"{REMOTE_TV}/{SHOW}/Season 01",
            'status': 'pending'}, '{}')
        result = self.engine.submit(SyncRequest(
            kind=S.SONARR_WEBHOOK, source='sonarr', media_type='tvshows',
            webhooks=[('sonarr_webhook', 'e1')]))
        self.engine.go_now(result.run_id)
        run = self.run_of(result.run_id)
        self.assertEqual(run['state'], S.QUEUED)
        self.assertEqual(self.launched, [])
        return result.run_id, run['transfer_id']

    def run_of(self, run_id):
        return self.engine.store.get(run_id)

    def row(self, transfer_id):
        return self.transfers.get(transfer_id)

    def watch(self, **who):
        self.jellyfin.now_playing = [playing(f"{IN_JELLYFIN}/{EPISODE}", **who)]

    def stop_watching(self):
        self.jellyfin.now_playing = []

    def parked(self, transfer_id):
        row = self.row(transfer_id)
        return row['status'] == 'queued' and QueueManager.waits_for_playback(row)

    def promoted_while_watched(self):
        run_id, transfer_id = self.queued_sync()
        self.watch(user='alex', device='Living room TV')
        self.free_the_slot()
        wait_for(lambda: self.parked(transfer_id), message='the transfer to wait for playback')
        return run_id, transfer_id

    def a_minute_later(self, run_id, seconds=PLAYBACK_RECHECK_SECONDS):
        self.offset += seconds + 1
        self.engine._run_advance(run_id)

    def started(self):
        return [command for command in self.launched if '--dry-run' in command]


class PromotedFromTheQueueTests(LaunchCase):

    def test_the_safety_check_writes_down_what_the_sync_replaces(self):
        run_id, _transfer_id = self.queued_sync()
        self.assertEqual(self.run_of(run_id)['options']['playback_files'], [self.here])

    def test_a_file_someone_started_during_the_queue_wait_is_not_written_over(self):
        run_id, transfer_id = self.promoted_while_watched()
        # rsync was never started, and the transfer says why.
        self.assertEqual(self.launched, [])
        self.assertIn('Waiting for playback to end before the copy starts',
                      self.row(transfer_id)['progress'])
        self.assertIn('by alex on Living room TV', self.row(transfer_id)['progress'])
        run = self.run_of(run_id)
        self.assertEqual(run['state'], S.QUEUED)
        stage = self.engine.store.stages(run_id)[S.QUEUE]
        self.assertEqual(stage['status'], S.WAITING)
        self.assertIn(EPISODE, stage['summary'])
        self.assertIn('Go now skips the wait', stage['summary'])
        self.assertEqual(stage['detail']['watching'][0]['user'], 'alex')
        self.assertIn('go_now', self.engine.describe_run(run_id)['actions'])
        self.assertTrue(self.engine.summarise(self.run_of(run_id))['playback_wait'],
                        'so its row on the Transfers page offers Go now too')

    def test_it_holds_no_slot_and_no_folder_while_it_waits(self):
        _run_id, transfer_id = self.promoted_while_watched()
        self.assertEqual(dict(self.queue.running_transfers), {})
        self.assertFalse(self.queue.check_duplicate_destination(self.dest, 'someone-else')[0])
        # Another transfer takes the slot and gives it back: the queue passes
        # over the one that waits, every time.
        self.take_the_slot('other')
        self.free_the_slot('other')
        self.queue.promote_waiting()
        time.sleep(0.2)
        self.assertEqual(self.launched, [])
        self.assertTrue(self.parked(transfer_id))

    def test_jellyfin_is_asked_once_a_minute_and_the_wait_goes_on(self):
        run_id, transfer_id = self.promoted_while_watched()
        asked = self.jellyfin.asked
        self.engine._run_advance(run_id)                 # not due yet
        self.assertEqual(self.jellyfin.asked, asked)
        self.a_minute_later(run_id)
        self.assertEqual(self.jellyfin.asked, asked + 1)
        self.assertTrue(self.parked(transfer_id))
        self.assertEqual(self.launched, [])

    def test_when_playback_ends_it_goes_back_in_line_and_the_queue_starts_it(self):
        run_id, transfer_id = self.promoted_while_watched()
        self.stop_watching()
        self.a_minute_later(run_id)
        wait_for(lambda: self.started(), message='rsync to start')
        self.assertEqual(len(self.started()), 1)
        wait_for(lambda: self.run_of(run_id)['state'] == S.TRANSFERRING, message='the sync to say copying')
        self.assertEqual(self.row(transfer_id)['queue_reason'], 'slot')
        self.assertIn(transfer_id, self.queue.running_transfers)
        messages = [event['message'] for event in self.engine.store.events(run_id)]
        self.assertTrue(any('Nobody is watching any more' in m for m in messages))
        self.assertIsNone(self.run_of(run_id)['options'].get('launch_hold'))
        self.assertFalse(self.engine.summarise(self.run_of(run_id))['playback_wait'])

    def test_released_while_the_slots_are_full_it_waits_its_turn(self):
        run_id, transfer_id = self.promoted_while_watched()
        self.take_the_slot('other')
        self.stop_watching()
        self.a_minute_later(run_id)
        time.sleep(0.2)
        self.assertEqual(self.launched, [])
        self.assertEqual(self.row(transfer_id)['queue_reason'], 'slot')
        self.free_the_slot('other')
        wait_for(lambda: self.started(), message='rsync to start')

    def test_go_now_starts_it_and_says_so(self):
        run_id, transfer_id = self.promoted_while_watched()
        self.assertTrue(self.engine.go_now(run_id).ok)
        wait_for(lambda: self.started(), message='rsync to start')
        wait_for(lambda: self.run_of(run_id)['state'] == S.TRANSFERRING, message='the sync to say copying')
        messages = [event['message'] for event in self.engine.store.events(run_id)]
        self.assertTrue(any('Go now was pressed' in m for m in messages))
        self.assertIn(transfer_id, self.queue.running_transfers)

    def test_a_cancel_while_it_waits_closes_it_for_good(self):
        run_id, transfer_id = self.promoted_while_watched()
        self.assertTrue(self.engine.cancel_run(run_id).ok)
        self.assertEqual(self.row(transfer_id)['status'], 'cancelled')
        self.assertEqual(self.run_of(run_id)['state'], S.CANCELLED)
        self.stop_watching()
        self.a_minute_later(run_id)
        self.queue.promote_waiting()
        time.sleep(0.2)
        self.assertEqual(self.launched, [])

    def test_after_a_restart_it_still_holds_no_folder(self):
        _run_id, transfer_id = self.promoted_while_watched()
        self.queue.force_unregister_stale_transfers(promote=True)
        time.sleep(0.2)
        self.assertFalse(self.queue.check_duplicate_destination(self.dest, 'someone-else')[0])
        self.assertTrue(self.parked(transfer_id))
        self.assertEqual(self.launched, [])

    def test_jellyfin_falling_silent_during_the_wait_lets_it_go_after_three_tries(self):
        run_id, _transfer_id = self.promoted_while_watched()
        self.jellyfin.error = 'connection refused'
        for _try in range(3):
            self.assertEqual(self.launched, [])
            self.a_minute_later(run_id, PLAYBACK_UNKNOWN_SECONDS
                                if _try else PLAYBACK_RECHECK_SECONDS)
        wait_for(lambda: self.started(), message='rsync to start')
        messages = [event['message'] for event in self.engine.store.events(run_id)]
        self.assertTrue(any('goes ahead without that check' in m for m in messages))


class NotHeldTests(LaunchCase):

    def test_nobody_watching_it_starts_as_before(self):
        run_id, transfer_id = self.queued_sync()
        asked = self.jellyfin.asked
        self.free_the_slot()
        wait_for(lambda: self.started(), message='rsync to start')
        self.assertEqual(self.jellyfin.asked, asked + 1)   # asked once more, and clear
        # Both are written just after rsync is launched, so they can be a moment late.
        wait_for(lambda: self.row(transfer_id)['status'] == 'running', message='the row to say running')
        wait_for(lambda: self.run_of(run_id)['state'] == S.TRANSFERRING, message='the sync to say copying')

    def test_someone_watching_another_file_does_not_hold_it(self):
        self.queued_sync()
        self.jellyfin.now_playing = [
            playing(f"{IN_JELLYFIN}/Example Show - S01E09 - India.mkv")]
        self.free_the_slot()
        wait_for(lambda: self.started(), message='rsync to start')

    def test_jellyfin_not_answering_at_that_moment_does_not_hold_it(self):
        run_id, _transfer_id = self.queued_sync()
        self.jellyfin.error = 'connection refused'
        self.free_the_slot()
        wait_for(lambda: self.started(), message='rsync to start')
        messages = [event['message'] for event in self.engine.store.events(run_id)]
        self.assertTrue(any('Could not ask Jellyfin who is watching before starting' in m
                            for m in messages))

    def test_the_switch_off_asks_nothing_of_it(self):
        self.queued_sync()
        self.watch()
        self.jellyfin.hold = False
        self.free_the_slot()
        wait_for(lambda: self.started(), message='rsync to start')

    def test_a_sync_that_only_adds_files_asks_nobody(self):
        os.remove(self.here)
        self.queued_sync()
        asked = self.jellyfin.asked
        self.watch()
        self.free_the_slot()
        wait_for(lambda: self.started(), message='rsync to start')
        self.assertEqual(self.jellyfin.asked, asked)

    def test_a_guard_that_breaks_never_stops_a_copy(self):
        self.queued_sync()
        self.engine.playback_guard = None
        self.free_the_slot()
        wait_for(lambda: self.started(), message='rsync to start')


class ResumedTests(LaunchCase):

    def paused_sync(self):
        """A copy that was let through, started, and then paused."""
        run_id, transfer_id = self.queued_sync()
        self.free_the_slot()
        wait_for(lambda: self.started(), message='rsync to start')
        # Its start writes the row after rsync is up. A pause written here before
        # that would be overwritten; the app's own pause takes the same lock.
        wait_for(lambda: self.row(transfer_id)['status'] == 'running'
                 and self.run_of(run_id)['state'] == S.TRANSFERRING,
                 message='the copy to be on record')
        # Paused, its rsync gone and its slot given back.
        self.transfers.update(transfer_id, {'status': 'paused'})
        self.engine.on_transfer_paused(transfer_id)
        self.queue.unregister_transfer(transfer_id, self.dest)
        self.assertEqual(self.run_of(run_id)['state'], S.PAUSED)
        return run_id, transfer_id

    def test_a_resume_is_asked_too_and_waits_without_a_slot(self):
        run_id, transfer_id = self.paused_sync()
        self.watch(user='alex')
        before = len(self.launched)
        ok, message = self.coordinator.resume_transfer(transfer_id)
        self.assertTrue(ok, message)
        self.assertIn('Waiting for playback to end before the copy starts', message)
        self.assertEqual(len(self.launched), before)
        self.assertTrue(self.parked(transfer_id))
        self.assertEqual(dict(self.queue.running_transfers), {})
        self.assertEqual(self.run_of(run_id)['state'], S.QUEUED)

        self.stop_watching()
        self.a_minute_later(run_id)
        wait_for(lambda: len(self.launched) > before, message='rsync to start again')
        wait_for(lambda: self.run_of(run_id)['state'] == S.TRANSFERRING, message='the sync to say copying')

    def test_a_resume_that_waits_for_a_viewer_drops_the_route_of_the_run_before(self):
        # It ran over SSH before the pause. Parked, it is not running at all,
        # and when it is let go the queue must not count it as an SSH copy.
        _run_id, transfer_id = self.paused_sync()
        self.transfers.update(transfer_id, {'transport': 'ssh_fallback'})
        self.watch(user='alex')
        ok, message = self.coordinator.resume_transfer(transfer_id)
        self.assertTrue(ok, message)
        self.assertTrue(self.parked(transfer_id))
        self.assertIsNone(self.row(transfer_id)['transport'])

    def test_let_go_next_to_one_ssh_copy_it_is_not_counted_as_a_second(self):
        """Fast transfers on, one copy running over SSH, a third waiting. The
        resumed copy takes the second slot with no route yet, which counts as
        a fast one: the third stays queued until the route is really known."""
        _run_id, transfer_id = self.paused_sync()
        self.transfers.update(transfer_id, {'transport': 'ssh_fallback'})
        self.watch(user='alex')
        self.coordinator.resume_transfer(transfer_id)
        self.assertTrue(self.parked(transfer_id))

        self.queue.MAX_CONCURRENT_TRANSFERS = 3
        self.queue.fast_route_on = lambda: True
        counted = []
        real_limit = self.queue.slot_limit

        def slot_limit():
            limit = real_limit()
            counted.append((sorted(self.queue.running_transfers), limit))
            return limit

        self.queue.slot_limit = slot_limit
        # rsync is not started here: the moment under test is before it.
        self.coordinator.start_queued_transfer = lambda tid: None
        self.transfers.create({
            'transfer_id': 'ssh1', 'media_type': 'tvshows', 'folder_name': 'Another Show (2021)',
            'season_name': 'Season 01', 'source_path': f'{REMOTE_TV}/Another Show (2021)/Season 01',
            'dest_path': self.elsewhere, 'operation_type': 'folder', 'status': 'running'})
        self.transfers.update('ssh1', {'transport': 'ssh'})
        self.assertEqual(self.queue.register_transfer('ssh1', self.elsewhere), (True, 'running'))
        third_dest = self.tv_dest('Third Show (2022)', 'Season 01')
        self.transfers.create({
            'transfer_id': 'third', 'media_type': 'tvshows', 'folder_name': 'Third Show (2022)',
            'season_name': 'Season 01', 'source_path': f'{REMOTE_TV}/Third Show (2022)/Season 01',
            'dest_path': third_dest, 'operation_type': 'folder', 'status': 'queued'})
        self.transfers.update('third', {'queue_reason': 'slot'})

        self.stop_watching()
        self.coordinator.release_playback_hold(transfer_id)
        wait_for(lambda: transfer_id in self.queue.running_transfers,
                 message='the resumed copy to be given its slot')
        self.finish_promotions()
        self.assertEqual(sorted(self.queue.running_transfers), sorted(['ssh1', transfer_id]))
        self.assertNotIn('third', self.queue.running_transfers,
                         'a third slot was granted on a route nobody had taken yet')
        self.assertEqual(self.row('third')['status'], 'queued')
        self.assertEqual(self.queue.slot_limit(), 2)

    def test_a_resume_with_nobody_watching_starts_at_once(self):
        _run_id, transfer_id = self.paused_sync()
        before = len(self.launched)
        self.coordinator.resume_transfer(transfer_id)
        self.assertEqual(len(self.launched), before + 1)


if __name__ == '__main__':
    unittest.main()
