#!/usr/bin/env python3
"""
Storage for records and numbers over time.

    app_event       one row per record, with its facts, for EVENT_DAYS
    app_event_day   how often each event happened per day, version and outcome,
                    for good: "never ran" has to stay true after the details go
    app_stat_day    the same, split by kind and reason, with sums and how the values
                    were spread, for good (`telemetry/measures.py`)
    app_once        what a job's one closing record added to the two above, so that a
                    second one for the same job can take its place
    app_meter_hour  calls, web requests, jobs and waits, added up per hour
    app_health      memory, load and queue lengths every few minutes
    app_health_day  the low, average and high of each health number per day

Days and hours are in UTC, like every other time in the database.
"""

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from telemetry.measures import Sum, add_spread, one

EVENT_DAYS = 180
METER_DAYS = 365
HEALTH_DAYS = 30

_EVENT_COLUMNS = ('at', 'version', 'service', 'event', 'outcome', 'reason', 'message',
                  'job', 'trace', 'rehearsal', 'facts')

_DAY_KEY = ('day', 'version', 'service', 'event', 'outcome', 'rehearsal')
_STAT_KEY = ('day', 'version', 'service', 'event', 'kind', 'outcome', 'why', 'rehearsal')
#: The measure that is only "how often". The others have a sum and a spread as well.
TIMES = ''


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec='milliseconds')


class TelemetryStore:
    def __init__(self, db_manager):
        self.db = db_manager

    # --------------------------------------------------------------- records

    def add(self, rows: Sequence[Dict[str, Any]]) -> None:
        """Save records and their share of the daily totals, all or none."""
        conn = self.db.get_connection()
        try:
            # One a job can have only once is written alone: its row number is needed.
            conn.executemany(_INSERT, [[row[name] for name in _EVENT_COLUMNS] for row in rows
                                       if row['detail'] and not row['once']])
            stats: Dict[Tuple, Sum] = {}
            for row in rows:
                day = {**row, 'day': row['at'][:10]}
                if row['once']:
                    # Before this one is counted: what is left is compared with the count.
                    self._replace_earlier(conn, day)
                self._count_day(conn, [day[name] for name in _DAY_KEY], row['at'])
                mine = _measures([day[name] for name in _STAT_KEY], row['numbers'])
                if row['once']:
                    # At once: the next one for this job can be in the same batch, and
                    # takes back what is in the table.
                    self._add_stats(conn, mine)
                    continue
                for key, more in mine.items():
                    _add_to(stats, key, more)
            self._add_stats(conn, stats)
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _count_day(conn, key: Sequence[Any], at: str) -> None:
        conn.execute(
            "INSERT INTO app_event_day (day, version, service, event, outcome, rehearsal, "
            "n, first_at, last_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?) "
            "ON CONFLICT(day, version, service, event, outcome, rehearsal) DO UPDATE SET "
            "n = n + 1, first_at = MIN(first_at, excluded.first_at), "
            "last_at = MAX(last_at, excluded.last_at)", (*key, at, at))

    def _replace_earlier(self, conn, row: Dict[str, Any]) -> None:
        """
        Take an earlier record of this name for this job out of the totals, and mark it.

        A sync that was refused and then started anyway ends twice, and a backup's end
        can be written twice after a busy database. Only the last one is how it ended.
        """
        before = conn.execute('SELECT event_id, took FROM app_once WHERE event = ? AND job = ?',
                              (row['event'], row['once'])).fetchone()
        if before:
            conn.execute('DELETE FROM app_once WHERE event = ? AND job = ?',
                         (row['event'], row['once']))
            if before['event_id']:
                conn.execute('UPDATE app_event SET superseded = 1 WHERE id = ?',
                             (before['event_id'],))
            self._take_back(conn, row['event'], json.loads(before['took']))
        event_id = None
        if row['detail']:
            event_id = conn.execute(_INSERT, [row[name] for name in _EVENT_COLUMNS]).lastrowid
        conn.execute(
            'INSERT INTO app_once (event, job, at, event_id, took) VALUES (?, ?, ?, ?, ?) '
            'ON CONFLICT(event, job) DO UPDATE SET at = excluded.at, '
            'event_id = excluded.event_id, took = excluded.took',
            (row['event'], row['once'], row['at'], event_id, json.dumps({
                'day': [row[name] for name in _DAY_KEY],
                'stat': [row[name] for name in _STAT_KEY], 'numbers': row['numbers']})))

    def _take_back(self, conn, event: str, took: Dict[str, Any]) -> None:
        """
        One record out of its day's totals.

        What is left of that day is read again for the first and last time and for the
        lowest and highest value. When not all of it can be (numbers from before
        `app_once` was there), they are unknown: '' and NULL.
        """
        day = took['day'][0]
        left = [(row['at'], json.loads(row['took'])) for row in conn.execute(
            'SELECT at, took FROM app_once WHERE event = ? AND substr(at, 1, 10) = ?',
            (event, day))]

        where = ' AND '.join(f'{name} = ?' for name in _DAY_KEY)
        conn.execute(f'UPDATE app_event_day SET n = n - 1 WHERE {where}', took['day'])
        conn.execute(f'DELETE FROM app_event_day WHERE n <= 0 AND {where}', took['day'])
        times = [at for at, other in left if other['day'] == took['day']]
        conn.execute(
            f"UPDATE app_event_day SET first_at = CASE WHEN n = ? THEN ? ELSE '' END, "
            f"last_at = CASE WHEN n = ? THEN ? ELSE '' END WHERE {where}",
            (len(times), min(times, default=''), len(times), max(times, default=''),
             *took['day']))

        same: Dict[Tuple, Sum] = {}
        for _, other in left:
            if other['stat'] == took['stat']:
                for key, more in _measures(other['stat'], other['numbers']).items():
                    _add_to(same, key, more)
        self._add_stats(conn, _measures(took['stat'], took['numbers']), left=same)

    @staticmethod
    def _add_stats(conn, stats: Dict[Tuple, Sum],
                   left: Optional[Dict[Tuple, Sum]] = None) -> None:
        """Add to the day's numbers. With `left`: take out, and `left` is what should remain."""
        columns = (*_STAT_KEY, 'measure')
        where = ' AND '.join(f'{name} = ?' for name in columns)
        for key, more in stats.items():
            row = conn.execute(f'SELECT n, total, low, high, spread FROM app_stat_day WHERE {where}',
                               key).fetchone()
            there = Sum(row['n'], row['total'], row['low'], row['high'],
                        json.loads(row['spread'])) if row else Sum()
            total = there.plus(more) if left is None else there.minus(more)
            if left and key in left and left[key].n == total.n:
                total = left[key]
            if total.n <= 0:
                conn.execute(f'DELETE FROM app_stat_day WHERE {where}', key)
                continue
            conn.execute(
                f"INSERT OR REPLACE INTO app_stat_day ({', '.join(columns)}, n, total, low, "
                f"high, spread) VALUES ({', '.join('?' for _ in columns)}, ?, ?, ?, ?, ?)",
                (*key, *total[:4], json.dumps(total.spread, sort_keys=True)))

    def last(self, event: str) -> Optional[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            row = conn.execute("SELECT * FROM app_event WHERE event = ? "
                               "ORDER BY id DESC LIMIT 1", (event,)).fetchone()
        return dict(row) if row else None

    def last_sign_of_life(self) -> Optional[str]:
        """When the app last wrote anything here."""
        with self.db.get_connection() as conn:
            row = conn.execute("SELECT MAX(at) AS at FROM (SELECT MAX(at) AS at FROM app_event "
                               "UNION ALL SELECT MAX(at) FROM app_health)").fetchone()
        return row['at'] if row else None

    # --------------------------------------------------------------- numbers

    def add_meters(self, rows: Iterable[Any], version: str) -> None:
        """
        Add to the hourly totals, and to the daily ones that stay.

        `rows` come from `telemetry/meters.py`: hour, kind, name, operation,
        whether it was a rehearsal, and the counts.
        """
        conn = self.db.get_connection()
        try:
            stats: Dict[Tuple, Sum] = {}
            for hour, kind, name, operation, rehearsal, more in rows:
                key = (hour, version, kind, name, operation, rehearsal)
                found = conn.execute(
                    'SELECT answers, outcomes, spread FROM app_meter_hour WHERE hour = ? '
                    'AND version = ? AND kind = ? AND name = ? AND operation = ? '
                    'AND rehearsal = ?', key).fetchone()
                sums = [json.loads(found[column]) if found else {}
                        for column in ('answers', 'outcomes', 'spread')]
                for into, extra in zip(sums, (more['answers'], more['outcomes'], more['spread'])):
                    add_spread(into, extra)
                conn.execute(
                    'INSERT INTO app_meter_hour (hour, version, kind, name, operation, rehearsal, '
                    'calls, failed, slow, total_ms, max_ms, answers, outcomes, spread) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) '
                    'ON CONFLICT(hour, version, kind, name, operation, rehearsal) DO UPDATE SET '
                    'calls = calls + excluded.calls, failed = failed + excluded.failed, '
                    'slow = slow + excluded.slow, total_ms = total_ms + excluded.total_ms, '
                    'max_ms = MAX(max_ms, excluded.max_ms), answers = excluded.answers, '
                    'outcomes = excluded.outcomes, spread = excluded.spread',
                    (*key, more['calls'], more['failed'], more['slow'], more['total_ms'],
                     more['max_ms'], *(json.dumps(part, sort_keys=True) for part in sums)))
                for service, event, what, outcome, why, took in more['daily']:
                    day = (hour[:10], version, service, event, what, outcome, why, rehearsal)
                    _add_to(stats, (*day, TIMES), Sum(took.n))
                    known = sum(took.spread.values())
                    if known:
                        _add_to(stats, (*day, 'took_ms'), took._replace(n=known))
            self._add_stats(conn, stats)
            conn.commit()
        finally:
            conn.close()

    def add_health(self, at: datetime, numbers: Dict[str, Any], version: str = '') -> None:
        """One reading, and its share of the day's low, average and high."""
        stamp = _iso(at)
        conn = self.db.get_connection()
        try:
            conn.execute("INSERT INTO app_health (at, version, numbers) VALUES (?, ?, ?)",
                         (stamp, version, json.dumps(numbers)))
            conn.executemany(
                "INSERT INTO app_health_day (day, version, name, low, high, total, readings) "
                "VALUES (?, ?, ?, ?, ?, ?, 1) ON CONFLICT(day, version, name) DO UPDATE SET "
                "low = MIN(low, excluded.low), high = MAX(high, excluded.high), "
                "total = total + excluded.total, readings = readings + 1",
                [(stamp[:10], version, name, value, value, value) for name, value in numbers.items()
                 if isinstance(value, (int, float)) and not isinstance(value, bool)])
            conn.commit()
        finally:
            conn.close()

    # -------------------------------------------------------------- cleaning

    def clean(self, now: datetime) -> Dict[str, int]:
        """
        Remove old details. The daily totals are never touched, nor the last start
        and stop: the next start needs them to say how this run ended.
        """
        removed = {}
        with self.db.get_connection() as conn:
            for table, column, days in (('app_event', 'at', EVENT_DAYS),
                                        ('app_once', 'at', EVENT_DAYS),
                                        ('app_meter_hour', 'hour', METER_DAYS),
                                        ('app_health', 'at', HEALTH_DAYS)):
                removed[table] = conn.execute(
                    f"DELETE FROM {table} WHERE {column} < ?" + (
                        " AND id NOT IN (SELECT MAX(id) FROM app_event WHERE event IN "
                        "('app.started', 'app.stopped') GROUP BY event)"
                        if table == 'app_event' else ''),
                    (_iso(now - timedelta(days=days)),)).rowcount
            conn.commit()
        return removed

    # --------------------------------------------------------------- reading

    def rows(self, sql: str, values: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            return [dict(row) for row in conn.execute(sql, tuple(values)).fetchall()]


_INSERT = (f"INSERT INTO app_event ({', '.join(_EVENT_COLUMNS)}) "
           f"VALUES ({', '.join('?' for _ in _EVENT_COLUMNS)})")


def _measures(key: Sequence[Any], numbers: Dict[str, float]) -> Dict[Tuple, Sum]:
    """What one record adds: that it happened, and each of its numbers."""
    return {(*key, name): one(value) for name, value in ((TIMES, None), *numbers.items())}


def _add_to(sums: Dict[Tuple, Sum], key: Tuple, more: Sum) -> None:
    sums[key] = sums.get(key, Sum()).plus(more)
