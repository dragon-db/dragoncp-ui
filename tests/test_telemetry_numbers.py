"""The numbers that are kept for good, what may not be lost on the way, and what may not wait."""

import json
import logging
import os
import re
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import telemetry
from models.database import DatabaseManager
from models.telemetry import TelemetryStore
from models.transfer import Transfer
from services.backup_engine.stages import EVENTS as BACKUP_EVENTS
from services.connectors import transport
from services.connectors.adapters import qbittorrent, sabnzbd
from services.connectors.dispatch import Dispatcher
from services.renames import tmdb
from services.scheduler import Job, SchedulerService
from services.seerr import service as seerr
from services.sync_engine.events import EVENTS as SYNC_EVENTS
from telemetry import context, measures, meters as counting, reasons, recorder
from telemetry.events import KINDS
from telemetry.lines import Annotate, JsonFormatter
from telemetry.meters import Meters
from telemetry.recorder import Recorder
from telemetry.report import Report, as_text

log = logging.getLogger('dragoncp.test')
ROOT = Path(__file__).resolve().parent.parent


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / 'app.db')
        self.db = DatabaseManager(self.path)
        self.store = TelemetryStore(self.db)
        self.now = time.time()
        self.meters = Meters(lambda: self.now)
        self.recorder = Recorder(self.store, '9.9.9', meters=self.meters, clock=lambda: self.now)
        recorder.configure(self.recorder)
        self.addCleanup(recorder.configure, None)
        for patch in (mock.patch.dict('os.environ', {'TEST_MODE': '0'}),
                      mock.patch.object(counting, 'meters', self.meters)):
            patch.start()
            self.addCleanup(patch.stop)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def save(self):
        self.assertTrue(self.recorder.flush())
        self.recorder.save_totals()

    def stats(self, event, measure=''):
        """{(kind, outcome, why): (how often, sum)} of what is kept for good."""
        return {(row['kind'], row['outcome'], row['why']): (row['n'], row['total'])
                for row in self.store.rows(
                    'SELECT kind, outcome, why, SUM(n) AS n, SUM(total) AS total FROM app_stat_day '
                    'WHERE event = ? AND measure = ? GROUP BY kind, outcome, why', (event, measure))}

    def totals(self, **asked):
        return {(entry['event'], entry['kind']): entry
                for entry in Report(self.store.rows, **asked).totals()}


class SpreadTests(unittest.TestCase):
    def test_percentiles_are_right_to_about_a_tenth(self):
        for scale in (1, 1e9):
            total = measures.Sum()
            for value in range(1, 1001):
                total = total.plus(measures.one(value * scale))
            found = measures.percentiles(total.spread, total.low, total.high)
            for name, wanted in (('p50', 500), ('p95', 950), ('p99', 990)):
                self.assertAlmostEqual(found[name] / scale / wanted, 1, delta=0.11, msg=name)

    def test_nothing_a_zero_and_a_single_value(self):
        self.assertIsNone(measures.percentile({}, 0.5))
        self.assertEqual(measures.percentile(measures.one(0).spread, 0.99), 0)
        one = measures.one(37)
        self.assertEqual(measures.percentiles(one.spread, one.low, one.high),
                         {'p50': 37, 'p95': 37, 'p99': 37})

    def test_what_is_taken_back_is_gone(self):
        both = measures.one(5).plus(measures.one(9))
        self.assertEqual(both.minus(measures.one(9))[:2], (1, 5))
        self.assertEqual(both.minus(measures.one(9)).spread, measures.one(5).spread)

    def test_only_fixed_words_split_a_number(self):
        kind, numbers = measures.of('files.step', {
            'action': 'move', 'files': 3, 'bytes': True, 'source': 'Example Show (2024)'})
        self.assertEqual((kind, numbers), ('move', {'files': 3}))
        for said in ('Example Show (2024)', 'Alpha - Bravo', 'a/b c'):
            self.assertEqual(measures.of('files.step', {'action': said})[0], measures.OTHER, said)
        self.assertEqual(measures.of('web.failed', {'request': 'GET /api/logs', 'status': 500})[0],
                         'GET /api/logs · 500')


class ReasonTests(unittest.TestCase):
    def test_a_sentence_becomes_one_of_a_few_words(self):
        for said, word in (
                ('rsync: write failed: No space left on device (28)', 'disk_full'),
                ('http://192.0.2.7/api did not answer within 10s', 'timeout'),
                ('database is locked', 'database_busy'),
                ('The remote server refuses our login', 'login_refused'),
                ('Transfer cancelled by user', 'cancelled'), ('Who knows', 'other'), (None, '')):
            self.assertEqual(reasons.kind_of(said), word, said)
        self.assertEqual(reasons.kind_of('Who knows', 'held_back'), 'held_back')
        self.assertEqual(reasons.kind_of('No space left', 'Not a word'), 'disk_full')
        self.assertEqual([reasons.of_status(*said) for said in (
            (None, 'x did not answer within 8s'), (None, 'refused'), (401,), (404,), (429,),
            (503,), (400,))],
            ['timeout', 'no_answer', 'login_refused', 'not_found', 'rate_limited', 'server_error',
             'request_refused'])


class KeptForGoodTests(Base):
    def test_every_measured_name_and_fact_exists(self):
        known = {*KINDS, *SYNC_EVENTS.names(), *BACKUP_EVENTS.names()}
        self.assertEqual(sorted(set(measures.MEASURED) - known), [])
        code = '\n'.join(path.read_text() for folder in ('services', 'telemetry', 'models', 'routes')
                         for path in (ROOT / folder).rglob('*.py') if path.name != 'measures.py')
        code += ''.join((ROOT / name).read_text() for name in ('activity_log.py', 'websocket.py'))
        wanted = {fact for kind in measures.MEASURED.values() for fact in (*kind.by, *kind.sums)}
        # A sync's seconds are named after its stages.
        wanted -= {f'{stage}_seconds' for stage in ('ready', 'safety', 'queue', 'transfer')}
        missing = [fact for fact in sorted(wanted)
                   if not re.search(rf"'{fact}'|\b{fact}=", code)]
        self.assertEqual(missing, [], 'facts that no record has')

    def test_the_numbers_stay_when_the_details_go(self):
        for size in (100, 300):
            telemetry.event(log, 'files.step', 'A step', facts={'action': 'copy', 'bytes': size})
        telemetry.event(log, 'files.step', 'A step', telemetry.FAILED, reason='No space left',
                        facts={'action': 'copy'})
        self.meters.called('radarr', ok=True, status=200, ms=40, error=None,
                           operation='GET /api/v3/movie')
        self.save()
        self.store.clean(datetime.now(timezone.utc) + timedelta(days=2 * 365))
        for table in ('app_event', 'app_meter_hour'):
            self.assertEqual(self.store.rows(f'SELECT * FROM {table}'), [], table)
        self.assertEqual(self.stats('files.step'), {
            ('copy', 'ok', ''): (2, 0), ('copy', 'failed', 'disk_full'): (1, 0)})
        self.assertEqual(self.stats('files.step', 'bytes'), {('copy', 'ok', ''): (2, 400)})
        self.assertEqual(self.stats('call', 'took_ms'), {('GET /api/v3/movie', 'ok', ''): (1, 40)})

    def test_the_last_end_of_a_job_takes_the_place_of_the_one_before(self):
        for apart in (False, True):
            for days in (0, 1):
                with self.subTest(apart=apart, days=days):
                    job = f'run_{apart}_{days}'
                    before = self.stats('sync.closed', 'total_seconds')
                    for state, outcome, seconds, at in (
                            ('refused', 'skipped', 3, self.now),
                            ('completed', 'ok', 4, self.now + days * 86400)):
                        self.recorder.put(self.recorder.row(
                            'sync.closed', state, service='sync', outcome=outcome, job=job,
                            once=job, at=at, reason='Too few files' if outcome != 'ok' else None,
                            facts={'state': state, 'total_seconds': seconds}))
                        if apart:
                            self.save()
                    self.save()
                    after = self.stats('sync.closed', 'total_seconds')
                    self.assertEqual(
                        sum(n for n, _ in after.values()) - sum(n for n, _ in before.values()), 1)
                    self.assertFalse([key for key in after if 'refused' in key])
                    self.assertEqual(self.store.rows(
                        'SELECT message FROM app_event WHERE job = ? AND superseded = 0', (job,)),
                        [{'message': 'completed'}])
        days = self.store.rows("SELECT outcome, SUM(n) AS n FROM app_event_day "
                               "WHERE event = 'sync.closed' GROUP BY outcome")
        self.assertEqual(days, [{'outcome': 'ok', 'n': 4}])

    def closing(self, job, state, seconds, at=0):
        self.recorder.put(self.recorder.row(
            'sync.closed', state, service='sync', outcome='ok' if state == 'completed' else 'skipped',
            job=job, once=job, at=self.now + at, facts={'state': state, 'total_seconds': seconds}))

    def test_a_low_high_or_last_time_that_was_taken_back_is_not_shown(self):
        self.now = datetime(2026, 6, 1, 12, tzinfo=timezone.utc).timestamp()
        self.closing('one', 'refused', 600, at=90)
        self.closing('two', 'refused', 5, at=30)
        self.closing('three', 'refused', 50, at=60)
        self.closing('one', 'completed', 700, at=120)
        self.save()
        entry = self.totals(now=datetime(2026, 6, 2, tzinfo=timezone.utc))[
            ('sync.closed', 'refused')]['sums']['total_seconds']
        self.assertEqual((entry['known_for'], entry['sum'], entry['low'], entry['high']),
                         (2, 55, 5, 50))
        day, = self.store.rows("SELECT first_at, last_at FROM app_event_day WHERE outcome = 'skipped'")
        self.assertEqual((day['first_at'][11:19], day['last_at'][11:19]), ('12:00:30', '12:01:00'))

    def test_the_same_end_written_twice_keeps_its_time_and_its_values(self):
        self.now = datetime(2026, 6, 1, 12, tzinfo=timezone.utc).timestamp()
        for others in (False, True):
            for apart in (False, True):
                with self.subTest(others=others, apart=apart):
                    with self.db.get_connection() as conn:
                        for table in ('app_event_day', 'app_stat_day', 'app_once'):
                            conn.execute(f'DELETE FROM {table}')
                    if others:
                        self.closing('two', 'completed', 9, at=10)
                    for at, seconds in ((0, 5), (30, 7)):
                        self.recorder.put(self.recorder.row(
                            'run.closed', 'Done', service='backup', job='one', once='one',
                            at=self.now + at, facts={'kind': 'manual', 'seconds': seconds},
                            detail=False))
                        self.closing('three', 'completed', seconds, at=at)
                        if apart:
                            self.save()
                    self.save()
                    days = {row['event']: (row['n'], row['first_at'][11:19], row['last_at'][11:19])
                            for row in self.store.rows('SELECT * FROM app_event_day')}
                    self.assertEqual(days, {
                        'run.closed': (1, '12:00:30', '12:00:30'),
                        'sync.closed': (2, '12:00:10', '12:00:30') if others
                        else (1, '12:00:30', '12:00:30')})
                    self.assertEqual(self.store.rows(
                        "SELECT n, total, low, high FROM app_stat_day WHERE event = 'run.closed' "
                        "AND measure = 'seconds'"), [{'n': 1, 'total': 7, 'low': 7, 'high': 7}])

    def test_what_cannot_be_read_again_is_unknown_and_not_wrong(self):
        self.now = datetime(2026, 6, 1, 12, tzinfo=timezone.utc).timestamp()
        self.closing('one', 'refused', 600)
        self.closing('two', 'refused', 5)
        self.save()
        with self.db.get_connection() as conn:
            conn.execute("DELETE FROM app_once WHERE job = 'two'")
        self.closing('one', 'completed', 700)
        self.save()

        def now_says():
            row, = self.store.rows("SELECT n, total, low, high FROM app_stat_day "
                                   "WHERE kind = 'refused' AND measure = 'total_seconds'")
            return tuple(row.values())

        self.assertEqual(now_says(), (1, 5, None, None))
        day, = self.store.rows("SELECT last_at FROM app_event_day WHERE outcome = 'skipped'")
        self.assertEqual(day['last_at'], '')
        Report(self.store.rows).build()
        self.closing('three', 'refused', 9, at=5)
        self.save()
        self.assertEqual(now_says(), (2, 14, None, None), 'a new one does not make it known')
        day, = self.store.rows("SELECT last_at FROM app_event_day WHERE outcome = 'skipped'")
        self.assertEqual(day['last_at'][11:19], '12:00:05')

    def test_the_old_number_tables_are_carried_over_once(self):
        with self.db.get_connection() as conn:
            for table in ('app_meter_hour', 'app_health', 'app_health_day'):
                conn.execute(f'DROP TABLE {table}')
            conn.execute('CREATE TABLE app_meter_hour (hour TEXT, kind TEXT, name TEXT, calls INTEGER, '
                         'failed INTEGER, slow INTEGER, total_ms INTEGER, max_ms INTEGER, answers TEXT)')
            conn.execute("INSERT INTO app_meter_hour VALUES ('2026-12-31T04:00:00+00:00', 'call', "
                         "'sonarr', 4, 1, 0, 90, 50, '{\"200\": 3}')")
            conn.execute('CREATE TABLE app_health (at TEXT, numbers TEXT)')
            conn.execute("INSERT INTO app_health VALUES ('2026-12-31T04:00:00+00:00', '{}')")
            conn.execute('CREATE TABLE app_health_day (day TEXT, name TEXT, low REAL, high REAL, '
                         'total REAL, readings INTEGER)')
            conn.execute("INSERT INTO app_health_day VALUES ('2026-12-31', 'a', 1, 2, 3, 2)")
        for _ in range(2):
            DatabaseManager(self.path)
        row, = self.store.rows('SELECT * FROM app_meter_hour')
        self.assertEqual((row['version'], row['operation'], row['rehearsal'], row['calls'],
                          row['answers']), ('', '', 1, 4, '{"200": 3}'))
        for table in ('app_health', 'app_health_day'):
            self.assertEqual(self.store.rows(f'SELECT version FROM {table}'), [{'version': ''}])
        self.assertEqual(self.store.rows(
            "SELECT name FROM sqlite_master WHERE name LIKE 'app_%_before'"), [])


class NothingIsLostOrHeldUpTests(Base):
    def test_one_record_that_cannot_be_saved_costs_only_itself(self):
        telemetry.event(log, 'job.finished', 'one')
        bad = self.recorder.row('job.finished', 'bad', service='scheduler')
        self.recorder.put({**bad, 'facts': object()})
        self.recorder.put({'event': 'job.finished', 'build': lambda: 1 / 0})
        telemetry.event(log, 'files.step', 'two', facts={'source': os.fsdecode(b'example_\xff')})
        self.save()
        self.save()
        said = self.store.rows('SELECT event, message, facts FROM app_event ORDER BY id')
        self.assertEqual([row['message'] for row in said], ['one', 'two', '2 records were lost'])
        self.assertEqual(json.loads(said[2]['facts']), {'records': 2, 'why': 'unreadable'})
        gaps = Report(self.store.rows).gaps()
        self.assertEqual((gaps['records_lost'], gaps['lost_by_reason']), (2, {'unreadable': 2}))

    def test_a_busy_database_is_asked_again_and_the_record_keeps_its_time(self):
        asked = []

        def build():
            asked.append(1)
            if len(asked) == 1:
                raise sqlite3.OperationalError('database is locked')
            return {'message': 'It ended', 'facts': {'state': 'completed'}}

        began = self.now
        with context.working_on(job='run_1', trace='run_0'):
            telemetry.event_later(log, 'sync.closed', build)
        self.assertEqual(asked, [], 'the work that ended does not ask the database')
        self.assertFalse(self.recorder.flush())
        self.now += 60
        self.save()
        row, = self.store.rows('SELECT at, job, trace, message FROM app_event')
        self.assertEqual((row['job'], row['trace'], row['message']), ('run_1', 'run_0', 'It ended'))
        self.assertAlmostEqual(datetime.fromisoformat(row['at']).timestamp(), began, places=2)

    def test_a_copy_names_itself_without_waiting_for_the_database(self):
        model = Transfer(self.db)
        with self.db.get_connection() as conn:
            conn.execute("INSERT INTO transfers (transfer_id, media_type, folder_name, source_path, "
                         "dest_path, operation_type, status, sync_run_id, is_simulation) VALUES "
                         "('copy_1', 'tvshows', 'x', 'x', 'x', 'folder', 'queued', 'run_1', 1)")
        lock = self.db.get_connection()
        self.addCleanup(lock.close)
        lock.execute('BEGIN EXCLUSIVE')
        began = time.monotonic()
        self.assertEqual(model.whose('copy_1'), (None, False))
        self.assertLess(time.monotonic() - began, 1.0)
        lock.rollback()
        self.assertEqual(model.whose('copy_1'), ('run_1', True))
        with mock.patch('models.transfer.sqlite3.connect', side_effect=AssertionError):
            self.assertEqual(model.whose('copy_1'), ('run_1', True))

    def test_waits_for_the_database_are_counted(self):
        quick = mock.patch('models.database.sqlite3.connect',
                           lambda path, **more: CONNECT(path, timeout=0.15, **more))
        lock = CONNECT(self.path)
        self.addCleanup(lock.close)
        lock.execute('BEGIN EXCLUSIVE')
        with mock.patch('models.database.waited_for_database', counting.waited_for_database), quick:
            conn = self.db.get_connection()
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("DELETE FROM app_health")
            conn.close()
        lock.rollback()
        self.save()
        waits = Report(self.store.rows).trends()['this_period']['waits_for_the_database']
        self.assertEqual([(row['name'], row['failed'], row['outcomes']) for row in waits],
                         [('write', 1, {'failed · database_busy': 1})])
        self.assertEqual(self.stats('database.waited'), {('write', 'failed', 'database_busy'): (1, 0)})
        gaps = Report(self.store.rows).gaps()
        self.assertIn('Database', gaps['services_only_counted'])
        self.assertNotIn('Database', gaps['services_not_seen'])


CONNECT = sqlite3.connect


class CallTests(Base):
    def test_every_call_says_what_it_asks(self):
        """A call without it is counted under its service only."""
        missing = []
        for path in (ROOT / 'services').rglob('*.py'):
            if path.name == 'transport.py':
                continue
            text = path.read_text()
            for found in re.finditer(r'transport\.(?:send|fetch_bytes|fetch_download)\b', text):
                depth, end = 0, found.end()
                while end < len(text) and not (depth == 0 and text[end] == ')'):
                    depth += {'(': 1, ')': -1}.get(text[end], 0)
                    end += 1
                    if depth == 0 and text[end - 1] == ')':
                        break
                if 'operation=' not in text[found.start():end]:
                    missing.append(f'{path.name}: {text[found.start():end][:60]}')
        self.assertEqual(missing, [])

    def test_what_is_no_word_of_the_service_is_left_out(self):
        for path, wanted in (
                ('/api/v3/series/12', 'GET /api/v3/series/*'), ('/tv/99/season/1', 'GET /tv/*/season/*'),
                ('/Items/0123456789abcdef/Images', 'GET /Items/*/Images'),
                ('/x/deadbeefcafe', 'GET /x/*'), ('/search?query=Example+Show', 'GET /search'),
                ('/a/Example%20Show', 'GET /a/*')):
            self.assertEqual(transport.operation('get', path), wanted)

    def test_a_no_inside_a_good_answer(self):
        def answer(**more):
            return transport.TransportResult(True, 200, **more)

        fails = answer(body='Fails.')
        self.assertFalse(qbittorrent._let_in(fails))
        self.assertTrue(qbittorrent._let_in(answer(body='Ok.', cookies={'SID': 'x'})))
        self.assertEqual(sabnzbd._refused(answer(parsed={'status': False, 'error': 'API Key Incorrect'})),
                         'login_refused')
        self.assertEqual(sabnzbd._refused(answer(parsed={'status': False, 'error': 'Broken'})),
                         'request_refused')
        self.assertEqual(sabnzbd._refused(answer(parsed={'queue': {}})), '')
        self.assertEqual(tmdb._no_match(answer(parsed={'results': []})), 'no_match')
        self.assertEqual(tmdb._no_match(answer(parsed={'tv_results': [], 'movie_results': [1]})), '')

        with mock.patch.object(transport, '_send', return_value=fails):
            transport.send('POST', 'http://192.0.2.7/login', service='qbittorrent',
                           operation='POST /auth/login', judge=lambda _: 'login_refused')
            transport.send('GET', 'http://192.0.2.7/x', service='tmdb', operation='GET /search/tv',
                           judge=lambda _: 'no_match')
            transport.send('GET', 'http://192.0.2.7/x', service='tmdb', operation='GET /tv/*',
                           judge=lambda _: 1 / 0)
        self.save()
        self.assertEqual(self.stats('call'), {
            ('POST /auth/login', 'failed', 'login_refused'): (1, 0),
            ('GET /search/tv', 'skipped', 'no_match'): (1, 0), ('GET /tv/*', 'ok', ''): (1, 0)})
        self.assertEqual(self.store.rows('SELECT SUM(failed) AS n FROM app_meter_hour'), [{'n': 0}],
                         'the service itself works')

    def test_a_practice_sync_counts_apart_and_is_no_news(self):
        with context.working_on(rehearsal=True):
            counting.called('sonarr', ok=False, status=503, ms=5, error='Down')
        counting.called('sonarr', ok=True, status=200, ms=10)
        self.save()
        self.assertEqual(self.store.rows('SELECT * FROM app_event'), [])
        for practice, calls, failed in ((None, 1, 0), (True, 1, 1), (False, 1, 0)):
            entry, = Report(self.store.rows, rehearsal=practice).trends()[
                'this_period']['calls_to_services']
            self.assertEqual((entry['calls'], entry['failed']), (calls, failed), practice)

    def test_the_report_has_percentiles_for_each_operation(self):
        for ms in range(1, 101):
            counting.called('sonarr', ok=True, status=200, ms=ms, operation='GET /a')
        counting.called('sonarr', ok=True, status=200, ms=9000, operation='GET /b')
        self.save()
        entry, = Report(self.store.rows).trends()['this_period']['calls_to_services']
        self.assertEqual([part['operation'] for part in entry['operations']], ['GET /b', 'GET /a'])
        self.assertAlmostEqual(entry['operations'][1]['p95_ms'], 95, delta=10)
        self.assertEqual((entry['calls'], entry['slowest_ms'], entry['slow']), (101, 9000, 1))

    def test_a_login_whose_time_is_not_known_adds_no_zero(self):
        counting.logged_in('copy', counting.ACCEPTED)
        counting.logged_in('session', counting.NO_CONNECTION, seconds=2)
        self.save()
        self.assertEqual(self.stats('login', 'took_ms'),
                         {('session', 'failed', 'no_answer'): (1, 2000)})
        logins = Report(self.store.rows).trends()['this_period']['logins_on_the_remote_server']
        self.assertEqual({row['name']: row['answers'] for row in logins},
                         {'session': {'no_connection': 1}, 'copy': {'accepted': 1}})
        took = {row['name']: row['p50_ms'] for row in logins}
        self.assertIsNone(took['copy'])
        self.assertAlmostEqual(took['session'], 2000, delta=200)

    def test_an_unknown_time_among_known_ones_is_not_counted_as_a_time(self):
        counting.logged_in('copy', counting.ACCEPTED)
        counting.logged_in('copy', counting.ACCEPTED, seconds=3)
        self.save()
        self.assertEqual(self.stats('login'), {('copy', 'ok', ''): (2, 0)})
        self.assertEqual(self.stats('login', 'took_ms'), {('copy', 'ok', ''): (1, 3000)})


class WhoAndWhenTests(Base):
    def test_every_run_of_a_quiet_job_is_counted(self):
        scheduler = SchedulerService.__new__(SchedulerService)
        job = Job('quiet', 'Quiet', 'x', interval=lambda: 5, run=dict)
        ok_before = None
        for number, ok in enumerate((True, True, False, False, True)):
            state = SimpleNamespace(next_run_at=105.0, last_run_at=100.0, last_ok=ok,
                                    last_finished_at=100.0 + number, last_result={
                                        'error': '' if ok else 'No answer'},
                                    consecutive_failures=0)
            scheduler._record(job, state, ok_before)
            ok_before = ok
        self.save()
        with self.db.get_connection() as conn:
            conn.execute("INSERT INTO scheduled_job (name, last_ok, updated_at) "
                         "VALUES ('quiet', 1, '')")
        entry = next(row for row in Report(self.store.rows).jobs() if row['job'] == 'quiet')
        self.assertEqual((entry['runs'], entry['failures'], entry['slowest_ms']), (5, 2, 4000))
        self.assertEqual(self.stats('job.finished', 'took_ms'), {
            ('quiet', 'ok', ''): (3, 5000), ('quiet', 'failed', 'no_answer'): (2, 5000)})
        self.assertEqual(len(self.store.rows('SELECT id FROM app_event')), 3, 'only the changes')

    def test_a_queued_copy_waits_from_when_it_joined(self):
        model = Transfer(self.db)

        def waits_since():
            return self.store.rows('SELECT queued_at FROM transfers')[0]['queued_at']

        with mock.patch('models.transfer._now', side_effect=['first', 'not used', 'again']):
            model.create({'transfer_id': 'copy_1', 'media_type': 'tvshows', 'folder_name': 'x',
                          'source_path': 'x', 'dest_path': 'x', 'operation_type': 'folder',
                          'status': 'queued'})
            self.assertEqual(waits_since(), 'first')
            model.update('copy_1', {'status': 'queued', 'queue_reason': 'slot'})
            self.assertEqual(waits_since(), 'first', 'another reason is no new wait')
            model.update('copy_1', {'status': 'running'})
            model.update('copy_1', {'status': 'queued'})
            self.assertEqual(waits_since(), 'again')

    def test_a_dropped_message_belongs_to_its_own_job(self):
        queue = Dispatcher(lambda item: None, maxsize=1)
        with mock.patch.object(queue, 'start'):
            for job, practice in (('old', True), ('new', False)):
                with context.working_on(job=job, rehearsal=practice):
                    queue.submit(SimpleNamespace(event=SimpleNamespace(key=f'about.{job}'),
                                                 scope=context.current()))
        self.save()
        row, = self.store.rows('SELECT job, rehearsal, facts FROM app_event')
        self.assertEqual((row['job'], row['rehearsal'], json.loads(row['facts'])['about']),
                         ('old', 1, 'about.old'))
        self.assertEqual(queue.pending, 1)

    def test_a_program_can_tell_a_rehearsal_from_the_line(self):
        for practice, test_mode, wanted in ((True, False, True), (False, True, True),
                                            (False, False, None)):
            line = logging.LogRecord('x', logging.INFO, __file__, 1, 'Copy', (), None)
            with context.working_on(job='copy_1', rehearsal=practice):
                Annotate().filter(line)
            said = json.loads(JsonFormatter('9.9.9', test_mode=test_mode).format(line))
            self.assertEqual(said.get('rehearsal'), wanted)

    def test_what_seerr_sends_is_written_by_kind_only(self):
        seerr._say_received(200, None, 'MEDIA_PENDING')
        seerr._say_received(200, None, 'SOMETHING_NEW')
        seerr._say_received(401, 'Wrong webhook password', '')
        self.save()
        rows = self.store.rows('SELECT service, facts FROM app_event ORDER BY id')
        self.assertEqual([(row['service'], json.loads(row['facts'])['event_type']) for row in rows],
                         [('seerr', 'MEDIA_PENDING'), ('seerr', 'other')],
                         'anyone can send a refused one, so it is only counted')
        self.assertEqual(self.stats('webhook.received'), {
            ('seerr · MEDIA_PENDING · 200', 'ok', ''): (1, 0),
            ('seerr · other · 200', 'ok', ''): (1, 0),
            ('seerr · 401', 'skipped', 'login_refused'): (1, 0)})


class ReportTests(Base):
    def test_totals_of_this_period_and_the_one_before(self):
        for days_ago, size in ((10, 1), (1, 200), (1, 400)):
            self.recorder.put(self.recorder.row(
                'files.step', 'x', service='file_manager', facts={'action': 'move', 'bytes': size},
                at=self.now - days_ago * 86400))
        self.save()
        entry = self.totals()[('files.step', 'move')]
        self.assertEqual((entry['times'], entry['times_before'], entry['outcomes'],
                          entry['sums']['bytes']['sum']), (2, 1, {'ok': 2}, 600))
        self.assertEqual(self.totals(version='9.9.8'), {})
        self.assertEqual(self.totals(rehearsal=True), {})

    def period(self):
        return Report(self.store.rows).trends()['this_period']

    def test_a_wait_that_is_not_known_is_not_zero(self):
        for waited, wanted in ((None, (None, None, 1)), (0, (0, 0, 1)), (40, (20, 40, 1))):
            telemetry.event(log, 'queue.promoted', 'Its turn', facts={'waited_seconds': waited})
            self.save()
            said = self.period()['waited_for_their_turn']
            self.assertEqual((said['middle_seconds'], said['longest_seconds'],
                              said['without_a_time']), wanted)

    def a_copy(self, *passes):
        for route, size, code in passes:
            telemetry.event(log, 'copy.pass', 'x', telemetry.OK if code == 0 else telemetry.SKIPPED,
                            reason=None if code == 0 else 'rsync exit 10',
                            facts={'route': route, 'bytes': size, 'exit_code': code})
        good = sum(size for _, size, code in passes if code == 0)
        broke = [size for _, size, code in passes if code != 0]
        telemetry.event(log, 'copy.ended', 'x', facts={
            'route': passes[-1][0], 'state': 'completed', 'good_pass_bytes': good,
            'failed_pass_bytes': sum(broke), 'bytes': None if broke else good,
            'passes': len(passes), 'failed_passes': len(broke)})

    def test_what_was_fetched_twice_is_not_called_brought(self):
        giga = 10 ** 9
        self.assertEqual(self.period()['copies']['gigabytes_brought'], 0)
        self.a_copy(('ssh', 8 * giga, 0), ('ssh', 2 * giga, 0))
        self.save()
        copies = self.period()['copies']
        self.assertEqual((copies['gigabytes'], copies['gigabytes_brought']), (10, 10))
        self.assertNotIn('broke off', as_text(Report(self.store.rows).build()))

        self.a_copy(('fast', 4 * giga, 10), ('ssh_fallback', 8 * giga, 0))
        self.save()
        copies = self.period()['copies']
        self.assertEqual((copies['gigabytes'], copies['gigabytes_in_failed_passes'],
                          copies['gigabytes_brought'], copies['without_an_exact_size']),
                         (18, 4, None, 1))
        self.assertEqual({route: (said['gigabytes'], said['gigabytes_in_failed_passes'])
                          for route, said in copies['by_route'].items()},
                         {'ssh': (10, 0), 'fast': (0, 4), 'ssh_fallback': (8, 0)})
        self.assertIn('copied: 18.0 GB (and 4.0 GB in runs that broke off, maybe the same)',
                      as_text(Report(self.store.rows).build()))
        for measure, wanted in (('bytes', 10), ('good_pass_bytes', 18), ('failed_pass_bytes', 4)):
            kept = self.stats('copy.ended', measure)
            self.assertEqual(sum(total for _, total in kept.values()), wanted * giga, measure)

        telemetry.event(log, 'copy.ended', 'x', facts={'route': 'ssh', 'state': 'completed',
                                                       'found_after_restart': True})
        self.save()
        self.assertEqual(self.period()['copies']['without_a_size'], 1)
        self.assertIn('18.0 GB, without 1 of unknown size', as_text(Report(self.store.rows).build()))

    def test_a_rounded_size_is_shown_and_not_called_exact(self):
        telemetry.event(log, 'copy.ended', 'x', facts={
            'route': 'ssh', 'state': 'completed', 'bytes': None, 'good_pass_bytes': 1_230_000_000,
            'failed_pass_bytes': 0, 'failed_passes': 0, 'only_rounded': True})
        self.save()
        copies = self.period()['copies']
        self.assertEqual((copies['gigabytes'], copies['gigabytes_brought'],
                          copies['without_an_exact_size'], copies['only_rounded'],
                          copies['without_a_size']), (1.2, None, 1, 1, 0))
        self.assertEqual(self.stats('copy.ended', 'bytes'), {})
        self.assertEqual(sum(total for _, total in self.stats('copy.ended', 'good_pass_bytes').values()),
                         1_230_000_000)

    def test_a_few_measured_calls_do_not_speak_for_all(self):
        counting.called('sonarr', ok=True, status=200, ms=10)
        self.save()

        def says():
            entry, = Report(self.store.rows).trends()['this_period']['calls_to_services']
            return entry['calls'], entry['average_ms'], entry['p95_ms']

        self.assertEqual(says(), (1, 10, 10))
        with self.db.get_connection() as conn:
            conn.execute("INSERT INTO app_meter_hour SELECT hour, '', kind, name, '', rehearsal, 99, "
                         "0, 0, 1980, 30, '{}', '{}', '{}' FROM app_meter_hour")
        calls, average, p95 = says()
        self.assertEqual((calls, average, p95), (100, 20, None))
        self.assertNotIn('95% within', as_text(Report(self.store.rows).build()))

    def test_a_service_that_is_only_called_is_not_silent(self):
        counting.called('tmdb', ok=True, status=200, ms=5)
        telemetry.event(log, 'app.started', 'Started')
        self.save()
        gaps = Report(self.store.rows).gaps()
        self.assertEqual(gaps['services_only_counted'], ['Integration: TMDB'])
        self.assertNotIn('Integration: TMDB', gaps['services_not_seen'])
        self.assertIn('Copy', gaps['services_not_seen'])

    def test_health_is_of_the_version_that_was_asked_for(self):
        at = datetime.now(timezone.utc)
        self.store.add_health(at - timedelta(minutes=1), {'app_memory_mb': 100}, '9.9.8')
        self.store.add_health(at, {'app_memory_mb': 300}, '9.9.9')
        for version, high in (('9.9.8', 100), ('9.9.9', 300), (None, 300)):
            health = Report(self.store.rows, version=version).health()
            self.assertEqual(health['numbers']['app_memory_mb']['high'], high)
            self.assertEqual(health['now']['app_memory_mb'], high)

    def test_requests_that_are_left_out_are_counted(self):
        for number in range(20):
            counting.requested('GET', f'/api/{"x" * (number + 1)}', 200, 5)
        self.save()
        period = Report(self.store.rows).trends()['this_period']
        self.assertEqual((len(period['requests_from_the_browser']), period['requests_left_out']),
                         (15, {'kinds': 5, 'requests': 5}))


if __name__ == '__main__':
    unittest.main()
