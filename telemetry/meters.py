#!/usr/bin/env python3
"""
Calls, requests and logins, counted: how many, how many failed, how long they took.

Two things happen thousands of times a day: a question to an outside service and
a request from the browser. One record each would bury everything else, so they are
added up per hour. A record is written only when something changes: a service stops
answering, and when it answers again.

`called` is used by the transport, `requested` by the web server's own hook. Both
only touch memory. The recorder saves the totals once a minute.
"""

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from telemetry import context
from telemetry.recorder import FAILED, event
from telemetry import services

logger = logging.getLogger(__name__)

CALL = 'call'
WEB = 'web'
#: Logins on the remote server. Too many get our address banned.
LOGIN = 'login'

#: A slow answer, in milliseconds. A page waits for a request, nobody for a call.
SLOW_CALL_MS = 5000
SLOW_WEB_MS = 1000

Row = Tuple[str, str, str, Dict[str, Any]]


class Meters:
    def __init__(self, clock=time.time):
        self.clock = clock
        self._lock = threading.Lock()
        self._totals: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        #: Services that do not answer now: since when, how often asked, why.
        self._down: Dict[str, Dict[str, Any]] = {}

    def add(self, kind: str, name: str, answer: str, ms: int, *, failed: bool,
            slow: bool) -> None:
        hour = self._hour()
        with self._lock:
            row = self._totals.setdefault((hour, kind, name), {
                'calls': 0, 'failed': 0, 'slow': 0, 'total_ms': 0, 'max_ms': 0, 'answers': {}})
            row['calls'] += 1
            row['failed'] += int(failed)
            row['slow'] += int(slow)
            row['total_ms'] += ms
            row['max_ms'] = max(row['max_ms'], ms)
            row['answers'][answer] = row['answers'].get(answer, 0) + 1

    def note(self, kind: str, name: str, answer: str, times: int) -> None:
        """Something about calls that are counted already."""
        with self._lock:
            row = self._totals.get((self._hour(), kind, name))
            if row is not None:
                row['answers'][answer] = row['answers'].get(answer, 0) + times

    def _hour(self) -> str:
        return datetime.fromtimestamp(self.clock(), timezone.utc).strftime(
            '%Y-%m-%dT%H:00:00+00:00')

    def take(self) -> List[Row]:
        """Everything counted since the last time, and start again from nothing."""
        with self._lock:
            taken, self._totals = self._totals, {}
        return [(*key, row) for key, row in taken.items()]

    def give_back(self, rows: List[Row]) -> None:
        """Totals that could not be saved, added to what was counted meanwhile."""
        with self._lock:
            for hour, kind, name, more in rows:
                row = self._totals.setdefault((hour, kind, name), {
                    'calls': 0, 'failed': 0, 'slow': 0, 'total_ms': 0, 'max_ms': 0,
                    'answers': {}})
                for key in ('calls', 'failed', 'slow', 'total_ms'):
                    row[key] += more[key]
                row['max_ms'] = max(row['max_ms'], more['max_ms'])
                for answer, count in more['answers'].items():
                    row['answers'][answer] = row['answers'].get(answer, 0) + count

    # --------------------------------------------------------- outside services

    def called(self, service: str, *, ok: bool, status: Optional[int], ms: int,
               error: Optional[str]) -> bool:
        """
        One question to an outside service. True when it is news: worth a line.

        "Failed" means the service: no answer, a server error, a refused key, asked
        too often. A 404 is an answer.
        """
        failed = not ok and (status is None or status >= 500 or status in (401, 403, 429))
        self.add(CALL, service, str(status or 'no answer'), ms, failed=failed,
                 slow=ms >= SLOW_CALL_MS)
        now = self.clock()
        with self._lock:
            down = self._down.get(service)
            if failed:
                news = down is None or down['status'] != status
                self._down[service] = {
                    'since': down['since'] if down else now, 'status': status,
                    'asked': (down['asked'] if down else 0) + 1}
            else:
                news = down is not None
                self._down.pop(service, None)
        if failed and news:
            event(logger, 'integration.failed', f'{_name(service)} does not work now', FAILED,
                  reason=error or 'No answer', service=service, level=logging.WARNING,
                  facts={'status': status, 'took_ms': ms})
        elif not failed and down is not None:
            event(logger, 'integration.recovered', f'{_name(service)} answers again',
                  service=service, facts={'down_seconds': round(now - down['since']),
                                          'failed_calls': down['asked']})
        return news if failed else not ok

    def not_answering(self) -> List[str]:
        with self._lock:
            return sorted(self._down)


def _name(service: str) -> str:
    return services.get(service).tag.replace('Integration: ', '')


meters = Meters()


def called(service: str, *, ok: bool, status: Optional[int], ms: int,
           error: Optional[str] = None) -> bool:
    """See `Meters.called`. A test from the settings form is not counted."""
    if context.current().rehearsal:
        return not ok
    try:
        return meters.called(service or 'integrations', ok=ok, status=status, ms=ms, error=error)
    except Exception:  # noqa: BLE001 - counting never breaks the call
        logger.exception('Could not count a call to %s', service)
        return not ok


def logged_in(what: str, *, ok: bool, seconds: float = 0.0) -> None:
    """One login on the remote server: `what` asked for it. rsync over SSH is one each."""
    ms = round(1000 * max(0.0, seconds))
    meters.add(LOGIN, what, 'accepted' if ok else 'failed', ms, failed=not ok,
               slow=ms >= SLOW_CALL_MS)


def asked_again(service: str, times: int) -> None:
    """One question that was only answered, or given up, after `times` more tries."""
    if times > 0 and not context.current().rehearsal:
        meters.note(CALL, service, 'asked again', times)


def requested(method: str, rule: str, status: int, ms: int,
              said: Optional[str] = None) -> None:
    """
    One request from the browser. Only changes, faults and slow ones get a line:
    an open page asks for its news every few seconds.
    """
    slow = ms >= SLOW_WEB_MS
    meters.add(WEB, f'{method} {rule}', str(status), ms, failed=status >= 500, slow=slow)
    if status >= 500:
        event(logger, 'web.failed', f'{method} {rule} ended in an error', FAILED,
              reason=said or f'Answer {status}',
              facts={'request': f'{method} {rule}', 'status': status, 'took_ms': ms})
    elif slow or method not in ('GET', 'HEAD', 'OPTIONS'):
        logger.info('%s %s -> %s (%s ms%s)', method, rule, status, ms, ', slow' if slow else '',
                    extra={'service': 'web', 'facts': {'status': status, 'took_ms': ms}})
