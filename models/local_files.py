#!/usr/bin/env python3
"""
File manager: what a run on the media server remembers.

Each rename, move, merge, new folder or delete an admin started, with what
happened to every step, so a restart or a closed tab loses nothing.

Nothing here touches a file. A run found half-done after a restart is marked
interrupted and left for a person; it is never picked up again.
"""

import json
from typing import Any, Dict, List, Optional

import timeutil

RUNNING = 'running'
DONE = 'done'
INTERRUPTED = 'interrupted'

#: States in which a sync is waiting or copying. Mirrors
#: `sync_engine.stages.LIVE_STATES` and `Transfer.ACTIVE_STATUSES`; written
#: out so this module needs neither import to answer one question.
_LIVE_RUNS = ('held', 'waiting', 'checking', 'queued', 'transferring', 'paused', 'finishing')
_LIVE_TRANSFERS = ('running', 'pending', 'queued', 'paused')


class LocalFilesStore:
    def __init__(self, db_manager):
        self.db = db_manager

    @staticmethod
    def _job(row) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        job = dict(row)
        for field, empty in (('steps', []), ('progress', {})):
            try:
                job[field] = json.loads(job.get(field) or 'null') or empty
            except (TypeError, ValueError):
                job[field] = empty
        job['rehearsal'] = bool(job.get('rehearsal'))
        return job

    def create_job(self, job: Dict[str, Any]) -> None:
        with self.db.get_connection() as conn:
            conn.execute(
                "INSERT INTO local_file_job (job_id, action, status, rehearsal, actor_name, "
                "actor_account_id, created_at, title, steps, progress, message) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (job['job_id'], job['action'], job['status'], 1 if job.get('rehearsal') else 0,
                 job.get('actor_name'), job.get('actor_account_id'),
                 job.get('created_at') or timeutil.utc_now_iso(), job.get('title') or '',
                 json.dumps(job.get('steps') or [], default=str),
                 json.dumps(job.get('progress') or {}, default=str),
                 job.get('message') or ''))
            conn.commit()

    def save_job(self, job: Dict[str, Any]) -> None:
        with self.db.get_connection() as conn:
            conn.execute(
                "UPDATE local_file_job SET status = ?, finished_at = ?, steps = ?, "
                "progress = ?, message = ? WHERE job_id = ?",
                (job['status'], job.get('finished_at'),
                 json.dumps(job.get('steps') or [], default=str),
                 json.dumps(job.get('progress') or {}, default=str),
                 job.get('message') or '', job['job_id']))
            conn.commit()

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            return self._job(conn.execute(
                "SELECT * FROM local_file_job WHERE job_id = ?", (job_id,)).fetchone())

    def latest_job(self) -> Optional[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            return self._job(conn.execute(
                "SELECT * FROM local_file_job ORDER BY created_at DESC, rowid DESC "
                "LIMIT 1").fetchone())

    def running_job(self) -> Optional[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            return self._job(conn.execute(
                "SELECT * FROM local_file_job WHERE status = ? "
                "ORDER BY created_at DESC LIMIT 1", (RUNNING,)).fetchone())

    def interrupt_running(self, message: str) -> int:
        """Close every run a restart cut short. Returns how many there were."""
        with self.db.get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM local_file_job WHERE status = ?", (RUNNING,)).fetchall()
        count = 0
        for row in rows:
            job = self._job(row)
            for step in job['steps']:
                if step.get('status') in ('waiting', 'running'):
                    was_running = step.get('status') == 'running'
                    step['status'] = 'failed' if was_running else 'skipped'
                    step['message'] = (
                        'DragonCP restarted in the middle of this. Check it by hand: it may '
                        'be partly done.' if was_running
                        else 'DragonCP restarted before this was reached. Nothing was changed.')
            job['status'] = INTERRUPTED
            job['finished_at'] = timeutil.utc_now_iso()
            job['message'] = message
            self.save_job(job)
            count += 1
        return count

    # ----------------------------------------------------- syncs in motion

    def live_destinations(self) -> List[Dict[str, Any]]:
        """Every sync waiting or copying, as the local folder it writes into.

        A sync that has not settled on a folder yet has no path; it is returned
        with its library and the title's name, so the caller can still match it.
        """
        found: List[Dict[str, Any]] = []
        with self.db.get_connection() as conn:
            marks = ', '.join('?' for _ in _LIVE_RUNS)
            try:
                for row in conn.execute(
                        f"SELECT dest_path, media_type, folder_name FROM sync_run "
                        f"WHERE state IN ({marks}) AND is_simulation = 0", _LIVE_RUNS):
                    found.append({'dest_path': row['dest_path'] or '',
                                  'media_type': row['media_type'] or '',
                                  'folder_name': row['folder_name'] or ''})
            except Exception:  # noqa: BLE001 - an older database without the table
                pass
            marks = ', '.join('?' for _ in _LIVE_TRANSFERS)
            for row in conn.execute(
                    f"SELECT dest_path, media_type, folder_name FROM transfers "
                    f"WHERE status IN ({marks})", _LIVE_TRANSFERS):
                found.append({'dest_path': row['dest_path'] or '',
                              'media_type': row['media_type'] or '',
                              'folder_name': row['folder_name'] or ''})
        return found
