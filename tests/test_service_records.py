"""Each part of the app says what it decided, once, and with the reason."""

import logging
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from flask import Flask, jsonify
from flask_socketio import SocketIO

import activity_log
import telemetry
import tests.test_auto_scanner as scanning
import tests.test_login_hold as logins
import tests.test_media_tools as reading
import tests.test_route_aware_slots as slots
import websocket
from models.alert import AlertStore
from models.database import DatabaseManager
from routes import webhooks
from services import transfer_records
from services.alert_service import AlertService
from services.connectors.dispatch import Dispatcher
from services.downloads.service import Downloads
from services.media_files.service import MediaFilesService
from services.prowlarr.service import ProwlarrService, Search
from services.remote_daemon import records as fast_server
from services.scheduler import Job, SchedulerService
from services.storage.service import StorageMonitor
from services.transfer_service import parse_rsync_progress
from telemetry import recorder
from telemetry.web import answered


class Written:
    """Stands in for the recorder: keeps the records in a list."""

    def __init__(self):
        self.rows = []

    def row(self, name, message, **more):
        return {'event': name, 'message': message, **more}

    def put(self, row):
        if 'build' in row:  # The real one does this in its own thread.
            row = row['build']()
        if row is not None:
            self.rows.append(row)


class Listening(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.written = Written()
        recorder.configure(self.written)
        self.addCleanup(recorder.configure, None)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def said(self, *names, detail=True):
        """(event, outcome) of what was written, only the kinds asked for."""
        return [(row['event'], row['outcome']) for row in self.written.rows
                if row.get('detail', True) is detail
                and (not names or row['event'].startswith(names))]

    def last(self, name):
        return [row for row in self.written.rows if row['event'] == name][-1]


class QueueTests(Listening, slots.SlotCase):
    def test_a_start_a_wait_and_why(self):
        for name in ('a', 'b', 'c', 'd'):
            self.start(name)
        started = [row for row in self.said('queue.started')]
        waits = self.last('queue.waits')
        self.assertEqual(len(started) + 1, 4)
        self.assertEqual((waits['job'], waits['facts']['for'], waits['facts']['running']),
                         ('d', 'slot', 3))
        self.assertTrue(waits['reason'])

    def test_the_next_copy_has_nothing_of_the_one_that_ends(self):
        self.queue.coordinator = mock.Mock()
        for name in ('a', 'b', 'c', 'd', 'e'):
            self.start(name)
        self.rows.update('d', {'sync_run_id': 'run_d', 'is_simulation': 0, 'dest_path': '/lib/b'})
        self.rows.update('e', {'sync_run_id': 'run_e', 'is_simulation': 0, 'dest_path': '/lib/e'})
        self.queue.active_destinations.pop(self.queue._normalize_path('/lib/d'), None)
        with telemetry.working_on(job='a', trace='run_a', rehearsal=True):
            self.queue.unregister_transfer('a', '/lib/a')
        waits, turn = self.last('queue.waits'), self.last('queue.promoted')
        self.assertEqual((waits['job'], waits['trace'], waits['rehearsal']), ('d', 'run_d', False))
        self.assertEqual((turn['job'], turn['trace'], turn['rehearsal']), ('e', 'run_e', False))

    def test_nor_has_the_one_that_waits_for_its_folder(self):
        self.queue.coordinator = mock.Mock()
        self.start('a')
        self.rows.add('b', status='queued')
        self.rows.update('b', {'queue_reason': 'path', 'dest_path': '/lib/a'})
        seen = []
        register = self.queue._register_running_transfer_internal
        with mock.patch.object(self.queue, '_register_running_transfer_internal',
                               side_effect=lambda *a, **k: (seen.append(telemetry.context.current()),
                                                            register(*a, **k))[1]), \
                telemetry.working_on(job='a', trace='run_a', rehearsal=True):
            self.queue.unregister_transfer('a', '/lib/a')
            self.fast = True
            self.queue.slot_limit()
        self.assertEqual(self.last('queue.promoted')['message'], 'Its turn: its folder is free')
        self.assertEqual(seen, [telemetry.context.Scope()])
        limit = self.last('queue.limit_changed')
        self.assertEqual((limit['job'], limit['trace'], limit['rehearsal']), (None, None, False))


class UnreadableFileTests(Listening):
    def test_the_record_names_the_file_and_the_tool(self):
        # Its files and tools, without running its tests a second time.
        local = reading.LocalTests()
        local.setUp()
        self.addCleanup(local.doCleanups)
        service = local.service()
        path = os.path.join('Example Show (2024)', 'Season 01', 'Example Show - S01E01 - Pilot.mkv')
        service.probe('local', 'tvshows', path)
        self.assertEqual(self.said('media_tools.not_read'), [])
        self.assertEqual(self.said('media_tools.read', detail=False), [('media_tools.read', 'ok')])
        local.fakes.fail.add('mkvmerge')
        service.probe('local', 'tvshows', path)
        said = self.last('media_tools.not_read')
        self.assertEqual((said['outcome'], said['facts']['tool'], said['facts']['side']),
                         ('failed', 'mkvmerge', 'local'))
        self.assertTrue(said['facts']['path'].endswith(path))
        self.assertTrue(said['reason'])


class LiveConnectionTests(Listening):
    def test_opened_refused_and_closed_are_counted_without_details(self):
        app = Flask(__name__)
        app.secret_key = 'for the test'
        server = SocketIO(app, async_mode='threading')
        websocket.register_websocket_handlers(server)
        self.addCleanup(websocket.websocket_connections.clear)
        who = {'username': 'someone', 'account_id': 1, 'token_version': 0}
        with mock.patch.object(websocket, 'validate_websocket_token',
                               lambda auth: who if auth.get('token') == 'good' else None):
            server.test_client(app)
            server.test_client(app, auth={'token': 'bad'})
            server.test_client(app, auth={'token': 'good'})
        with mock.patch.object(websocket, 'websocket_identity_still_valid', return_value=False):
            websocket.reap_stale_connections(server)
        self.assertEqual(self.said('live.', detail=False), [
            ('live.refused', 'skipped'), ('live.refused', 'skipped'),
            ('live.opened', 'ok'), ('live.closed', 'ok')])
        self.assertEqual(self.last('live.closed')['facts']['why'], 'signed_out')

    def test_a_page_that_comes_back_within_a_minute_had_lost_it(self):
        self.addCleanup(websocket._lost_at.clear)
        with mock.patch.object(websocket.time, 'monotonic', return_value=1000.0) as clock:
            self.assertEqual(websocket._again_or_new('someone'), 'new')
            websocket._say_closed('x', {'session': 'someone'}, 'transport close')
            clock.return_value = 1059.0
            self.assertEqual(websocket._again_or_new('someone'), 'again')
            self.assertEqual(websocket._again_or_new('someone'), 'new', 'one loss, one return')
            websocket._say_closed('x', {'session': 'someone'}, 'ping timeout')
            clock.return_value = 1120.0
            self.assertEqual(websocket._again_or_new('someone'), 'new')
        self.assertEqual([row['facts']['why'] for row in self.written.rows],
                         ['transport_close', 'ping_timeout'])


class CopyTests(Listening):
    """What a copy came to is told by its own passes, never what the row says."""

    def attempt(self, *passes, **more):
        return SimpleNamespace(**{
            'transfer_id': 'sync_1', 'started_at': 0.0, 'outcome': 'completed', 'message': '',
            'is_simulation': False, 'fell_back': True, 'exit_codes': [10, 0], 'number': 1,
            'found_running': False, 'asked_at': None, 'route': None,
            'bytes_before_restart': None, 'passes': list(passes), **more})

    def one_pass(self, route, *lines, code=0, seconds=10.0):
        made = transfer_records.Pass(route)
        for line in lines:
            made.heard(line, parse_rsync_progress(line))
        made.began -= seconds
        if code is not None:
            made.ended(code, 'sync_1')
        return made

    def test_what_a_broken_pass_brought_is_kept_apart(self):
        fast = self.one_pass('fast', '2.00G  40%  10.00MB/s    0:00:09', code=10)
        ssh = self.one_pass(
            'ssh_fallback', '8.00G 100%  10.00MB/s    0:00:00', 'Literal data: 3.00G bytes',
            'Total bytes received: 3.01G', 'Number of regular files transferred: 1,234')
        transfer_records.ended(self.attempt(fast, ssh))
        row = self.last('copy.ended')
        facts = row['facts']
        self.assertEqual(
            (row['outcome'], facts['route'], facts['bytes'], facts['good_pass_bytes'],
             facts['failed_pass_bytes'], facts['failed_passes'], facts['files'], facts['passes'],
             facts['mb_per_second']),
            ('ok', 'ssh_fallback', None, 3 * 10 ** 9, 2 * 10 ** 9, 1, 1234, 2, 300.0),
            'the second may have used those 2 GB or fetched them again')
        self.assertEqual([(row['outcome'], row['facts']['route'], row['facts']['bytes'])
                          for row in self.written.rows if row['event'] == 'copy.pass'],
                         [('skipped', 'fast', 2 * 10 ** 9), ('ok', 'ssh_fallback', 3 * 10 ** 9)])

    def test_passes_that_ended_well_are_added_up(self):
        ends = [self.one_pass('ssh', f'{size}.00G 100%  10.00MB/s    0:00:00',
                              f'Literal data: {size},000,000,000 bytes',
                              'Number of regular files transferred: 2') for size in (8, 2)]
        transfer_records.ended(self.attempt(*ends))
        facts = self.last('copy.ended')['facts']
        self.assertEqual((facts['bytes'], facts['good_pass_bytes'], facts['failed_pass_bytes'],
                          facts['files']), (10 ** 10, 10 ** 10, 0, 4))

    def test_a_rounded_sum_is_not_exact(self):
        for said, exact, about in (
                ('1.23M', None, 1_230_000), ('2.01M', None, 2_010_000), ('1.00K', None, 1000),
                ('999', 999, 999), ('0', 0, 0), ('1,234,567', 1_234_567, 1_234_567)):
            with self.subTest(said=said):
                transfer_records.ended(self.attempt(
                    self.one_pass('ssh', f'Literal data: {said} bytes')))
                facts = self.last('copy.ended')['facts']
                self.assertEqual((facts['bytes'], facts['good_pass_bytes'], facts['only_rounded']),
                                 (exact, about, exact is None))
                self.assertEqual(self.last('copy.pass')['facts']['bytes_exact'], exact is not None)
        transfer_records.ended(self.attempt(
            self.one_pass('ssh', 'Literal data: 1,234 bytes'),
            self.one_pass('ssh', 'Literal data: 1.23M bytes')))
        facts = self.last('copy.ended')['facts']
        self.assertEqual((facts['bytes'], facts['good_pass_bytes']), (None, 1_231_234),
                         'one rounded part makes the sum rounded')

    def test_a_size_is_only_exact_when_rsync_gave_the_sum(self):
        whole = '8.00G 100%  10.00MB/s    0:00:00'
        for passes, exact, good, broke in (
                ([self.one_pass('ssh', whole)], None, 8 * 10 ** 9, 0),
                ([self.one_pass('ssh')], None, None, 0),
                ([self.one_pass('fast', code=10), self.one_pass('ssh', whole)],
                 None, 8 * 10 ** 9, None),
                ([self.one_pass('ssh', whole, code=-15)], None, 0, 8 * 10 ** 9),
                ([], 0, 0, 0)):
            with self.subTest(exact=exact, good=good, broke=broke):
                transfer_records.ended(self.attempt(*passes))
                facts = self.last('copy.ended')['facts']
                self.assertEqual((facts['bytes'], facts['good_pass_bytes'],
                                  facts['failed_pass_bytes']), (exact, good, broke))

    def test_a_copy_that_was_found_running_claims_no_size(self):
        transfer_records.ended(self.attempt(found_running=True, bytes_before_restart=7,
                                            route='ssh', outcome='failed', message='Not known'))
        row = self.last('copy.ended')
        self.assertNotIn('bytes', row['facts'])
        self.assertEqual((row['facts']['route'], row['facts']['bytes_before_restart'],
                          row['reason']), ('ssh', 7, 'Not known'))

    def test_a_pass_that_nobody_saw_end_is_closed_with_the_copy(self):
        transfer_records.ended(self.attempt(self.one_pass('ssh', code=None), outcome='failed',
                                            message='Disk full'))
        self.assertEqual(self.last('copy.pass')['reason'], 'Nobody saw it end')
        self.assertIsNone(self.last('copy.ended')['facts']['bytes'], 'not known is not 0')

    def test_how_the_login_of_an_rsync_went(self):
        nothing = 'rsync: connection unexpectedly closed (0 bytes received so far) [Receiver]'
        cases = (
            ('accepted', 0, [], False), ('accepted', 23, [], False),
            ('accepted', 255, ['client_loop: send disconnect: Broken pipe'], True),
            ('accepted', 12, ['rsync: connection unexpectedly closed (42 bytes received so far)'],
             False),
            ('no_connection', 255, ['ssh: connect to host remote.example port 22: Connection '
                                    'timed out', nothing], False),
            ('no_connection', 255, ['ssh: Could not resolve hostname remote.example: no'], False),
            ('unknown', 255, [nothing], False), ('unknown', 20, [], False))
        for wanted, code, lines, copied in cases:
            with self.subTest(code=code, lines=lines):
                self.assertEqual(transfer_records.login_answer(code, lines, False, copied), wanted)
        self.assertEqual(transfer_records.login_answer(255, [], True, False), 'refused')


class RemoteServerTests(Listening, logins.SessionHoldTests):
    """The cases of `SessionHoldTests` run again here: records change none of them."""

    def test_a_login_a_refusal_and_the_hold(self):
        self.session.ensure()
        self.clock.now += 5
        self.refuse(by_sync=True)
        self.clock.now += 60
        self.session.connect()
        self.assertEqual(self.said('login.'), [
            ('login.opened', 'ok'), ('login.refused', 'failed'), ('login.hold_started', 'failed'),
            ('login.opened', 'ok'), ('login.hold_ended', 'ok')])

    def test_why_a_copy_does_not_take_the_fast_route(self):
        fast_server.route_chosen('', True)
        fast_server.route_chosen('It does not answer', True)
        fast_server.route_chosen('It is switched off', False)
        self.assertEqual(self.said('route.'), [
            ('route.chosen', 'ok'), ('route.chosen', 'skipped'), ('route.chosen', 'ok')])

    def test_an_answer_of_the_fast_server_is_written_when_it_changes(self):
        for before, now in ((None, 'up'), ('up', 'up'), ('up', 'down')):
            fast_server.answer_changed(before, now, '')
        self.assertEqual([row['facts']['now'] for row in self.written.rows], ['up', 'down'])


class AlertTests(Listening):
    def setUp(self):
        super().setUp()
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.db = DatabaseManager(os.path.join(folder, 'app.db'))
        self.alerts = AlertService(AlertStore(self.db))

    def test_opened_repeated_and_answered(self):
        for _ in range(2):
            self.alerts.raise_alert('sync_failed', 'A sync failed', dedupe_key='x', run_id='run_1')
        alert = AlertStore(self.db).list()[0]
        self.alerts.act(alert['alert_id'], 'dismiss')
        self.assertEqual(self.said('alert.'), [
            ('alert.opened', 'ok'), ('alert.repeated', 'ok'), ('alert.answered', 'ok')])
        self.assertEqual({row['trace'] for row in self.written.rows
                          if row['event'].startswith('alert.')}, {'run_1'})

    def test_a_job_of_every_few_seconds_is_written_when_its_result_changes(self):
        clock = logins.Clock()
        scheduler = SchedulerService(self.db, alerts=self.alerts, clock=clock)
        scheduler.inline = True
        results = [True, True, False, False, True]
        scheduler.register(Job(name='look', label='Look', description='', first_run_delay=1,
                               interval=lambda: 10, run=lambda: {'ok': results.pop(0),
                                                                 'summary': 'seen'}))
        while results:
            clock.now += 10
            scheduler.tick()
        self.assertEqual([outcome for _, outcome in self.said('job.finished')],
                         ['ok', 'failed', 'ok'])
        self.assertEqual(len(self.said('job.finished', detail=False)), 2)


class ScannerRecordTests(Listening, scanning.ScannerTestCase):
    def test_each_look_and_a_look_that_could_not_be_made(self):
        self.scan()
        self.arr.history = mock.Mock(side_effect=RuntimeError('gone'))
        self.scanner.scan('sonarr')
        self.assertEqual(self.said('scanner.scan'), [('scanner.scan', 'ok')] * 2)
        with mock.patch.object(self.scanner, '_scan', return_value={
                'ok': False, 'summary': 'Sonarr did not answer'}):
            self.scanner.scan('sonarr')
        said = self.last('scanner.scan')
        self.assertEqual((said['outcome'], said['reason'], said['service']),
                         ('failed', 'Sonarr did not answer', 'sonarr'))


class DispatchTests(Listening):
    def test_a_message_thrown_away_is_said(self):
        busy, go_on = threading.Event(), threading.Event()
        dispatcher = Dispatcher(lambda _item: (busy.set(), go_on.wait(5)), maxsize=1)
        self.addCleanup(dispatcher.stop)
        self.addCleanup(go_on.set)
        dispatcher.submit('stuck')
        busy.wait(5)
        for item in ('waits', 'too many'):
            dispatcher.submit(item)
        self.assertEqual(self.said('notification.'), [('notification.dropped', 'failed')])


class WebTests(Listening):
    def setUp(self):
        super().setUp()
        app = Flask(__name__)
        app.after_request(lambda response: (answered(webhooks.request, response, 7), response)[1])

        @app.route('/api/things/<name>', methods=['GET', 'POST'])
        def things(name):
            if name == 'broken':
                return jsonify({'status': 'error', 'message': 'It broke'}), 500
            return jsonify({'status': 'error', 'message': 'Another run is in progress'}), 409

        @app.route('/api/webhook/x', methods=['POST'])
        @webhooks._recorded('sonarr')
        def hook():
            sent = webhooks.request.get_json()
            if sent['eventType'] == 'Grab':
                return jsonify({'status': 'success', 'ignored': True, 'message': 'Not an import'})
            if sent['eventType'] == 'Rename':
                return jsonify({'status': 'success', 'result': {'notification_id': 'rename_1'}})
            return jsonify({'status': 'success', 'run_id': 'run_1', 'notification_id': 'n1'})
        self.client = app.test_client()

    def test_a_refusal_has_the_sentence_the_person_saw_and_no_title(self):
        self.client.post('/api/things/Example Show')
        row = self.last('web.refused')
        self.assertEqual((row['outcome'], row['reason'], row['facts']['request']),
                         ('skipped', 'Another run is in progress', 'POST /api/things/<name>'))

    def test_a_read_that_is_refused_is_counted_only_but_a_fault_is_written(self):
        self.client.get('/api/things/x')
        self.assertEqual(self.said('web.'), [])
        self.client.get('/api/things/broken')
        self.assertEqual(self.last('web.failed')['reason'], 'It broke')

    def test_what_became_of_a_webhook(self):
        for kind in ('Download', 'Grab'):
            self.client.post('/api/webhook/x', json={'eventType': kind})
        self.assertEqual(self.said('webhook.'),
                         [('webhook.received', 'ok'), ('webhook.received', 'skipped')])
        self.assertEqual(self.written.rows[0]['trace'], 'run_1')
        self.client.post('/api/webhook/x', json={'eventType': 'Rename'})
        self.assertEqual(self.last('webhook.received')['job'], 'rename_1')


class OutcomeTests(Listening):
    def test_a_refused_fix_is_not_a_success(self):
        index = MediaFilesService.__new__(MediaFilesService)
        index._status = {}
        for refused, outcome in ((None, 'ok'), ('The disk changed', 'skipped')):
            index._say_ended('history.fixed', 'Recorded', {
                'libraries': {}, 'fixed': {'refused': refused}}, True)
            self.assertEqual(self.last('history.fixed')['outcome'], outcome)

    def test_left_alone_on_purpose_is_not_a_failure(self):
        monitor = StorageMonitor.__new__(StorageMonitor)
        monitor.test_mode = True
        monitor.restart_disk_api()
        self.assertEqual(self.last('storage.api_restarted')['outcome'], 'skipped')

    def test_a_second_measurement_is_no_failure(self):
        downloads = Downloads.__new__(Downloads)
        downloads._measure_lock = threading.Lock()
        with downloads._measure_lock:
            self.assertFalse(downloads.measure()['ok'])
        self.assertEqual(self.last('downloads.measured')['outcome'], 'skipped')

    def test_an_action_belongs_to_the_part_that_did_it(self):
        for action, service in (('storage.download_remove', 'downloads'), ('auth.login', 'sign_in'),
                                ('storage.remote_delete', 'remote_space'), ('storage.cleanup', 'storage')):
            self.assertEqual(activity_log._service_of(action), service)

    def test_a_prowlarr_search_says_how_many_answered(self):
        search = Search('s1', (), 'x', 'search', [], [
            {'state': 'done', 'error': None}, {'state': 'failed', 'error': 'Too slow'}], 10.0)
        search.finished = 12.0
        ProwlarrService._say_searched(None, search)
        said = self.last('prowlarr.searched')
        self.assertEqual((said['outcome'], said['reason'], said['facts']['indexers_failed']),
                         ('ok', 'Too slow', 1))


class JobRecordTests(Listening):
    def test_the_sum_of_a_job_has_one_outcome(self):
        log = logging.getLogger('dragoncp.test')
        for more in ({'done': 2}, {'done': 1, 'failed': 1}, {'done': 0, 'skipped': 3},
                     {'done': 0, 'why': 'Nothing to do'}):
            telemetry.job_ended(log, 'files.finished', 'Moved', **more)
        self.assertEqual([outcome for _, outcome in self.said()],
                         ['ok', 'failed', 'skipped', 'skipped'])


if __name__ == '__main__':
    unittest.main()
