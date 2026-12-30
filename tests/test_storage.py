#!/usr/bin/env python3
"""
The storage monitor: readings, bands, alerts and reminders.

Pins what the operator asked for: the remote figure comes from the disk API
and from `quota` over SSH when that is down; a disk at 90% and at 95% is
announced once as it crosses; reminders go out at the set times and never
twice; a restart sends nothing again; and those messages always ping.
"""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import settings_registry as registry
from models.alert import AlertStore
from models.connector import ConnectorStore
from models.database import DatabaseManager
from models.storage import StorageStore
from services.alert_service import AlertService
from services.connectors import events as event_catalogue
from services.connectors import routing
from services.storage import readers
from services.storage.readers import Reading
from services.storage.service import (CRITICAL, OK, WARNING, StorageMonitor, band_for,
                                      format_size, parse_times)

GIB = 1024 ** 3
IST = timezone(timedelta(hours=5, minutes=30), 'IST')

QUOTA = """Disk quotas for user someone (uid 1000): 
     Filesystem  blocks   quota   limit   grace   files   quota   limit   grace
     /dev/md3 1865380736  1953497088 1953497088           41285       0       0        
"""
QUOTA_OVER = """Disk quotas for user someone (uid 1000): 
     Filesystem  blocks   quota   limit   grace   files   quota   limit   grace
     /dev/md3 1953497100* 1953497088 1953497088   6days   41285       0       0        
"""


def api_payload(used=1779, total=1863, traffic=9.04):
    return {'service_stats_info': {
        'free_storage_bytes': (total - used) * GIB, 'free_storage_gb': float(total - used),
        'last_traffic_reset': '2026-11-19T00:00:00', 'next_traffic_reset': '2026-12-19T00:00:00',
        'total_storage_unit': 'G', 'total_storage_value': total,
        'traffic_available_percentage': 100 - traffic, 'traffic_used_percentage': traffic,
        'used_storage_unit': 'G', 'used_storage_value': used}}


class ReaderTests(unittest.TestCase):
    def test_quota_is_read_in_kib(self):
        reading = readers.parse_quota(QUOTA)
        self.assertTrue(reading.ok)
        self.assertEqual(reading.used_bytes, 1865380736 * 1024)
        self.assertEqual(reading.total_bytes, 1953497088 * 1024)
        self.assertEqual(reading.percent, 95.5)

    def test_quota_over_its_limit_carries_a_star(self):
        reading = readers.parse_quota(QUOTA_OVER)
        self.assertTrue(reading.ok)
        self.assertEqual(reading.free_bytes, 0)
        self.assertEqual(reading.percent, 100.0)

    def test_quota_with_nothing_set_is_a_failed_reading(self):
        self.assertFalse(readers.parse_quota('Disk quotas for user someone (uid 1): none').ok)
        self.assertFalse(readers.parse_quota('').ok)

    def test_disk_api_figures_are_binary_units(self):
        reading = readers.parse_disk_api(api_payload())
        self.assertTrue(reading.ok)
        self.assertEqual(reading.used_bytes, 1779 * GIB)
        self.assertEqual(reading.total_bytes, 1863 * GIB)
        self.assertEqual(reading.extra['traffic']['used_percent'], 9.0)
        self.assertEqual(reading.extra['traffic']['next_reset'], '2026-12-19T00:00:00')

    def test_disk_api_in_another_shape_is_a_failed_reading(self):
        self.assertFalse(readers.parse_disk_api({'error': 'nope'}).ok)
        self.assertFalse(readers.parse_disk_api(None).ok)

    def test_a_failed_request_is_a_failed_reading(self):
        def send(*_args, **_kwargs):
            return SimpleNamespace(ok=False, error='HTTP 502', json=None)
        reading = readers.read_disk_api('https://remote.example/api', 'token', send=send)
        self.assertFalse(reading.ok)
        self.assertIn('502', reading.error)

    def test_an_error_never_carries_the_api_address(self):
        def send(*_args, **_kwargs):
            return SimpleNamespace(
                ok=False, json=None,
                error='Could not reach https://remote.example/someone/api/stats (timed out)')
        reading = readers.read_disk_api('https://remote.example/someone/api/stats', send=send)
        self.assertNotIn('remote.example', reading.error)
        self.assertEqual(reading.error, 'Could not reach the disk API (timed out)')

    def test_local_disk_reads_this_filesystem(self):
        reading = readers.read_local(tempfile.gettempdir())
        self.assertTrue(reading.ok)
        self.assertGreater(reading.total_bytes, 0)
        self.assertFalse(readers.read_local('/no/such/folder/anywhere').ok)


class BandTests(unittest.TestCase):
    def test_lines_decide_on_the_way_up(self):
        self.assertEqual(band_for(89.9, OK, 90, 95), OK)
        self.assertEqual(band_for(90.0, OK, 90, 95), WARNING)
        self.assertEqual(band_for(95.0, WARNING, 90, 95), CRITICAL)

    def test_a_disk_leaves_two_points_under_its_line(self):
        self.assertEqual(band_for(89.0, WARNING, 90, 95), WARNING)
        self.assertEqual(band_for(87.9, WARNING, 90, 95), OK)
        self.assertEqual(band_for(93.5, CRITICAL, 90, 95), CRITICAL)
        self.assertEqual(band_for(92.9, CRITICAL, 90, 95), WARNING)

    def test_times_are_read_forgivingly(self):
        self.assertEqual(parse_times('18:00, 9, 09:00, junk, 25:00'), [(9, 0), (18, 0)])
        self.assertEqual(parse_times(''), [])

    def test_sizes_use_binary_units(self):
        self.assertEqual(format_size(1863 * GIB), '1,863 GiB')
        self.assertEqual(format_size(int(8.5 * GIB)), '8.5 GiB')


class Settings:
    def __init__(self, **values):
        self.values = values

    def get(self, key, default=None):
        if key in self.values:
            return self.values[key]
        setting = registry.get(key)
        return setting.default if default is None and setting else default

    def get_int(self, key, default=0):
        try:
            return int(self.get(key))
        except (TypeError, ValueError):
            return default

    def get_bool(self, key, default=False):
        raw = self.get(key)
        return default if raw in (None, '') else str(raw).lower() in ('1', 'true', 'yes', 'on')


class Session:
    """The shared browse session: answers `quota -w`, or refuses to connect."""

    def __init__(self, output=QUOTA, error=None):
        self.output, self.error, self.commands = output, error, []

    def ensure(self):
        if self.error:
            raise RuntimeError(self.error)
        return self

    def run_command(self, command, timeout=60.0):
        self.commands.append(command)
        return 0, self.output, ''


class MonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = DatabaseManager(os.path.join(tmp.name, 'storage.db'))
        self.store = StorageStore(self.db)
        self.alerts = AlertService(AlertStore(self.db))
        # 08:00 IST on a Monday.
        self.now = datetime(2026, 12, 7, 2, 30, tzinfo=timezone.utc)
        self.sent = []
        self.api = api_payload(used=1600)          # 85.9%
        self.api_ok = True
        self.session = Session()
        self.local_percent = 50.0
        self.settings = Settings()
        self.config = {'DISK_PATH_1': '/data', 'DISK_API_ENDPOINT': 'https://remote.example/api',
                       'DISK_API_TOKEN': 'token', 'REMOTE_IP': 'remote.example'}
        self.monitor = self.build()

    def build(self):
        def send(*_args, **_kwargs):
            if self.api_ok:
                return SimpleNamespace(ok=True, error='', json=self.api)
            return SimpleNamespace(ok=False, error='HTTP 502', json=None)

        def local(_path):
            used = int(self.local_percent * 10 * GIB)
            return Reading(ok=True, source=readers.SOURCE_LOCAL, used_bytes=used,
                           total_bytes=1000 * GIB, free_bytes=1000 * GIB - used)

        return StorageMonitor(
            SimpleNamespace(get=lambda key, default='': self.config.get(key, default)),
            self.settings, self.store, session=self.session, alerts=self.alerts,
            clock=lambda: self.now, notify=self.sent.append, send=send, local_zone=IST,
            test_mode=False, local_reader=local)

    def step(self, minutes=15):
        self.now += timedelta(minutes=minutes)
        return self.monitor.check()

    def keys(self):
        return [event.key for event in self.sent]

    def open_alerts(self):
        return [a['dedupe_key'] for a in self.alerts.store.list(states=['open'], limit=50)]

    # ---- reading the remote server

    def test_the_disk_api_is_the_first_source(self):
        result = self.monitor.check()
        self.assertTrue(result['ok'])
        self.assertIn('via disk API', result['summary'])
        self.assertEqual(self.session.commands, [])
        self.assertEqual(self.store.latest('remote')['source'], 'disk_api')

    def test_ssh_quota_answers_when_the_api_is_down(self):
        self.api_ok = False
        result = self.monitor.check()
        self.assertEqual(self.session.commands, ['quota -w'])
        latest = self.store.latest('remote')
        self.assertEqual((latest['source'], latest['ok']), ('ssh', 1))
        self.assertIn('via SSH', result['summary'])

    def test_api_down_for_half_an_hour_is_said_once_without_a_ping(self):
        self.api_ok = False
        self.session.output = QUOTA.replace('1865380736', '1500000000')   # 76.8%
        self.monitor.check()
        self.step()
        self.assertEqual(self.sent, [])
        self.step()
        self.step()
        self.assertEqual(self.keys(), ['storage.source_down'])
        self.assertIn('storage:api_down', self.open_alerts())
        self.api_ok = True
        self.step()
        self.assertNotIn('storage:api_down', self.open_alerts())

    def test_both_sources_failing_keeps_the_last_figure_and_alerts_after_30_minutes(self):
        self.monitor.check()
        self.api_ok = False
        self.session.error = 'Could not reach the remote server (timed out).'
        self.step()
        self.assertEqual(self.sent, [])
        remote = next(d for d in self.monitor.overview()['disks'] if d['key'] == 'remote')
        self.assertEqual(remote['state'], 'stale')
        self.assertEqual(remote['percent'], 85.9)
        self.assertIn('timed out', remote['error'])
        self.step()
        self.step()
        self.assertEqual(self.keys(), ['storage.unreadable'])
        self.step()
        self.assertEqual(self.keys(), ['storage.unreadable'])
        self.api_ok = True
        self.step()
        self.assertEqual(self.keys(), ['storage.unreadable', 'storage.recovered'])

    # ---- bands

    def test_crossing_a_line_is_announced_once(self):
        self.monitor.check()
        self.assertEqual(self.sent, [])
        self.api = api_payload(used=1690)          # 90.7%
        self.step()
        self.assertEqual(self.keys(), ['storage.warning'])
        self.assertIn('90.7% full', self.sent[0].title)
        self.assertEqual(self.sent[0].author, 'STORAGE WARNING - REMOTE SERVER')
        self.assertEqual(self.sent[0].link_path, '/notifications')
        self.step()
        self.assertEqual(self.keys(), ['storage.warning'])
        self.api = api_payload(used=1779)          # 95.5%
        self.step()
        self.assertEqual(self.keys(), ['storage.warning', 'storage.critical'])
        self.assertEqual(self.sent[1].severity, 'failure')
        self.assertEqual(self.open_alerts(), ['storage:critical:remote'])

    def test_recovery_closes_the_alert_and_says_so(self):
        self.api = api_payload(used=1779)
        self.monitor.check()
        self.assertEqual(self.keys(), ['storage.critical'])
        self.api = api_payload(used=1650)          # 88.6%: still within the gap
        self.step()
        self.assertEqual(self.open_alerts(), ['storage:warning:remote'])
        self.api = api_payload(used=1600)
        self.step()
        self.assertEqual(self.keys(), ['storage.critical', 'storage.recovered'])
        self.assertEqual(self.open_alerts(), [])

    def test_a_restart_sends_nothing_again(self):
        self.api = api_payload(used=1779)
        self.monitor.check()
        self.monitor = self.build()                # a new process, the same database
        self.step()
        self.assertEqual(self.keys(), ['storage.critical'])

    def test_a_muted_disk_is_read_but_never_announced(self):
        self.settings.values['STORAGE_MUTED_DISKS'] = 'local:1'
        self.local_percent = 97.0
        self.monitor.check()
        self.assertEqual(self.sent, [])
        local = next(d for d in self.monitor.overview()['disks'] if d['key'] == 'local:1')
        self.assertEqual((local['percent'], local['muted']), (97.0, True))

    def test_alerts_switched_off_still_reads(self):
        self.settings.values['STORAGE_ALERTS_ENABLED'] = 'false'
        self.api = api_payload(used=1779)
        self.monitor.check()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.open_alerts(), [])
        self.assertEqual(self.store.latest('remote')['ok'], 1)

    # ---- reminders

    def test_reminders_go_out_at_the_set_times_and_only_once(self):
        self.api = api_payload(used=1779)
        self.local_percent = 91.0
        self.monitor.check()                       # 08:00 IST: both announced as they enter
        self.assertEqual(sorted(self.keys()), ['storage.critical', 'storage.warning'])
        self.sent.clear()
        self.step(45)                              # 08:45
        self.assertEqual(self.sent, [])
        self.step(15)                              # 09:00
        self.assertEqual(self.keys(), ['storage.critical'])
        reminder = self.sent[0]
        self.assertEqual(reminder.author, 'STORAGE REMINDER - CRITICAL')
        self.assertEqual(reminder.title, '2 disks are still above 90%')
        self.assertEqual([f.name for f in reminder.fields],
                         ['Remote server (critical)', 'Local Disk 1 (warning)'])
        self.step(15)
        self.assertEqual(len(self.sent), 1)
        self.step(8 * 60 + 45)                     # 18:00
        self.assertEqual(len(self.sent), 2)
        self.step(15)
        self.assertEqual(len(self.sent), 2)

    def test_a_restart_does_not_repeat_or_skip_a_reminder(self):
        self.api = api_payload(used=1779)
        self.monitor.check()
        self.sent.clear()
        self.step(60)                              # 09:00: reminder
        self.assertEqual(len(self.sent), 1)
        self.monitor = self.build()
        self.step(15)
        self.assertEqual(len(self.sent), 1)
        self.monitor = self.build()                # down across 18:00, back at 18:20
        self.step(9 * 60 + 5)
        self.assertEqual(len(self.sent), 2)

    def test_a_reminder_missed_by_hours_is_dropped(self):
        self.api = api_payload(used=1779)
        self.monitor.check()
        self.sent.clear()
        self.step(5 * 60)                          # 13:00: four hours after the 09:00 slot
        self.assertEqual(self.sent, [])
        self.step(5 * 60)                          # 18:00
        self.assertEqual(len(self.sent), 1)

    def test_no_times_means_no_reminders(self):
        self.settings.values['STORAGE_REMINDER_TIMES'] = ''
        self.api = api_payload(used=1779)
        self.monitor.check()
        self.sent.clear()
        self.step(24 * 60)
        self.assertEqual(self.sent, [])

    def test_a_disk_that_just_crossed_is_not_reminded_in_the_same_check(self):
        self.monitor.check()
        self.api = api_payload(used=1779)
        self.step(60)                              # 09:00, and it crosses now
        self.assertEqual(self.keys(), ['storage.critical'])
        self.assertEqual(self.sent[0].author, 'STORAGE CRITICAL - REMOTE SERVER')

    # ---- traffic

    def test_traffic_warns_once_per_period(self):
        self.api = api_payload(used=1600, traffic=91.2)
        self.monitor.check()
        self.assertEqual(self.keys(), ['storage.traffic'])
        self.step()
        self.assertEqual(self.keys(), ['storage.traffic'])
        self.assertIn('storage:traffic', self.open_alerts())
        self.api = api_payload(used=1600, traffic=2.0)
        self.step()
        self.assertNotIn('storage:traffic', self.open_alerts())
        overview = self.monitor.overview()
        self.assertEqual(overview['traffic']['used_percent'], 2.0)

    def test_traffic_without_a_reset_date_still_clears(self):
        def no_date(traffic):
            payload = api_payload(used=1600, traffic=traffic)
            del payload['service_stats_info']['next_traffic_reset']
            return payload
        self.api = no_date(91.2)
        self.monitor.check()
        self.step()
        self.assertEqual(self.keys(), ['storage.traffic'])
        self.api = no_date(2.0)
        self.step()
        self.assertNotIn('storage:traffic', self.open_alerts())
        # And it can warn again the next time it fills.
        self.api = no_date(95.0)
        self.step()
        self.assertEqual(self.keys(), ['storage.traffic', 'storage.traffic'])

    def test_the_traffic_line_is_known_before_the_disk_api_answers(self):
        self.settings.values['STORAGE_TRAFFIC_WARNING_PERCENT'] = 80
        overview = self.monitor.overview()
        self.assertIsNone(overview['traffic'])
        self.assertEqual(overview['traffic_warning_percent'], 80)

    # ---- the dashboard's view

    def test_overview_reads_only_stored_figures(self):
        self.monitor.check()
        self.step(24 * 60)
        self.api = api_payload(used=1700)
        self.step(24 * 60)
        calls = len(self.session.commands)
        overview = self.monitor.overview()
        self.assertEqual(len(self.session.commands), calls)
        self.assertEqual((overview['warning_percent'], overview['critical_percent']), (90, 95))
        self.assertEqual(overview['reminder_times'], ['09:00', '18:00'])
        remote = next(d for d in overview['disks'] if d['key'] == 'remote')
        self.assertEqual((remote['state'], remote['source'], remote['band']),
                         ('live', 'disk_api', WARNING))
        self.assertEqual(remote['total_bytes'], 1863 * GIB)
        self.assertEqual(remote['change_24h_bytes'], 100 * GIB)
        # 100 GiB in two days, 163 GiB left.
        self.assertEqual(remote['full_in_days'], 3.3)
        self.assertGreaterEqual(len(remote['history']), 2)

    def test_checking_by_hand_is_spaced(self):
        calls = []
        self.monitor.scheduler = SimpleNamespace(
            run_now=lambda name: calls.append(name) or True, job_status=lambda name: None)
        self.assertTrue(self.monitor.check_now()[0])
        ok, message = self.monitor.check_now()
        self.assertFalse(ok)
        self.assertIn('less than a minute', message)
        self.assertEqual(calls, ['storage_check'])

    def test_restarting_the_disk_api_runs_one_command(self):
        ok, message = self.monitor.restart_disk_api()
        self.assertTrue(ok, message)
        self.assertEqual(len(self.session.commands), 1)
        self.assertTrue(self.session.commands[0].startswith('export XDG_RUNTIME_DIR='))
        self.assertTrue(self.session.commands[0].endswith('; systemctl --user restart ultra-api'))

    def test_the_test_instance_does_not_restart_the_disk_api(self):
        self.monitor.test_mode = True
        ok, message = self.monitor.restart_disk_api()
        self.assertFalse(ok)
        self.assertIn('Test mode', message)
        self.assertEqual(self.session.commands, [])


class CompulsoryPingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = ConnectorStore(DatabaseManager(os.path.join(tmp.name, 'pings.db')))
        self.store.upsert_connector('discord', 'Discord')
        self.admins = self.store.create_mention('discord', 'Admins', 'role', '112233445566778899')

    def test_storage_alerts_always_ping(self):
        for key in ('storage.warning', 'storage.critical', 'storage.unreadable',
                    'storage.traffic'):
            self.assertTrue(event_catalogue.get(key).ping_locked, key)
            self.assertEqual(routing.ping_rule({'ping_when': 'never'}, key), 'always')
        self.assertEqual(routing.ping_rule(None, 'storage.recovered'), 'never')

    def test_with_nobody_chosen_everyone_saved_is_pinged(self):
        pinged = routing.mentions_for(self.store, 'discord', 'storage.critical', 'failure',
                                      {'mention_ids': []})
        self.assertEqual([m.label for m in pinged], ['Admins'])
        quiet = routing.mentions_for(self.store, 'discord', 'transfer.failed', 'failure',
                                     {'mention_ids': []})
        self.assertEqual(quiet, [])


class SettingTests(unittest.TestCase):
    def test_reminder_times_are_tidied_on_save(self):
        setting = registry.get('STORAGE_REMINDER_TIMES')
        self.assertEqual(registry.coerce(setting, '18:00, 9'), '09:00,18:00')
        self.assertEqual(registry.coerce(setting, ''), '')
        with self.assertRaises(ValueError):
            registry.coerce(setting, '25:00')
        with self.assertRaises(ValueError):
            registry.coerce(setting, 'nine')


if __name__ == '__main__':
    unittest.main()
