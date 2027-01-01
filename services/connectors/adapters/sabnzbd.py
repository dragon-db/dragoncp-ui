#!/usr/bin/env python3
"""
SABnzbd.

The usenet client on the remote server. DragonCP reads its history to know
which finished or failed jobs still hold space, and its queue to know what
is still arriving and whether it has paused itself.

SABnzbd only removes the files of a failed job. A finished job's folder is
removed over SSH by the Remote space run, never from here; what this adapter
can do is take the job off SABnzbd's history afterwards.

Its own page in Integrations (2.4.4) also reads one page of history, the
orphaned job folders and SABnzbd's warnings, and can ask SABnzbd to try a
failed job again, to take an orphaned folder back into its queue or delete
it, and to clear its warnings. Every write goes through `_write`: refused in
test mode, never sent twice.
"""

import logging
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlencode

from env_flags import test_mode_enabled
from services.connectors import transport
from services.connectors.base import (
    CAP_COMMAND,
    CAP_QUERY,
    CheckResult,
    ConfigField,
    Connector,
)
from services.connectors.registry import register

logger = logging.getLogger(__name__)

READ_TIMEOUT = 20.0
LIST_TIMEOUT = 45.0
WRITE_TIMEOUT = 45.0

#: History rows read in one call, and the most read in all.
HISTORY_PAGE = 500
HISTORY_MAX = 5000

#: History states in which SABnzbd is still working on a job.
WORKING_STATES = frozenset({'queued', 'quickcheck', 'verifying', 'repairing', 'fetching',
                            'extracting', 'moving', 'running'})


@dataclass(frozen=True)
class Answer:
    """One answer from SABnzbd: what it said, or what went wrong, in words."""

    ok: bool
    data: Any = None
    error: str = ''
    status: Optional[int] = None


@register
class SabnzbdConnector(Connector):
    id = 'sabnzbd'
    display_name = 'SABnzbd'
    description = ('Usenet client on the remote server. Shows which finished and failed '
                   'jobs still hold space, and whether it has paused itself.')
    capabilities = frozenset({CAP_QUERY, CAP_COMMAND})
    views = ('downloads', 'sab_problems')

    config_fields = (
        ConfigField(
            'base_url', 'Address',
            'Where SABnzbd\'s web page is reachable from the DragonCP host.',
            kind='url', required=True, placeholder='https://example.host/sabnzbd',
        ),
        ConfigField(
            'api_key', 'API key',
            'Config → General → Security → API Key in SABnzbd. The full key, '
            'not the NZB key.',
            kind='password', secret=True, required=True,
        ),
    )

    settings_description = 'How DragonCP reaches it.'

    def _base(self) -> str:
        base = self.setting('base_url').rstrip('/')
        if base.endswith('/api'):
            base = base[:-len('/api')]
        return base

    def _call(self, mode: str, *, timeout: float = READ_TIMEOUT, **params: Any) -> Answer:
        if not self._base():
            return Answer(False, error='No address set')
        query = {'output': 'json', 'apikey': self.secret('api_key'), 'mode': mode}
        query.update({k: v for k, v in params.items() if v not in (None, '')})
        result = transport.send('GET', f"{self._base()}/api?{urlencode(query)}",
                                service=self.id, timeout=timeout, max_retries=0,
                                operation=mode, judge=_refused)
        parsed = result.json
        said = _said(parsed if parsed is not None else result.body)
        if said and 'api key' in said.lower():
            return Answer(False, error='SABnzbd rejected the API key', status=result.status_code)
        if not result.ok:
            if result.status_code in (401, 403):
                return Answer(False, error='SABnzbd rejected the API key',
                              status=result.status_code)
            return Answer(False, error=result.error or 'Could not reach SABnzbd',
                          status=result.status_code)
        if said:
            return Answer(False, error=f"SABnzbd said: {said[:200]}", status=result.status_code)
        if not isinstance(parsed, dict):
            return Answer(False, error='Something answered, but it was not SABnzbd. '
                                       'Check the address.', status=result.status_code)
        return Answer(True, data=parsed, status=result.status_code)

    def check(self) -> CheckResult:
        if not self._base():
            return CheckResult(False, 'No address set')
        # The queue needs the key; the version call does not, so it would say
        # "connected" with a wrong one.
        queue = self.queue(limit=1)
        if not queue.ok:
            return CheckResult(False, queue.error)
        version = str(queue.data.get('version') or '').strip()
        return CheckResult(True, f"Connected to SABnzbd {version}".strip(),
                           detail={'version': version})

    # -- reads ---------------------------------------------------------------

    def queue(self, limit: int = 200) -> Answer:
        """What is arriving now. On success `data` is SABnzbd's queue object."""
        answer = self._call('queue', limit=int(limit), timeout=LIST_TIMEOUT)
        if not answer.ok:
            return answer
        queue = answer.data.get('queue')
        if not isinstance(queue, dict):
            return Answer(False, error='SABnzbd answered in a form DragonCP does not know')
        return Answer(True, data=queue, status=answer.status)

    def history(self) -> Answer:
        """Every job in SABnzbd's history, newest first. `data` is the list."""
        rows: List[Dict[str, Any]] = []
        start = 0
        while start < HISTORY_MAX:
            answer = self._call('history', start=start or None, limit=HISTORY_PAGE,
                                timeout=LIST_TIMEOUT)
            if not answer.ok:
                return answer
            history = answer.data.get('history')
            if not isinstance(history, dict):
                return Answer(False, error='SABnzbd answered in a form DragonCP does not know')
            page = [row for row in history.get('slots') or [] if isinstance(row, dict)]
            rows.extend(page)
            try:
                total = int(history.get('noofslots') or 0)
            except (TypeError, ValueError):
                total = 0
            start += HISTORY_PAGE
            if len(page) < HISTORY_PAGE or start >= total:
                break
        return Answer(True, data=rows)

    def folders(self) -> Answer:
        """Where SABnzbd keeps finished and unfinished jobs, as full paths.

        `data` is {'complete': path, 'incomplete': path}; either can be ''.
        """
        found = {'complete': '', 'incomplete': ''}
        answer = self._call('fullstatus', skip_dashboard=1)
        if not answer.ok:
            answer = self._call('status', skip_dashboard=1)
        if answer.ok:
            status = answer.data.get('status')
            if isinstance(status, dict):
                found['complete'] = _absolute(status.get('completedir'))
                found['incomplete'] = _absolute(status.get('downloaddir'))
        if not (found['complete'] and found['incomplete']):
            config = self._call('get_config', section='misc')
            if not config.ok and not answer.ok:
                return config
            misc = ((config.data or {}).get('config') or {}).get('misc') if config.ok else None
            if isinstance(misc, dict):
                found['complete'] = found['complete'] or _absolute(misc.get('complete_dir'))
                found['incomplete'] = found['incomplete'] or _absolute(misc.get('download_dir'))
        return Answer(True, data=found)

    def category_folders(self, complete: str) -> List[str]:
        """Each category's own folder, as a full path. Empty when not readable."""
        answer = self._call('get_config', section='categories')
        if not answer.ok:
            return []
        rows = ((answer.data or {}).get('config') or {}).get('categories')
        out: List[str] = []
        for row in rows if isinstance(rows, list) else []:
            folder = str((row or {}).get('dir') or '').strip() if isinstance(row, dict) else ''
            if not folder:
                continue
            if not folder.startswith('/'):
                if not complete:
                    continue
                folder = f"{complete.rstrip('/')}/{folder}"
            out.append(folder.rstrip('/'))
        return out

    def warnings(self) -> Answer:
        answer = self._call('warnings')
        if not answer.ok:
            return answer
        rows = answer.data.get('warnings')
        return Answer(True, data=[row for row in rows or [] if isinstance(row, (dict, str))])

    def history_page(self, start: int = 0, limit: int = 50, search: str = '',
                     failed_only: bool = False) -> Answer:
        """One page of history, newest first. `data` is SABnzbd's history object."""
        answer = self._call('history', start=int(start) or None, limit=int(limit),
                            search=search or None, failed_only=1 if failed_only else None,
                            timeout=LIST_TIMEOUT)
        if not answer.ok:
            return answer
        history = answer.data.get('history')
        if not isinstance(history, dict):
            return Answer(False, error='SABnzbd answered in a form DragonCP does not know')
        return Answer(True, data=history, status=answer.status)

    def job(self, job_id: str) -> Answer:
        """One history row by its id. `data` is the row, or None when it is gone."""
        answer = self._call('history', nzo_ids=str(job_id), limit=5)
        if not answer.ok:
            return answer
        history = answer.data.get('history')
        rows = history.get('slots') if isinstance(history, dict) else None
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and str(row.get('nzo_id') or '') == str(job_id):
                return Answer(True, data=row)
        return Answer(True, data=None)

    def orphans(self) -> Answer:
        """Job folders left in the unfinished folder that SABnzbd no longer has
        in its queue. `data` is the list of folder names."""
        answer = self._call('fullstatus', skip_dashboard=1)
        if not answer.ok:
            answer = self._call('status', skip_dashboard=1)
        if not answer.ok:
            return answer
        status = answer.data.get('status')
        folders = status.get('folders') if isinstance(status, dict) else None
        return Answer(True, data=[str(name) for name in folders or []
                                  if isinstance(name, str) and name.strip()])

    # -- the writes ----------------------------------------------------------

    def _write(self, what: str, mode: str, **params: Any) -> Tuple[bool, str]:
        """Send one change. (sent, words). Refused in test mode; never retried."""
        if test_mode_enabled():
            logger.info(f"TEST_MODE: did not {what} in SABnzbd")
            return False, 'Test mode: SABnzbd was not changed'
        answer = self._call(mode, timeout=WRITE_TIMEOUT, **params)
        if not answer.ok:
            return False, answer.error or 'SABnzbd refused it'
        if answer.data.get('status') is False:
            return False, 'SABnzbd refused it'
        return True, 'SABnzbd accepted it'

    def retry(self, job_id: str) -> Tuple[bool, str]:
        """Ask SABnzbd to try a failed job again. It starts a download."""
        if not job_id:
            return False, 'Nothing to try again'
        return self._write('retry a job', 'retry', value=str(job_id))

    def add_orphan(self, folder: str) -> Tuple[bool, str]:
        """Put an orphaned job folder back in SABnzbd's queue."""
        if not folder:
            return False, 'Nothing to put back'
        return self._write('re-add an orphaned job', 'status', name='add_orphan',
                           value=str(folder))

    def delete_orphan(self, folder: str) -> Tuple[bool, str]:
        """Have SABnzbd delete one orphaned job folder from its unfinished folder."""
        if not folder:
            return False, 'Nothing to delete'
        return self._write('delete an orphaned job', 'status', name='delete_orphan',
                           value=str(folder))

    def clear_warnings(self) -> Tuple[bool, str]:
        return self._write('clear the warnings', 'warnings', name='clear')

    def forget(self, job_ids: Iterable[str], delete_files: bool = False) -> Tuple[bool, str]:
        """Take jobs off SABnzbd's history. Returns (sent, words).

        With `delete_files`, SABnzbd also removes what a failed job left
        behind. It never removes a finished job's folder. Refused in test
        mode; never retried.
        """
        wanted = [str(job) for job in job_ids if job]
        if not wanted:
            return False, 'Nothing to remove'
        return self._write(f"remove {len(wanted)} job(s)", 'history', name='delete',
                           value=','.join(wanted), del_files=1 if delete_files else None)


def _absolute(value: Any) -> str:
    """A folder as SABnzbd reports it, kept only when it is a full path."""
    text = str(value or '').strip()
    return text.rstrip('/') if text.startswith('/') and len(text) > 1 else ''


def _said(payload: Any) -> str:
    """The error SABnzbd answered with, or ''."""
    if isinstance(payload, dict):
        if payload.get('status') is False and payload.get('error'):
            return str(payload['error']).strip()
        return ''
    text = str(payload or '').strip()
    if text.lower().startswith('error:'):
        return text[len('error:'):].strip()
    if text.lower() in ('api key incorrect', 'api key required', 'api key missing'):
        return text
    return ''


def _refused(answer: Any) -> str:
    """SABnzbd says no with a 200. Only how the call is counted; `_call` decides."""
    said = _said(answer.parsed if answer.parsed is not None else answer.body)
    if said:
        return 'login_refused' if 'api key' in said.lower() else 'request_refused'
    return '' if isinstance(answer.parsed, dict) else 'unknown_answer'
