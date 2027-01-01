#!/usr/bin/env python3
"""
The storage monitor: how full every disk is, and who gets told.

One scheduler job reads every disk every 15 minutes: the media server's disks
from the filesystem, the remote server from its disk API, and over SSH
(`quota -w`) when that API is down. Pages read the stored figure; no page view
ever asks a disk or the remote server.

Alerts (operator, 2026-12-06 and 2026-12-08):

* a disk reaching the warning line (90%) or the critical line (95%) is
  announced at once, and the admin role is pinged;
* while any disk stays at or above the warning line, a reminder goes out at
  the set times each day (09:00 and 18:00 by default);
* a disk leaves a band only two points below its line, so one sitting on the
  line does not flap;
* a disk that cannot be read for 30 minutes is announced too.

Which band each disk is in, and which reminder went out last, live in the
database: a restart sends nothing twice. Alerts only: a full disk does not
pause or refuse a sync.
"""

import logging
import threading
from dataclasses import dataclass
from datetime import datetime, time as clock_time, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from env_flags import test_mode_enabled
from services.storage import readers
from services.storage.readers import Reading, percent_used
from telemetry import afresh, event, job_step, tally
import timeutil

log = logging.getLogger('dragoncp.storage')

JOB_NAME = 'storage_check'
CHECK_INTERVAL_SECONDS = 900.0
#: A reading older than this is no longer "live" on the dashboard.
LIVE_FOR = timedelta(minutes=45)
#: Past this the last figure is too old to stand in for the disk.
STALE_FOR = timedelta(hours=24)
#: How long a disk (or the disk API) must stay unreadable before anyone is told.
UNREADABLE_AFTER = timedelta(minutes=30)
#: A disk leaves a band this many points below the line it crossed.
LEAVE_GAP = 2
#: A reminder whose time passed longer ago than this (the app was down) is
#: dropped rather than sent in the middle of the night.
REMINDER_LATE_LIMIT = timedelta(hours=3)
#: The least time between two checks a person asks for.
MANUAL_SPACING = timedelta(seconds=60)

OK = 'ok'
WARNING = 'warning'
CRITICAL = 'critical'
_RANK = {OK: 0, WARNING: 1, CRITICAL: 2}

MONITOR_STATE = '_monitor'
REMOTE_KEY = 'remote'

GIB = 1024 ** 3
TIB = 1024 ** 4

DEFAULT_RESTART_COMMAND = 'systemctl --user restart ultra-api'


@dataclass(frozen=True)
class Disk:
    key: str
    label: str
    #: local | remote
    kind: str
    path: str = ''


def format_size(value: Optional[float]) -> str:
    """Binary units, the ones `df -h` and `quota` count in."""
    if value is None:
        return '—'
    size = abs(float(value))
    sign = '-' if value < 0 else ''
    if size >= 10 * TIB:
        return f"{sign}{size / TIB:,.1f} TiB"
    if size >= 10 * GIB:
        return f"{sign}{size / GIB:,.0f} GiB"
    if size >= GIB:
        return f"{sign}{size / GIB:,.1f} GiB"
    return f"{sign}{size / (1024 ** 2):,.0f} MiB"


def parse_times(text: str) -> List[Tuple[int, int]]:
    """`09:00,18:00` as (hour, minute) pairs, in order, without repeats."""
    found = set()
    for part in str(text or '').replace(';', ',').split(','):
        part = part.strip()
        if not part:
            continue
        hour, _, minute = part.partition(':')
        try:
            pair = (int(hour), int(minute or 0))
        except ValueError:
            continue
        if 0 <= pair[0] <= 23 and 0 <= pair[1] <= 59:
            found.add(pair)
    return sorted(found)


def band_for(percent: float, previous: str, warning: int, critical: int) -> str:
    """The band a disk is in, given the one it was in.

    Going up, the lines themselves decide. Coming down, a disk stays in its
    band until it is `LEAVE_GAP` points under the line.
    """
    if percent >= critical:
        return CRITICAL
    if previous == CRITICAL and percent >= critical - LEAVE_GAP:
        return CRITICAL
    if percent >= warning:
        return WARNING
    if previous in (WARNING, CRITICAL) and percent >= warning - LEAVE_GAP:
        return WARNING
    return OK


def _parse(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


class StorageMonitor:
    def __init__(self, config, settings, store, session=None, alerts=None, socketio=None,
                 clock: Optional[Callable[[], datetime]] = None,
                 notify: Optional[Callable[[Any], Any]] = None,
                 send=None, local_zone=None, test_mode: Optional[bool] = None,
                 local_reader: Optional[Callable[[str], Reading]] = None):
        self.config = config
        self.settings = settings
        self.store = store
        self.session = session
        self.alerts = alerts
        self.socketio = socketio
        self.scheduler = None
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._notify = notify
        self._send = send
        self._read_local = local_reader or readers.read_local
        #: The zone reminder times are in. None: the media server's own.
        self.local_zone = local_zone
        if test_mode is None:
            test_mode = test_mode_enabled()
        self.test_mode = bool(test_mode)
        self._lock = threading.Lock()
        self._last_manual: Optional[datetime] = None
        #: Set by the downloads service (2.4.1): one line saying what leftover
        #: downloads could be freed, and where the remote space is. Both read
        #: stored figures only.
        self.freeable: Optional[Callable[[], Optional[str]]] = None
        self.breakdown: Optional[Callable[[], Optional[Dict[str, Any]]]] = None

    # ------------------------------------------------------------- settings

    def _env(self, key: str, default: str = '') -> str:
        try:
            return (self.config.get(key, default) or default) if self.config else default
        except Exception:  # noqa: BLE001 - unreadable reads as not set
            return default

    def _int(self, key: str, default: int) -> int:
        try:
            return int(self.settings.get_int(key, default))
        except Exception:  # noqa: BLE001 - the default is safe
            return default

    def alerts_enabled(self) -> bool:
        try:
            return bool(self.settings.get_bool('STORAGE_ALERTS_ENABLED', True))
        except Exception:  # noqa: BLE001 - unreadable keeps the alerts on
            return True

    def thresholds(self) -> Tuple[int, int]:
        warning = max(50, min(98, self._int('STORAGE_WARNING_PERCENT', 90)))
        critical = max(warning + 1, min(100, self._int('STORAGE_CRITICAL_PERCENT', 95)))
        return warning, critical

    def traffic_threshold(self) -> int:
        return max(50, min(100, self._int('STORAGE_TRAFFIC_WARNING_PERCENT', 90)))

    def reminder_times(self) -> List[Tuple[int, int]]:
        try:
            text = self.settings.get('STORAGE_REMINDER_TIMES', '09:00,18:00')
        except Exception:  # noqa: BLE001 - the default is safe
            text = '09:00,18:00'
        return parse_times(text)

    def muted(self) -> List[str]:
        try:
            text = self.settings.get('STORAGE_MUTED_DISKS', '') or ''
        except Exception:  # noqa: BLE001 - nothing muted
            text = ''
        return [part.strip() for part in text.split(',') if part.strip()]

    # ---------------------------------------------------------------- disks

    def disks(self) -> List[Disk]:
        found: List[Disk] = []
        paths: List[str] = []
        for number in (1, 2, 3):
            # Disk 1 has always defaulted to /home when it is not set.
            path = self._env(f"DISK_PATH_{number}", '/home' if number == 1 else '')
            if path:
                found.append(Disk(f"local:{number}", f"Local Disk {number}", 'local', path))
                paths.append(path)
        backup = self._env('BACKUP_PATH')
        if backup and not any(readers.same_filesystem(backup, path) for path in paths):
            import os
            if os.path.exists(backup):
                found.append(Disk('local:backup', 'Backup disk', 'local', backup))
        if self._env('DISK_API_ENDPOINT') or self._env('REMOTE_IP'):
            found.append(Disk(REMOTE_KEY, 'Remote server', 'remote'))
        return found

    # ---------------------------------------------------------------- check

    def scheduler_job(self):
        from services.scheduler import Job
        return Job(name=JOB_NAME, label='Storage check',
                   description='Reads how full every disk is, on the media server and the '
                               'remote server, and sends the storage alerts and reminders.',
                   interval=lambda: CHECK_INTERVAL_SECONDS, run=self.check,
                   first_run_delay=45.0)

    def check(self) -> Dict[str, Any]:
        """Read every disk once, store it, and say what needs saying."""
        if not self._lock.acquire(blocking=False):
            return {'ok': True, 'summary': 'A check is already running'}
        try:
            now = self.clock()
            monitor = self.store.get_state(MONITOR_STATE)
            disks = self.disks()
            readings: Dict[str, Reading] = {}
            for disk in disks:
                reading = self._read(disk, monitor, now)
                readings[disk.key] = reading
                tally('storage.read', 'storage', 'ok' if reading.ok else 'failed',
                      reason=reading.error, facts={'disk': disk.key, 'from': reading.source})
                self.store.add_reading(
                    disk.key, ok=reading.ok, at=now, used_bytes=reading.used_bytes,
                    total_bytes=reading.total_bytes, free_bytes=reading.free_bytes,
                    source=reading.source, error=reading.error)
            self._evaluate(disks, readings, monitor, now)
            self.store.set_state(MONITOR_STATE, monitor, now)
            self.store.prune(now)
            self._emit()
            return {'ok': True, 'summary': self._summary(disks, readings)}
        finally:
            self._lock.release()

    def _read(self, disk: Disk, monitor: Dict[str, Any], now: datetime) -> Reading:
        if disk.kind == 'local':
            return self._read_local(disk.path)

        endpoint = self._env('DISK_API_ENDPOINT')
        api: Optional[Reading] = None
        if endpoint:
            api = readers.read_disk_api(endpoint, self._env('DISK_API_TOKEN'), send=self._send)
            if api.ok:
                if monitor.get('api_down_since'):
                    event(log, 'storage.reader_changed', 'The disk API answers again',
                          service='disk_api', facts={'down_since': monitor['api_down_since']})
                monitor['api_down_since'] = None
                monitor['api_error'] = ''
                monitor['api_answered_at'] = now.isoformat()
                traffic = api.extra.get('traffic')
                if traffic:
                    monitor['traffic'] = {**traffic, 'read_at': now.isoformat()}
                return api
            if not monitor.get('api_down_since'):
                event(log, 'storage.reader_changed', 'The disk API does not answer', 'failed',
                      reason=api.error or 'No answer', service='disk_api', level=logging.WARNING)
                monitor['api_down_since'] = now.isoformat()
            monitor['api_error'] = api.error

        ssh = readers.read_quota_over_ssh(self.session)
        if ssh.ok or api is None:
            return ssh
        return readers.failed(readers.SOURCE_SSH,
                              f"Disk API: {api.error}. SSH: {ssh.error}")

    def _summary(self, disks: List[Disk], readings: Dict[str, Reading]) -> str:
        good = sum(1 for r in readings.values() if r.ok)
        text = f"{good} of {len(disks)} disks read"
        remote = readings.get(REMOTE_KEY)
        if remote is not None:
            if remote.ok:
                via = 'disk API' if remote.source == readers.SOURCE_API else 'SSH'
                text += f" · remote server {remote.percent}% (via {via})"
            else:
                text += ' · remote server could not be read'
        return text

    # ------------------------------------------------------------- evaluate

    def _evaluate(self, disks: List[Disk], readings: Dict[str, Reading],
                  monitor: Dict[str, Any], now: datetime) -> None:
        warning, critical = self.thresholds()
        enabled = self.alerts_enabled()
        muted = set(self.muted())
        entered: List[Tuple[Disk, Reading, str]] = []
        in_band: List[Tuple[Disk, Reading, str]] = []

        for disk in disks:
            reading = readings[disk.key]
            state = self.store.get_state(disk.key)
            previous = state.get('band') or OK
            speak = enabled and disk.key not in muted

            if reading.ok:
                if state.get('unreadable_alerted'):
                    self._clear_alert(f"unreadable:{disk.key}")
                    if speak:
                        self._announce_readable(disk, reading)
                state['unreadable_since'] = None
                state['unreadable_alerted'] = False
                state['mount_point'] = reading.extra.get('mount_point', '')
                state['device'] = reading.extra.get('device', '')

                band = band_for(reading.percent or 0.0, previous, warning, critical)
                if band != previous:
                    event(log, 'storage.level_changed', f'{disk.key} is now: {band}',
                          facts={'disk': disk.key, 'before': previous, 'now': band,
                                 'percent': reading.percent, 'free_bytes': reading.free_bytes})
                    state['band'] = band
                    state['band_since'] = now.isoformat()
                if speak:
                    if _RANK[band] > _RANK[previous]:
                        entered.append((disk, reading, band))
                    elif band == OK and previous != OK:
                        self._announce_recovered(disk, reading, warning)
                    self._sync_band_alert(disk, reading, band, warning, critical)
                    if band != OK and _RANK[band] <= _RANK[previous]:
                        in_band.append((disk, reading, band))
                else:
                    self._sync_band_alert(disk, reading, OK, warning, critical)
            else:
                since = _parse(state.get('unreadable_since'))
                if since is None:
                    event(log, 'storage.not_read', f'{disk.key} could not be read', 'failed',
                          reason=reading.error or 'No reason given', level=logging.WARNING,
                          facts={'disk': disk.key})
                    since = now
                    state['unreadable_since'] = now.isoformat()
                if speak and not state.get('unreadable_alerted') and \
                        now - since >= UNREADABLE_AFTER:
                    state['unreadable_alerted'] = True
                    self._announce_unreadable(disk, reading, since)

            self.store.set_state(disk.key, state, now)

        for disk, reading, band in entered:
            self._announce_band(disk, reading, band, warning, critical, now)

        self._api_down(monitor, readings.get(REMOTE_KEY), enabled, now)
        self._traffic(monitor, enabled and REMOTE_KEY not in muted, now)
        self._reminder(monitor, in_band, enabled, warning, critical, now)

    # ------------------------------------------------------------ reminders

    def _local(self, now: datetime) -> datetime:
        return now.astimezone(self.local_zone) if self.local_zone else now.astimezone()

    def due_slot(self, now: datetime) -> Optional[datetime]:
        """The latest reminder time that has passed, today's or yesterday's."""
        times = self.reminder_times()
        if not times:
            return None
        local = self._local(now)
        passed = []
        for back in (0, 1):
            day = (local - timedelta(days=back)).date()
            for hour, minute in times:
                slot = datetime.combine(day, clock_time(hour, minute), tzinfo=local.tzinfo)
                if slot <= local:
                    passed.append(slot)
        return max(passed) if passed else None

    def _reminder(self, monitor: Dict[str, Any], in_band: List[Tuple[Disk, Reading, str]],
                  enabled: bool, warning: int, critical: int, now: datetime) -> None:
        slot = self.due_slot(now)
        if slot is None:
            return
        name = slot.strftime('%Y-%m-%d %H:%M')  # not-display-time: stored slot key
        last = monitor.get('last_reminder_slot')
        if last is not None and name <= last:
            return
        monitor['last_reminder_slot'] = name
        # The first check ever has nothing to remind about: anything over the
        # line was announced a moment ago as it entered its band.
        if last is None or not enabled or not in_band:
            return
        if self._local(now) - slot > REMINDER_LATE_LIMIT:
            return
        self._announce_reminder(in_band, warning, critical, now)

    # -------------------------------------------------------------- traffic

    def _traffic(self, monitor: Dict[str, Any], speak: bool, now: datetime) -> None:
        traffic = monitor.get('traffic') or {}
        used = traffic.get('used_percent')
        if used is None:
            return
        period = str(traffic.get('next_reset') or '')
        line = self.traffic_threshold()
        if used >= line:
            if speak and monitor.get('traffic_alerted_for') != period:
                monitor['traffic_alerted_for'] = period
                self._announce_traffic(traffic, line)
        elif monitor.get('traffic_alerted_for') is not None:
            # `is not None`: with no reset date from the disk API the period is
            # '', which is still "an alert is open".
            monitor['traffic_alerted_for'] = None
            self._clear_alert('traffic')

    # --------------------------------------------------------- the disk API

    def _api_down(self, monitor: Dict[str, Any], remote: Optional[Reading],
                  enabled: bool, now: datetime) -> None:
        since = _parse(monitor.get('api_down_since'))
        if since is None:
            if monitor.get('api_down_alerted'):
                monitor['api_down_alerted'] = False
                self._clear_alert('api_down')
            return
        # With SSH failing too the disk itself is unreadable, and that alert
        # says so. This one is for "the figure is fine, its usual source is not".
        if not enabled or monitor.get('api_down_alerted') or remote is None or not remote.ok:
            return
        if now - since < UNREADABLE_AFTER:
            return
        monitor['api_down_alerted'] = True
        reason = monitor.get('api_error') or 'no answer'
        message = (f"The remote server's disk API has not answered since "
                   f"{self._clock_text(since)} ({reason}). The disk figure is being read "
                   f"over SSH instead; traffic cannot be read that way.")
        self._open_alert('api_down', 'Disk API down - reading the remote disk over SSH',
                         message, 'warning')
        self._send_event('storage.source_down', 'warning',
                         'Disk API down - reading over SSH', message,
                         [('What to do', 'Dashboard → Storage → Remote server → '
                                         'Restart disk API.')],
                         'STORAGE', 'DISK API DOWN')

    # ------------------------------------------------------------ announcing

    def _clock_text(self, moment: datetime) -> str:
        return timeutil.date_time(moment, year=False)

    def _disk_fields(self, disk: Disk, reading: Reading, now: datetime) -> List[Tuple[str, str]]:
        fields = [
            ('Used', f"{format_size(reading.used_bytes)} of "
                     f"{format_size((reading.used_bytes or 0) + (reading.free_bytes or 0))}"),
            ('Free', format_size(reading.free_bytes)),
        ]
        change = self._change_24h(disk.key, reading.used_bytes, now)
        if change is not None:
            fields.append(('Last 24 hours',
                           ('+' if change >= 0 else '') + format_size(change)))
        days = self._full_in_days(disk.key, reading.used_bytes, reading.free_bytes, now)
        if days is not None:
            fields.append(('Full in', self._days_text(days)))
        if disk.kind == 'remote':
            fields.append(('Read', 'via the disk API' if reading.source == readers.SOURCE_API
                           else 'over SSH (disk API down)'))
            hint = self._freeable()
            if hint:
                fields.append(('Can be freed', hint))
        return fields

    def _freeable(self) -> str:
        """What leftover downloads could be freed on the remote server, or ''."""
        if self.freeable is None:
            return ''
        try:
            return str(self.freeable() or '')
        except Exception:  # noqa: BLE001 - a hint must never stop a message
            log.exception('Could not read what can be freed')
            return ''

    def _breakdown(self) -> Optional[Dict[str, Any]]:
        if self.breakdown is None:
            return None
        try:
            return self.breakdown()
        except Exception:  # noqa: BLE001 - the dashboard must still load
            log.exception('Could not read where the remote space is')
            return None

    @staticmethod
    def _days_text(days: float) -> str:
        if days < 1:
            return 'less than a day'
        return f"about {round(days)} day{'s' if round(days) != 1 else ''}"

    def _announce_band(self, disk: Disk, reading: Reading, band: str, warning: int,
                       critical: int, now: datetime) -> None:
        is_critical = band == CRITICAL
        line = critical if is_critical else warning
        summary = f"It crossed the {'critical' if is_critical else 'warning'} line ({line}%)."
        if disk.kind == 'remote':
            summary += ' Downloads and imports stop when the remote server fills.'
        self._send_event(
            'storage.critical' if is_critical else 'storage.warning',
            'failure' if is_critical else 'warning',
            f"{disk.label} is {reading.percent:g}% full", summary,
            self._disk_fields(disk, reading, now),
            'STORAGE CRITICAL' if is_critical else 'STORAGE WARNING', disk.label)

    def _announce_reminder(self, in_band: List[Tuple[Disk, Reading, str]], warning: int,
                           critical: int, now: datetime) -> None:
        worst = max((band for _, _, band in in_band), key=lambda b: _RANK[b])
        is_critical = worst == CRITICAL
        fields = []
        for disk, reading, band in sorted(in_band, key=lambda row: -(row[1].percent or 0)):
            detail = (f"{reading.percent:g}% full · {format_size(reading.free_bytes)} free of "
                      f"{format_size((reading.used_bytes or 0) + (reading.free_bytes or 0))}")
            days = self._full_in_days(disk.key, reading.used_bytes, reading.free_bytes, now)
            if days is not None:
                detail += f" · full in {self._days_text(days)}"
            fields.append((f"{disk.label} ({band})", detail))
        if any(disk.kind == 'remote' for disk, _, _ in in_band):
            hint = self._freeable()
            if hint:
                fields.append(('Can be freed', hint))
        count = len(in_band)
        title = (f"{in_band[0][0].label} is still {in_band[0][1].percent:g}% full"
                 if count == 1 else f"{count} disks are still above {warning}%")
        self._send_event(
            'storage.critical' if is_critical else 'storage.warning',
            'failure' if is_critical else 'warning', title,
            f"Reminder. Warning line {warning}%, critical line {critical}%.", fields,
            'STORAGE REMINDER', 'CRITICAL' if is_critical else 'WARNING')

    def _announce_recovered(self, disk: Disk, reading: Reading, warning: int) -> None:
        self._send_event(
            'storage.recovered', 'success', f"{disk.label} is back to {reading.percent:g}%",
            f"Below the warning line ({warning}%) again.",
            [('Free', format_size(reading.free_bytes))], 'STORAGE RECOVERED', disk.label)

    def _announce_unreadable(self, disk: Disk, reading: Reading, since: datetime) -> None:
        last = self.store.latest(disk.key, ok_only=True)
        fields = [('Reason', reading.error or 'no answer')]
        if last:
            percent = percent_used(last.get('used_bytes'), last.get('free_bytes'))
            when = _parse(last.get('at'))
            fields.append(('Last good reading',
                           f"{percent:g}% full, {self._clock_text(when)}" if when and
                           percent is not None else 'none'))
        title = f"{disk.label} cannot be read"
        message = (f"No reading since {self._clock_text(since)}. The dashboard shows the "
                   f"last known figure.")
        self._open_alert(f"unreadable:{disk.key}", title,
                         f"{message} Reason: {reading.error or 'no answer'}", 'failure')
        self._send_event('storage.unreadable', 'failure', title, message, fields,
                         'STORAGE UNREADABLE', disk.label)

    def _announce_readable(self, disk: Disk, reading: Reading) -> None:
        self._send_event(
            'storage.recovered', 'success', f"{disk.label} can be read again",
            f"It is {reading.percent:g}% full.",
            [('Free', format_size(reading.free_bytes))], 'STORAGE', 'READABLE AGAIN')

    def _announce_traffic(self, traffic: Dict[str, Any], line: int) -> None:
        used = traffic.get('used_percent')
        reset = _parse(traffic.get('next_reset'))
        title = f"Remote traffic is {used:g}% used"
        message = f"It crossed the traffic warning line ({line}%) for this period."
        fields = [('Resets', timeutil.day(reset))] if reset else []
        self._open_alert('traffic', title, message + (
            f" It resets on {fields[0][1]}." if fields else ''), 'warning')
        self._send_event('storage.traffic', 'warning', title, message, fields,
                         'STORAGE WARNING', 'TRAFFIC')

    def _send_event(self, key: str, severity: str, title: str, summary: str,
                    fields: List[Tuple[str, str]], topic: str, detail: str) -> None:
        try:
            from services.connectors.events import ALERTS_PAGE, Event, Field, headline
            notify = self._notify
            if notify is None:
                from services.connectors import notify as default_notify
                notify = default_notify
            if self.test_mode:
                summary = f"{summary} (Sent by the test instance.)".strip()
            notify(Event(
                key=key, severity=severity, title=title, summary=summary,
                fields=tuple(Field(name, value, inline=len(value) <= 40)
                             for name, value in fields if value),
                author=headline(topic, detail),
                # Good news closes an alert; anything else opened one.
                link_path='' if severity == 'success' else ALERTS_PAGE))
        except Exception:  # noqa: BLE001 - a message must never break the check
            log.exception('Could not announce %s', key)

    # --------------------------------------------------------------- alerts

    def _sync_band_alert(self, disk: Disk, reading: Reading, band: str, warning: int,
                         critical: int) -> None:
        """One open alert per disk, in the band it is in now; none when it is fine."""
        for other in (WARNING, CRITICAL):
            if other != band:
                self._clear_alert(f"{other}:{disk.key}")
        if band == OK:
            return
        line = critical if band == CRITICAL else warning
        self._open_alert(
            f"{band}:{disk.key}", f"{disk.label} is {reading.percent:g}% full",
            f"{disk.label} is above the {band} line ({line}%): "
            f"{format_size(reading.free_bytes)} free of "
            f"{format_size((reading.used_bytes or 0) + (reading.free_bytes or 0))}. "
            f"This closes by itself below {warning - LEAVE_GAP}%.",
            'failure' if band == CRITICAL else 'warning')

    def _open_alert(self, key: str, title: str, message: str, severity: str) -> None:
        if self.alerts is None:
            return
        try:
            self.alerts.storage_open(key, title, message, severity)
        except Exception:  # noqa: BLE001
            log.exception('Could not open the storage alert %s', key)

    def _clear_alert(self, key: str) -> None:
        if self.alerts is None:
            return
        try:
            self.alerts.storage_clear(key)
        except Exception:  # noqa: BLE001
            log.exception('Could not close the storage alert %s', key)

    def _emit(self) -> None:
        if self.socketio is None:
            return
        try:
            self.socketio.emit('storage_changed', {})
        except Exception:  # noqa: BLE001 - a missed live update; the poll catches up
            pass

    # -------------------------------------------------------------- figures

    def _change_24h(self, key: str, used: Optional[int], now: datetime) -> Optional[int]:
        if used is None:
            return None
        before = self.store.at_or_before(key, now - timedelta(hours=24))
        when = _parse(before.get('at')) if before else None
        if not before or when is None or now - when > timedelta(hours=36) or \
                before.get('used_bytes') is None:
            return None
        return int(used) - int(before['used_bytes'])

    def _full_in_days(self, key: str, used: Optional[int], free: Optional[int],
                      now: datetime) -> Optional[float]:
        """Days until full at the last week's pace; None when not filling."""
        if used is None or free is None:
            return None
        first = self.store.oldest_since(key, now - timedelta(days=7))
        when = _parse(first.get('at')) if first else None
        if not first or when is None or first.get('used_bytes') is None:
            return None
        span = (now - when).total_seconds() / 86400.0
        if span < 1.0:
            return None
        per_day = (int(used) - int(first['used_bytes'])) / span
        if per_day <= 0:
            return None
        days = free / per_day
        return round(days, 1) if days <= 90 else None

    # ------------------------------------------------------------- overview

    def overview(self) -> Dict[str, Any]:
        """Everything the dashboard shows, from stored readings only."""
        now = self.clock()
        warning, critical = self.thresholds()
        monitor = self.store.get_state(MONITOR_STATE)
        muted = set(self.muted())
        disks = [self._describe(disk, now, disk.key in muted) for disk in self.disks()]

        traffic = monitor.get('traffic') or None
        if traffic:
            read_at = _parse(traffic.get('read_at'))
            traffic = {**traffic, 'warning_percent': self.traffic_threshold(),
                       'age_seconds': int((now - read_at).total_seconds()) if read_at else None}

        endpoint = bool(self._env('DISK_API_ENDPOINT'))
        job = self.scheduler.job_status(JOB_NAME) if self.scheduler is not None else None
        local = self._local(now)
        return {
            'checked_at': (job or {}).get('last_finished_at'),
            'next_check_at': (job or {}).get('next_run_at'),
            'checking': bool((job or {}).get('running')),
            'alerts_enabled': self.alerts_enabled(),
            'warning_percent': warning,
            'critical_percent': critical,
            # Also on `traffic`, but that is absent until the disk API answers.
            'traffic_warning_percent': self.traffic_threshold(),
            'reminder_times': [f"{h:02d}:{m:02d}" for h, m in self.reminder_times()],
            'time_zone': local.tzname() or '',
            'disks': disks,
            'traffic': traffic,
            # Where the remote space is, from the last measurement (2.4.1).
            'remote_breakdown': self._breakdown(),
            'disk_api': {
                'configured': endpoint,
                'down_since': monitor.get('api_down_since') if endpoint else None,
                'answered_at': monitor.get('api_answered_at') if endpoint else None,
                'error': monitor.get('api_error') if endpoint and
                monitor.get('api_down_since') else '',
                'can_restart': endpoint and bool(self._restart_command()),
            },
        }

    def _describe(self, disk: Disk, now: datetime, muted: bool) -> Dict[str, Any]:
        latest = self.store.latest(disk.key)
        good = self.store.latest(disk.key, ok_only=True)
        state = self.store.get_state(disk.key)
        out: Dict[str, Any] = {
            'key': disk.key, 'label': disk.label, 'kind': disk.kind, 'path': disk.path,
            'mount_point': state.get('mount_point') or '', 'device': state.get('device') or '',
            'band': state.get('band') or OK, 'muted': muted,
            'state': 'pending', 'error': '', 'percent': None, 'used_bytes': None,
            'free_bytes': None, 'total_bytes': None, 'source': None, 'read_at': None,
            'age_seconds': None, 'change_24h_bytes': None, 'full_in_days': None,
            'history': [],
        }
        if latest is not None and not latest.get('ok'):
            out['error'] = latest.get('error') or 'No answer'
        if good is None:
            if latest is not None:
                out['state'] = 'unreadable'
            return out

        read_at = _parse(good.get('at')) or now
        age = now - read_at
        used, free = good.get('used_bytes'), good.get('free_bytes')
        if latest and latest.get('ok') and age <= LIVE_FOR:
            out['state'] = 'live'
        elif age <= STALE_FOR:
            out['state'] = 'stale'
        else:
            out['state'] = 'unreadable'
        out.update({
            'percent': percent_used(used, free), 'used_bytes': used, 'free_bytes': free,
            # What can be used, so used + free add up to it on every disk.
            'total_bytes': (used or 0) + (free or 0), 'source': good.get('source'),
            'read_at': read_at.isoformat(), 'age_seconds': int(age.total_seconds()),
        })
        if out['state'] != 'unreadable':
            out['change_24h_bytes'] = self._change_24h(disk.key, used, now)
            out['full_in_days'] = self._full_in_days(disk.key, used, free, now)
        out['history'] = self._history(disk.key, now)
        return out

    def _history(self, key: str, now: datetime) -> List[Dict[str, Any]]:
        """The last 7 days, one point per two hours: enough for a sparkline."""
        points: Dict[int, Dict[str, Any]] = {}
        for row in self.store.history(key, now - timedelta(days=7)):
            when = _parse(row.get('at'))
            percent = percent_used(row.get('used_bytes'), row.get('free_bytes'))
            if when is None or percent is None:
                continue
            points[int(when.timestamp() // 7200)] = {'at': when.isoformat(), 'percent': percent}
        return [points[bucket] for bucket in sorted(points)]

    # -------------------------------------------------------------- actions

    def check_now(self) -> Tuple[bool, str]:
        """A person asked for a fresh reading. Spaced, and never a second at once."""
        now = self.clock()
        if self._last_manual is not None and now - self._last_manual < MANUAL_SPACING:
            return False, 'The disks were read less than a minute ago.'
        if self.scheduler is None:
            return False, 'The scheduler is not running.'
        if not self.scheduler.run_now(JOB_NAME):
            return False, 'A check is already running.'
        self._last_manual = now
        return True, 'Reading the disks now.'

    def _restart_command(self) -> str:
        return self._env('DISK_API_RESTART_COMMAND', DEFAULT_RESTART_COMMAND).strip()

    def restart_disk_api(self) -> Tuple[bool, str]:
        """Restart the disk API on the remote server, over the shared SSH session."""
        done, said = self._restart_disk_api()
        job_step(log, 'storage.api_restarted', 'Restart of the disk API',
                 'done' if done else 'skipped' if self.test_mode else 'failed', said, rehearsal=self.test_mode)
        return done, said

    def _restart_disk_api(self) -> Tuple[bool, str]:
        if self.test_mode:
            return False, 'Test mode: the disk API on the remote server was not restarted.'
        command = self._restart_command()
        if not self._env('DISK_API_ENDPOINT') or not command:
            return False, 'No disk API is configured.'
        if self.session is None:
            return False, 'No SSH session to the remote server.'
        try:
            manager = self.session.ensure()
        except Exception as error:  # noqa: BLE001
            return False, getattr(error, 'message', '') or str(error)
        # `systemctl --user` needs this address, and a session without a screen
        # does not always have it.
        code, _out, err = manager.run_command(
            'export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"; ' + command,
            timeout=30)
        if code != 0:
            return False, f"The restart failed on the remote server ({err or f'exit {code}'})."
        # The service needs a moment before it answers; read it again then.
        if self.scheduler is not None:
            timer = threading.Timer(20.0, afresh(lambda: self.scheduler.run_now(JOB_NAME)))
            timer.daemon = True
            timer.start()
        return True, 'Disk API restarted. It is read again in about 20 seconds.'
