#!/usr/bin/env python3
"""
SABnzbd's own page in Integrations (2.4.4): what is arriving now, its
history, and what it says is wrong.

Everything here is asked of SABnzbd over its API. Nothing goes over SSH, and
nothing is measured: how much a job still holds on the remote server is the
Leftover downloads list's to say, and the page joins the two by key.

The changes it can make are SABnzbd's own, the ones its web page offers:

  * try a failed job again;
  * take a job off its history. Never with files: a job that still has
    something on the remote server is removed from Leftover downloads, where
    it is measured and reviewed;
  * put an orphaned job folder back in the queue, or have SABnzbd delete it.
    Deleting asks for the admin's password, like every delete on the remote
    server, and only ever names a folder SABnzbd lists as orphaned right now;
  * clear its warnings.

Each is a person pressing a button. In test mode every check is made and
nothing is sent.
"""

import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from activity_log import record, record_failure
from services.connectors.adapters.sabnzbd import WORKING_STATES
from services.downloads import clients as c
from services.downloads import entries as e

#: How long one read of the queue answers every open page.
LIVE_SECONDS = 3.0
PROBLEMS_SECONDS = 20.0
#: Jobs shown from the queue, and history rows looked through for the ones
#: SABnzbd is still unpacking.
QUEUE_SHOWN = 50
WORKING_LOOKED = 15
HISTORY_PAGE_MAX = 100
WARNINGS_SHOWN = 100
ORPHANS_PER_CALL = 50

MB = 1024 * 1024

_OFF = 'SABnzbd is off or not set up in DragonCP.'


def _number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _free_bytes(value: Any) -> Optional[int]:
    """SABnzbd's free space, said in GiB. A full disk is 0; None is "not said"."""
    try:
        free = float(value)
    except (TypeError, ValueError):
        return None
    return int(free * 1024 ** 3) if free >= 0 else None


def _seconds(value: Any) -> Optional[int]:
    """SABnzbd's time left, `H:MM:SS` or `D:HH:MM:SS`, as seconds."""
    parts = str(value or '').strip().split(':')
    if not 2 <= len(parts) <= 4:
        return None
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return None
    total = 0
    for number, size in zip(reversed(numbers), (1, 60, 3600, 86400)):
        total += number * size
    return total


def _iso(value: Any) -> Optional[str]:
    moment = _number(value)
    if moment <= 0:
        return None
    return datetime.fromtimestamp(moment, timezone.utc).isoformat()


def _line(value: Any, limit: int = 300) -> str:
    text = str(value or '').strip()
    return text.splitlines()[0][:limit] if text else ''


def queue_job(slot: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One job in the queue, in the page's words."""
    job_id = str(slot.get('nzo_id') or '').strip()
    if not job_id:
        return None
    status = str(slot.get('status') or '').strip()
    low = status.lower()
    phase = ('downloading' if low == 'downloading'
             else 'paused' if low == 'paused' else 'waiting')
    total = int(_number(slot.get('mb')) * MB)
    left = int(_number(slot.get('mbleft')) * MB)
    percent = _number(slot.get('percentage'))
    if not percent and total > 0:
        percent = 100.0 * (total - left) / total
    return {
        'id': job_id,
        'name': str(slot.get('filename') or job_id),
        'status': status or 'Queued',
        'phase': phase,
        'percent': max(0.0, min(100.0, round(percent, 1))),
        'total_bytes': total,
        'left_bytes': max(0, left),
        'time_left_seconds': _seconds(slot.get('timeleft')) if phase == 'downloading' else None,
        'category': str(slot.get('cat') or ''),
        'priority': str(slot.get('priority') or ''),
        'unpacking': str(slot.get('direct_unpack') or ''),
    }


def history_row(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One history row, in the page's words."""
    job_id = str(row.get('nzo_id') or '').strip()
    if not job_id:
        return None
    status = str(row.get('status') or '').strip()
    low = status.lower()
    phase = 'done' if low == 'completed' else 'failed' if low == 'failed' else 'working'
    return {
        'id': job_id,
        'key': f"{c.SABNZBD}:{job_id}",
        'name': str(row.get('name') or row.get('nzb_name') or job_id),
        'status': status,
        'phase': phase,
        'category': str(row.get('category') or ''),
        'bytes': int(_number(row.get('bytes'))),
        'added_at': _iso(row.get('time_added')),
        'completed_at': _iso(row.get('completed')),
        'took_seconds': int(_number(row.get('download_time'))) or None,
        'fail_message': _line(row.get('fail_message')) if phase == 'failed' else '',
        'doing': _line(row.get('action_line'), 160) if phase == 'working' else '',
        'can_retry': phase == 'failed' and bool(row.get('retry')),
    }


def warning(row: Any) -> Optional[Dict[str, Any]]:
    if isinstance(row, str):
        text, kind, at = row.strip(), 'warning', None
    elif isinstance(row, dict):
        text = str(row.get('text') or '').strip()
        kind = str(row.get('type') or 'warning').strip().lower()
        at = _iso(row.get('time'))
    else:
        return None
    if not text:
        return None
    if kind not in ('warning', 'error', 'info'):
        kind = 'warning'
    return {'kind': kind, 'text': text[:600], 'at': at}


class SabnzbdPage:
    """`downloads` is the Leftover downloads service: its adapter lookup, its
    reading of Sonarr's and Radarr's queues, and its `Refused`."""

    def __init__(self, downloads, monotonic: Callable[[], float] = time.monotonic):
        self.downloads = downloads
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._live: Optional[Tuple[float, Dict[str, Any]]] = None
        self._problems: Optional[Tuple[float, Dict[str, Any]]] = None

    # ------------------------------------------------------------ plumbing

    def _adapter(self):
        return self.downloads._adapter(c.SABNZBD)

    def _refuse(self, message: str, status: int = 409):
        from services.downloads.service import Refused
        return Refused(message, status)

    def _need(self):
        adapter = self._adapter()
        if adapter is None:
            raise self._refuse(_OFF)
        return adapter

    @property
    def rehearsing(self) -> bool:
        return bool(self.downloads.rehearsing)

    def _changed(self) -> None:
        """SABnzbd was changed: the next read asks it again."""
        with self._lock:
            self._live = None
            self._problems = None
        self.downloads._built = None

    def _rehearsed(self, summary: str, would: str, target_id: str, label: str
                   ) -> Dict[str, Any]:
        record('storage.sabnzbd_rehearsal', summary, target_type='downloads',
               target_id=target_id, target_label=label)
        return {'rehearsal': True,
                'message': f"Test mode: SABnzbd was not changed. {would}"}

    # --------------------------------------------------------------- reads

    def live(self) -> Dict[str, Any]:
        """What SABnzbd is doing now: its queue, and what it is unpacking."""
        adapter = self._adapter()
        if adapter is None:
            return {'state': 'off', 'message': _OFF}
        stamp = self._monotonic()
        with self._lock:
            held = self._live
        if held and stamp - held[0] < LIVE_SECONDS:
            return held[1]
        queue = adapter.queue(limit=QUEUE_SHOWN)
        if not queue.ok:
            return {'state': 'down', 'message': queue.error or 'SABnzbd did not answer'}
        data = queue.data
        jobs = [job for job in (queue_job(slot) for slot in data.get('slots') or []
                                if isinstance(slot, dict)) if job]
        working: List[Dict[str, Any]] = []
        recent = adapter.history_page(limit=WORKING_LOOKED)
        if recent.ok:
            for row in recent.data.get('slots') or []:
                if isinstance(row, dict) and str(row.get('status') or '').lower() \
                        in WORKING_STATES:
                    shaped = history_row(row)
                    if shaped:
                        working.append(shaped)
        paused = bool(data.get('paused')) or bool(data.get('paused_all'))
        pause_minutes = _number(data.get('pause_int'))
        answer = {
            'state': 'ok', 'message': '',
            'version': str(data.get('version') or ''),
            'status': str(data.get('status') or ('Paused' if paused else 'Idle')),
            'paused': paused,
            'resumes_in_seconds': _seconds(data.get('pause_int')) or (
                int(pause_minutes * 60) if pause_minutes > 0 else None),
            'speed_bytes': int(_number(data.get('kbpersec')) * 1024),
            'total_bytes': int(_number(data.get('mb')) * MB),
            'left_bytes': int(_number(data.get('mbleft')) * MB),
            'time_left_seconds': _seconds(data.get('timeleft')),
            'speed_limit_bytes': int(_number(data.get('speedlimit_abs'))) or None,
            'free_bytes': _free_bytes(data.get('diskspace1')),
            'waiting': int(_number(data.get('noofslots_total'))),
            'warnings': int(_number(data.get('have_warnings'))),
            'jobs': jobs,
            'working': working,
            'at': datetime.now(timezone.utc).isoformat(),
        }
        with self._lock:
            self._live = (self._monotonic(), answer)
        return answer

    def history(self, start: int = 0, limit: int = 50, search: str = '',
                failed_only: bool = False) -> Dict[str, Any]:
        adapter = self._adapter()
        if adapter is None:
            return {'state': 'off', 'message': _OFF}
        start = max(0, int(start or 0))
        limit = max(1, min(HISTORY_PAGE_MAX, int(limit or 50)))
        answer = adapter.history_page(start=start, limit=limit,
                                      search=str(search or '').strip()[:120],
                                      failed_only=bool(failed_only))
        if not answer.ok:
            return {'state': 'down', 'message': answer.error or 'SABnzbd did not answer'}
        data = answer.data
        rows = [row for row in (history_row(raw) for raw in data.get('slots') or []
                                if isinstance(raw, dict)) if row]
        return {
            'state': 'ok', 'message': '',
            'rows': rows, 'start': start, 'limit': limit,
            'total': int(_number(data.get('noofslots'))),
            'sizes': {name: str(data.get(f"{name}_size") or '')
                      for name in ('day', 'week', 'month', 'total')},
            'rehearsal': self.rehearsing,
        }

    def problems(self, fresh: bool = False) -> Dict[str, Any]:
        """Orphaned job folders, and SABnzbd's own warnings, newest first."""
        adapter = self._adapter()
        if adapter is None:
            return {'state': 'off', 'message': _OFF}
        stamp = self._monotonic()
        with self._lock:
            held = self._problems
        if held and not fresh and stamp - held[0] < PROBLEMS_SECONDS:
            return held[1]
        listed = adapter.orphans()
        said = adapter.warnings()
        if not listed.ok and not said.ok:
            return {'state': 'down',
                    'message': listed.error or said.error or 'SABnzbd did not answer'}
        incomplete = ''
        if listed.ok and listed.data:
            folders = adapter.folders()
            if folders.ok:
                incomplete = folders.data.get('incomplete') or ''
        orphans = [{'name': name,
                    'key': e.folder_key(f"{incomplete}/{name}") if incomplete else ''}
                   for name in (listed.data if listed.ok else [])]
        warnings = [w for w in (warning(row) for row in (said.data if said.ok else [])) if w]
        warnings.reverse()
        answer = {
            'state': 'ok', 'message': '',
            'orphans': orphans,
            'orphans_error': '' if listed.ok else (listed.error or 'Could not be read'),
            'warnings': warnings[:WARNINGS_SHOWN],
            'warnings_total': len(warnings),
            'warnings_error': '' if said.ok else (said.error or 'Could not be read'),
            'rehearsal': self.rehearsing,
        }
        with self._lock:
            self._problems = (self._monotonic(), answer)
        return answer

    # ------------------------------------------------------------- history

    def _job(self, adapter, job_id: str) -> Dict[str, Any]:
        """The history row for an id as SABnzbd has it now, or a refusal."""
        job_id = str(job_id or '').strip()
        if not job_id:
            raise self._refuse('No job was named.', 400)
        answer = adapter.job(job_id)
        if not answer.ok:
            raise self._refuse(f"SABnzbd did not answer ({answer.error}).", 502)
        if answer.data is None:
            raise self._refuse('It is no longer in SABnzbd\'s history.')
        return answer.data

    def retry_job(self, job_id: str) -> Dict[str, Any]:
        adapter = self._need()
        row = self._job(adapter, job_id)
        name = str(row.get('name') or job_id)
        if str(row.get('status') or '').lower() != 'failed' or not row.get('retry'):
            raise self._refuse('SABnzbd says this one cannot be tried again.')
        if self.rehearsing:
            return self._rehearsed(f"Rehearsed trying {name} again in SABnzbd",
                                   'It would have been asked to try this job again.',
                                   job_id, name)
        done, words = adapter.retry(job_id)
        if not done:
            record_failure('storage.sabnzbd_retry', f"Could not try {name} again in SABnzbd",
                           target_type='downloads', target_id=job_id, target_label=name,
                           detail={'error': words})
            raise self._refuse(f"SABnzbd did not try it again: {words}.", 502)
        self._changed()
        record('storage.sabnzbd_retry', f"Asked SABnzbd to try {name} again",
               target_type='downloads', target_id=job_id, target_label=name)
        return {'message': 'SABnzbd is trying it again. It is back in its queue.'}

    def forget_job(self, job_id: str) -> Dict[str, Any]:
        """Take one job off SABnzbd's history. Its files, if any, are not touched."""
        adapter = self._need()
        row = self._job(adapter, job_id)
        name = str(row.get('name') or job_id)
        if str(row.get('status') or '').lower() in WORKING_STATES:
            raise self._refuse('SABnzbd is still working on it.')
        # Sonarr and Radarr find a finished job through this history row.
        tracked, unread = self.downloads._tracked()
        track = tracked.get(str(job_id).lower())
        if track and track.get('holds'):
            raise self._refuse(f"{track.get('service') or 'Sonarr or Radarr'} is still "
                               f"downloading or importing it. Nothing was changed.")
        if unread:
            raise self._refuse(f"{' and '.join(unread)} did not answer, so DragonCP cannot "
                               f"tell whether this is still being imported. Nothing was "
                               f"changed.")
        if self.rehearsing:
            return self._rehearsed(f"Rehearsed taking {name} off SABnzbd's history",
                                   'This job would have been taken off its history.',
                                   job_id, name)
        done, words = adapter.forget([job_id], delete_files=False)
        if not done:
            record_failure('storage.sabnzbd_forget',
                           f"Could not take {name} off SABnzbd's history",
                           target_type='downloads', target_id=job_id, target_label=name,
                           detail={'error': words})
            raise self._refuse(f"SABnzbd did not do it: {words}.", 502)
        self._changed()
        record('storage.sabnzbd_forget', f"Took {name} off SABnzbd's history",
               target_type='downloads', target_id=job_id, target_label=name)
        return {'message': 'Taken off SABnzbd\'s history.'}

    # ------------------------------------------------------------- orphans

    def _listed_orphans(self, adapter, names: List[str]) -> List[str]:
        """The named folders SABnzbd lists as orphaned right now, in order."""
        wanted: List[str] = []
        for name in names or []:
            if isinstance(name, str) and name and name not in wanted:
                wanted.append(name)
        if not wanted:
            raise self._refuse('No orphaned job was named.', 400)
        if len(wanted) > ORPHANS_PER_CALL:
            raise self._refuse(f"Pick at most {ORPHANS_PER_CALL} at a time.", 400)
        listed = adapter.orphans()
        if not listed.ok:
            raise self._refuse(f"SABnzbd did not answer ({listed.error}).", 502)
        now = set(listed.data)
        # A folder name, never a path: SABnzbd looks for it in its own
        # unfinished folder and nowhere else.
        found = [name for name in wanted
                 if name in now and '/' not in name and name not in ('.', '..')]
        if not found:
            raise self._refuse('SABnzbd no longer lists that as an orphaned job. '
                               'Nothing was changed.')
        return found

    def retry_orphan(self, name: str) -> Dict[str, Any]:
        adapter = self._need()
        found = self._listed_orphans(adapter, [name])[0]
        if self.rehearsing:
            return self._rehearsed(f"Rehearsed putting the orphaned job {found} back",
                                   'This job would have been put back in its queue.',
                                   found, found)
        done, words = adapter.add_orphan(found)
        if not done:
            record_failure('storage.sabnzbd_orphan_retry',
                           f"Could not put the orphaned job {found} back in SABnzbd's queue",
                           target_type='downloads', target_id=found, target_label=found,
                           detail={'error': words})
            raise self._refuse(f"SABnzbd did not do it: {words}.", 502)
        self._changed()
        record('storage.sabnzbd_orphan_retry',
               f"Put the orphaned job {found} back in SABnzbd's queue",
               target_type='downloads', target_id=found, target_label=found)
        return {'message': 'Back in SABnzbd\'s queue.'}

    def delete_orphans(self, names: List[str]) -> Dict[str, Any]:
        """Have SABnzbd delete orphaned job folders. The route asked for the
        password before this is reached."""
        adapter = self._need()
        found = self._listed_orphans(adapter, names)
        count = len(found)
        words = f"{count} orphaned job{'' if count == 1 else 's'}"
        if self.rehearsing:
            return self._rehearsed(f"Rehearsed deleting {words} in SABnzbd",
                                   f"{words[0].upper() + words[1:]} would have been deleted.",
                                   found[0], found[0] if count == 1 else words)
        deleted: List[str] = []
        failed: List[Dict[str, str]] = []
        for name in found:
            done, said = adapter.delete_orphan(name)
            if done:
                deleted.append(name)
                record('storage.sabnzbd_orphan_delete',
                       f"Deleted the orphaned SABnzbd job {name}",
                       target_type='downloads', target_id=name, target_label=name)
            else:
                failed.append({'name': name, 'why': said})
                record_failure('storage.sabnzbd_orphan_delete',
                               f"Could not delete the orphaned SABnzbd job {name}",
                               target_type='downloads', target_id=name, target_label=name,
                               detail={'error': said})
        self._changed()
        if deleted:
            # The remote folders changed: measure them again soon.
            self.downloads.after_run()
        if not deleted:
            raise self._refuse(f"SABnzbd did not delete it: {failed[0]['why']}.", 502)
        message = f"Deleted {len(deleted)} of {count}." if failed else (
            'Deleted.' if count == 1 else f"Deleted {count} orphaned jobs.")
        return {'message': message, 'deleted': deleted, 'failed': failed}

    # ------------------------------------------------------------ warnings

    def clear_warnings(self) -> Dict[str, Any]:
        adapter = self._need()
        if self.rehearsing:
            return self._rehearsed('Rehearsed clearing SABnzbd\'s warnings',
                                   'Its warnings would have been cleared.',
                                   c.SABNZBD, 'SABnzbd')
        done, words = adapter.clear_warnings()
        if not done:
            raise self._refuse(f"SABnzbd did not clear them: {words}.", 502)
        self._changed()
        record('storage.sabnzbd_warnings_clear', 'Cleared SABnzbd\'s warnings',
               target_type='downloads', target_id=c.SABNZBD, target_label='SABnzbd')
        return {'message': 'Warnings cleared.'}
