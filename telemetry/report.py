#!/usr/bin/env python3
"""
How the whole app behaved in a period, in one answer, for an AI or a person.

It only reads, with many short questions and never one long one: a copy that cannot
save a row for 5 seconds because somebody reads is a copy that fails. Used by
`scripts/app_report.py` and by the Logs page. Titles, paths, addresses and account names
are left out unless asked for (`telemetry/names.py`).
"""

import json
import logging
import re
import sqlite3
import statistics
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote

import timeutil
from telemetry import log_files, measures, services
from telemetry.events import KINDS
from telemetry.names import Hider, Open

logger = logging.getLogger(__name__)

Row = Dict[str, Any]
Rows = Callable[..., List[Row]]

#: The server reads this much of the log at most. The script reads all of it.
SERVER_LOG_BYTES = 40 * 1024 * 1024
MOST_GROUPS = 40
MOST_IDS = 5
MOST_REQUESTS = 15
_IDS = re.compile(r'\b(?=\w*\d)[0-9a-z]*_?[0-9a-f]{6,}\b', re.I)


def reader(db_path: str) -> Rows:
    """Read-only: the ordinary way of opening the database changes its tables."""
    address = f'file:{quote(str(Path(db_path).resolve()))}?mode=ro'

    def rows(sql: str, values: Iterable[Any] = ()) -> List[Row]:
        conn = sqlite3.connect(address, uri=True, timeout=5)
        try:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(sql, tuple(values)).fetchall()]
        finally:
            conn.close()
    return rows


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec='milliseconds')


def _hour(at: str) -> str:
    return f'{at[:13]}:00:00+00:00'


def _facts(row: Row) -> Row:
    try:
        facts = json.loads(row.get('facts') or '{}')
    except ValueError:
        return {}
    return facts if isinstance(facts, dict) else {}


def _middle(numbers: Iterable[Any]) -> Optional[float]:
    found = [number for number in numbers if isinstance(number, (int, float))]
    return round(statistics.median(found), 1) if found else None


def _share(part: int, whole: int) -> float:
    return round(100 * part / whole, 1) if whole else 0.0


def _gigabytes(sizes: Iterable[Any]) -> Optional[float]:
    """None when there are some and none is known. Nothing at all is 0."""
    sizes = list(sizes)
    known = [size for size in sizes if size is not None]
    return round(sum(known) / 1e9, 1) if known or not sizes else None


def _passes(found: List[Row]) -> Row:
    """The passes of rsync over one route, those that broke off apart."""
    good = [facts for facts in found if facts.get('exit_code') == 0]
    broke = [facts for facts in found if facts.get('exit_code') != 0]
    return {'passes': len(found), 'failed_passes': len(broke),
            'gigabytes': _gigabytes(facts.get('bytes') for facts in good),
            'gigabytes_in_failed_passes': _gigabytes(facts.get('bytes') for facts in broke),
            'middle_mb_per_second': _middle(facts.get('mb_per_second') or None for facts in good)}


def _no_hours() -> Row:
    return {'calls': 0, 'failed': 0, 'slow': 0, 'total_ms': 0, 'max_ms': 0,
            'timed': 0, 'answers': {}, 'outcomes': {}, 'spread': {}}


def _add_hour(entry: Row, row: Row) -> None:
    for name in ('calls', 'failed', 'slow', 'total_ms'):
        entry[name] += row[name]
    entry['max_ms'] = max(entry['max_ms'], row['max_ms'])
    # Hours from before the spread was kept have a sum of all their calls and no spread.
    entry['timed'] += sum(_facts({'facts': row['spread']}).values()) or (
        row['calls'] if row['total_ms'] else 0)
    for name in ('answers', 'outcomes', 'spread'):
        measures.add_spread(entry[name], _facts({'facts': row[name]}))


def _told(entry: Row) -> Row:
    timed = entry['timed']
    # A few measured calls do not speak for thousands.
    spread = entry['spread'] if sum(entry['spread'].values()) == timed else {}
    return {
        'calls': entry['calls'], 'failed': entry['failed'],
        'failed_percent': _share(entry['failed'], entry['calls']), 'slow': entry['slow'],
        'average_ms': round(entry['total_ms'] / timed) if timed else None,
        **{f'{name}_ms': value for name, value in measures.percentiles(
            spread, high=entry['max_ms']).items()},
        'slowest_ms': entry['max_ms'], 'answers': entry['answers'], 'outcomes': entry['outcomes']}


def _slowest_first(entries: Dict[str, Row]) -> List[Tuple[str, Row]]:
    return sorted(entries.items(), key=lambda pair: -pair[1]['total_ms'])


class Report:
    def __init__(self, rows: Rows, *, days: float = 7, now: Optional[datetime] = None,
                 version: Optional[str] = None, names: bool = False,
                 rehearsal: Optional[bool] = None,
                 log_file: Optional[Path] = None, log_bytes: int = SERVER_LOG_BYTES):
        self.rows = rows
        self.now = now or datetime.now(timezone.utc)
        self.days = days
        self.version = version
        self.log_file = log_file
        self.log_bytes = log_bytes
        self.names = names
        self.asked_rehearsal = rehearsal
        self.hide = Open() if names else Hider.from_database(rows)
        self.since = _iso(self.now - timedelta(days=days))
        self.before = _iso(self.now - timedelta(days=2 * days))
        self.until = _iso(self.now)
        #: What is written while the report is made may be in it.
        self.end = _iso(self.now + timedelta(minutes=1))

    def build(self) -> Row:
        report: Row = {}
        for name, part in (
                ('about', self.about), ('health', self.health), ('problems', self.problems),
                ('coverage', self.coverage), ('jobs_on_the_clock', self.jobs),
                ('unfinished', self.unfinished), ('trends', self.trends),
                ('totals', self.totals),
                ('log', self.log), ('gaps', self.gaps)):
            try:
                report[name] = part()
            except Exception as error:  # noqa: BLE001 - the other parts are still worth reading
                logger.exception('The report has no part "%s"', name)
                report[name] = {'not_available': type(error).__name__}
        return report

    # --------------------------------------------------------------- reading

    def events(self, name: str, start: str, end: str) -> List[Row]:
        """Records of one name, with their facts. Practice syncs are left out."""
        found = self.rows(
            'SELECT at, version, outcome, reason, job, facts FROM app_event WHERE event = ? '
            'AND at >= ? AND at < ? AND rehearsal = ? AND superseded = 0 '
            'AND (? IS NULL OR version = ?) ORDER BY id',
            (name, start, end, self.rehearsal, self.version, self.version))
        return [{**row, 'facts': _facts(row)} for row in found]

    @property
    def rehearsal(self) -> int:
        """
        On the beta everything is a rehearsal, so there those are what counts. On
        production a practice sync is left out, unless the report is asked for those.
        """
        return self.on_the_beta if self.asked_rehearsal is None else int(self.asked_rehearsal)

    @property
    def on_the_beta(self) -> int:
        if not hasattr(self, '_beta'):
            last = self.rows("SELECT rehearsal FROM app_event WHERE event = 'app.started' "
                             'ORDER BY id DESC LIMIT 1')
            self._beta = last[0]['rehearsal'] if last else 0
        return self._beta

    # ----------------------------------------------------------------- parts

    def about(self) -> Row:
        first = self.rows('SELECT MIN(day) AS day FROM app_event_day')[0]['day']
        versions = self.rows('SELECT version, MIN(day) AS first_day, MAX(day) AS last_day '
                             'FROM app_event_day GROUP BY version ORDER BY first_day')
        return {
            'what': 'How DragonCP behaved. It copies new films and episodes from a remote server '
                    'to a media server at home, by itself.',
            'from': self.since, 'to': self.until, 'days': self.days,
            'compared_with': f'the {self.days:g} days before', 'version': self.version or 'all',
            'installation': 'beta: every change to media is rehearsed' if self.on_the_beta
                            else 'production',
            'counts': 'rehearsals only' if self.rehearsal else 'real work, no rehearsals',
            'versions_seen': versions, 'records_since': first,
            'names': 'shown' if self.names else 'Titles, paths, addresses and accounts are hidden',
            'how_to_read': {
                'outcomes': 'ok, failed, or skipped: left undone on purpose, with the reason',
                'ids': 'A job id finds the whole story of that job on the Logs page',
                'never_ran': 'The feature has not run since records began, or it is broken in '
                             'silence. When "expected" is false, never is good news',
                'coverage_days': 'Whole days in UTC, so the first day may reach before "from"',
                'p50_p95_p99': 'Half, 95 and 99 percent took no longer. Read from counters, so '
                               'right to about a tenth',
                'gigabytes': 'What runs of rsync that ended well brought. What a run that broke '
                             'off brought is apart, because the next one may use it or fetch it '
                             'again: the truth is between the first and both together. '
                             'gigabytes_brought is there only when every copy is known to the '
                             'byte. rsync rounds to three digits, so usually it is empty. '
                             'only_rounded counts the copies where that is the only reason',
            }}

    def health(self) -> Row:
        starts = self.events('app.started', self.since, self.end)
        stops = self.events('app.stopped', self.since, self.end)
        crashes = self.events('app.crashed', self.since, self.end)
        last = self.rows('SELECT at, version, numbers FROM app_health '
                         'WHERE (? IS NULL OR version = ?) ORDER BY at DESC LIMIT 1',
                         (self.version, self.version))
        days = self.rows('SELECT day, version, name, low, high, total, readings '
                         'FROM app_health_day WHERE day >= ? AND (? IS NULL OR version = ?) '
                         'ORDER BY day', (self.since[:10], self.version, self.version))
        numbers: Dict[str, List[Row]] = {}
        for row in days:
            numbers.setdefault(row['name'], []).append(row)
        return {
            'starts': [{'at': row['at'], 'version': row['version'],
                        **self.hide.facts(row['facts'])} for row in starts[-MOST_GROUPS:]],
            'crashes': [{'found_at': row['at'], **self.hide.facts(row['facts'])}
                        for row in crashes[-MOST_GROUPS:]],
            'stopped_because_broken': [
                {'at': row['at'], 'why': self.hide.text(row['reason'])}
                for row in stops if row['outcome'] == 'failed'],
            'now': {'at': last[0]['at'], 'version': last[0]['version'], **json.loads(last[0]['numbers'])} if last else None,
            'numbers': {name: {
                'low': min(row['low'] for row in found), 'high': max(row['high'] for row in found),
                'average': round(sum(row['total'] for row in found)
                                 / sum(row['readings'] for row in found), 1),
                'first_day_average': round(found[0]['total'] / found[0]['readings'], 1),
                'last_day_average': round(found[-1]['total'] / found[-1]['readings'], 1),
            } for name, found in sorted(numbers.items())},
        }

    def problems(self) -> List[Row]:
        """The same failure is one entry, with how often, since when and where to look."""
        groups: Dict[Tuple, Row] = {}
        told = set()
        # The short list last: what the Activity page says of a failure is left out when
        # the part that failed has said it itself.
        for table, service in (('sync_run_event', 'sync'), ('backup_run_event', 'backup'),
                               ('app_event', None)):
            rows = self._failed(table, service)
            told.update(row['job'] for row in rows if row['event'] != 'activity.recorded')
            for row in rows:
                if row['event'] == 'activity.recorded' and row['job'] and row['job'] in told:
                    continue
                reason = self._reason(row)
                kind = row['event'] or 'without a name'
                key = (row['service'], kind, _shape(reason))
                group = groups.setdefault(key, {
                    'service': services.get(row['service']).tag, 'event': kind, 'times': 0,
                    'first_at': row['at'], 'jobs': []})
                group['times'] += 1
                group['last_at'], group['reason'] = row['at'], reason
                group['facts'] = self.hide.facts(_facts(row))
                if row['job'] and row['job'] not in group['jobs']:
                    group['jobs'] = [*group['jobs'], row['job']][-MOST_IDS:]
        found = sorted(groups.values(), key=lambda group: -group['times'])
        return found[:MOST_GROUPS]

    def _reason(self, row: Row) -> str:
        # The Activity page's sentence is made of names. The action and the error are not.
        if row['event'] == 'activity.recorded' and not self.names:
            facts = _facts(row)
            detail = facts.get('detail') if isinstance(facts.get('detail'), dict) else {}
            error = self.hide.text(detail.get('error'))
            return f"{facts.get('action') or 'An action'}{': ' + error if error else ''}"
        return self.hide.text(row['reason'] or row['message'])

    def _ran_then(self, at: str) -> bool:
        """Whether the asked version ran at this time. The engines' own tables do not say."""
        if not self.version:
            return True
        if not hasattr(self, '_starts'):
            self._starts = self.rows("SELECT at, version FROM app_event "
                                     "WHERE event = 'app.started' ORDER BY id")
        ran = [row['version'] for row in self._starts if row['at'][:19] <= at[:19]]
        return bool(ran) and ran[-1] == self.version

    def _failed(self, table: str, service: Optional[str]) -> List[Row]:
        if service is None:
            sql = ('SELECT at, service, event, reason, message, job, facts, version FROM app_event '
                   "WHERE at >= ? AND outcome = 'failed' AND rehearsal = ? AND superseded = 0 "
                   'ORDER BY id')
            return [row for row in self.rows(sql, (self.since, self.rehearsal))
                    if not self.version or row['version'] == self.version]
        run, practice = (('sync_run', 'is_simulation') if service == 'sync'
                         else ('backup_run', 'rehearsal'))
        only = '' if self.rehearsal else f'AND r.{practice} = 0 '
        # By number and not by time: these tables have no index on it.
        found = self.rows(
            f'SELECT e.created_at AS at, e.event, e.reason, e.message, e.run_id AS job, '
            f'e.data AS facts FROM {table} e JOIN {run} r ON r.run_id = e.run_id '
            f'WHERE e.id > COALESCE((SELECT id FROM {table} WHERE created_at < ? '
            f"ORDER BY id DESC LIMIT 1), 0) AND e.outcome = 'failed' {only}ORDER BY e.id",
            (self.since,))
        return [{**row, 'service': service} for row in found if self._ran_then(row['at'])]

    def coverage(self) -> List[Row]:
        """Everything the app can record: how often, how it ended, and what never ran."""
        from services.backup_engine.stages import EVENTS as BACKUP  # loads the whole app
        from services.sync_engine.events import EVENTS as SYNC
        known = [(None, kind.service, kind.name, kind.about, kind.expected)
                 for kind in KINDS.values()]
        for service, catalogue in (('sync', SYNC), ('backup', BACKUP)):
            known += [(service, service, name, catalogue.get(name).description,
                       catalogue.get(name).expected) for name in catalogue.names()]
        engines = {(service, name) for service, _, name, _, _ in known if service}
        counted: Dict[Tuple, Dict[str, Row]] = {}
        for row in self.rows(
                'SELECT service, event, outcome, rehearsal, SUM(n) AS ever, '
                'SUM(CASE WHEN day >= ? THEN n ELSE 0 END) AS lately, MAX(last_at) AS last_at '
                'FROM app_event_day WHERE (? IS NULL OR version = ?) '
                'GROUP BY service, event, outcome, rehearsal',
                (self.since[:10], self.version, self.version)):
            # An engine's name can also be another part's: `sync.closed` is in the short list.
            pair = (row['service'], row['event'])
            key = (row['service'] if pair in engines and row['event'] not in KINDS else None,
                   row['event'])
            entry = counted.setdefault(key, {}).setdefault(row['service'], {
                'ok': 0, 'failed': 0, 'skipped': 0, 'ever': 0, 'rehearsed': 0, 'last_at': None})
            if row['rehearsal'] != self.rehearsal:
                entry['rehearsed'] += row['ever']
                continue
            entry[row['outcome']] += row['lately']
            entry['ever'] += row['ever']
            entry['last_at'] = max(filter(None, (entry['last_at'], row['last_at'])), default=None)
        out = []
        for engine, usual, name, about, expected in known:
            # Each part that wrote it has its own line: Sonarr down is not Radarr down.
            # The usual one stands in only for a name that nobody wrote.
            for service, entry in sorted((counted.get((engine, name)) or {usual: {}}).items()):
                lately = {word: entry.get(word, 0) for word in ('ok', 'failed', 'skipped')}
                out.append({
                    'service': services.get(service).tag, 'event': name, 'about': about, **lately,
                    'state': 'ran' if any(lately.values()) else
                             'not in this period' if entry.get('ever') else 'never ran',
                    'expected': expected, 'last_at': entry.get('last_at'),
                    'only_rehearsed': bool(entry.get('rehearsed')) and not entry.get('ever')})
        return out

    def jobs(self) -> List[Row]:
        ran = {entry['name']: entry for entry in self._meters('job', self.since, self.end)}
        skipped = Counter(row['facts'].get('job') for row in
                          self.events('job.skipped', self.since, self.end))
        out = []
        for row in self.rows('SELECT name, last_run_at, last_finished_at, last_ok, last_result, '
                             'consecutive_failures FROM scheduled_job ORDER BY name'):
            found = ran.get(row['name']) or {}
            last = timeutil.epoch(row['last_run_at'])
            said = _facts({'facts': row['last_result']})
            out.append({
                'job': row['name'], 'last_run_at': row['last_run_at'],
                'hours_since': round((self.now.timestamp() - last) / 3600, 1) if last else None,
                'last_ok': bool(row['last_ok']), 'failures_in_a_row': row['consecutive_failures'],
                'last_said': self.hide.text(said.get('summary') or said.get('error')) or None,
                # Every run, also of a job that leaves no record when nothing changed.
                'runs': found.get('calls', 0), 'failures': found.get('failed', 0),
                **{f'{name}_ms': found.get(f'{name}_ms') for name in ('p50', 'p95', 'p99')},
                'slowest_ms': found.get('slowest_ms'),
                'still_running_when_due': skipped.get(row['name'], 0)})
        return out

    def unfinished(self) -> Row:
        from services.backup_engine.stages import TERMINAL_STATES as BACKUP_ENDED
        from services.sync_engine.stages import HELD, TERMINAL_STATES as SYNC_ENDED

        def real(practice: str) -> str:
            return '' if self.rehearsal else f'AND {practice} = 0 '

        def still_open(table: str, state: str, ended: Tuple[str, ...], ident: str,
                       practice: str) -> List[Row]:
            marks = ', '.join('?' for _ in ended)
            return sorted(({
                'id': row['id'], 'state': row['state'],
                'open_hours': round((self.now.timestamp()
                                     - (timeutil.epoch(row['at']) or 0)) / 3600, 1),
            } for row in self.rows(f'SELECT {ident} AS id, {state} AS state, created_at AS at '
                                   f'FROM {table} WHERE {state} NOT IN ({marks}) {real(practice)}'
                                   f'ORDER BY id DESC LIMIT 200', ended)),
                key=lambda row: -row['open_hours'])[:MOST_GROUPS]

        syncs = still_open('sync_run', 'state', SYNC_ENDED, 'run_id', 'is_simulation')
        return {
            'syncs_open': [row for row in syncs if row['state'] != HELD],
            # Not stuck: automatic sync is off for them.
            'syncs_that_wait_for_a_person': [row for row in syncs if row['state'] == HELD],
            'backups_open': still_open('backup_run', 'state', BACKUP_ENDED, 'run_id', 'rehearsal'),
            'copies_open': still_open('transfers', 'status', ('completed', 'failed', 'cancelled'),
                                      'transfer_id', 'is_simulation'),
            'fewer_files_than_planned': self._too_few()[-MOST_GROUPS:],
            'backups_with_files_missing': [{
                'id': row['run_id'], 'kind': row['kind'], 'at': row['created_at'],
                'planned': row['expected_files'], 'done': row['actual_files'],
                'failed': row['failed_files'], 'skipped': row['skipped_files'],
            } for row in self.rows(
                'SELECT run_id, kind, created_at, expected_files, actual_files, failed_files, '
                'skipped_files FROM backup_run WHERE created_at >= ? AND finished_at IS NOT NULL '
                'AND (failed_files > 0 OR expected_files > actual_files + failed_files '
                f"+ skipped_files) {real('rehearsal')}ORDER BY id DESC LIMIT ?", (self.since, MOST_GROUPS))],
        }

    def _too_few(self) -> List[Row]:
        """
        Finished syncs that copied fewer files than the plan had videos. The plan leaves
        out subtitles, so more is normal. The count is of the last run of rsync, so a copy
        that took more than one run says nothing.
        """
        runs = Counter(row['job'] for row in self.events('copy.started', self.before, self.end))
        # Any of these is a second run by itself: the first can be from before the period.
        more = {row['job'] for name in ('copy.second_pass', 'copy.moved_to_ssh', 'copy.found_running')
                for row in self.events(name, self.before, self.end)}
        return [{
            'id': row['job'], 'at': row['at'], 'videos_planned': row['facts']['videos_planned'],
            'files_copied': row['facts']['files_in_last_pass'],
        } for row in self.events('sync.closed', self.since, self.end)
            if row['facts'].get('state') == 'completed'
            and row['facts'].get('videos_planned') is not None
            and row['facts'].get('files_in_last_pass') is not None
            and row['facts']['files_in_last_pass'] < row['facts']['videos_planned']
            and row['facts'].get('transfer_id') not in more
            and runs[row['facts'].get('transfer_id')] <= 1]

    def trends(self) -> Row:
        return {'this_period': self._period(self.since, self.end),
                'period_before': self._period(self.before, self.since)}

    def _period(self, start: str, end: str) -> Row:
        copies = self.events('copy.ended', start, end)
        closed = self.events('sync.closed', start, end)
        promoted = self.events('queue.promoted', start, end)
        waited = [row['facts']['waited_seconds'] for row in promoted
                  if row['facts'].get('waited_seconds') is not None]
        inexact = sum(row['facts'].get('bytes') is None for row in copies)
        web = self._meters('web', start, end)
        routes: Dict[str, List[Row]] = {}
        for row in self.events('copy.pass', start, end):
            routes.setdefault(row['facts'].get('route') or 'unknown', []).append(row['facts'])
        return {
            'syncs': {
                'ended': dict(Counter(row['facts'].get('state') or '?' for row in closed)),
                'middle_seconds': {name: _middle(row['facts'].get(name) for row in closed) for name in
                                   ('total_seconds', 'ready_seconds', 'safety_seconds',
                                    'queue_seconds', 'transfer_seconds')}},
            'copies': {
                'ended': dict(Counter(row['facts'].get('state') or '?' for row in copies)),
                'gigabytes': _gigabytes(row['facts'].get('good_pass_bytes') for row in copies),
                'gigabytes_in_failed_passes': _gigabytes(
                    row['facts'].get('failed_pass_bytes') for row in copies),
                # These two leave it out, such as a copy found running after a restart.
                'without_a_size': sum(None in (row['facts'].get('good_pass_bytes'),
                                               row['facts'].get('failed_pass_bytes'))
                                      for row in copies),
                'gigabytes_brought': None if inexact else
                _gigabytes(row['facts'].get('bytes') for row in copies),
                'without_an_exact_size': inexact,
                'only_rounded': sum(bool(row['facts'].get('only_rounded')) for row in copies),
                'moved_to_ssh': sum(bool(row['facts'].get('fell_back_to_ssh')) for row in copies),
                'by_route': {route: _passes(found) for route, found in routes.items()}},
            'waited_for_their_turn': {
                'copies': len(promoted),
                'middle_seconds': _middle(row['facts'].get('waited_seconds') for row in promoted),
                'longest_seconds': max(waited, default=None),
                'without_a_time': len(promoted) - len(waited)},
            'calls_to_services': self._meters('call', start, end),
            'logins_on_the_remote_server': self._meters('login', start, end),
            'waits_for_the_database': self._meters('database', start, end),
            'requests_from_the_browser': web[:MOST_REQUESTS],
            'requests_left_out': {
                'kinds': len(web[MOST_REQUESTS:]),
                'requests': sum(entry['calls'] for entry in web[MOST_REQUESTS:])},
        }

    def _meters(self, kind: str, start: str, end: str) -> List[Row]:
        """The hourly totals of one kind, the ones that took most time first."""
        # Whole hours: the one a period begins in belongs to it, and not to the one before.
        start = _hour(start)
        end = end if end == self.end else _hour(end)
        found: Dict[str, Row] = {}
        parts: Dict[str, Dict[str, Row]] = {}
        for row in self.rows('SELECT name, operation, calls, failed, slow, total_ms, max_ms, '
                             'answers, outcomes, spread FROM app_meter_hour WHERE hour >= ? '
                             'AND hour < ? AND kind = ? AND rehearsal = ? '
                             'AND (? IS NULL OR version = ?)',
                             (start, end, kind, self.rehearsal, self.version, self.version)):
            _add_hour(found.setdefault(row['name'], _no_hours()), row)
            if row['operation']:
                _add_hour(parts.setdefault(row['name'], {}).setdefault(
                    row['operation'], _no_hours()), row)
        return [{
            'name': services.get(name).tag if kind == 'call' else name, **_told(entry),
            **({'operations': [{'operation': operation, **_told(part)}
                               for operation, part in _slowest_first(parts[name])[:MOST_GROUPS]]}
               if name in parts else {}),
        } for name, entry in _slowest_first(found)]

    def totals(self) -> List[Row]:
        """
        What is kept for good, for the days of this period: each record by kind and by
        reason, with its sums. The whole days of the period before it stand beside it.
        """
        found: Dict[Tuple, Row] = {}
        for row in self.rows(
                'SELECT day, service, event, kind, outcome, why, measure, n, total, low, high, '
                'spread FROM app_stat_day WHERE day >= ? AND rehearsal = ? '
                'AND (? IS NULL OR version = ?)',
                (self.before[:10], self.rehearsal, self.version, self.version)):
            entry = found.setdefault((row['service'], row['event'], row['kind']), {
                'times': 0, 'before': 0, 'outcomes': Counter(), 'sums': {}})
            counts = not row['measure']
            if row['day'] < self.since[:10]:
                entry['before'] += row['n'] if counts else 0
            elif counts:
                entry['times'] += row['n']
                entry['outcomes'][measures.joined((row['outcome'], row['why']))] += row['n']
            else:
                entry['sums'][row['measure']] = entry['sums'].get(
                    row['measure'], measures.Sum()).plus(measures.Sum(
                        row['n'], row['total'], row['low'], row['high'],
                        _facts({'facts': row['spread']})))
        return [{
            'service': services.get(service).tag, 'event': event,
            'kind': self._kind(kind) or None, 'times': entry['times'],
            'times_before': entry['before'], 'outcomes': dict(entry['outcomes']),
            'sums': {name: {
                'known_for': total.n, 'sum': round(total.total, 1), 'low': total.low,
                'high': total.high, **measures.percentiles(total.spread, total.low, total.high),
            } for name, total in sorted(entry['sums'].items())},
        } for (service, event, kind), entry in sorted(found.items())]

    def _kind(self, kind: str) -> str:
        """Fixed words of the code, as far as anyone knows: so looked at once more."""
        return measures.joined(self.hide.word(part) for part in kind.split(' · '))

    def log(self) -> Row:
        """What the log says beside the records: lines per part, and errors without a record."""
        if self.log_file is None:
            return {'not_available': 'No log file was given'}
        since = (self.now - timedelta(days=self.days)).astimezone().isoformat(timespec='milliseconds')
        lines: Counter = Counter()
        groups: Dict[Tuple, Row] = {}
        locked = total = size = 0
        oldest, cut = None, False
        version = f'"version": "{self.version}"'.encode() if self.version else b''
        for line, stopped in log_files.headers(self.log_file, since, self.log_bytes):
            cut = cut or stopped
            if version and version not in line:
                continue
            total, size = total + 1, size + len(line)
            head = _HEAD.match(line)
            if not head:
                continue
            oldest, level, service = (part.decode() for part in head.groups())
            lines[(service, level)] += 1
            if level in ('DEBUG', 'INFO'):
                continue
            locked += b'database is locked' in line
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get('event'):
                continue  # It is a record already
            said = self.hide.text(entry.get('message'))
            error = (entry.get('error') or {}).get('type')
            group = groups.setdefault((service, level, _shape(said)), {
                'service': services.get(service).tag, 'level': level, 'times': 0,
                'last_at': entry['at'], 'message': said[:400], 'error': error,
                'source': entry.get('source'), 'jobs': []})
            group['times'] += 1
            group['first_at'] = entry['at']
            if entry.get('job') and entry['job'] not in group['jobs'] \
                    and len(group['jobs']) < MOST_IDS:
                group['jobs'].append(entry['job'])
        per_service: Dict[str, Dict[str, int]] = {}
        for (service, level), count in lines.most_common():
            per_service.setdefault(services.get(service).tag, {})[level] = count
        ordered = sorted(groups.values(), key=lambda group: (
            group['level'] not in ('ERROR', 'CRITICAL'), -group['times']))
        return {'lines': total, 'megabytes': round(size / 1e6, 1), 'reaches_back_to': oldest,
                'older_lines_left_out': cut, 'lines_per_service': per_service,
                'database_was_locked': locked, 'without_a_record': ordered[:MOST_GROUPS]}

    def gaps(self) -> Row:
        """What this report cannot know."""
        lost = self.events('records.lost', self.since, self.end)
        first = self.rows('SELECT MIN(at) AS at FROM app_event')[0]['at']
        who = {table: {row['service'] for row in self.rows(
            f'SELECT DISTINCT service FROM {table} WHERE day >= ? AND rehearsal = ? '
            'AND (? IS NULL OR version = ?)',
            (self.since[:10], self.rehearsal, self.version, self.version))}
            for table in ('app_event_day', 'app_stat_day')}
        spoke, counted = who['app_event_day'], who['app_stat_day']
        why: Counter = Counter()
        for row in lost:
            facts = row['facts']
            why[facts.get('why') or 'log_file'] += (facts.get('records') or 0) + (
                facts.get('lines') or 0)
        return {
            'records_lost': sum(row['facts'].get('records') or 0 for row in lost),
            'log_lines_lost': sum(row['facts'].get('lines') or 0 for row in lost),
            'lost_by_reason': dict(why),
            'records_begin_after_the_period_began': bool(first is None or first > self.since),
            'details_begin_at': first,
            # Called or asked, and nothing worth a record happened: healthy.
            'services_only_counted': [service.tag for name, service in services.SERVICES.items()
                                      if name in counted - spoke],
            'services_not_seen': [service.tag for name, service in services.SERVICES.items()
                                  if name not in counted | spoke],
            'hours_without_a_version': self.rows(
                "SELECT COUNT(DISTINCT hour) AS n FROM app_meter_hour WHERE version = '' "
                'AND hour >= ?', (_hour(self.since),))[0]['n'],
        }


_HEAD = re.compile(rb'^\{"at": "([^"]+)", "level": "(\w+)", "service": "(\w+)"')


def _shape(text: str) -> str:
    """The same sentence about another file or number is the same problem."""
    return re.sub(r'\d+', 'N', _IDS.sub('ID', text))[:200]


# ------------------------------------------------------------------ for a person

def _copied(copies: Row) -> str:
    good, broke = copies['gigabytes'], copies['gigabytes_in_failed_passes']
    said = 'not known' if good is None else f'{good} GB'
    if copies['without_a_size'] and good is not None:
        said += f", without {copies['without_a_size']} of unknown size"
    return said + (f' (and {broke} GB in runs that broke off, maybe the same)' if broke else '')


def as_text(report: Row) -> str:
    """The short form. Everything is in the JSON."""
    out: List[str] = []

    def title(words: str) -> None:
        out.extend(['', words.upper()])

    def part(name: str) -> Any:
        found = report.get(name)
        return None if isinstance(found, dict) and 'not_available' in found else found

    about = part('about') or {}
    out.append(f"DragonCP, the last {about.get('days', 0):g} days until {about.get('to', '')[:16]} UTC "
               f"({about.get('installation', '')})")
    out.append(str(about.get('names', '')))

    health = part('health')
    if health:
        title('Health')
        out.append(f"{len(health['starts'])} starts, {len(health['crashes'])} after a crash, "
                   f"{len(health['stopped_because_broken'])} stopped because it was stuck")
        for name in ('app_memory_mb', 'machine_free_mb', 'database_mb'):
            found = health['numbers'].get(name)
            if found:
                out.append(f"{name.replace('_', ' ')}: {found['low']} to {found['high']}, "
                           f"average {found['first_day_average']} on the first day and "
                           f"{found['last_day_average']} on the last")

    problems = part('problems')
    title('What failed')
    for group in (problems or [])[:15]:
        jobs = f" [{', '.join(group['jobs'][-2:])}]" if group['jobs'] else ''
        out.append(f"{group['times']} x {group['service']}: {group['reason']} "
                   f"({group['event']}, last {group['last_at'][:16]}){jobs}")
    if not problems:
        out.append('Nothing' if problems is not None else 'Not available')

    log = part('log')
    if log:
        title('Errors in the log without a record')
        errors = [group for group in log['without_a_record'] if group['level'] != 'WARNING']
        for group in errors[:10]:
            out.append(f"{group['times']} x {group['service']}: {group['message']} "
                       f"({group['source']}, last {group['last_at'][:16]})")
        if not errors:
            out.append('None')
        if log['older_lines_left_out']:
            out.append(f"The log was only read back to {log['reaches_back_to']}")

    unfinished = part('unfinished')
    if unfinished:
        title('Unfinished')
        for name, found in unfinished.items():
            out.append(f"{name.replace('_', ' ')}: {len(found)}")

    trends = part('trends')
    if trends:
        title('Now and the period before')
        now, before = trends['this_period'], trends['period_before']
        out.append(f"syncs: {now['syncs']['ended'] or 'none'}, before: {before['syncs']['ended'] or 'none'}")
        out.append(f"copied: {_copied(now['copies'])}, before: {_copied(before['copies'])}")
        earlier = {entry['name']: entry for entry in before['calls_to_services']}
        for entry in now['calls_to_services']:
            then = earlier.get(entry['name'])
            out.append(f"{entry['name']}: {entry['calls']} calls, {entry['failed_percent']}% failed, "
                       f"{entry['average_ms']} ms"
                       + (f", 95% within {entry['p95_ms']} ms" if entry['p95_ms'] is not None else '')
                       + (f", before {then['failed_percent']}% and {then['average_ms']} ms" if then else ''))

    jobs = [entry for entry in part('jobs_on_the_clock') or []
            if entry['failures'] or entry['still_running_when_due']]
    if jobs:
        title('Jobs on the clock with trouble')
        out.extend(f"{entry['job']}: {entry['failures']} of {entry['runs']} runs failed, "
                   f"{entry['still_running_when_due']} times still running when due"
                   for entry in jobs)

    coverage = part('coverage')
    if coverage:
        title('Never ran, though it should at some time')
        silent: Dict[str, List[str]] = {}
        for entry in coverage:
            if entry['state'] == 'never ran' and entry['expected']:
                silent.setdefault(entry['service'], []).append(entry['event'])
        out.extend(f"{service}: {', '.join(names)}" for service, names in silent.items())
        if not silent:
            out.append('Nothing')

    gaps = part('gaps')
    if gaps:
        title('What this report cannot know')
        out.append(f"{gaps['records_lost']} records and {gaps['log_lines_lost']} log lines were lost")
        if gaps['services_not_seen']:
            out.append(f"No sign at all of: {', '.join(gaps['services_not_seen'])}")
        if gaps['records_begin_after_the_period_began']:
            out.append('Records began after this period did, so the numbers are too low')
    return '\n'.join(out) + '\n'
