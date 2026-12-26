#!/usr/bin/env python3
"""
Storage for the Backup Engine: runs, their stages, their records and their files.

A run is one pass through the backup flow: a sync's old files being kept, a
restore, an undo, an auto-delete sweep. Everything a person or a program might
ask about it later is written here as it happens, never rebuilt afterwards:

    backup_run         one row per run: who asked, for what, how it ended
    backup_run_stage   where each of the seven stages got to, and why
    backup_run_event   the records: a fixed event name, an outcome, the facts
    backup_run_item    one row per FILE: the library it belongs to, its exact
                       path, the title, season and episode, and where it went

The item table is what lets a restore be undone: it holds both halves of
every swap.
"""

import json
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence

from services import records
from services.backup_engine.stages import (
    LIVE_STATES,
    PENDING,
    STAGE_DONE,
    STAGE_IDS,
)

#: A run's records are read by people too. One pathological run must not be
#: able to grow without bound.
MAX_EVENTS_PER_RUN = 2000

ITEM_PLANNED = 'planned'
ITEM_DONE = 'done'
ITEM_FAILED = 'failed'
ITEM_SKIPPED = 'skipped'

_RUN_JSON = ('options',)
_ITEM_COLUMNS = (
    'run_id', 'seq', 'action', 'state', 'reason', 'library', 'library_path', 'title',
    'season_number', 'episode_number', 'role', 'size', 'from_path', 'to_path',
    'capture_id', 'method', 'placed_size', 'placed_mtime', 'data',
)


#: A path whose name is not valid UTF-8 cannot be a text column. The column
#: holds it readable, and the path itself is kept here, inside `data`.
_PATH_COLUMNS = ('from_path', 'to_path')
_EXACT_PATHS = 'exact_paths'


def _exact_paths(fields: Dict[str, Any], known: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Which of a file line's paths have to be kept beside their readable form."""
    exact = dict(known or {})
    for name in _PATH_COLUMNS:
        if name in fields:
            exact.pop(name, None)
            if fields[name] != records.readable(fields[name]):
                exact[name] = fields[name]
    return exact


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dumps(value: Any) -> Optional[str]:
    if value is None:
        return None
    try:
        return json.dumps(value, default=str)
    except (TypeError, ValueError):
        return json.dumps(str(value))


def _loads(value: Optional[str], fallback: Any) -> Any:
    if value in (None, ''):
        return fallback
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


class BackupRunStore:
    """Reads and writes backup runs."""

    def __init__(self, db_manager):
        self.db = db_manager

    # ------------------------------------------------------------------ runs

    @staticmethod
    def _row(row) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        data = dict(row)
        data['options'] = _loads(data.get('options'), {})
        return data

    def create(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Insert a run and a pending row for every stage. Returns the run."""
        now = utc_now_iso()
        row = dict(data)
        row.setdefault('created_at', now)
        row['updated_at'] = now
        row['options'] = _dumps(row.get('options') or {})
        row = {key: records.readable(value) for key, value in row.items()}
        columns = list(row.keys())
        with self.db.get_connection() as conn:
            conn.execute(
                f"INSERT INTO backup_run ({', '.join(columns)}) "
                f"VALUES ({', '.join('?' for _ in columns)})",
                [row[c] for c in columns])
            conn.executemany(
                "INSERT OR IGNORE INTO backup_run_stage (run_id, stage, status, updated_at) "
                "VALUES (?, ?, ?, ?)",
                [(row['run_id'], stage, PENDING, now) for stage in STAGE_IDS])
            conn.commit()
        return self.get(row['run_id'])

    def get(self, run_id: str) -> Optional[Dict[str, Any]]:
        if not run_id:
            return None
        with self.db.get_connection() as conn:
            return self._row(conn.execute(
                "SELECT * FROM backup_run WHERE run_id = ?", (run_id,)).fetchone())

    def update(self, run_id: str, **fields) -> bool:
        if not fields:
            return False
        fields['updated_at'] = utc_now_iso()
        for name in _RUN_JSON:
            if name in fields and not isinstance(fields[name], str):
                fields[name] = _dumps(fields[name] or {})
        fields = {key: records.readable(value) for key, value in fields.items()}
        sets = ', '.join(f"{key} = ?" for key in fields)
        with self.db.get_connection() as conn:
            cursor = conn.execute(f"UPDATE backup_run SET {sets} WHERE run_id = ?",
                                  [*fields.values(), run_id])
            conn.commit()
            return cursor.rowcount > 0

    def merge_options(self, run_id: str, **values) -> Dict[str, Any]:
        run = self.get(run_id) or {}
        options = dict(run.get('options') or {})
        options.update(values)
        self.update(run_id, options=options)
        return options

    def waiting_for_transfer(self, transfer_id: str) -> Optional[Dict[str, Any]]:
        """The run opened for a copy that has not ended yet, if there is one."""
        if not transfer_id:
            return None
        with self.db.get_connection() as conn:
            return self._row(conn.execute(
                "SELECT * FROM backup_run WHERE transfer_id = ? AND state = 'waiting' "
                "ORDER BY id DESC LIMIT 1", (transfer_id,)).fetchone())

    def latest_for_transfer(self, transfer_id: str,
                            kinds: Optional[Sequence[str]] = None,
                            not_run: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """The newest run for a copy; `not_run` leaves one run out (the one asking)."""
        if not transfer_id:
            return None
        query = "SELECT * FROM backup_run WHERE transfer_id = ?"
        params: List[Any] = [transfer_id]
        if not_run:
            query += " AND run_id != ?"
            params.append(not_run)
        if kinds:
            query += f" AND kind IN ({', '.join('?' for _ in kinds)})"
            params.extend(kinds)
        with self.db.get_connection() as conn:
            return self._row(conn.execute(query + " ORDER BY id DESC LIMIT 1",
                                          params).fetchone())

    def runs_with_files_left(self, kind: str, reason: str,
                             limit: int = 100) -> List[Dict[str, Any]]:
        """Closed runs of a kind that left a file where it was for this reason, newest first."""
        with self.db.get_connection() as conn:
            return [self._row(r) for r in conn.execute(
                "SELECT * FROM backup_run WHERE kind = ? AND transfer_id IS NOT NULL "
                "AND run_id IN (SELECT run_id FROM backup_run_item WHERE state = ? "
                "AND reason = ?) ORDER BY id DESC LIMIT ?",
                (kind, ITEM_SKIPPED, reason, int(limit))).fetchall()]

    def live(self) -> List[Dict[str, Any]]:
        marks = ', '.join('?' for _ in LIVE_STATES)
        with self.db.get_connection() as conn:
            return [self._row(r) for r in conn.execute(
                f"SELECT * FROM backup_run WHERE state IN ({marks}) ORDER BY id ASC",
                list(LIVE_STATES)).fetchall()]

    def _filter(self, kinds=None, states=None, search=None, library=None, title=None,
                season=None, media_title_id=None):
        conditions, params = [], []
        if kinds:
            conditions.append(f"kind IN ({', '.join('?' for _ in kinds)})")
            params.extend(kinds)
        if states:
            conditions.append(f"state IN ({', '.join('?' for _ in states)})")
            params.extend(states)
        if library:
            conditions.append("library = ?")
            params.append(library)
        if media_title_id is not None:
            conditions.append("(media_title_id = ? OR (media_title_id IS NULL AND title = ?))")
            params.extend([media_title_id, title or ''])
        elif title:
            conditions.append("title = ?")
            params.append(title)
        if season is not None:
            conditions.append("(season_number = ? OR season_number IS NULL)")
            params.append(season)
        if search:
            term = f"%{search.strip().lower()}%"
            conditions.append("(LOWER(COALESCE(label, '')) LIKE ? OR LOWER(COALESCE(title, '')) "
                              "LIKE ? OR run_id LIKE ? OR COALESCE(source_ref, '') LIKE ?)")
            params.extend([term] * 4)
        where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
        return where, params

    def list(self, limit: int = 50, offset: int = 0, **filters) -> List[Dict[str, Any]]:
        where, params = self._filter(**filters)
        with self.db.get_connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM backup_run{where} ORDER BY id DESC LIMIT ? OFFSET ?",
                [*params, max(1, int(limit)), max(0, int(offset))]).fetchall()
        return [self._row(r) for r in rows]

    def count(self, **filters) -> int:
        where, params = self._filter(**filters)
        with self.db.get_connection() as conn:
            return conn.execute(f"SELECT COUNT(*) AS n FROM backup_run{where}",
                                params).fetchone()['n']

    def kind_counts(self) -> List[Dict[str, Any]]:
        """Per kind and end state: how many runs. The short production tally."""
        with self.db.get_connection() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT kind, state, COUNT(*) AS n, MAX(created_at) AS last_at "
                "FROM backup_run GROUP BY kind, state ORDER BY kind, state").fetchall()]

    # ---------------------------------------------------------------- stages

    def set_stage(self, run_id: str, stage: str, status: str,
                  summary: Optional[str] = None,
                  detail: Optional[Dict[str, Any]] = None) -> None:
        now = utc_now_iso()
        with self.db.get_connection() as conn:
            row = conn.execute(
                "SELECT started_at FROM backup_run_stage WHERE run_id = ? AND stage = ?",
                (run_id, stage)).fetchone()
            started_at = row['started_at'] if row else None
            if started_at is None and status != PENDING:
                started_at = now
            finished_at = now if status in STAGE_DONE else None
            conn.execute(
                "INSERT INTO backup_run_stage (run_id, stage, status, summary, detail, "
                "started_at, finished_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(run_id, stage) DO UPDATE SET status = excluded.status, "
                "summary = COALESCE(excluded.summary, backup_run_stage.summary), "
                "detail = COALESCE(excluded.detail, backup_run_stage.detail), "
                "started_at = excluded.started_at, finished_at = excluded.finished_at, "
                "updated_at = excluded.updated_at",
                (run_id, stage, status, records.readable(summary),
                 _dumps(records.readable(detail)), started_at,
                 finished_at, now))
            conn.commit()

    def stages(self, run_id: str) -> Dict[str, Dict[str, Any]]:
        with self.db.get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM backup_run_stage WHERE run_id = ?", (run_id,)).fetchall()
        out = {}
        for row in rows:
            data = dict(row)
            data['detail'] = _loads(data.get('detail'), None)
            out[data['stage']] = data
        return out

    def stage_strips(self, run_ids: Iterable[str]) -> Dict[str, Dict[str, str]]:
        ids = [r for r in run_ids if r]
        out: Dict[str, Dict[str, str]] = {run_id: {} for run_id in ids}
        if not ids:
            return out
        with self.db.get_connection() as conn:
            for start in range(0, len(ids), 400):
                batch = ids[start:start + 400]
                for row in conn.execute(
                        f"SELECT run_id, stage, status FROM backup_run_stage "
                        f"WHERE run_id IN ({', '.join('?' for _ in batch)})", batch).fetchall():
                    out.setdefault(row['run_id'], {})[row['stage']] = row['status']
        return out

    # ---------------------------------------------------------------- events

    def add_event(self, run_id: str, stage: str, event: str, outcome: str,
                  message: str, reason: Optional[str] = None, level: str = 'info',
                  data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        now = utc_now_iso()
        reason, message, data = (records.readable(value) for value in (reason, message, data))
        with self.db.get_connection() as conn:
            cursor = conn.execute(
                "INSERT INTO backup_run_event (run_id, stage, event, outcome, reason, "
                "level, message, data, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, stage, event, outcome, reason, level, message, _dumps(data), now))
            event_id = cursor.lastrowid
            count = conn.execute(
                "SELECT COUNT(*) AS n FROM backup_run_event WHERE run_id = ?",
                (run_id,)).fetchone()['n']
            if count > MAX_EVENTS_PER_RUN:
                conn.execute(
                    "DELETE FROM backup_run_event WHERE id IN (SELECT id FROM backup_run_event "
                    "WHERE run_id = ? ORDER BY id ASC LIMIT ?)",
                    (run_id, count - MAX_EVENTS_PER_RUN))
            conn.commit()
        return {'id': event_id, 'run_id': run_id, 'stage': stage, 'event': event,
                'outcome': outcome, 'reason': reason, 'level': level, 'message': message,
                'data': data, 'created_at': now}

    def events(self, run_id: str, after_id: int = 0,
               limit: Optional[int] = None) -> List[Dict[str, Any]]:
        query = "SELECT * FROM backup_run_event WHERE run_id = ? AND id > ? ORDER BY id ASC"
        params: List[Any] = [run_id, int(after_id or 0)]
        if limit:
            query += " LIMIT ?"
            params.append(int(limit))
        with self.db.get_connection() as conn:
            rows = conn.execute(query, params).fetchall()
        out = []
        for row in rows:
            data = dict(row)
            data['data'] = _loads(data.get('data'), None)
            out.append(data)
        return out

    def event_tallies(self) -> List[Dict[str, Any]]:
        """Per event name and outcome: how often, first and last time."""
        with self.db.get_connection() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT event, outcome, COUNT(*) AS n, MIN(created_at) AS first_at, "
                "MAX(created_at) AS last_at FROM backup_run_event "
                "GROUP BY event, outcome").fetchall()]

    # ----------------------------------------------------------------- items

    @staticmethod
    def _item(row) -> Dict[str, Any]:
        data = dict(row)
        data['data'] = _loads(data.get('data'), {})
        data.update(data['data'].pop(_EXACT_PATHS, None) or {})
        return data

    def add_items(self, run_id: str, items: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Write the files of a run, in order. Returns them with their ids."""
        if not items:
            return []
        now = utc_now_iso()
        with self.db.get_connection() as conn:
            start = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS n FROM backup_run_item WHERE run_id = ?",
                (run_id,)).fetchone()['n']
            for offset, item in enumerate(items, start=1):
                row = {key: item.get(key) for key in _ITEM_COLUMNS}
                row['run_id'] = run_id
                row['seq'] = start + offset
                row['state'] = row['state'] or ITEM_PLANNED
                facts = dict(item.get('data') or {})
                exact = _exact_paths(row)
                if exact:
                    facts[_EXACT_PATHS] = exact
                row['data'] = _dumps(facts)
                row = {key: records.readable(value) for key, value in row.items()}
                conn.execute(
                    f"INSERT INTO backup_run_item ({', '.join(_ITEM_COLUMNS)}, updated_at) "
                    f"VALUES ({', '.join('?' for _ in _ITEM_COLUMNS)}, ?)",
                    [row[c] for c in _ITEM_COLUMNS] + [now])
            conn.commit()
        return self.items(run_id)[start:]

    def drop_items(self, run_id: str) -> None:
        """Forget the files of a plan that was made again before anything moved."""
        with self.db.get_connection() as conn:
            conn.execute("DELETE FROM backup_run_item WHERE run_id = ?", (run_id,))
            conn.commit()

    def update_item(self, item_id: int, **fields) -> None:
        if not fields:
            return
        with self.db.get_connection() as conn:
            if 'data' in fields or any(name in fields for name in _PATH_COLUMNS):
                stored = conn.execute("SELECT data FROM backup_run_item WHERE id = ?",
                                      (item_id,)).fetchone()
                before = _loads(stored['data'] if stored else None, {})
                known = before.pop(_EXACT_PATHS, None)
                exact = _exact_paths(fields, known)
                facts = fields.get('data', before)
                facts = dict(_loads(facts, {}) if isinstance(facts, str) else facts or {})
                if exact:
                    facts[_EXACT_PATHS] = exact
                if 'data' in fields or exact or known:
                    fields['data'] = _dumps(facts)
            fields = {key: records.readable(value) for key, value in fields.items()}
            fields['updated_at'] = utc_now_iso()
            sets = ', '.join(f"{key} = ?" for key in fields)
            conn.execute(f"UPDATE backup_run_item SET {sets} WHERE id = ?",
                         [*fields.values(), item_id])
            conn.commit()

    def items(self, run_id: str) -> List[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            return [self._item(r) for r in conn.execute(
                "SELECT * FROM backup_run_item WHERE run_id = ? ORDER BY seq ASC",
                (run_id,)).fetchall()]

    def item_counts(self, run_id: str) -> Dict[str, int]:
        with self.db.get_connection() as conn:
            rows = conn.execute(
                "SELECT state, COUNT(*) AS n FROM backup_run_item WHERE run_id = ? "
                "GROUP BY state", (run_id,)).fetchall()
        return {r['state']: r['n'] for r in rows}

    def items_for_capture(self, capture_id: str) -> List[Dict[str, Any]]:
        """Every file line that names a version, newest first."""
        with self.db.get_connection() as conn:
            return [self._item(r) for r in conn.execute(
                "SELECT * FROM backup_run_item WHERE capture_id = ? ORDER BY id DESC",
                (capture_id,)).fetchall()]

    # --------------------------------------------------------------- cleanup

    def delete_runs(self, run_ids: Sequence[str]) -> int:
        ids = [r for r in run_ids if r]
        deleted = 0
        with self.db.get_connection() as conn:
            for start in range(0, len(ids), 400):
                batch = ids[start:start + 400]
                marks = ', '.join('?' for _ in batch)
                for table in ('backup_run_event', 'backup_run_stage', 'backup_run_item'):
                    conn.execute(f"DELETE FROM {table} WHERE run_id IN ({marks})", batch)
                deleted += conn.execute(
                    f"DELETE FROM backup_run WHERE run_id IN ({marks})", batch).rowcount
            conn.commit()
        return deleted
