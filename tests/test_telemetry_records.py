"""Records, hourly totals, the health check, and how a start tells what came before."""

import ast
import logging
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import telemetry
from models.database import DatabaseManager
from models.telemetry import EVENT_DAYS, TelemetryStore
from telemetry import context, recorder, run_life
from telemetry.events import KINDS
from telemetry.health import HealthWatch
from telemetry.meters import Meters, requested
from telemetry.recorder import Recorder

log = logging.getLogger('dragoncp.test')
ROOT = Path(__file__).resolve().parent.parent


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / 'app.db')
        self.store = TelemetryStore(DatabaseManager(self.path))
        self.clock = Clock()
        self.meters = Meters(self.clock)
        self.recorder = Recorder(self.store, '9.9.9', meters=self.meters, clock=self.clock)
        recorder.configure(self.recorder)
        self.addCleanup(recorder.configure, None)
        quiet = mock.patch.dict('os.environ', {'TEST_MODE': '0'})
        quiet.start()
        self.addCleanup(quiet.stop)

    def rows(self, table='app_event', order='rowid'):
        return self.store.rows(f'SELECT * FROM {table} ORDER BY {order}')


class RecordTests(Base):
    def test_a_record_is_saved_with_its_job_and_counted(self):
        with telemetry.working_on(job='run_1'):
            telemetry.event(log, 'job.finished', 'Scan: 2 found', facts={'found': 2})
        telemetry.event(log, 'job.finished', 'Scan failed', telemetry.FAILED, reason='No answer')
        self.recorder.flush()
        first, second = self.rows()
        self.assertEqual((first['job'], first['trace'], first['facts'], first['version']),
                         ('run_1', 'run_1', '{"found": 2}', '9.9.9'))
        self.assertEqual((second['outcome'], second['reason']), ('failed', 'No answer'))
        self.assertEqual([(r['outcome'], r['n']) for r in self.rows('app_event_day', 'outcome')],
                         [('failed', 1), ('ok', 1)])

    def test_a_badly_written_record_costs_the_caller_nothing(self):
        with self.assertLogs(log, 'ERROR'):
            telemetry.event(log, 'no.such.name', 'x')
        with self.assertLogs(log, 'ERROR'):
            telemetry.event(log, 'job.finished', 'x', telemetry.FAILED)
        self.recorder.flush()
        self.assertEqual(self.rows(), [])

    def test_a_locked_database_loses_nothing_and_stops_nobody(self):
        telemetry.event(log, 'job.finished', 'one')
        with mock.patch.object(self.store, 'add', side_effect=sqlite3.OperationalError('locked')):
            self.assertFalse(self.recorder.flush())
            self.assertFalse(self.recorder.flush())
        telemetry.event(log, 'job.finished', 'two')
        self.assertTrue(self.recorder.flush())
        self.assertEqual([r['message'] for r in self.rows()], ['one', 'two'])
        self.assertEqual(self.rows('app_event_day')[0]['n'], 2)

    def test_what_does_not_fit_is_counted_and_said(self):
        small = Recorder(self.store, '9.9.9', clock=self.clock, queue_size=2)
        recorder.configure(small)
        for number in range(5):
            telemetry.event(log, 'job.finished', str(number))
        small.flush()
        self.assertEqual([r['event'] for r in self.rows()],
                         ['job.finished', 'job.finished', 'records.lost'])
        self.assertIn('"records": 3', self.rows()[-1]['facts'])

    def test_a_secret_is_not_saved(self):
        telemetry.event(log, 'job.finished', 'asked with apikey=abcdef123456',
                        facts={'password': 'hunter2'})
        self.recorder.flush()
        self.assertNotIn('abcdef123456', str(self.rows()))
        self.assertNotIn('hunter2', str(self.rows()))

    def test_long_facts_are_cut_whole(self):
        telemetry.event(log, 'job.finished', 'x', facts={'files': ['a' * 100] * 100, 'n': 1})
        self.recorder.flush()
        self.assertEqual(self.rows()[0]['facts'], '{"files_count": 100, "n": 1}')

    def test_a_practice_sync_is_counted_apart(self):
        telemetry.tally('transfer.started', 'sync', telemetry.OK)
        with telemetry.working_on(rehearsal=True):
            telemetry.tally('transfer.started', 'sync', telemetry.OK)
        self.recorder.flush()
        self.assertEqual([(r['rehearsal'], r['n']) for r in self.rows('app_event_day', 'rehearsal')],
                         [(0, 1), (1, 1)])
        self.assertEqual(self.rows(), [], 'its details are kept with the sync')

    def test_cleaning_keeps_the_daily_totals(self):
        telemetry.event(log, 'job.finished', 'old')
        self.recorder.flush()
        later = datetime.fromtimestamp(self.clock.now, timezone.utc) + timedelta(days=EVENT_DAYS + 1)
        self.assertEqual(self.store.clean(later)['app_event'], 1)
        self.assertEqual(self.rows(), [])
        self.assertEqual(len(self.rows('app_event_day')), 1)

    def test_the_writer_saves_by_itself_and_at_the_stop(self):
        with mock.patch('telemetry.recorder.GATHER_SECONDS', 0.01):
            self.recorder.start()
            telemetry.event(log, 'job.finished', 'one')
            self.recorder.stop()
        self.assertEqual(len(self.rows()), 1)


class MeterTests(Base):
    def call(self, ok=True, status=200, ms=10, error=None):
        return self.meters.called('sonarr', ok=ok, status=status, ms=ms, error=error)

    def test_calls_are_added_up_per_hour(self):
        self.call()
        self.call(ms=6000)
        self.recorder.save_totals()
        self.call(ok=False, status=404)
        self.recorder.save_totals()
        row, = self.rows('app_meter_hour')
        self.assertEqual((row['calls'], row['failed'], row['slow'], row['max_ms'], row['answers']),
                         (3, 0, 1, 6000, '{"200": 2, "404": 1}'))

    def test_down_and_back_are_two_records_however_often_it_is_asked(self):
        for _ in range(3):
            self.call(ok=False, status=None, error='No answer')
        self.assertEqual(self.meters.not_answering(), ['sonarr'])
        self.clock.now += 90
        self.call()
        self.recorder.flush()
        down, back = self.rows()
        self.assertEqual((down['event'], down['service'], down['reason']),
                         ('integration.failed', 'sonarr', 'No answer'))
        self.assertEqual(back['event'], 'integration.recovered')
        self.assertIn('"down_seconds": 90', back['facts'])
        self.assertIn('"failed_calls": 3', back['facts'])

    def test_totals_that_could_not_be_saved_are_kept(self):
        self.call()
        with mock.patch.object(self.store, 'add_meters', side_effect=sqlite3.OperationalError('x')):
            self.recorder.save_totals()
        self.call()
        self.recorder.save_totals()
        self.assertEqual(self.rows('app_meter_hour')[0]['calls'], 2)

    def test_a_stop_waits_for_totals_that_are_being_saved(self):
        self.meters.called('sonarr', ok=True, status=200, ms=5, error=None)
        inside, go_on = threading.Event(), threading.Event()

        def locked(_rows):
            inside.set()
            go_on.wait(5)
            raise sqlite3.OperationalError('database is locked')
        with mock.patch.object(self.store, 'add_meters', locked):
            saving = threading.Thread(target=self.recorder.save_totals)
            saving.start()
            inside.wait(5)
        stopping = threading.Thread(target=self.recorder.stop)
        stopping.start()
        go_on.set()
        saving.join(5)
        stopping.join(5)
        self.assertEqual(self.rows('app_meter_hour')[0]['calls'], 1)

    def test_an_ordinary_page_request_gets_no_line(self):
        with mock.patch('telemetry.meters.meters', self.meters):
            with self.assertNoLogs('telemetry.meters', 'INFO'):
                requested('GET', '/api/transfers', 200, 20)
            with self.assertLogs('telemetry.meters', 'INFO'):
                requested('POST', '/api/transfers', 200, 20)
            with self.assertLogs('telemetry.meters', 'INFO'):
                requested('GET', '/api/transfers', 200, 1500)
            with self.assertLogs('telemetry.meters', 'ERROR'):
                requested('GET', '/api/transfers', 500, 20)


class HealthTests(Base):
    def watch(self, **more):
        return HealthWatch(self.store, self.recorder, db_path=self.path, **more)

    def test_a_reading_is_saved_with_the_days_low_and_high(self):
        numbers = iter([3, 5])
        watch = self.watch(copies=lambda: {'copies_running': next(numbers)})
        watch.run()
        with mock.patch('telemetry.health.datetime') as moment:
            moment.now.return_value = datetime.now(timezone.utc) + timedelta(milliseconds=5)
            watch.run()
        row, = [r for r in self.rows('app_health_day') if r['name'] == 'copies_running']
        self.assertEqual((row['low'], row['high'], row['readings']), (3, 5, 2))
        self.assertGreater(watch.read.__self__.store.rows(
            "SELECT high FROM app_health_day WHERE name = 'app_memory_mb'")[0]['high'], 1)

    def test_a_number_that_cannot_be_read_costs_only_itself(self):
        def broken():
            raise OSError('gone')
        numbers = self.watch(copies=broken).read()
        self.assertNotIn('copies_running', numbers)
        self.assertIn('app_memory_mb', numbers)

    def test_a_start_tells_a_crash_from_a_stop(self):
        def start():
            self.watch().started('9.9.9')
            self.recorder.flush()
            return [r['event'] for r in self.rows()]
        self.assertEqual(start(), ['app.started'], 'the first start ever')
        self.assertEqual(start()[1:], ['app.crashed', 'app.started'])
        telemetry.event(log, 'app.stopped', 'stopped')
        self.recorder.flush()
        self.assertEqual(start()[3:], ['app.stopped', 'app.started'])

    def test_a_stop_because_it_was_stuck_is_neither_clean_nor_a_crash(self):
        self.watch().started('9.9.9')
        telemetry.event(log, 'app.stopped', 'stopped', telemetry.FAILED, reason='No answer')
        self.recorder.flush()
        self.watch().started('9.9.9')
        self.recorder.flush()
        self.assertEqual([r['event'] for r in self.rows()],
                         ['app.started', 'app.stopped', 'app.started'])
        self.assertIn('"stopped_cleanly": false', self.rows()[-1]['facts'])

    def test_cleaning_keeps_the_last_start(self):
        self.watch().started('9.9.9')
        self.recorder.flush()
        self.store.clean(datetime.now(timezone.utc) + timedelta(days=9999))
        self.watch().started('9.9.9')
        self.recorder.flush()
        self.assertEqual([r['event'] for r in self.rows()],
                         ['app.started', 'app.crashed', 'app.started'])

    def test_the_stop_is_written_once(self):
        with mock.patch.multiple(run_life, _recorder=self.recorder, _version='9.9.9',
                                 _once=run_life.threading.Lock()):
            run_life.stopping('Asked to stop')
            run_life.stopping()
        self.assertEqual([r['event'] for r in self.rows()], ['app.stopped'])


class CatalogueTests(unittest.TestCase):
    def test_each_name_has_a_known_service_and_a_sentence(self):
        from telemetry.services import SERVICES
        for kind in KINDS.values():
            self.assertIn(kind.service, SERVICES, kind.name)
            self.assertRegex(kind.name, r'^[a-z_]+\.[a-z_]+$')
            self.assertTrue(kind.about)


class EveryNameTests(unittest.TestCase):
    """A misspelt name would only show on a running server, as a line that is not counted."""

    def test_names_in_the_code_are_in_the_list_and_the_other_way_round(self):
        used, unknown = set(), []
        for path in [*ROOT.glob('*.py'), *(p for folder in ('models', 'routes', 'services', 'telemetry')
                                        for p in (ROOT / folder).rglob('*.py'))]:
            if path.name == 'events.py' and path.parent.name == 'telemetry':
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Constant) and node.value in KINDS:
                    used.add(node.value)
                if isinstance(node, ast.Call) and len(node.args) > 1 \
                        and ast.unparse(node.func).rpartition('.')[2] in (
                            'event', 'job_step', 'job_ended') and ast.unparse(
                                node.args[0]) in ('log', 'logger'):
                    unknown += [f'{path.name}:{node.lineno} {name}'
                                for name in _strings(node.args[1]) if name not in KINDS]
        self.assertEqual(unknown, [])
        self.assertEqual(sorted(set(KINDS) - used), [], 'nothing writes these')


def _strings(node):
    if isinstance(node, ast.IfExp):
        return _strings(node.body) + _strings(node.orelse)
    return [node.value] if isinstance(node, ast.Constant) else []


class ScopeTests(unittest.TestCase):
    def test_a_job_of_its_own_starts_with_nothing(self):
        with telemetry.working_on(job='run_1'):
            self.assertEqual(telemetry.afresh(context.current)(), context.Scope())
            self.assertEqual(telemetry.carry(context.current)().job, 'run_1')


if __name__ == '__main__':
    unittest.main()
