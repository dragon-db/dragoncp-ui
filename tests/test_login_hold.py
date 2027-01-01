#!/usr/bin/env python3
"""
One refused login stops every login, and new syncs wait for a person (2.4.7).

The remote server blocks an address after a run of refused logins, and a block
stops every sync. The browse session always kept to that rule; a sync did not:
its dry run, its copy and the fast server's set-up each tried for themselves.

The real coordinator, queue, engine, alerts and session, with rsync captured
and the remote server stood in for.
"""

import io
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from services.remote_daemon.service import RemoteDaemonError  # noqa: E402
from services.remote_session import RemoteSession  # noqa: E402
from services.sync_engine import recovery, stages as S  # noqa: E402
from services.sync_engine.engine import (  # noqa: E402
    LOGIN_MODE, LOGIN_RECHECK_SECONDS, LOGIN_SPREAD_SECONDS, SyncRequest)
from services.transfer_service import CopyAttempt, login_failure  # noqa: E402
from ssh import FAILED_AUTH, FAILED_HOST_KEY, FAILED_NETWORK  # noqa: E402
from tests.test_pause_resume import wait_for  # noqa: E402
from tests.test_remote_session import Clock, Config, Factory, Settings  # noqa: E402
from tests.test_test_mode_sync_paths import REMOTE_TV, RealCoordinatorTestCase  # noqa: E402

SHOW = 'Example Show (2020)'
REFUSED = 'someone@192.0.2.1: Permission denied (publickey,password).'


class WhatSshSaysTests(unittest.TestCase):
    def test_a_refused_login_is_recognised(self):
        self.assertEqual(login_failure(['Warning: added', REFUSED, 'rsync error: x (code 255)']),
                         (FAILED_AUTH, 'Permission denied (publickey,password)'))
        self.assertEqual(login_failure(['Host key verification failed.']),
                         (FAILED_HOST_KEY, 'Host key verification failed'))
        self.assertEqual(
            login_failure(['Received disconnect from 192.0.2.1 port 22:2: '
                           'Too many authentication failures']),
            (FAILED_AUTH, 'Too many authentication failures'))

    def test_other_trouble_is_not_a_refused_login(self):
        for line in ('rsync: [sender] send_files failed to open "/srv/x": Permission denied (13)',
                     '@ERROR: auth failed on module media',
                     'ssh: connect to host 192.0.2.1 port 22: Connection refused',
                     'Example Show - S01E01 - Permission denied (alpha).mkv',
                     'Example Show - S01E02 - Host key verification failed.mkv',
                     'Host key verification failed.mkv'):
            self.assertIsNone(login_failure([line]), line)


class SessionHoldTests(unittest.TestCase):
    """What the session knows about logins it did not make itself."""

    def setUp(self):
        self.clock = Clock()
        self.factory = Factory()
        self.session = RemoteSession(Config(), settings=Settings(), factory=self.factory,
                                     clock=self.clock)
        self.told = []
        self.session.on_hold_change = lambda: self.told.append(self.session.logins_on_hold())

    def refuse(self, **more):
        self.session.login_refused(FAILED_AUTH, 'Permission denied (publickey)',
                                   self.clock(), **more)

    def test_a_refusal_elsewhere_holds_every_login(self):
        self.session.ensure()
        self.clock.now += 5
        self.refuse(by_sync=True)
        self.assertIn('refused the login of a sync', self.session.logins_on_hold())
        self.assertIn('with a key, never', self.session.logins_on_hold())
        self.assertEqual(len(self.told), 1)
        status = self.session.status()
        self.assertTrue(status['paused'])
        self.assertFalse(status['connected'], 'an open session would hide it in Settings')
        self.assertIn('Permission denied', status['last_error'])

    def test_connect_tries_the_login_although_a_session_is_open(self):
        self.session.ensure()
        self.clock.now += 5
        self.refuse()
        self.clock.now += 60
        self.factory.script = [FAILED_AUTH]
        self.assertFalse(self.session.connect()[0])
        self.assertTrue(self.session.logins_on_hold())
        self.clock.now += 60
        self.assertTrue(self.session.connect()[0])
        self.assertEqual(len(self.factory.built), 3)
        self.assertEqual(self.session.logins_on_hold(), '')
        self.assertEqual(self.told[-1], '')
        self.assertEqual(len(self.told), 2, 'told when it starts and when it ends')

    def test_a_login_that_began_before_the_last_good_one_says_nothing(self):
        began = self.clock()
        self.clock.now += 5
        self.session.connect()
        self.session.login_refused(FAILED_AUTH, 'Permission denied (publickey)', began)
        self.assertEqual(self.session.logins_on_hold(), '')

    def test_a_network_failure_holds_nothing(self):
        self.session.login_refused(FAILED_NETWORK, 'timed out', self.clock())
        self.assertEqual(self.session.logins_on_hold(), '')
        self.assertEqual(self.told, [])

    def test_asking_does_not_wait_for_a_login_in_progress(self):
        with self.session._lock:
            self.assertEqual(self.session.logins_on_hold(), '')


class LoginHoldCase(RealCoordinatorTestCase):
    def setUp(self):
        super().setUp()
        self.offset = 0.0
        self.now = lambda: time.time() + self.offset
        self.factory = Factory()
        self.session = RemoteSession(Config(), settings=Settings(), factory=self.factory,
                                     clock=self.now)
        self.engine.clock = self.now
        self.queue = self.coordinator.queue_manager
        self.transfers = self.coordinator.transfer_model
        self.coordinator.set_remote_logins(self.session)
        # The queue starts a promoted transfer on a thread of its own; each is
        # finished before the database goes away with the test.
        self.addCleanup(self.finish_promotions)
        self.refusing = False
        answer = subprocess.run.side_effect

        def run(args, **kwargs):
            if self.refusing:
                self.dry_checks.append(list(args))
                return subprocess.CompletedProcess(args, 255, stdout='', stderr=REFUSED)
            return answer(args, **kwargs)
        subprocess.run.side_effect = run

    # -- helpers -------------------------------------------------------------

    def finish_promotions(self):
        for thread in threading.enumerate():
            if 'start_queued_transfer' in thread.name:
                thread.join(5)

    def refuse_logins(self):
        self.session.login_refused(FAILED_AUTH, 'Permission denied (publickey)', self.now())

    def person_connects(self):
        self.offset += 61
        self.assertEqual(self.session.connect(), (True, 'Connected'))

    def look_again(self, run_id):
        self.offset += LOGIN_RECHECK_SECONDS + 1
        self.engine._run_advance(run_id)

    def webhook(self, name='e1', season=1):
        self.coordinator.series_webhook_model.create({
            'notification_id': name, 'media_type': 'tvshows', 'series_title': 'Example Show',
            'series_title_slug': 'example-show', 'series_id': 7,
            'series_path': f"{REMOTE_TV}/{SHOW}", 'tvdb_id': 900001,
            'season_number': season, 'episodes': [{'seasonNumber': season, 'episodeNumber': 1}],
            'episode_files': [], 'season_path': f"{REMOTE_TV}/{SHOW}/Season {season:02d}",
            'status': 'pending'}, '{}')
        run_id = self.engine.submit(SyncRequest(
            kind=S.SONARR_WEBHOOK, source='sonarr', media_type='tvshows',
            webhooks=[('sonarr_webhook', name)])).run_id
        self.engine.go_now(run_id)
        return run_id

    def manual(self, season=2, **more):
        return self.engine.submit(SyncRequest(
            kind=S.MANUAL, source='manual', media_type='tvshows',
            source_path=f"{REMOTE_TV}/{SHOW}/Season {season:02d}",
            dest_path=self.tv_dest(SHOW, f"Season {season:02d}"), folder_name=SHOW,
            season_name=f"Season {season:02d}", title='Example Show',
            operation_type='folder', **more))

    def run_of(self, run_id):
        return self.engine.store.get(run_id)

    def assert_waits(self, run_id):
        run = self.run_of(run_id)
        self.assertEqual((run['state'], run['ready_mode']), (S.WAITING_STATE, LOGIN_MODE))
        self.assertIsNone(run['transfer_id'])

    def says(self, run_id, stage=S.SAFETY):
        return self.engine.store.stages(run_id)[stage]['summary']

    def open_alerts(self, kind='login_refused'):
        return [a for a in self.coordinator.alerts.store.list(states=['open'])
                if a['kind'] == kind]


class NewSyncTests(LoginHoldCase):

    def test_the_sync_that_meets_the_refusal_waits_and_the_next_one_does_not_try(self):
        self.refusing = True
        first = self.webhook('e1')
        self.assert_waits(first)
        self.assertEqual(len(self.dry_checks), 1)
        second = self.webhook('e2', season=2)
        self.assert_waits(second)
        self.assertEqual(len(self.dry_checks), 1, 'no second login')
        self.assertEqual(self.launched, [])
        self.assertEqual(self.open_alerts('sync_refused'), [])
        self.assertEqual(len(self.open_alerts()), 1, 'one alert for all of them')

    def test_it_goes_on_by_itself_once_someone_connects(self):
        self.refuse_logins()
        run_id = self.webhook()
        self.look_again(run_id)
        self.assert_waits(run_id)
        self.assertEqual(self.dry_checks, [])
        self.person_connects()
        self.assertEqual(self.open_alerts(), [], 'closed by itself')
        self.look_again(run_id)
        self.assertEqual(self.run_state(run_id), S.TRANSFERRING)
        self.assertEqual(self.engine.store.stages(run_id)[S.READY]['summary'].count('Go now'), 1)

    def test_the_engine_finds_a_waiting_sync_by_itself(self):
        # The other tests look by hand. In the app only this list brings it back.
        self.refuse_logins()
        run_id = self.webhook()
        self.assertEqual(self.engine.store.due(self.now()), [])
        self.assertEqual(self.engine.store.due(self.now() + LOGIN_RECHECK_SECONDS + 1), [run_id])
        self.look_again(run_id)
        self.assertEqual(self.engine.store.due(self.now() + LOGIN_RECHECK_SECONDS + 1), [run_id])

    def test_after_connect_they_go_on_one_after_another(self):
        self.refuse_logins()
        first, second = self.webhook('e1'), self.webhook('e2', season=2)
        self.person_connects()
        self.assertEqual(self.engine.store.due(self.now() + 1), [first])
        self.assertIn('in a moment', self.engine.go_now(second).message)
        self.assertIn('in a moment', self.says(second), 'nobody has to press Connect now')
        # The login of a sync is still refused: only the first one tried.
        self.refusing = True
        with mock.patch('services.transfer_service.time', mock.Mock(wraps=time, time=self.now)):
            self.offset += 1
            self.engine._run_advance(first)
        self.offset += LOGIN_SPREAD_SECONDS
        self.assertEqual(self.engine.store.due(self.now()), [second])
        self.engine._run_advance(second)
        self.assertEqual(len(self.dry_checks), 1)
        self.assert_waits(first)
        self.assert_waits(second)
        self.assertIn('presses Connect', self.says(second), 'true again, though it never tried')

    def test_a_retry_whose_record_is_deleted_while_it_waits_is_closed(self):
        # It has nothing left to repeat. Going on would copy the whole folder's way.
        run_id = self.webhook()
        transfer_id = self.run_of(run_id)['transfer_id']
        self.coordinator.transfer_model.update(transfer_id, {'status': 'failed'})
        self.engine.on_transfer_finished(transfer_id, 'failed')
        self.refuse_logins()
        retry = self.engine.restart_transfer(transfer_id).run_id
        self.assertEqual(self.run_of(retry)['ready_mode'], LOGIN_MODE)
        with self.coordinator.db.get_connection() as conn:
            conn.execute('DELETE FROM transfers WHERE transfer_id = ?', (transfer_id,))
            conn.commit()
        self.person_connects()
        checks = len(self.dry_checks)
        self.look_again(retry)
        self.assertEqual(self.run_state(retry), S.CANCELLED)
        self.assertEqual(len(self.dry_checks), checks)
        self.assertIsNone(self.transfers.get(transfer_id))

    def test_a_sync_that_goes_on_closes_an_alert_that_came_too_late(self):
        self.refuse_logins()
        run_id = self.webhook()
        self.person_connects()
        self.coordinator.alerts.login_refused('written after Connect')
        self.look_again(run_id)
        self.assertEqual(self.open_alerts(), [])

    def test_a_simulation_and_a_restore_need_no_login(self):
        self.refuse_logins()
        for run in ({'kind': S.SIMULATION, 'is_simulation': 1}, {'kind': S.RESTORE}):
            self.assertFalse(self.engine._hold_for_login({'run_id': 'x', **run}), run)

    def test_waiting_writes_no_line_and_tells_no_page_each_time(self):
        self.refuse_logins()
        run_id = self.webhook()
        self.engine.socketio = mock.Mock()
        lines = len(self.engine.store.events(run_id))
        for _ in range(3):
            self.look_again(run_id)
        self.assertEqual(len(self.engine.store.events(run_id)), lines)
        self.engine.socketio.emit.assert_not_called()
        self.assertGreater(self.run_of(run_id)['next_check_at'], self.now())

    def test_a_sync_pressed_by_hand_waits_too_and_is_not_marked_go_now(self):
        self.refuse_logins()
        waiting = self.manual()
        self.assert_waits(waiting.run_id)
        again = self.manual()
        self.assertTrue(again.ok)
        self.assertEqual(again.run_id, waiting.run_id)
        self.assertIn('presses Connect', again.message)
        self.assertFalse(self.run_of(waiting.run_id)['go_now'])

    def test_a_webhook_joins_the_batch_that_waits(self):
        self.refuse_logins()
        first = self.webhook('e1')
        self.assertEqual(self.webhook('e2'), first)
        self.assert_waits(first)

    def test_what_the_screens_get(self):
        self.refuse_logins()
        run_id = self.webhook()
        shown = self.engine.describe_run(run_id)
        self.assertTrue(shown['login_wait'])
        self.assertEqual(shown['state_label'], 'Waiting for a login')
        self.assertIsNone(shown['next_check_at'])
        self.assertEqual(shown['actions'], ['cancel'], 'Go now cannot help')
        self.assertFalse(self.engine.go_now(run_id).ok)
        self.assert_waits(run_id)
        self.assertTrue(self.engine.cancel_run(run_id).ok)
        self.assertEqual(self.run_state(run_id), S.CANCELLED)

    def test_going_ahead_after_a_stopped_check_still_needs_a_login(self):
        self.dry_run_lists = ''
        with mock.patch.object(self.coordinator.transfer_service, 'perform_dry_run_rsync',
                               return_value={'safe_to_sync': False, 'reason': 'folder missing'}):
            run_id = self.webhook()
        self.assertEqual(self.run_state(run_id), S.REFUSED_STATE)
        self.refuse_logins()
        result = self.engine.sync_anyway(run_id)
        self.assertFalse(result.ok)
        self.assertIn('Press Connect', result.message)
        self.assertEqual(self.run_state(run_id), S.REFUSED_STATE)

    def test_a_dry_run_that_fails_for_another_reason_is_refused_as_before(self):
        with mock.patch.object(self.coordinator.transfer_service, 'perform_dry_run_rsync',
                               return_value={'safe_to_sync': False, 'reason': 'no answer'}):
            run_id = self.webhook()
        self.assertEqual(self.run_state(run_id), S.REFUSED_STATE)
        self.assertEqual(self.open_alerts(), [])


class RestartTests(LoginHoldCase):
    """A new login works only after a restart, so the syncs that waited try it."""

    def restart(self):
        self.session = RemoteSession(Config(), settings=Settings(), factory=self.factory,
                                     clock=self.now)
        self.coordinator.set_remote_logins(self.session)
        return recovery.recover_after_restart(self.engine)

    def test_a_sync_that_waited_goes_on_by_itself(self):
        self.refuse_logins()
        run_id = self.webhook()
        found = self.restart()
        self.assertEqual((found['waiting_for_login'], found['interrupted']), (1, 0))
        self.assert_waits(run_id)
        self.assertEqual(self.open_alerts('restart_unfinished'), [])
        self.assertNotIn('Connect', self.says(run_id))
        # An app that crashes at start is started again every 10 seconds.
        self.assertEqual(self.engine.store.due(self.now() + 20), [])
        self.offset += recovery.RESTART_LOGIN_SECONDS + 1
        self.assertEqual(self.engine.store.due(self.now()), [run_id])
        self.engine._run_advance(run_id)
        self.assertEqual(self.run_state(run_id), S.TRANSFERRING)

    def test_only_the_first_one_tries_when_the_login_is_still_refused(self):
        self.refuse_logins()
        first, second = self.webhook('e1'), self.webhook('e2', season=2)
        self.restart()
        self.refusing = True
        self.offset += recovery.RESTART_LOGIN_SECONDS + 1
        self.assertEqual(self.engine.store.due(self.now()), [first])
        with mock.patch('services.transfer_service.time', mock.Mock(wraps=time, time=self.now)):
            self.engine._run_advance(first)
        self.offset += LOGIN_SPREAD_SECONDS
        self.engine._run_advance(second)
        self.assertEqual(len(self.dry_checks), 1)
        self.assert_waits(first)
        self.assert_waits(second)
        self.assertIn('presses Connect', self.says(second))
        self.assertEqual(len(self.open_alerts()), 1)

    def test_an_app_that_keeps_restarting_stops_trying(self):
        self.refuse_logins()
        run_id = self.webhook()
        for _ in range(recovery.LOGIN_RESTARTS):
            self.restart()
            self.assert_waits(run_id)
        self.assertEqual(self.restart()['interrupted'], 1)
        self.assertEqual(self.run_state(run_id), S.INTERRUPTED)
        self.assertIn('waiting for a login', self.run_of(run_id)['outcome_message'])
        self.assertEqual(len(self.open_alerts('restart_unfinished')), 1)

    def test_trouble_with_another_sync_does_not_let_them_log_in_at_once(self):
        self.refuse_logins()
        other, waiting = self.webhook('e1'), self.webhook('e2', season=2)
        self.engine.store.update(other, state=S.CHECKING, ready_mode=None)
        self.offset += LOGIN_RECHECK_SECONDS + 1
        with mock.patch.object(recovery, '_interrupt', side_effect=RuntimeError('broken')):
            with self.assertRaises(RuntimeError):
                self.restart()
        self.assertEqual(self.engine.store.due(self.now() + 1), [])
        self.assert_waits(waiting)

    def test_a_sync_that_was_being_checked_still_becomes_an_alert(self):
        self.refuse_logins()
        run_id = self.webhook()
        self.engine.store.update(run_id, state=S.CHECKING, ready_mode=None)
        self.assertEqual(self.restart()['interrupted'], 1)
        self.assertEqual(self.run_state(run_id), S.INTERRUPTED)


class QueueTests(LoginHoldCase):

    def queued(self):
        """A sync past its safety check, waiting for the one slot."""
        self.queue.MAX_CONCURRENT_TRANSFERS = 1
        elsewhere = self.tv_dest('Another Show (2021)', 'Season 01')
        self.queue.register_transfer('blocker', elsewhere)
        run_id = self.webhook()
        self.assertEqual(self.run_state(run_id), S.QUEUED)
        return run_id, lambda: self.queue.unregister_transfer('blocker', elsewhere)

    def test_a_queued_copy_does_not_start_until_someone_connects(self):
        run_id, free_the_slot = self.queued()
        self.refuse_logins()
        free_the_slot()
        time.sleep(0.05)
        self.assertEqual(self.launched, [])
        self.assertEqual(self.run_state(run_id), S.QUEUED)
        self.assertTrue(self.engine.describe_run(run_id)['login_wait'])
        self.person_connects()
        wait_for(lambda: self.launched, message='the queue to start it')
        wait_for(lambda: self.run_state(run_id) == S.TRANSFERRING, message='the sync to copy')

    def test_a_sync_queued_during_the_hold_says_why_it_waits(self):
        # The refusal of another sync lands between this one's check and the queue.
        ask = self.engine._to_queue

        def refused_meanwhile(run, files=None):
            self.refuse_logins()
            return ask(run, files)
        with mock.patch.object(self.engine, '_to_queue', refused_meanwhile):
            run_id = self.webhook()
        self.assertEqual(self.run_state(run_id), S.QUEUED)
        self.assertIn('presses Connect', self.says(run_id, S.QUEUE))
        self.assertEqual(self.launched, [])

    def test_after_connect_a_queued_sync_waits_for_a_slot_and_says_so(self):
        run_id, _free_the_slot = self.queued()
        self.refuse_logins()
        self.engine._stage(run_id, S.QUEUE, S.WAITING, self.engine._login_sentence())
        self.person_connects()
        self.assertEqual(self.run_state(run_id), S.QUEUED)
        self.assertEqual(self.says(run_id, S.QUEUE), 'Waiting for a free transfer slot.')

    def test_a_simulation_in_the_queue_says_why_it_waits(self):
        self.refuse_logins()
        source = os.path.join(self.root, '.simulations', 'run_1', 'source')
        os.makedirs(source)
        run_id = self.engine.submit(SyncRequest(
            kind=S.SIMULATION, media_type='tvshows', source_path=source,
            dest_path=os.path.join(self.root, '.simulations', 'run_1', 'dest'),
            folder_name='Simulation A', title='Simulation A', is_simulation=True)).run_id
        self.assertEqual(self.run_state(run_id), S.QUEUED)
        self.assertTrue(self.engine.describe_run(run_id)['login_wait'])
        self.assertIn('presses Connect', self.says(run_id, S.QUEUE))
        self.person_connects()
        wait_for(lambda: self.launched, message='the simulation to start')

    def test_connect_lets_the_fast_server_go(self):
        # A stop that fell due during the hold could not log in.
        self.refuse_logins()
        with mock.patch.object(self.coordinator.remote_daemon, 'release') as release:
            self.person_connects()
        release.assert_called_once()

    def test_a_paused_simulation_can_be_resumed(self):
        self.transfers.create({'transfer_id': 't1', 'media_type': 'tvshows', 'folder_name': SHOW,
                               'source_path': '/srv/media/x', 'dest_path': self.tv_dest(SHOW),
                               'operation_type': 'folder', 'status': 'paused',
                               'is_simulation': True})
        self.refuse_logins()
        self.assertTrue(self.coordinator.resume_transfer('t1')[0])
        self.assertEqual(self.transfers.get('t1')['status'], 'queued')

    def test_a_paused_copy_stays_paused(self):
        run_id = self.webhook()
        transfer_id = self.run_of(run_id)['transfer_id']
        self.transfers.update(transfer_id, {'status': 'paused'})
        self.queue.unregister_transfer(transfer_id)
        self.refuse_logins()
        ok, message = self.coordinator.resume_transfer(transfer_id)
        self.assertFalse(ok)
        self.assertIn('Press Connect', message)
        self.assertEqual(self.transfers.get(transfer_id)['status'], 'paused')


class LoginsOfACopyTests(LoginHoldCase):

    def setUp(self):
        super().setUp()
        self.service = self.coordinator.transfer_service

    def test_the_fast_server_is_not_set_up_during_the_hold(self):
        self.refuse_logins()
        with mock.patch('services.remote_daemon.service.SSHManager') as manager:
            with self.assertRaises(RemoteDaemonError) as caught:
                with self.coordinator.remote_daemon._ssh():
                    pass
        manager.assert_not_called()
        self.assertIn('refused the login', str(caught.exception))

    def test_a_login_the_fast_server_was_refused_holds_the_rest(self):
        with mock.patch('services.remote_daemon.service.SSHManager') as manager:
            manager.return_value.connect.return_value = False
            manager.return_value.last_error_kind = FAILED_AUTH
            manager.return_value.last_error = 'Login refused'
            with self.assertRaises(RemoteDaemonError):
                with self.coordinator.remote_daemon._ssh():
                    pass
        self.assertTrue(self.session.logins_on_hold())
        # The dry run that would have followed over SSH is not run.
        answer = self.service.perform_dry_run_rsync('/srv/media/x', self.tv_dest(SHOW))
        self.assertFalse(answer['safe_to_sync'])
        self.assertIn('refused the login', answer['reason'])
        self.assertEqual(self.dry_checks, [])

    def test_a_copy_that_would_need_a_refused_login_is_not_started(self):
        self.transfers.create({'transfer_id': 't1', 'media_type': 'tvshows', 'folder_name': SHOW,
                               'source_path': '/srv/media/x', 'dest_path': self.tv_dest(SHOW),
                               'operation_type': 'folder', 'status': 'pending'})
        self.refuse_logins()
        self.assertFalse(self.service.start_rsync_process(
            't1', '/srv/media/x', self.tv_dest(SHOW), 'folder',
            os.path.join(self.root, 'tray')))
        self.assertEqual(self.launched, [])
        self.assertIn('refused the login', self.transfers.get('t1')['progress'])

    def test_a_copy_that_is_refused_holds_the_next(self):
        self.transfers.create({'transfer_id': 't1', 'media_type': 'tvshows', 'folder_name': SHOW,
                               'source_path': '/srv/media/x', 'dest_path': self.tv_dest(SHOW),
                               'operation_type': 'folder', 'status': 'running'})
        process = mock.Mock(pid=4_000_000, stdout=io.StringIO(REFUSED + '\n'))
        process.wait.return_value = 255
        attempt = CopyAttempt('t1')
        self.service._attempts['t1'] = attempt
        self.service._watch_run('t1', process, attempt)
        self.assertTrue(self.session.logins_on_hold())
        self.assertEqual(len(self.open_alerts()), 1)

    def test_a_copy_that_fails_on_the_fast_route_is_not_run_again_over_ssh(self):
        self.transfers.create({'transfer_id': 't1', 'media_type': 'tvshows', 'folder_name': SHOW,
                               'source_path': '/srv/media/x', 'dest_path': self.tv_dest(SHOW),
                               'operation_type': 'folder', 'status': 'running'})
        attempt = CopyAttempt('t1')
        self.service._attempts['t1'] = attempt
        self.refuse_logins()
        self.assertIsNone(self.service._fall_back_to_ssh('t1', ['rsync'], 12, [], attempt))
        self.assertEqual(self.launched, [])
        self.person_connects()
        self.assertIsNotNone(self.service._fall_back_to_ssh('t1', ['rsync'], 12, [], attempt),
                             'without the hold it does run again')

    def test_a_practice_copy_is_not_counted_as_a_login(self):
        for practice, counted in ((True, 0), (False, 1)):
            name = f't{practice}'
            self.transfers.create({'transfer_id': name, 'media_type': 'tvshows', 'folder_name': SHOW,
                                   'source_path': '/srv/media/x', 'dest_path': self.tv_dest(SHOW),
                                   'operation_type': 'folder', 'status': 'running'})
            process = mock.Mock(pid=4_000_000, stdout=io.StringIO(''))
            process.wait.return_value = 0
            attempt = CopyAttempt(name, is_simulation=practice)
            self.service._attempts[name] = attempt
            with mock.patch('services.transfer_service.logged_in') as logged_in:
                self.service._watch_run(name, process, attempt)
            self.assertEqual(logged_in.call_count, counted, practice)

    def test_a_copy_that_worked_was_not_refused(self):
        self.service._note_login(0, [REFUSED], self.now())
        self.assertEqual(self.session.logins_on_hold(), '')


class AlertTests(LoginHoldCase):

    def test_a_dismissed_alert_comes_back_with_the_next_sync(self):
        self.refuse_logins()
        alert = self.open_alerts()[0]
        self.assertEqual(alert['link'], '/settings?tab=remote')
        self.coordinator.alerts.act(alert['alert_id'], 'dismiss')
        self.assertEqual(self.open_alerts(), [])
        self.webhook()
        self.assertEqual(len(self.open_alerts()), 1)

    def test_an_alert_from_before_a_restart_is_closed(self):
        self.refuse_logins()
        after = RemoteSession(Config(), settings=Settings(), factory=self.factory)
        self.coordinator.set_remote_logins(after)
        self.assertEqual(self.open_alerts(), [])


if __name__ == '__main__':
    unittest.main()
