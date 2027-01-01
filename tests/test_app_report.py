"""Reading the log back, the story of one job, the report, and what a page reports."""

import json
import logging
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from flask import Flask

import auth
import telemetry
from models.backup_run import BackupRunStore
from models.database import DatabaseManager
from models.sync_run import SyncRunStore
from models.telemetry import TelemetryStore
from routes.logs import logs_bp
from telemetry import browser, chain, log_files, recorder
from telemetry.lines import Annotate, JsonFormatter
from telemetry.meters import Meters
from telemetry.names import Hider
from telemetry.recorder import Recorder
from telemetry.report import Report, as_text, reader

log = logging.getLogger('dragoncp.test')

SHOW = 'Example Show'
FILM = 'Alpha - Bravo, Charlie of the Delta'


def line(message, level='INFO', service='sync', minutes_ago=0, **more):
    at = (datetime.now().astimezone() - timedelta(minutes=minutes_ago)).isoformat(
        timespec='milliseconds')
    return json.dumps({'at': at, 'level': level, 'service': service, 'message': message, **more},
                      ensure_ascii=False)


class LogFileTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'app.jsonl'

    def write(self, *lines, name=''):
        Path(f'{self.path}{name}').write_text('\n'.join(lines) + '\n', encoding='utf-8')

    def said(self, **asked):
        return [entry['message'] for entry in log_files.read(self.path, **asked).entries]

    def test_levels_services_jobs_and_words(self):
        self.write(line('one'), line('two', 'ERROR', 'sonarr', job='run_1'),
                   line('three', 'WARNING', trace='run_1', reason='Too late'),
                   line('four "level": "ERROR"'))
        self.assertEqual(self.said(level='ERROR'), ['two'])
        self.assertEqual(self.said(level='WARNING'), ['two', 'three'])
        self.assertEqual(self.said(level='INFO'), ['one', 'four "level": "ERROR"'])
        self.assertEqual(self.said(level='ALL', service='sonarr'), ['two'])
        self.assertEqual(self.said(level='ALL', job='run_1'), ['two', 'three'])
        self.assertEqual(self.said(level='ALL', search='too LATE'), ['three'])
        self.assertEqual(self.said(level='ALL', search='integration: sonarr'), ['two'])

    def test_goes_on_in_the_older_file_and_says_where_it_stopped(self):
        self.write(line('old'), name='.1')
        self.write(line('new'))
        found = log_files.read(self.path, level='ALL')
        self.assertEqual([entry['message'] for entry in found.entries], ['old', 'new'])
        self.assertTrue(found.everything)
        self.assertFalse(log_files.read(self.path, level='ALL', limit=1).everything)
        self.assertFalse(log_files.read(self.path, level='ALL', most_bytes=10).everything)

    def test_the_log_is_cut_while_it_is_read(self):
        for name, said in (('.2', 'oldest'), ('.1', 'older'), ('', 'new')):
            self.write(line(said), name=name)
        lines = log_files._all_backwards(self.path)
        found = [next(lines)]
        for old, new in (('.1', '.2'), ('', '.1')):
            os.replace(f'{self.path}{old}', f'{self.path}{new}')
        found += lines
        self.assertEqual([json.loads(one)['message'] for one in found], ['new', 'older', 'oldest'])

    def test_a_part_that_is_gone_or_seen_twice(self):
        self.write(line('only'))
        gone = self.path.with_name('gone')
        with mock.patch.object(log_files, 'files', return_value=[self.path, self.path, gone]):
            self.assertEqual(self.said(level='ALL'), ['only'])

    def test_a_line_cut_by_a_kill_costs_only_itself(self):
        self.write(line('whole'), line('half')[:40])
        self.assertEqual(self.said(level='ALL'), ['whole'])

    def test_lines_longer_than_one_read(self):
        long = 'ü' * log_files._CHUNK
        self.write(line('first'), line(long), line('last'))
        self.assertEqual(self.said(level='ALL'), ['first', long, 'last'])

    def test_what_the_app_writes_can_be_read(self):
        record = log.makeRecord('dragoncp.x', logging.ERROR, __file__, 1, 'Broke', (), None,
                                extra={'service': 'copy', 'job': 'run_9'})
        Annotate().filter(record)
        self.write(JsonFormatter('9.9.9').format(record))
        entry = log_files.read(self.path, service='copy', job='run_9').entries[0]
        self.assertEqual((entry['tag'], entry['message']), ('Copy', 'Broke'))
        self.assertEqual(len(list(log_files.headers(self.path, '2000', 10 ** 6))), 1)


class HidingTests(unittest.TestCase):
    def setUp(self):
        self.hide = Hider([SHOW, FILM, 'You', 'Dune'], ['someone'])

    def test_nothing_private_is_left(self):
        for said in (
            f'{SHOW} could not be matched',
            f'Could not copy {FILM} now',
            "No such file: '/srv/media/Hidden Name/Season 01/a.mkv'",
            'Could not read /srv/media/Hidden Name/file.mkv: Permission denied',
            'http://hidden.example:8989/api?name=Hidden did not answer',
            'Could not reach hidden.example',
            '192.0.2.7 was refused, 2001:db8::7 too',
            'someone pressed Go now',
            'Hidden Name - S01E02 is not here',
            'Hidden Name.2024.1080p.mkv is locked',
            'The folder "Hidden Name" is busy',
            'mail to hidden@mail.example',
            'Queued: Waiting for "Bob\'s Hidden Name - Season 01" to complete',
            "Jellyfin did not start scanning 'Bob's Hidden Name': refused",
            'Could not approve the request for Hidden of the Name (2025) again',
            'Could not send Hidden.Name.2025.1080p.WEB-DL-GRP to a download client',
            'Could not hold Movies/Hidden Name/Season 01 for editing',
            'Could not connect to HIDDEN.EXAMPLE.NET: Connection refused',
            'Could not connect to Hidden.example: Connection refused',
            'Could not connect to Hidden.Example.Net: Connection refused',
            'Could not approve the request for Hidden - Part II (2025)',
            'Could not approve the request for Hidden & Name (2025)',
            'Could not approve the request for Hidden? (US) (2025)',
            'http://hidden.example/report.py did not answer',
        ):
            with self.subTest(said=said):
                left = self.hide.text(said)
                self.assertNotRegex(left, r'(?i)hidden|example|192\.|2001:|someone|bravo')
                self.assertIn('<', left)

    def test_an_ordinary_sentence_stays(self):
        for said in ('Did you press it? No answer after 10 s, trying again',
                     "The queue didn't start it and couldn't say why",
                     'Sonarr answered 503 at 14:02:11',
                     'Another run is in progress and/or waiting',
                     'sync.closed was not written to dragoncp.db by report.py',
                     "Couldn't read 'state' from the 'sync.closed' record",
                     'requests.exceptions.ConnectionError and sqlite3.OperationalError',
                     'Sonarr/Radarr sent nothing'):
            self.assertEqual(self.hide.text(said), said)

    def test_the_reason_beside_a_name_stays(self):
        for said, left in (
            ('Could not read /srv/media/Hidden Name/a.mkv because the disk is full',
             'Could not read <path> because the disk is full'),
            (f'Could not copy {FILM}: Permission denied', 'Could not copy <title>: Permission denied'),
            ('Waiting for "Hidden Name" to complete', 'Waiting for <name> to complete'),
            ('Could not send Hidden.Name.2025.1080p.WEB-DL-GRP to a download client',
             'Could not send <title> to a download client'),
        ):
            with self.subTest(said=said):
                self.assertEqual(self.hide.text(said), left)

    def test_a_very_long_text_is_cut_and_hides_what_the_cut_opens(self):
        left = self.hide.text('word ' * 198 + '"Hidden Name is busy"' + 'a.' * 50_000)
        self.assertLess(len(left), 1100)
        self.assertNotIn('Hidden', left)

    def test_a_page_that_is_not_a_route_is_hidden_too(self):
        self.assertEqual(self.hide.facts({'page': '/media/$type'}), {'page': '/media/$type'})
        self.assertEqual(self.hide.facts({'page': '/library/Hidden Name (2025)'}), {'page': '<path>'})

    def test_facts_keep_numbers_and_words_of_the_code(self):
        self.assertEqual(self.hide.facts({
            'files': 3, 'route': 'ssh', 'title': SHOW, 'path': '/srv/media/x', 'done': True,
            'exit_codes': [23, 0], 'said': 'free text', 'library': SHOW, 'empty': None,
            'request': 'GET /api/logs/<int:id>',
        }), {'files': 3, 'route': 'ssh', 'done': True, 'exit_codes': [23, 0],
             'library': '<title>', 'request': 'GET /api/logs/<int:id>'})


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.db = DatabaseManager(str(self.folder / 'app.db'))
        self.meters = Meters()
        self.recorder = Recorder(TelemetryStore(self.db), '9.9.9', meters=self.meters)
        recorder.configure(self.recorder)
        self.addCleanup(recorder.configure, None)
        quiet = mock.patch.dict('os.environ', {'TEST_MODE': '0'})
        quiet.start()
        self.addCleanup(quiet.stop)
        self.rows = reader(self.db.db_path)
        self.log_file = self.folder / 'app.jsonl'

    def a_sync(self, run_id='run_1', transfer='sync_1', state='completed', **more):
        SyncRunStore(self.db).create({
            'run_id': run_id, 'kind': 'manual', 'source': 'manual', 'media_type': 'tvshows',
            'state': state, 'title': SHOW, 'folder_name': SHOW, 'transfer_id': transfer, **more})


class ChainTests(Base):
    def test_any_id_of_a_chain_finds_all_of_it(self):
        self.a_sync()
        SyncRunStore(self.db).add_event('run_1', 'batch', 'Opened', event='batch.opened')
        telemetry.event(log, 'copy.started', 'rsync runs', job='sync_1', trace='run_1')
        telemetry.event(log, 'notification.sent', 'Told Discord', trace='run_1')
        telemetry.event(log, 'copy.started', 'Another copy', job='sync_2', trace='run_2')
        self.recorder.flush()
        for start in ('run_1', 'sync_1'):
            found = chain.chain(self.rows, start)
            self.assertEqual({entry['message'] for entry in found},
                             {'Opened', 'rsync runs', 'Told Discord'}, start)
            self.assertEqual([entry['at'][:19] for entry in found],
                             sorted(entry['at'][:19] for entry in found))
        self.assertEqual(chain.chain(self.rows, 'nothing'), [])

    def test_a_backup_that_knows_only_its_copy_leads_to_the_sync_and_its_other_backup(self):
        self.a_sync()
        SyncRunStore(self.db).add_event('run_1', 'batch', 'Opened', event='batch.opened')
        backups = BackupRunStore(self.db)
        for run_id, known in (('bkp_1', {'transfer_id': 'sync_1'}), ('bkp_2', {'sync_run_id': 'run_1'})):
            backups.create({'run_id': run_id, 'kind': 'replaced', 'state': 'done', **known})
            backups.add_event(run_id, 'request', 'request.received', 'ok', run_id)
        for start in ('bkp_1', 'bkp_2', 'run_1', 'sync_1'):
            self.assertEqual({entry['message'] for entry in chain.chain(self.rows, start)},
                             {'Opened', 'bkp_1', 'bkp_2'}, start)


class ReportTests(Base):
    def build(self, **asked):
        self.recorder.flush()
        self.recorder.save_totals()
        report = Report(self.rows, log_file=self.log_file, **asked).build()
        for name, part in report.items():
            self.assertFalse(isinstance(part, dict) and 'not_available' in part, name)
        return report

    def covered(self, report, name):
        return next(entry for entry in report['coverage'] if entry['event'] == name)

    def test_an_empty_database_gives_a_report(self):
        report = self.build()
        self.assertEqual(report['problems'], [])
        self.assertEqual(self.covered(report, 'copy.ended')['state'], 'never ran')
        self.assertIn('Nothing', as_text(report))
        self.assertTrue(report['gaps']['records_begin_after_the_period_began'])

    def test_the_same_failure_is_one_problem(self):
        for number in range(3):
            telemetry.event(log, 'copy.ended', 'The copy ended', telemetry.FAILED,
                            reason=f'{SHOW}: rsync stopped after {number} files',
                            job=f'sync_{number}', facts={'route': 'ssh', 'title': SHOW})
        self.a_sync()
        report = self.build()
        problem, = report['problems']
        self.assertEqual((problem['times'], problem['service'], problem['jobs']),
                         (3, 'Copy', ['sync_0', 'sync_1', 'sync_2']))
        self.assertEqual(problem['facts'], {'route': 'ssh'})
        self.assertNotIn(SHOW, json.dumps(report))
        self.assertIn(SHOW, json.dumps(self.build(names=True)))

    def test_a_failed_step_of_a_sync_is_a_problem_but_not_in_practice(self):
        store = SyncRunStore(self.db)
        for run_id, practice in (('run_1', 0), ('run_2', 1)):
            self.a_sync(run_id, None, is_simulation=practice)
            store.add_event(run_id, 'safety', 'The dry run failed', 'error', event='run.broken',
                            outcome='failed', reason='The dry run failed')
        problem, = self.build()['problems']
        self.assertEqual((problem['times'], problem['jobs']), (1, ['run_1']))

    def test_coverage_tells_ran_from_only_rehearsed(self):
        telemetry.event(log, 'copy.dry_run', 'Asked')
        telemetry.event(log, 'copy.started', 'Practice', rehearsal=True)
        telemetry.tally('batch.opened', 'sync', telemetry.OK)
        telemetry.tally('request.received', 'backup', telemetry.OK)
        report = self.build()
        self.assertEqual(self.covered(report, 'copy.dry_run')['ok'], 1)
        self.assertEqual(self.covered(report, 'batch.opened')['ok'], 1)
        practised = self.covered(report, 'copy.started')
        self.assertEqual((practised['state'], practised['only_rehearsed']), ('never ran', True))
        both = {entry['service']: entry['ok'] for entry in report['coverage']
                if entry['event'] == 'request.received'}
        self.assertEqual(both, {'Sync Engine': 0, 'Backup Engine': 1})
        self.assertFalse(self.covered(report, 'app.crashed')['expected'])

    def test_what_is_open_or_came_out_different(self):
        self.a_sync(state='held')
        for run, planned, copied, runs in (('run_7', 3, 2, 1), ('run_8', 3, 5, 1), ('run_9', 3, 2, 2)):
            for _ in range(runs):
                telemetry.event(log, 'copy.started', 'rsync runs', job=f'copy of {run}')
            telemetry.event(log, 'sync.closed', 'Sync ended', job=run, facts={
                'state': 'completed', 'videos_planned': planned, 'files_in_last_pass': copied,
                'transfer_id': f'copy of {run}'})
        # Begun before the period, or by the version before: only its second run is known.
        telemetry.event(log, 'copy.found_running', 'Still copying', job='copy of run_10')
        telemetry.event(log, 'sync.closed', 'Sync ended', job='run_10', facts={
            'state': 'completed', 'videos_planned': 3, 'files_in_last_pass': 1,
            'transfer_id': 'copy of run_10'})
        unfinished = self.build()['unfinished']
        self.assertEqual(unfinished['syncs_open'], [])
        self.assertEqual([row['id'] for row in unfinished['syncs_that_wait_for_a_person']], ['run_1'])
        self.assertEqual([row['id'] for row in unfinished['fewer_files_than_planned']], ['run_7'],
                         'subtitles are not planned, and a second run counts only its own files')

    def test_practice_is_not_unfinished_work(self):
        self.a_sync('run_1', state='checking')
        self.a_sync('run_2', state='checking', is_simulation=1)
        telemetry.event(log, 'copy.started', 'Practice', rehearsal=True)
        report = self.build()
        self.assertEqual([row['id'] for row in report['unfinished']['syncs_open']], ['run_1'])
        self.assertIn('Copy', report['gaps']['services_not_seen'])

    def test_only_one_version(self):
        self.a_sync('run_1', None)
        SyncRunStore(self.db).add_event('run_1', 'safety', 'Broke', 'error', event='run.broken',
                                        outcome='failed', reason='Broke')
        with self.db.get_connection() as conn:
            conn.execute("UPDATE sync_run_event SET created_at = ?",
                         ((datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),))
        self.assertEqual(len(self.build()['problems']), 1)
        telemetry.event(log, 'app.started', 'Started')
        self.log_file.write_text(line('Broke', 'ERROR', version='9.9.8') + '\n'
                                 + line('Too', 'ERROR', version='9.9.9') + '\n')
        SyncRunStore(self.db).add_event('run_1', 'safety', 'Broke', 'error', event='run.broken',
                                        outcome='failed', reason='Broke')
        # One failure from before the first start, and one of this version.
        for version, problems, said in (('9.9.8', 0, ['Broke']), ('9.9.9', 1, ['Too'])):
            report = self.build(version=version)
            self.assertEqual(sum(entry['times'] for entry in report['problems']), problems)
            self.assertEqual(report['log']['lines'], 1)
            self.assertEqual([group['message'] for group in report['log']['without_a_record']], said)
        self.assertIn('DragonCP', self.build(version='9.9.8')['gaps']['services_not_seen'])

    def test_a_failure_the_activity_page_repeats_is_one_problem(self):
        telemetry.event(log, 'downloads.item', 'Removing', telemetry.FAILED, reason='No', job='job_1')
        for job in ('job_1', None):
            telemetry.event(log, 'activity.recorded', 'x', telemetry.FAILED, job=job,
                            reason='Could not approve Hidden Name by hidden_person', facts={
                                'action': 'seerr.approve', 'detail': {'error': 'It is down'}})
        problems = self.build()['problems']
        self.assertEqual(sorted((entry['event'], entry['reason'], entry['times'])
                                for entry in problems),
                         [('activity.recorded', 'seerr.approve: It is down', 1),
                          ('downloads.item', 'No', 1)])

    def test_the_hour_a_period_begins_in_belongs_to_it(self):
        now = datetime(2026, 12, 31, 5, 20, tzinfo=timezone.utc)
        with self.db.get_connection() as conn:
            conn.executemany(
                'INSERT INTO app_meter_hour (hour, version, kind, name, operation, rehearsal, calls, '
                'failed, slow, total_ms, max_ms, answers, outcomes, spread) '
                "VALUES (?, '', 'call', 'sonarr', '', 0, ?, 0, 0, 1, 1, '{}', '{}', '{}')",
                [('2026-12-31T05:00:00+00:00', 5), ('2026-12-31T04:00:00+00:00', 4)])
        for minutes, this, before in ((15, 5, [4]), (20, 5, [4]), (80, 9, [])):
            trends = self.build(days=minutes / 1440, now=now)['trends']
            self.assertEqual(trends['this_period']['calls_to_services'][0]['calls'], this, minutes)
            self.assertEqual([row['calls'] for row in trends['period_before']['calls_to_services']],
                             before, minutes)

    def test_numbers_of_the_services(self):
        self.meters.called('sonarr', ok=True, status=200, ms=100, error=None)
        self.meters.called('sonarr', ok=False, status=503, ms=300, error='down')
        now = self.build()['trends']['this_period']['calls_to_services']
        self.assertEqual((now[0]['name'], now[0]['calls'], now[0]['failed_percent'],
                          now[0]['average_ms']), ('Integration: Sonarr', 2, 50.0, 200))

    def test_errors_of_the_log_that_have_no_record(self):
        self.log_file.write_text('\n'.join((
            line('Too old', 'ERROR', minutes_ago=60 * 24 * 9),
            line('Fine'), line('A record', 'ERROR', event='copy.ended'),
            line(f'{SHOW} is broken, 3 times', 'ERROR', job='run_1'),
            line(f'{SHOW} is broken, 4 times', 'ERROR', 'copy',
                 error={'type': 'OperationalError', 'trace': 'database is locked'}),
            line(f'{SHOW} is broken, 5 times', 'ERROR', job='run_1'))) + '\n', encoding='utf-8')
        self.a_sync()
        found = self.build()['log']
        self.assertEqual((found['lines'], found['database_was_locked']), (5, 1))
        self.assertEqual([(group['times'], group['message']) for group in found['without_a_record']],
                         [(2, '<title> is broken, 5 times'), (1, '<title> is broken, 4 times')])

    def test_reading_changes_nothing(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.rows('DELETE FROM app_event')


class RouteTests(Base):
    def setUp(self):
        super().setUp()
        app = Flask(__name__)
        app.config['DATABASE_PATH'] = self.db.db_path
        app.register_blueprint(logs_bp, url_prefix='/api')
        self.client = app.test_client()
        self.log_file.write_text(line('Broke', 'ERROR') + '\n')
        for patch in (mock.patch('routes.logs.get_records_file_path', return_value=self.log_file),
                      mock.patch.object(auth, 'get_token_from_request', return_value='x'),
                      mock.patch.object(auth, 'validate_token', return_value={'sub': 'someone'}),
                      mock.patch.object(auth, 'resolve_identity', return_value=(
                          {'username': 'someone', 'account_id': 1}, auth.REASON_OK)),
                      mock.patch.object(browser, '_lately', browser.deque(maxlen=20))):
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_log_the_chain_and_the_report(self):
        said = self.client.get('/api/logs').get_json()
        self.assertEqual([entry['message'] for entry in said['entries']], ['Broke'])
        self.assertTrue(any(service['tag'] == 'Integration: Sonarr' for service in said['services']))
        self.assertEqual(self.client.get('/api/logs/chain?id=run_1').get_json()['entries'], [])
        self.assertEqual(self.client.get('/api/logs/chain').status_code, 400)
        self.assertIn('coverage', self.client.get('/api/logs/report?days=x').get_json()['report'])
        self.assertIn('HEALTH', self.client.get('/api/logs/report?format=text').get_data(True))

    def test_a_page_reports_an_error(self):
        sent = {'kind': 'screen', 'message': 'x' * 900, 'stack': 'y' * 5000, 'page': '/media/$type',
                'version': '9.9.9', 'width': 390, 'browser': 'Some browser'}
        self.assertTrue(self.client.post('/api/browser-errors', json=sent).get_json()['saved'])
        self.recorder.flush()
        row, = self.rows("SELECT * FROM app_event WHERE event = 'browser.error'")
        facts = json.loads(row['facts'])
        self.assertEqual((len(row['reason']), len(facts['stack']), facts['page'], row['service']),
                         (300, 2000, '/media/$type', 'web'))

    def test_too_much_from_a_page_is_refused_or_only_counted(self):
        self.assertEqual(self.client.post('/api/browser-errors', json={'stack': 'x' * 9000}).status_code, 413)
        self.assertEqual(self.client.post('/api/browser-errors', json=[1]).status_code, 400)
        for _ in range(browser.PER_MINUTE + 5):
            self.client.post('/api/browser-errors', json={'message': 'again'})
        self.recorder.flush()
        self.assertEqual(self.rows('SELECT COUNT(*) AS n FROM app_event')[0]['n'], browser.PER_MINUTE)
        self.assertEqual(self.rows('SELECT SUM(n) AS n FROM app_event_day')[0]['n'],
                         browser.PER_MINUTE + 5)

    def test_every_address_needs_a_sign_in(self):
        mock.patch.stopall()
        with mock.patch.object(auth, 'get_token_from_request', return_value=None):
            for address in ('/api/logs', '/api/logs/chain?id=x', '/api/logs/report',
                            '/api/logs/download'):
                self.assertEqual(self.client.get(address).status_code, 401, address)
            self.assertEqual(self.client.post('/api/browser-errors', json={}).status_code, 401)


if __name__ == '__main__':
    unittest.main()
