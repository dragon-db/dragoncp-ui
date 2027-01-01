#!/usr/bin/env python3
"""Who a log line comes from, which job it belongs to, and what it never shows."""

import ast
import json
import logging
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import telemetry  # noqa: E402
from services.connectors import registry  # noqa: E402
import services.connectors.adapters  # noqa: E402,F401 - registers every integration
from telemetry import context, services as catalogue  # noqa: E402
from telemetry.lines import Annotate, JsonFormatter, TextFormatter  # noqa: E402
from telemetry.redact import clean_facts, clean_text  # noqa: E402

FOLDERS = ('models', 'routes', 'services', 'telemetry')
SOURCES = [path for path in ROOT.glob('*.py') if path.name != 'start.py'] + [
    path for folder in FOLDERS for path in (ROOT / folder).rglob('*.py')]

#: Loops that serve many runs. They open a scope for each run themselves.
LOOPS = {
    'services/connectors/dispatch.py:self._run',
    'services/scheduler.py:self._loop',
    'telemetry/recorder.py:self._loop',
    'services/sync_engine/engine.py:self._loop',
    'websocket.py:cleanup_stale_connections',
}


def record(message='hello', *args, level=logging.INFO, path='app.py', name='dragoncp.x', **extra):
    made = logging.LogRecord(name, level, str(ROOT / path), 12, message, args, extra.pop('exc', None))
    for key, value in extra.items():
        setattr(made, key, value)
    Annotate().filter(made)
    return made


def as_json(made):
    return json.loads(JsonFormatter('9.9.9').format(made))


class ServiceTests(unittest.TestCase):
    def test_every_file_has_a_service_or_is_named_as_shared(self):
        missing = [str(path.relative_to(ROOT)) for path in SOURCES
                   if path.name != '__init__.py'
                   and not catalogue.knows_file(path.relative_to(ROOT).as_posix())]
        self.assertEqual(sorted(missing), [], 'Give these files a line in telemetry/services.py')

    def test_the_list_names_only_files_and_services_that_exist(self):
        for path, service in catalogue._FILES.items():
            self.assertTrue((ROOT / path).exists(), path)
            self.assertTrue(service is None or service in catalogue.SERVICES, service)

    def test_every_integration_has_its_own_tag(self):
        for connector_id in registry.known_ids():
            with self.subTest(connector_id):
                name = registry.get_class(connector_id).display_name
                self.assertEqual(catalogue.get(connector_id).tag, f'Integration: {name}')

    def test_a_line_is_tagged_by_the_file_it_was_written_in(self):
        self.assertEqual(record(path='services/queue_manager.py').dcp['service'], 'queue')
        self.assertEqual(record(path='services/backup_engine/swap.py').dcp['service'], 'backup')

    def test_a_shared_file_speaks_for_whoever_uses_it(self):
        with telemetry.working_on(service='radarr'):
            made = record(path='services/connectors/adapters/_arr.py')
            self.assertEqual(made.dcp['service'], 'radarr')
            # A file of its own keeps its own name.
            self.assertEqual(record(path='services/queue_manager.py').dcp['service'], 'queue')
        self.assertEqual(record(path='services/connectors/transport.py').dcp['service'], 'app')

    def test_a_picture_that_does_not_come_is_the_services_fault(self):
        from services.connectors import transport
        for ask in (transport.fetch_bytes, transport.fetch_download):
            with mock.patch.object(transport, '_ask', side_effect=OSError('gone')), \
                    mock.patch.object(transport.requests, 'get', side_effect=OSError('gone')), \
                    mock.patch.object(transport, '_count', side_effect=lambda *_, **__: heard.append(
                        context.current().service)):
                heard = []
                ask('http://192.0.2.7/x', service='jellyfin')
                self.assertEqual(heard, ['jellyfin'])

    def test_a_library_is_known_by_its_logger(self):
        made = record(name='paramiko.transport', path='../elsewhere/transport.py')
        self.assertEqual(made.dcp['service'], 'remote_login')
        self.assertEqual(as_json(made)['source'], 'paramiko.transport')


class ScopeTests(unittest.TestCase):
    def test_a_job_inside_a_job_keeps_the_first_as_its_trace(self):
        with telemetry.working_on(job='run_1'):
            with telemetry.working_on(job='copy_1'):
                self.assertEqual(context.current(), context.Scope(None, 'copy_1', 'run_1'))
            self.assertEqual(context.current().job, 'run_1')
        self.assertEqual(context.current(), context.Scope())

    def test_a_thread_goes_on_with_the_job(self):
        seen = []
        with telemetry.working_on(job='run_1'):
            thread = threading.Thread(target=telemetry.carry(
                lambda: seen.append(context.current().job)))
        thread.start()
        thread.join()
        self.assertEqual(seen, ['run_1'])

    def test_a_pool_worker_forgets_the_job_afterwards(self):
        with ThreadPoolExecutor(max_workers=1) as pool:
            with telemetry.working_on(job='run_1'):
                first = pool.submit(telemetry.carry(lambda: context.current().job))
            second = pool.submit(lambda: context.current().job)
        self.assertEqual((first.result(), second.result()), ('run_1', None))

    def test_no_thread_timer_or_pool_starts_without_the_scope(self):
        """Bare threads lose the job, and their lines belong to nobody."""
        bare = []
        for path in SOURCES:
            name = path.relative_to(ROOT).as_posix()
            text = path.read_text(encoding='utf-8')
            for node in ast.walk(ast.parse(text)):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                call, owner = node.func.attr, ast.unparse(node.func.value)
                if call in ('Thread', 'Timer') and owner == 'threading':
                    targets = [one.value for one in node.keywords if one.arg == 'target'] \
                        or node.args[1:2]
                elif call in ('submit', 'map') and ('pool' in owner or 'executor' in owner):
                    targets = node.args[:1]
                else:
                    continue
                for target in targets:
                    said = ast.unparse(target)
                    if not said.startswith(('carry(', 'afresh(')) and f'{name}:{said}' not in LOOPS:
                        bare.append(f'{name}:{node.lineno} {said}')
        self.assertEqual(bare, [], 'Hand the target over with telemetry.carry(...) or afresh(...)')


class LineTests(unittest.TestCase):
    def test_a_person_reads_the_tag_and_the_job(self):
        made = record('No answer after %s s', 10, level=logging.WARNING, service='sonarr',
                      job='run_1')
        text = TextFormatter().format(made)
        self.assertIn('| WARNING  | Integration: Sonarr | run_1 | No answer after 10 s', text)

    def test_a_program_reads_every_fact(self):
        made = record('Copy ended', path='services/transfer_service.py', event='copy.ended',
                      outcome='failed', reason='exit 23', facts={'bytes': 5, 'route': 'ssh'})
        entry = as_json(made)
        self.assertEqual((entry['service'], entry['event'], entry['outcome'], entry['reason']),
                         ('copy', 'copy.ended', 'failed', 'exit 23'))
        self.assertEqual(entry['facts'], {'bytes': 5, 'route': 'ssh'})
        self.assertEqual(entry['version'], '9.9.9')
        self.assertEqual(entry['source'], 'services/transfer_service.py:12')
        self.assertRegex(entry['at'], r'[+-]\d\d:\d\d$')
        self.assertNotIn('job', entry)

    def test_a_warning_names_the_error_being_handled(self):
        try:
            raise ValueError('broken')
        except ValueError:
            made = record('Could not read it', level=logging.WARNING)
        self.assertEqual(as_json(made)['error']['type'], 'ValueError')
        self.assertIn('broken', as_json(made)['error']['trace'])
        # A person gets one line; the whole error is in the other file.
        self.assertNotIn('Traceback', TextFormatter().format(made))

    def test_a_badly_written_line_does_not_stop_the_work(self):
        self.assertIn('%d files', record('%d files', 'many').getMessage())

    def test_a_line_that_cannot_be_put_into_words_raises_nothing(self):
        class Broken:
            def __str__(self):
                raise RuntimeError('no words')
            __repr__ = __str__
        self.assertIn('could not be written', record(Broken()).getMessage())

    def test_a_name_that_is_not_utf8_does_not_cost_the_line(self):
        made = record('Read \udcff.mkv')
        TextFormatter().format(made).encode('utf-8')
        JsonFormatter().format(made).encode('utf-8')


class HiddenTests(unittest.TestCase):
    def test_a_secret_in_the_facts_is_hidden_by_its_name(self):
        said = clean_facts({'api_key': 'hunter2', 'inner': [{'Password': 'hunter2'}],
                            'note': 'token=hunter2', 'has_token': True, 'size': 3})
        self.assertNotIn('hunter2', json.dumps(said))
        self.assertEqual((said['size'], said['has_token']), (3, True))

    def test_a_secret_in_the_middle_of_an_error_is_hidden(self):
        self.assertNotIn('hunter2', clean_text('line one\npassword: hunter2 x\nline three'))
        for said in ('Sent Basic dXNlcjpodW50ZXIy', 'https://someone:hunter2@sonarr.example:8989/api',
                     'BASIC dXNlcjpodW50ZXIy', 'https://someone:p@hunter2@sonarr.example/api',
                     'Sent Basic bmljazpvbmlvbg==', 'Sent Basic bmljazppcmlz'):
            self.assertNotRegex(clean_text(said), 'hunter2|dXNl|bmlj')
        self.assertEqual(clean_text('The basic settings of http://sonarr.example/a@b'),
                         'The basic settings of http://sonarr.example/a@b')
        for odd in ('a.' * 25_000, 'token' * 10_000, 'http://a:' * 5_000, 'Basic ' * 8_000):
            began = time.monotonic()
            clean_text(odd)
            self.assertLess(time.monotonic() - began, 1, odd[:9])
        self.assertIn('line three', clean_text('line one\npassword: hunter2 x\nline three'))

    def test_facts_that_hold_themselves_end(self):
        loop = {}
        loop['again'] = loop
        json.dumps(clean_facts(loop))


class SourceTests(unittest.TestCase):
    def test_nothing_prints(self):
        """A printed line has no level and no service: only a guess from its words."""
        printed = [f'{path.relative_to(ROOT)}:{node.lineno}' for path in SOURCES
                   for node in ast.walk(ast.parse(path.read_text(encoding='utf-8')))
                   if isinstance(node, ast.Call) and getattr(node.func, 'id', '') == 'print']
        self.assertEqual(printed, [], 'Use the logger of the file')


if __name__ == '__main__':
    unittest.main()
