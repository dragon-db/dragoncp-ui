"""
How many copies run at once: two on the fast transfer server, three over SSH.

One copy on the fast route already fills the link, so a third only slows the
other two and makes the disk write three files in turns. Over SSH one copy is
far slower than the link, and three really do bring three times as much.
"""

import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from services.queue_manager import QueueManager
from services.remote_daemon import RemoteDaemonService
from services.sync_engine import stages as S
from services.sync_engine.engine import SyncRequest
from services.transfer_coordinator import TransferCoordinator
from services.transfer_service import TransferService
from tests.test_remote_daemon import FakeConfig, FakeSettings
from tests.test_test_mode_sync_paths import REMOTE_TV, RealCoordinatorTestCase


class Rows:
    """The transfers table, as much of it as the queue reads."""

    def __init__(self):
        self.rows = {}

    def add(self, transfer_id, status='running', transport=None, dest=None, created='1'):
        self.rows[transfer_id] = {
            'transfer_id': transfer_id, 'status': status, 'transport': transport,
            'dest_path': dest or f'/lib/{transfer_id}', 'created_at': created,
            'queue_reason': 'slot' if status == 'queued' else None,
        }

    def transports(self, transfer_ids):
        return {tid: self.rows[tid]['transport'] for tid in transfer_ids if tid in self.rows}

    def get_all(self, statuses=None, **kwargs):
        return [dict(r) for r in self.rows.values() if not statuses or r['status'] in statuses]

    def get(self, transfer_id):
        return self.rows.get(transfer_id)

    def update(self, transfer_id, fields):
        self.rows[transfer_id].update(fields)


class Starter:
    """Stands in for the coordinator: notes which queued copies were started."""

    series_webhook_model = None

    def __init__(self):
        self.started = []

    def start_queued_transfer(self, transfer_id):
        self.started.append(transfer_id)

    def _hook(self, *args):
        pass


class SlotCase(unittest.TestCase):
    def setUp(self):
        self.rows = Rows()
        self.queue = QueueManager(self.rows)
        self.fast = False
        self.queue.fast_route_on = lambda: self.fast

    def start(self, transfer_id, transport=None):
        """Ask for a slot the way a new copy does; its route is known once it runs."""
        self.rows.add(transfer_id, status='pending')
        ok, state = self.queue.register_transfer(transfer_id, f'/lib/{transfer_id}')
        if ok:
            self.rows.update(transfer_id, {'status': 'running', 'transport': transport})
        else:
            self.rows.update(transfer_id, {'status': 'queued', 'queue_reason': 'slot'})
        return state


class SlotLimitTests(SlotCase):
    def test_over_ssh_three_copies_run_and_the_fourth_waits(self):
        states = [self.start(name, 'ssh') for name in 'abcd']
        self.assertEqual(states, ['running', 'running', 'running', 'queued'])
        self.assertEqual(self.queue.slot_limit(), 3)

    def test_on_the_fast_route_two_copies_run_and_the_third_waits(self):
        self.fast = True
        states = [self.start(name, 'daemon') for name in 'abc']
        self.assertEqual(states, ['running', 'running', 'queued'])
        self.assertEqual(self.queue.slot_limit(), 2)

    def test_a_third_may_start_when_both_running_copies_are_on_ssh(self):
        # Fast transfers are switched on, yet nothing is using them: the
        # server is down, or these folders are not ones it publishes.
        self.fast = True
        self.assertEqual(self.start('a', 'ssh'), 'running')
        self.assertEqual(self.start('b', 'ssh_fallback'), 'running')
        self.assertEqual(self.queue.slot_limit(), 3)
        self.assertEqual(self.start('c', 'ssh'), 'running')
        self.assertEqual(self.start('d', 'ssh'), 'queued', 'never more than three')

    def test_one_fast_copy_among_the_running_keeps_the_limit_at_two(self):
        self.fast = True
        self.start('a', 'daemon')
        self.start('b', 'ssh_fallback')
        self.assertEqual(self.queue.slot_limit(), 2)
        self.assertEqual(self.start('c', 'ssh'), 'queued')

    def test_a_copy_whose_route_is_not_known_yet_counts_as_a_fast_one(self):
        # Between getting a slot and rsync starting, the row has no route.
        self.fast = True
        self.start('a', 'ssh')
        self.start('b', None)
        self.assertEqual(self.queue.slot_limit(), 2)
        self.assertEqual(self.start('c', 'ssh'), 'queued')

    def test_switching_fast_transfers_on_stops_nothing_that_is_running(self):
        for name in 'abc':
            self.start(name, 'daemon')
        self.fast = True
        self.assertEqual(sorted(self.queue.running_transfers), ['a', 'b', 'c'])
        self.assertEqual(self.start('d', 'daemon'), 'queued')

        self.queue.unregister_transfer('a')
        self.rows.update('a', {'status': 'completed'})
        self.assertEqual(sorted(self.queue.running_transfers), ['b', 'c'],
                         'two are still running, so the waiting copy keeps waiting')

    def test_the_queue_page_is_told_the_limit_in_force(self):
        self.fast = True
        self.start('a', 'daemon')
        status = self.queue.get_queue_status()
        self.assertEqual(status['max_concurrent'], 2)
        self.assertEqual(status['available_slots'], 1)

        self.fast = False
        status = self.queue.get_queue_status()
        self.assertEqual(status['max_concurrent'], 3)
        self.assertEqual(status['available_slots'], 2)

    def test_with_no_fast_route_at_all_the_limit_is_three(self):
        self.queue.fast_route_on = None
        self.assertEqual(self.queue.slot_limit(), 3)

    def test_not_being_able_to_tell_never_stalls_the_queue(self):
        def broken():
            raise RuntimeError('settings unreadable')
        self.queue.fast_route_on = broken
        self.assertEqual(self.queue.slot_limit(), 3)

    def test_routes_that_cannot_be_read_keep_the_lower_limit(self):
        self.fast = True
        self.start('a', 'ssh')
        self.start('b', 'ssh')
        self.rows.transports = MagicMock(side_effect=RuntimeError('database is locked'))
        self.assertEqual(self.queue.slot_limit(), 2)

    def test_a_lower_ssh_limit_is_never_raised_by_the_fast_one(self):
        # Tests, and anyone tuning it, set the SSH limit below two.
        self.queue.MAX_CONCURRENT_TRANSFERS = 1
        self.fast = True
        self.assertEqual(self.queue.slot_limit(), 1)


class WaitingCopiesStartTests(SlotCase):
    def setUp(self):
        super().setUp()
        self.starter = Starter()
        self.queue.set_coordinator(self.starter)

        # The queue hands a start to a thread; here it runs on the spot.
        def run_now(target=None, args=(), **kwargs):
            thread = MagicMock()
            thread.start = lambda: target(*args)
            return thread

        patcher = patch('threading.Thread', side_effect=run_now)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_waiting_copy_starts_when_one_of_two_fast_copies_ends(self):
        self.fast = True
        self.start('a', 'daemon')
        self.start('b', 'daemon')
        self.assertEqual(self.start('c'), 'queued')

        self.rows.update('a', {'status': 'completed'})
        self.queue.unregister_transfer('a')
        self.assertEqual(self.starter.started, ['c'])
        self.assertEqual(sorted(self.queue.running_transfers), ['b', 'c'])

    def test_the_waiting_copy_starts_when_the_fast_route_gives_out(self):
        # Both running copies failed on the fast route and carried on over
        # SSH. The coordinator asks the queue to look again each time.
        self.fast = True
        self.start('a', 'daemon')
        self.start('b', 'daemon')
        self.assertEqual(self.start('c'), 'queued')

        self.rows.update('a', {'transport': 'ssh_fallback'})
        self.queue.promote_waiting()
        self.assertEqual(self.starter.started, [], 'one copy is still on the fast route')

        self.rows.update('b', {'transport': 'ssh_fallback'})
        self.queue.promote_waiting()
        self.assertEqual(self.starter.started, ['c'])

    def test_after_a_restart_only_two_start_when_fast_transfers_are_on(self):
        self.fast = True
        for index, name in enumerate('abc'):
            self.rows.add(name, status='queued', created=str(index))
        self.queue.force_unregister_stale_transfers(promote=True)
        self.assertEqual(self.starter.started, ['a', 'b'])


class ACopyThatStartsOverSshLooksAtTheQueueTests(WaitingCopiesStartTests):
    """
    The transfer server is switched on and down. Three syncs arrive together:
    the first two take the two slots before either has a route, the third
    queues, and both then start over SSH. The third has a slot from that
    moment, and something has to ask the queue again.
    """

    def setUp(self):
        super().setUp()
        self.fast = True
        self.switched_on = lambda: self.fast
        self.coordinator = SimpleNamespace(
            remote_daemon=SimpleNamespace(switched_on=lambda: self.switched_on()),
            transfer_model=self.rows, queue_manager=self.queue)

    def launched(self, transfer_id, transport):
        """rsync starts: the route is written, and the coordinator is told."""
        self.rows.update(transfer_id, {'status': 'running', 'transport': transport})
        TransferCoordinator._after_started(self.coordinator, transfer_id)

    def three_arrive_together(self):
        self.assertEqual(self.start('a'), 'running')
        self.assertEqual(self.start('b'), 'running')
        self.assertEqual(self.start('c'), 'queued', 'neither route is known yet')

    def test_the_third_starts_once_both_have_started_over_ssh(self):
        self.three_arrive_together()
        self.launched('a', 'ssh')
        self.assertEqual(self.starter.started, [], 'the second has no route yet')
        self.launched('b', 'ssh')
        self.assertEqual(self.starter.started, ['c'])
        self.assertEqual(sorted(self.queue.running_transfers), ['a', 'b', 'c'])

    def test_without_the_look_the_third_stays_queued(self):
        # What happened before: the routes are written and nobody asks.
        self.three_arrive_together()
        self.rows.update('a', {'status': 'running', 'transport': 'ssh'})
        self.rows.update('b', {'status': 'running', 'transport': 'ssh'})
        self.assertEqual(self.starter.started, [])
        self.assertEqual(self.queue.slot_limit(), 3, 'the slot was there all along')

    def test_one_copy_on_the_fast_route_keeps_the_third_waiting(self):
        self.three_arrive_together()
        self.launched('a', 'daemon')
        self.launched('b', 'ssh')
        self.assertEqual(self.starter.started, [])

    def test_a_fourth_still_waits(self):
        self.three_arrive_together()
        self.assertEqual(self.start('d'), 'queued')
        self.launched('a', 'ssh')
        self.launched('b', 'ssh')
        self.assertEqual(self.starter.started, ['c'])
        self.launched('c', 'ssh')
        self.assertEqual(self.starter.started, ['c'], 'three is the limit over SSH')

    def test_a_copy_on_the_fast_route_does_not_ask(self):
        self.queue.promote_waiting = MagicMock()
        self.start('a')
        self.launched('a', 'daemon')
        self.queue.promote_waiting.assert_not_called()

    def test_with_the_fast_route_switched_off_nothing_is_asked(self):
        # Three run over SSH anyway; a start changes nothing the queue counted.
        self.fast = False
        self.queue.promote_waiting = MagicMock()
        self.start('a')
        self.launched('a', 'ssh')
        self.queue.promote_waiting.assert_not_called()

    def test_a_copy_that_fell_back_at_its_start_counts_as_ssh(self):
        self.three_arrive_together()
        self.launched('a', 'ssh_fallback')
        self.launched('b', 'ssh')
        self.assertEqual(self.starter.started, ['c'])

    def test_not_being_able_to_look_never_fails_the_start(self):
        def broken():
            raise RuntimeError('settings unreadable')
        self.switched_on = broken
        self.start('a')
        self.launched('a', 'ssh')        # does not raise
        self.queue.promote_waiting = MagicMock(side_effect=RuntimeError('queue'))
        self.switched_on = lambda: True
        self.launched('a', 'ssh')        # nor this


class EveryStartLooksAtTheQueueTests(RealCoordinatorTestCase):
    """The four ways a copy starts each end with the look, and only a start that worked."""

    SHOW = 'Example Show (2020)'

    def setUp(self):
        super().setUp()
        self.model = self.coordinator.transfer_model
        self.looked = []
        self.coordinator._after_started = self.looked.append
        self.addCleanup(self.finish_promotions)

    def finish_promotions(self):
        for thread in threading.enumerate():
            if 'start_queued_transfer' in thread.name:
                thread.join(5)

    def submit(self):
        run = self.engine.submit(SyncRequest(
            kind=S.MANUAL, source='manual', media_type='tvshows',
            source_path=f"{REMOTE_TV}/{self.SHOW}/Season 01",
            dest_path=self.tv_dest(self.SHOW, 'Season 01'),
            folder_name=self.SHOW, season_name='Season 01', title='Example Show'))
        return self.engine.store.get(run.run_id)['transfer_id']

    def test_a_first_start(self):
        transfer_id = self.submit()
        self.assertEqual(self.looked, [transfer_id])

    def test_a_resume(self):
        transfer_id = self.submit()
        ok, message = self.coordinator.pause_transfer(transfer_id)
        self.assertTrue(ok, message)
        self.looked.clear()
        ok, message = self.coordinator.resume_transfer(transfer_id)
        self.assertTrue(ok, message)
        self.assertEqual(self.looked, [transfer_id])

    def test_a_retry(self):
        transfer_id = self.submit()
        self.model.update(transfer_id, {'status': 'failed'})
        self.coordinator.queue_manager.unregister_transfer(transfer_id)
        self.looked.clear()
        result = self.engine.restart_transfer(transfer_id)
        self.assertTrue(result.ok, result.message)
        self.assertEqual(self.looked, [transfer_id])

    def test_a_start_from_the_queue(self):
        self.model.create({
            'transfer_id': 'q1', 'media_type': 'tvshows', 'folder_name': self.SHOW,
            'season_name': 'Season 01', 'source_path': f'{REMOTE_TV}/{self.SHOW}/Season 01',
            'dest_path': self.tv_dest(self.SHOW, 'Season 01'), 'operation_type': 'folder',
            'status': 'queued'})
        self.assertTrue(self.coordinator.start_queued_transfer('q1'))
        self.assertEqual(self.looked, ['q1'])

    def test_a_start_that_failed_does_not(self):
        with patch.object(TransferService, 'start_rsync_process', return_value=False):
            self.submit()
        self.assertEqual(self.looked, [])


class TheRouteOfTheLastTryIsNotCountedTests(RealCoordinatorTestCase):
    """
    A retry or a resume keeps its row, and the row said how the try before it
    travelled. Until rsync starts again the queue counted the copy by that.
    """

    SHOW = 'Example Show (2020)'

    def setUp(self):
        super().setUp()
        self.model = self.coordinator.transfer_model
        self.queue = self.coordinator.queue_manager

    def ran_over_ssh(self, status):
        run = self.engine.submit(SyncRequest(
            kind=S.MANUAL, source='manual', media_type='tvshows',
            source_path=f"{REMOTE_TV}/{self.SHOW}/Season 01",
            dest_path=self.tv_dest(self.SHOW, 'Season 01'),
            folder_name=self.SHOW, season_name='Season 01', title='Example Show'))
        transfer_id = self.engine.store.get(run.run_id)['transfer_id']
        self.queue.unregister_transfer(transfer_id)
        self.model.update(transfer_id, {'status': status, 'transport': 'ssh_fallback'})
        return transfer_id

    def full_queue(self):
        return patch.object(self.queue, 'register_transfer', return_value=(False, 'queued'))

    def test_a_retry_that_queues_has_no_route(self):
        transfer_id = self.ran_over_ssh('failed')
        with self.full_queue():
            ok, state = self.coordinator.requeue_transfer(transfer_id)
        self.assertTrue(ok, state)
        row = self.model.get(transfer_id)
        self.assertEqual(row['status'], 'queued')
        self.assertIsNone(row['transport'])

    def test_a_retry_waiting_for_its_folder_has_no_route(self):
        transfer_id = self.ran_over_ssh('failed')
        with patch.object(self.queue, 'check_duplicate_destination',
                          return_value=(True, 'other')):
            ok, state = self.coordinator.requeue_transfer(transfer_id)
        self.assertEqual((ok, state), (True, 'QUEUED_PATH'))
        self.assertIsNone(self.model.get(transfer_id)['transport'])

    def test_a_resume_that_queues_has_no_route(self):
        transfer_id = self.ran_over_ssh('paused')
        with self.full_queue():
            ok, message = self.coordinator.resume_transfer(transfer_id)
        self.assertTrue(ok, message)
        row = self.model.get(transfer_id)
        self.assertEqual(row['status'], 'queued')
        self.assertIsNone(row['transport'])

    def test_a_retry_that_starts_carries_the_route_it_took_this_time(self):
        transfer_id = self.ran_over_ssh('failed')
        seen = []
        real = TransferService.start_rsync_process

        def start(service, tid, *args, **kwargs):
            seen.append(self.model.get(tid)['transport'])   # before rsync is built
            return real(service, tid, *args, **kwargs)

        with patch.object(TransferService, 'start_rsync_process', start):
            ok, state = self.coordinator.requeue_transfer(transfer_id)
        self.assertTrue(ok, state)
        self.assertEqual(seen, [None], 'the old route was gone before the start')
        self.assertEqual(self.model.get(transfer_id)['transport'], 'ssh')

    def test_a_resume_that_starts_carries_the_route_it_took_this_time(self):
        transfer_id = self.ran_over_ssh('paused')
        seen = []
        real = TransferService.start_rsync_process

        def start(service, tid, *args, **kwargs):
            seen.append(self.model.get(tid)['transport'])
            return real(service, tid, *args, **kwargs)

        with patch.object(TransferService, 'start_rsync_process', start):
            ok, message = self.coordinator.resume_transfer(transfer_id)
        self.assertTrue(ok, message)
        self.assertEqual(seen, [None])
        self.assertEqual(self.model.get(transfer_id)['transport'], 'ssh')

    def test_a_retried_copy_is_counted_as_a_fast_one_until_it_starts(self):
        # The queue's own rule for "route not known yet", now true of a retry.
        rows = Rows()
        queue = QueueManager(rows)
        queue.fast_route_on = lambda: True
        rows.add('a', transport='ssh')
        rows.add('retried', transport=None)
        queue.running_transfers = {'a': '/lib/a', 'retried': '/lib/retried'}
        self.assertEqual(queue.slot_limit(), 2)
        rows.update('retried', {'transport': 'ssh_fallback'})   # what the row used to say
        self.assertEqual(queue.slot_limit(), 3)


class SwitchedOnTests(unittest.TestCase):
    """What the queue asks the transfer server: are copies meant to use you?"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch('services.remote_daemon.service._app_dir',
                        return_value=self.tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self, config=None, settings=None):
        service = RemoteDaemonService(FakeConfig(config), FakeSettings(settings))
        # Nothing here may reach for the remote server.
        service._ssh = MagicMock(side_effect=AssertionError('no SSH for this question'))
        return service

    def test_off_when_the_switch_is_off(self):
        service = self.build()
        service.password()
        self.assertFalse(service.switched_on())

    def test_off_until_a_password_has_been_generated(self):
        service = self.build(settings={'FAST_TRANSPORT_ENABLED': 'true'})
        self.assertFalse(service.switched_on())
        self.assertFalse(os.listdir(self.tmp.name), 'asking does not create one')

    def test_off_when_it_is_not_set_up(self):
        service = self.build(config={'REMOTE_IP': ''},
                             settings={'FAST_TRANSPORT_ENABLED': 'true'})
        service.password()
        self.assertFalse(service.switched_on())

    def test_on_when_switched_on_and_set_up(self):
        service = self.build(settings={'FAST_TRANSPORT_ENABLED': 'true'})
        service.password()
        self.assertTrue(service.switched_on())


class DryRunCountsEverythingTests(unittest.TestCase):
    """The dry run's count of what a copy would bring, of any kind."""

    def parse(self, output):
        service = TransferService.__new__(TransferService)
        return service._parse_dry_run_output(output, '', None)

    def test_nothing_arrives_when_every_file_is_unchanged(self):
        result = self.parse('\n'.join([
            'sending incremental file list',
            'delta-transmission enabled',
            '.d          ./',
            '.f          Example Show - S01E01 - Pilot.mkv',
            '.f          Example Show - S01E01 - Pilot.en.srt',
            'total: matches=0  hash_hits=0  false_alarms=0 data=0',
        ]))
        self.assertEqual(result['change_count'], 0)
        self.assertEqual(result['incoming_count'], 0)

    def test_a_subtitle_alone_is_something_to_copy(self):
        result = self.parse('\n'.join([
            '.f          Example Show - S01E01 - Pilot.mkv',
            '>f+++++++++ Example Show - S01E01 - Pilot.en.srt',
        ]))
        self.assertEqual(result['incoming_count'], 0, 'no video arrives')
        self.assertEqual(result['change_count'], 1)

    def test_a_new_folder_and_its_file_both_count(self):
        result = self.parse('\n'.join([
            'cd+++++++++ Extras/',
            '>f+++++++++ Extras/Example Show - Behind the Scenes.mkv',
            '>f.st...... Example Show - S01E02 - Second.mkv',
        ]))
        self.assertEqual(result['change_count'], 3)
        self.assertEqual(result['incoming_count'], 2)

    def test_a_file_only_here_is_not_something_to_copy(self):
        result = self.parse('\n'.join([
            '*deleting   Example Show - S01E09 - Old.mkv',
            '.d..t...... ./',
            'created directory /somewhere',
        ]))
        self.assertEqual(result['change_count'], 0)


if __name__ == '__main__':
    unittest.main()
