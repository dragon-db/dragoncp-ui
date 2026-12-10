#!/usr/bin/env python3
"""
Storage for the storage monitor: every disk reading, and what was last said.

`storage_reading` holds one row per disk per check, failed ones included, for
90 days. It feeds the dashboard (which never asks a disk itself), the change
over 24 hours and the "full in about N days" forecast.

`storage_state` is the monitor's memory across restarts: which band each disk
is in, and which reminder was last sent. Without it a restart would send every
alert again, or skip the day's reminder.
"""

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


class StorageStore:
    def __init__(self, db_manager):
        self.db = db_manager

    # ------------------------------------------------------------- readings

    def add_reading(self, disk_key: str, *, ok: bool, at: datetime,
                    used_bytes: Optional[int] = None, total_bytes: Optional[int] = None,
                    free_bytes: Optional[int] = None, source: str = '',
                    error: str = '') -> None:
        with self.db.get_connection() as conn:
            conn.execute(
                "INSERT INTO storage_reading (disk_key, used_bytes, total_bytes, free_bytes, "
                "source, ok, error, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (disk_key, used_bytes, total_bytes, free_bytes, source, int(bool(ok)),
                 (error or '')[:500], _iso(at)))
            conn.commit()

    def latest(self, disk_key: str, ok_only: bool = False) -> Optional[Dict[str, Any]]:
        where = "disk_key = ?" + (" AND ok = 1" if ok_only else "")
        with self.db.get_connection() as conn:
            row = conn.execute(
                f"SELECT * FROM storage_reading WHERE {where} ORDER BY at DESC, id DESC LIMIT 1",
                (disk_key,)).fetchone()
        return dict(row) if row else None

    def at_or_before(self, disk_key: str, moment: datetime) -> Optional[Dict[str, Any]]:
        """The newest good reading no later than `moment`."""
        with self.db.get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM storage_reading WHERE disk_key = ? AND ok = 1 AND at <= ? "
                "ORDER BY at DESC, id DESC LIMIT 1", (disk_key, _iso(moment))).fetchone()
        return dict(row) if row else None

    def oldest_since(self, disk_key: str, moment: datetime) -> Optional[Dict[str, Any]]:
        """The oldest good reading no earlier than `moment`."""
        with self.db.get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM storage_reading WHERE disk_key = ? AND ok = 1 AND at >= ? "
                "ORDER BY at ASC, id ASC LIMIT 1", (disk_key, _iso(moment))).fetchone()
        return dict(row) if row else None

    def history(self, disk_key: str, since: datetime) -> List[Dict[str, Any]]:
        """Good readings since `since`, oldest first."""
        with self.db.get_connection() as conn:
            rows = conn.execute(
                "SELECT used_bytes, total_bytes, free_bytes, at FROM storage_reading "
                "WHERE disk_key = ? AND ok = 1 AND at >= ? ORDER BY at ASC, id ASC",
                (disk_key, _iso(since))).fetchall()
        return [dict(r) for r in rows]

    def prune(self, now: datetime, keep_days: int = 90) -> int:
        with self.db.get_connection() as conn:
            cursor = conn.execute("DELETE FROM storage_reading WHERE at < ?",
                                  (_iso(now - timedelta(days=keep_days)),))
            conn.commit()
            return cursor.rowcount or 0

    # ---------------------------------------------------------------- state

    def get_state(self, key: str) -> Dict[str, Any]:
        with self.db.get_connection() as conn:
            row = conn.execute("SELECT data FROM storage_state WHERE key = ?",
                               (key,)).fetchone()
        if not row:
            return {}
        try:
            data = json.loads(row[0] or '{}')
        except (TypeError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def set_state(self, key: str, data: Dict[str, Any], now: datetime) -> None:
        with self.db.get_connection() as conn:
            conn.execute(
                "INSERT INTO storage_state (key, data, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET data = excluded.data, "
                "updated_at = excluded.updated_at",
                (key, json.dumps(data, default=str), _iso(now)))
            conn.commit()
