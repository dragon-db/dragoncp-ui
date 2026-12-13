#!/usr/bin/env python3
"""
Remote space: what the remote cleanup remembers.

Two things live here. Each delete run an admin started, with what happened to
every season or film in it, so a restart or a closed tab loses nothing. And
the last read of how much of each remote folder a download still holds, which
is what "still seeding" on the Remote space page is worked out from.

Nothing here deletes anything. A run found half-done after a restart is
marked interrupted and left for a person; it is never picked up again.
"""

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

RUNNING = 'running'
DONE = 'done'
INTERRUPTED = 'interrupted'

LINKS_STATE = 'remote_links'

#: What a run removes: seasons and films, or downloads.
KIND_LIBRARY = 'library'
KIND_DOWNLOADS = 'downloads'

#: States in which a sync here is waiting or copying. Mirrors
#: `sync_engine.stages.LIVE_STATES` and `Transfer.ACTIVE_STATUSES`; written
#: out so this module needs neither import to answer one question.
_LIVE_RUNS = ('held', 'waiting', 'checking', 'queued', 'transferring', 'paused', 'finishing')
_LIVE_TRANSFERS = ('running', 'pending', 'queued', 'paused')


def _iso(moment: Optional[datetime] = None) -> str:
    return (moment or datetime.now(timezone.utc)).isoformat()


class RemoteSpaceStore:
    def __init__(self, db_manager):
        self.db = db_manager

    # ---------------------------------------------------------------- runs

    @staticmethod
    def _job(row) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        job = dict(row)
        try:
            job['items'] = json.loads(job.get('items') or '[]')
        except (TypeError, ValueError):
            job['items'] = []
        job['rehearsal'] = bool(job.get('rehearsal'))
        job['kind'] = job.get('kind') or KIND_LIBRARY
        return job

    def create_job(self, job: Dict[str, Any]) -> None:
        with self.db.get_connection() as conn:
            conn.execute(
                "INSERT INTO remote_cleanup_job (job_id, status, rehearsal, actor_name, "
                "actor_account_id, created_at, freed_bytes, items, message, kind) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (job['job_id'], job['status'], 1 if job.get('rehearsal') else 0,
                 job.get('actor_name'), job.get('actor_account_id'),
                 job.get('created_at') or _iso(), int(job.get('freed_bytes') or 0),
                 json.dumps(job.get('items') or [], default=str), job.get('message') or '',
                 job.get('kind') or KIND_LIBRARY))
            conn.commit()

    def save_job(self, job: Dict[str, Any]) -> None:
        with self.db.get_connection() as conn:
            conn.execute(
                "UPDATE remote_cleanup_job SET status = ?, finished_at = ?, freed_bytes = ?, "
                "items = ?, message = ?, remote_percent = ? WHERE job_id = ?",
                (job['status'], job.get('finished_at'), int(job.get('freed_bytes') or 0),
                 json.dumps(job.get('items') or [], default=str), job.get('message') or '',
                 job.get('remote_percent'), job['job_id']))
            conn.commit()

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            return self._job(conn.execute(
                "SELECT * FROM remote_cleanup_job WHERE job_id = ?", (job_id,)).fetchone())

    def latest_job(self) -> Optional[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            return self._job(conn.execute(
                "SELECT * FROM remote_cleanup_job ORDER BY created_at DESC LIMIT 1").fetchone())

    def running_job(self) -> Optional[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            return self._job(conn.execute(
                "SELECT * FROM remote_cleanup_job WHERE status = ? "
                "ORDER BY created_at DESC LIMIT 1", (RUNNING,)).fetchone())

    def interrupt_running(self, message: str) -> int:
        """Close every run a restart cut short. Returns how many there were."""
        with self.db.get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM remote_cleanup_job WHERE status = ?", (RUNNING,)).fetchall()
        count = 0
        for row in rows:
            job = self._job(row)
            for item in job['items']:
                if item.get('status') in ('waiting', 'running'):
                    was_running = item.get('status') == 'running'
                    item['status'] = 'failed' if was_running else 'skipped'
                    item['step'] = None
                    item['message'] = (
                        'DragonCP restarted while this was being deleted. Check it by hand: '
                        'it may be partly done.' if was_running
                        else 'DragonCP restarted before this was reached. Nothing was deleted.')
            job['status'] = INTERRUPTED
            job['finished_at'] = _iso()
            job['message'] = message
            self.save_job(job)
            count += 1
        return count

    # --------------------------------------------------- syncs in motion here

    def live_syncs(self) -> List[Dict[str, Any]]:
        """Every sync waiting or copying here, as the remote folder it reads from."""
        found: List[Dict[str, Any]] = []
        with self.db.get_connection() as conn:
            marks = ', '.join('?' for _ in _LIVE_RUNS)
            try:
                for row in conn.execute(
                        f"SELECT source_path, season_number, season_name FROM sync_run "
                        f"WHERE state IN ({marks}) AND is_simulation = 0", _LIVE_RUNS):
                    found.append({'source_path': row['source_path'] or '',
                                  'season_number': row['season_number'],
                                  'season_name': row['season_name'] or ''})
            except Exception:  # noqa: BLE001 - an older database without the table
                pass
            marks = ', '.join('?' for _ in _LIVE_TRANSFERS)
            for row in conn.execute(
                    f"SELECT source_path, season_name FROM transfers "
                    f"WHERE status IN ({marks})", _LIVE_TRANSFERS):
                found.append({'source_path': row['source_path'] or '',
                              'season_number': None,
                              'season_name': row['season_name'] or ''})
        return found

    # ------------------------------------------------------- the link read

    def links(self) -> Dict[str, Any]:
        with self.db.get_connection() as conn:
            row = conn.execute("SELECT data FROM storage_state WHERE key = ?",
                               (LINKS_STATE,)).fetchone()
        if not row:
            return {}
        try:
            data = json.loads(row[0] or '{}')
        except (TypeError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def set_links(self, data: Dict[str, Any]) -> None:
        with self.db.get_connection() as conn:
            conn.execute(
                "INSERT INTO storage_state (key, data, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET data = excluded.data, "
                "updated_at = excluded.updated_at",
                (LINKS_STATE, json.dumps(data), _iso()))
            conn.commit()
