#!/usr/bin/env python3
"""
Storage for records and numbers over time.

    app_event       one row per record, with its facts, for EVENT_DAYS
    app_event_day   how often each event happened per day, version and outcome,
                    for good: "never ran" has to stay true after the details go
    app_meter_hour  calls to each service and web requests, added up per hour
    app_health      memory, load and queue lengths every few minutes
    app_health_day  the low, average and high of each health number per day

Days and hours are in UTC, like every other time in the database.
"""

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

EVENT_DAYS = 180
METER_DAYS = 365
HEALTH_DAYS = 30

_EVENT_COLUMNS = ('at', 'version', 'service', 'event', 'outcome', 'reason', 'message',
                  'job', 'trace', 'rehearsal', 'facts')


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
            conn.executemany(
                f"INSERT INTO app_event ({', '.join(_EVENT_COLUMNS)}) "
                f"VALUES ({', '.join('?' for _ in _EVENT_COLUMNS)})",
                [[row[name] for name in _EVENT_COLUMNS] for row in rows if row['detail']])
            conn.executemany(
                "INSERT INTO app_event_day (day, version, service, event, outcome, rehearsal, "
                "n, first_at, last_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?) "
                "ON CONFLICT(day, version, service, event, outcome, rehearsal) DO UPDATE SET "
                "n = n + 1, first_at = MIN(first_at, excluded.first_at), "
                "last_at = MAX(last_at, excluded.last_at)",
                [(row['at'][:10], row['version'], row['service'], row['event'], row['outcome'],
                  row['rehearsal'], row['at'], row['at']) for row in rows])
            conn.commit()
        finally:
            conn.close()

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

    def add_meters(self, rows: Iterable[Tuple[str, str, str, Dict[str, Any]]]) -> None:
        """Add to the hourly totals. Each row: hour, kind, name, the counts."""
        conn = self.db.get_connection()
        try:
            for hour, kind, name, more in rows:
                found = conn.execute(
                    "SELECT answers FROM app_meter_hour WHERE hour = ? AND kind = ? "
                    "AND name = ?", (hour, kind, name)).fetchone()
                answers = json.loads(found['answers'] or '{}') if found else {}
                for answer, count in more['answers'].items():
                    answers[answer] = answers.get(answer, 0) + count
                conn.execute(
                    "INSERT INTO app_meter_hour (hour, kind, name, calls, failed, slow, "
                    "total_ms, max_ms, answers) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(hour, kind, name) DO UPDATE SET calls = calls + excluded.calls, "
                    "failed = failed + excluded.failed, slow = slow + excluded.slow, "
                    "total_ms = total_ms + excluded.total_ms, "
                    "max_ms = MAX(max_ms, excluded.max_ms), answers = excluded.answers",
                    (hour, kind, name, more['calls'], more['failed'], more['slow'],
                     more['total_ms'], more['max_ms'], json.dumps(answers, sort_keys=True)))
            conn.commit()
        finally:
            conn.close()

    def add_health(self, at: datetime, numbers: Dict[str, Any]) -> None:
        """One reading, and its share of the day's low, average and high."""
        stamp = _iso(at)
        conn = self.db.get_connection()
        try:
            conn.execute("INSERT INTO app_health (at, numbers) VALUES (?, ?)",
                         (stamp, json.dumps(numbers)))
            conn.executemany(
                "INSERT INTO app_health_day (day, name, low, high, total, readings) "
                "VALUES (?, ?, ?, ?, ?, 1) ON CONFLICT(day, name) DO UPDATE SET "
                "low = MIN(low, excluded.low), high = MAX(high, excluded.high), "
                "total = total + excluded.total, readings = readings + 1",
                [(stamp[:10], name, value, value, value) for name, value in numbers.items()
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
