#!/usr/bin/env python3
"""
One time layer: one reader, one wire format, one way to print a time.

The database holds times in four shapes, sometimes in one column, and the app
used to guess which one it was looking at in a dozen places. A UTC time with no
zone was shown 5 h 30 min in the past; text built on the server was 24-hour.

These tests pin `timeutil`:

* every stored shape reads as the same moment, whatever zone the server is in;
* everything `/api` and Socket.IO send has its zone marked;
* a time a person reads is IST, 12-hour (the same outputs
  `frontend/src/lib/time.test.ts` pins for the React half);
* nothing outside the layer formats a clock time or guesses a zone.
"""

import json
import os
import re
import subprocess
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import timeutil  # noqa: E402

# 2026-10-06 13:01:05 UTC = 6:31:05 PM IST.
MOMENT = datetime(2026, 10, 6, 13, 1, 5, tzinfo=timezone.utc)


class _ServerZone:
    """Run a block with the server's local zone set to something else."""

    def __init__(self, zone):
        self.zone = zone

    def __enter__(self):
        self.before = os.environ.get('TZ')
        os.environ['TZ'] = self.zone
        time.tzset()

    def __exit__(self, *exc):
        if self.before is None:
            os.environ.pop('TZ', None)
        else:
            os.environ['TZ'] = self.before
        time.tzset()


class ReadingTests(unittest.TestCase):
    def test_zoned_and_epoch_shapes_read_the_same_in_any_server_zone(self):
        shapes = {
            'B UTC, no zone': '2026-10-06 13:01:05',
            'C UTC, Z': '2026-10-06T13:01:05Z',
            'C UTC, offset': '2026-10-06T13:01:05+00:00',
            'C other offset': '2026-10-06T09:01:05-04:00',
            'D epoch seconds': MOMENT.timestamp(),
            'D epoch milliseconds': MOMENT.timestamp() * 1000,
            'D epoch text': str(MOMENT.timestamp()),
            'aware datetime': MOMENT,
        }
        for zone in ('UTC', 'Asia/Kolkata', 'America/New_York'):
            with _ServerZone(zone):
                for name, value in shapes.items():
                    with self.subTest(zone=zone, shape=name):
                        self.assertEqual(timeutil.parse(value), MOMENT)

    def test_a_zoneless_T_value_is_server_local_time(self):
        """Shape A: written by `datetime.now().isoformat()`."""
        cases = {
            'Asia/Kolkata': '2026-10-06T18:31:05',
            'UTC': '2026-10-06T13:01:05',
            'America/New_York': '2026-10-06T09:01:05',
        }
        for zone, text in cases.items():
            with _ServerZone(zone), self.subTest(zone=zone):
                self.assertEqual(timeutil.parse(text), MOMENT)
                self.assertEqual(timeutil.parse(datetime.fromisoformat(text)), MOMENT)

    def test_a_zoneless_space_value_is_utc(self):
        """Shape B: written by SQLite's CURRENT_TIMESTAMP."""
        with _ServerZone('America/New_York'):
            self.assertEqual(timeutil.parse('2026-10-06 13:01:05'), MOMENT)

    def test_assume_settles_a_zoneless_value_by_hand(self):
        with _ServerZone('Asia/Kolkata'):
            self.assertEqual(timeutil.parse('2026-10-06T13:01:05', assume='utc'), MOMENT)
            self.assertEqual(timeutil.parse('2026-10-06 18:31:05', assume='local'), MOMENT)
            # A value that carries its zone is never overridden.
            self.assertEqual(timeutil.parse('2026-10-06T13:01:05Z', assume='local'), MOMENT)

    def test_one_row_with_two_shapes_is_one_moment(self):
        """The real case: `created_at` (B) beside `start_time` (A)."""
        with _ServerZone('Asia/Kolkata'):
            created = timeutil.parse('2026-10-06 13:01:00')
            started = timeutil.parse('2026-10-06T18:31:00')
        self.assertEqual(created, started)

    def test_fractions_survive(self):
        self.assertEqual(timeutil.parse('2026-10-06T13:01:05.250Z'),
                         MOMENT + timedelta(milliseconds=250))

    def test_nothing_and_nonsense_read_as_none(self):
        for value in (None, '', '   ', 'not a time', True, False, 'yesterday'):
            with self.subTest(value=value):
                self.assertIsNone(timeutil.parse(value))
                self.assertIsNone(timeutil.to_wire(value))
                self.assertEqual(timeutil.clock(value), '')
                self.assertEqual(timeutil.ago(value), '')

    def test_epoch_is_seconds(self):
        self.assertEqual(timeutil.epoch('2026-10-06T13:01:05Z'), MOMENT.timestamp())
        self.assertIsNone(timeutil.epoch('nope'))


class WireTests(unittest.TestCase):
    def test_to_wire_is_utc_with_a_z(self):
        with _ServerZone('Asia/Kolkata'):
            self.assertEqual(timeutil.to_wire('2026-10-06T18:31:05'), '2026-10-06T13:01:05Z')
            self.assertEqual(timeutil.to_wire('2026-10-06 13:01:05'), '2026-10-06T13:01:05Z')
            self.assertEqual(timeutil.to_wire('2026-10-06T18:31:05.827791'),
                             '2026-10-06T13:01:05.827791Z')
        self.assertEqual(timeutil.to_wire(MOMENT), '2026-10-06T13:01:05Z')

    def test_utc_now_iso_reads_back_as_now(self):
        text = timeutil.utc_now_iso()
        self.assertTrue(text.endswith('Z'))
        self.assertLess(abs((timeutil.utc_now() - timeutil.parse(text)).total_seconds()), 5)

    def test_a_payload_leaves_with_every_zoneless_time_marked(self):
        with _ServerZone('Asia/Kolkata'):
            payload = {
                'status': 'success',
                'transfers': [{
                    'created_at': '2026-10-06 13:01:00',
                    'start_time': '2026-10-06T18:31:00',
                    'end_time': None,
                    'folder_name': 'Example Show',
                    'logs': ['2026-10-06 13:01:00 rsync started', 'sent 12 bytes'],
                    'progress_percent': 40,
                }],
                'nested': {'when': ('2026-10-06 13:01:00', 7)},
            }
            fixed = timeutil.normalise_payload(payload)

        row = fixed['transfers'][0]
        self.assertEqual(row['created_at'], '2026-10-06T13:01:00Z')
        self.assertEqual(row['start_time'], '2026-10-06T13:01:00Z')
        self.assertIsNone(row['end_time'])
        self.assertEqual(row['folder_name'], 'Example Show')
        # A log line that merely starts with a time is text, not a time.
        self.assertEqual(row['logs'], ['2026-10-06 13:01:00 rsync started', 'sent 12 bytes'])
        self.assertEqual(row['progress_percent'], 40)
        self.assertEqual(fixed['nested']['when'][0], '2026-10-06T13:01:00Z')

    def test_what_is_already_unambiguous_is_left_alone(self):
        payload = {
            'zoned': '2026-10-06T13:01:05+00:00',
            'z': '2026-10-06T13:01:05Z',
            'air_date': '2026-10-06',
            'year': '2026',
            'title': 'Alpha - Bravo, Charlie of the Delta',
            'epoch': 1791291690.49,
            'path': '/library/Example Show/Season 01',
        }
        self.assertIs(timeutil.normalise_payload(payload), payload)

    def test_the_input_is_never_modified(self):
        payload = {'rows': [{'created_at': '2026-10-06 13:01:00'}]}
        before = json.dumps(payload)
        fixed = timeutil.normalise_payload(payload)
        self.assertEqual(json.dumps(payload), before)
        self.assertIsNot(fixed, payload)

    def test_socket_packets_go_out_normalised(self):
        packet = ['transfer_update', {'completed_at': '2026-10-06 13:01:00'}]
        text = timeutil.SocketJSON.dumps(packet, separators=(',', ':'))
        self.assertEqual(json.loads(text)[1]['completed_at'], '2026-10-06T13:01:00Z')
        self.assertEqual(timeutil.SocketJSON.loads(text), json.loads(text))

    def test_jsonify_goes_out_normalised(self):
        from flask import Flask, jsonify

        app = Flask(__name__)
        timeutil.install_json_boundary(app)

        @app.route('/rows')
        def rows():
            return jsonify({'rows': [{'created_at': '2026-10-06 13:01:00',
                                      'updated_at': '2026-10-06T13:01:00Z'}]})

        body = app.test_client().get('/rows').get_json()
        self.assertEqual(body['rows'][0]['created_at'], '2026-10-06T13:01:00Z')
        self.assertEqual(body['rows'][0]['updated_at'], '2026-10-06T13:01:00Z')


class DisplayTests(unittest.TestCase):
    """IST, 12-hour. The same expectations as frontend/src/lib/time.test.ts."""

    def test_times_print_in_ist_whatever_the_server_zone_is(self):
        for zone in ('UTC', 'Asia/Kolkata', 'America/New_York'):
            with _ServerZone(zone), self.subTest(zone=zone):
                self.assertEqual(timeutil.clock(MOMENT), '6:31 PM')
                self.assertEqual(timeutil.clock(MOMENT, seconds=True), '6:31:05 PM')
                self.assertEqual(timeutil.day(MOMENT), '6 Oct 2026')
                self.assertEqual(timeutil.day(MOMENT, year=False), '6 Oct')
                self.assertEqual(timeutil.date_time(MOMENT), '6 Oct 2026, 6:31 PM')
                self.assertEqual(timeutil.date_time(MOMENT, year=False), '6 Oct, 6:31 PM')
                self.assertEqual(timeutil.clock('2026-10-06 13:01:05'), '6:31 PM')

    def test_midnight_and_noon_are_12(self):
        self.assertEqual(timeutil.clock('2026-10-06T18:30:00Z'), '12:00 AM')
        self.assertEqual(timeutil.clock('2026-10-06T06:30:00Z'), '12:00 PM')
        self.assertEqual(timeutil.clock('2026-10-06T19:35:00Z'), '1:05 AM')

    def test_the_calendar_day_is_the_ist_day(self):
        self.assertEqual(timeutil.day('2026-10-06T19:30:00Z'), '7 Oct 2026')
        self.assertEqual(timeutil.day('2026-12-31T18:29:59Z'), '31 Dec 2026')
        self.assertEqual(timeutil.day('2026-12-31T18:30:00Z'), '1 Jan 2027')

    def test_ago(self):
        self.assertEqual(timeutil.ago(MOMENT, now=MOMENT + timedelta(seconds=10)), 'just now')
        self.assertEqual(timeutil.ago('2026-10-06 13:01:05',
                                      now=MOMENT + timedelta(minutes=30)), '30 min ago')
        self.assertEqual(timeutil.ago(MOMENT, now=MOMENT + timedelta(hours=3)), '3 h ago')
        self.assertEqual(timeutil.ago(MOMENT, now=MOMENT + timedelta(days=1)), '1 day ago')
        self.assertEqual(timeutil.ago(MOMENT, now=MOMENT + timedelta(days=5)), '5 days ago')
        self.assertEqual(timeutil.ago(MOMENT, now=MOMENT - timedelta(seconds=5)), 'just now')

    def test_the_served_rule_is_the_declared_one(self):
        rule = timeutil.display_rule()
        self.assertEqual(rule['zone'], 'Asia/Kolkata')
        self.assertEqual(rule['patterns'], timeutil.DISPLAY_RULE['patterns'])
        self.assertEqual(len(rule['months']), 12)
        with _ServerZone('Asia/Kolkata'):
            self.assertEqual(timeutil.display_rule()['server_offset_minutes'], 330)
        # Twelve-hour is the rule: every clock pattern carries AM/PM.
        for name, pattern in rule['patterns'].items():
            if 'm' in pattern:
                self.assertIn('A', pattern, name)
                self.assertNotIn('H', pattern, name)

    def test_the_frontend_test_pins_the_same_rule(self):
        """The React half's test carries a fixture of the rule; keep it honest."""
        source = (REPO_ROOT / 'frontend/src/lib/time.test.ts').read_text(encoding='utf-8')
        rule = timeutil.display_rule()
        self.assertIn(f'zone: "{rule["zone"]}"', source)
        for name, pattern in rule['patterns'].items():
            self.assertIn(f'{name}: "{pattern}"', source)


class ServedToThePageTests(unittest.TestCase):
    def test_the_shell_carries_the_rule_inline(self):
        import tempfile

        from flask import Flask

        import frontend_serving

        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp)
            (dist / 'index.html').write_text(
                '<html><head><title>x</title></head><body><div id="root"></div></body></html>')
            app = Flask(__name__, static_folder=None)

            @app.route('/', defaults={'path': ''})
            @app.route('/<path:path>')
            def shell(path):
                return frontend_serving.serve_frontend(path, dist)

            html = app.test_client().get('/transfers').get_data(as_text=True)

        found = re.search(
            r'<script type="application/json" id="dragoncp-config">(.*?)</script>', html)
        self.assertIsNotNone(found)
        self.assertEqual(json.loads(found.group(1))['time_rule'], timeutil.display_rule())
        self.assertLess(html.index('dragoncp-config'), html.index('</head>'))


class OneLayerOnlyTests(unittest.TestCase):
    """Fails the build when a time is formatted or a zone assumed elsewhere."""

    # Files that may format a clock time themselves, each for a stated reason.
    MAY_FORMAT = {
        'timeutil.py': 'the layer',
        'telemetry/lines.py': 'log files stay server local, 24-hour, by decision',
        'services/connectors/adapters/discord.py': 'the ISO timestamp field Discord requires',
        'services/prowlarr/service.py': 'an ISO query parameter sent to Prowlarr',
        'services/prowlarr/arr.py': 'an ISO query parameter sent to Sonarr and Radarr',
        'services/seerr/titles.py': 'an ISO value stored, not shown',
        'services/seerr/views.py': 'an ISO value stored, not shown',
        'services/seerr/arrivals.py': 'SQLite UTC text for a query, not shown',
        'telemetry/meters.py': 'the hour a total is stored under, not shown',
        'models/activity.py': 'SQLite UTC text for a query, not shown',
    }

    CLOCK_FORMAT = re.compile(r'strftime\(\s*[frb]*[\'"][^\'"]*%[HIMSp]')
    # One line in a file that otherwise shows times: say so on it, or above it.
    MARKER = '# not-display-time:'

    def _sources(self):
        skip = {'venv', 'tests', 'test', 'scripts', 'node_modules', 'frontend', 'demo',
                'planning', '__pycache__', 'docs', 'deploy', 'logs'}
        for path in REPO_ROOT.rglob('*.py'):
            relative = path.relative_to(REPO_ROOT)
            if relative.parts[0] in skip or '__pycache__' in relative.parts:
                continue
            yield relative.as_posix(), path.read_text(encoding='utf-8')

    def test_no_clock_time_is_formatted_outside_the_layer(self):
        offenders = []
        for name, source in self._sources():
            if name in self.MAY_FORMAT:
                continue
            lines = source.splitlines()
            for number, line in enumerate(lines, 1):
                if not self.CLOCK_FORMAT.search(line):
                    continue
                if self.MARKER in line or (number > 1 and self.MARKER in lines[number - 2]):
                    continue
                offenders.append(f'{name}:{number}: {line.strip()}')
        self.assertEqual(
            offenders, [],
            'These lines format a clock time themselves. Use timeutil.clock / day / '
            'date_time so it reads IST 12-hour. If the value is stored or sent to a '
            'service and never read by a person, mark the line with '
            '"# not-display-time: <reason>" or add the file to MAY_FORMAT.')

    def test_the_exemptions_still_exist(self):
        for name in self.MAY_FORMAT:
            self.assertTrue((REPO_ROOT / name).is_file(), f'{name} is exempted but gone')


class OtherServerZonesTests(unittest.TestCase):
    """The whole module again in a fresh process started in another zone."""

    def test_reading_and_printing_do_not_depend_on_the_process_zone(self):
        code = (
            "import timeutil\n"
            "print(timeutil.to_wire('2026-10-06 13:01:05'))\n"
            "print(timeutil.to_wire('2026-10-06T13:01:05Z'))\n"
            "print(timeutil.date_time('2026-10-06 13:01:05'))\n"
        )
        outputs = set()
        for zone in ('UTC', 'America/New_York', 'Asia/Kolkata'):
            result = subprocess.run(
                [sys.executable, '-c', code], cwd=REPO_ROOT, capture_output=True, text=True,
                env={**os.environ, 'TZ': zone}, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            outputs.add(result.stdout)
        self.assertEqual(outputs, {
            '2026-10-06T13:01:05Z\n2026-10-06T13:01:05Z\n6 Oct 2026, 6:31 PM\n'})


if __name__ == '__main__':
    unittest.main()
