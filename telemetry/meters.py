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

from env_flags import test_mode_enabled
from telemetry import context, measures, reasons, services
from telemetry.recorder import FAILED, OK, SKIPPED, event
from telemetry.redact import printable

logger = logging.getLogger(__name__)

CALL = 'call'
WEB = 'web'
#: Logins on the remote server. Too many get our address banned.
LOGIN = 'login'
#: Runs of the jobs on the clock. Most of them leave no record of their own.
JOB = 'job'
#: Statements that waited for the database, or were refused because it was busy.
DATABASE = 'database'

#: A slow answer, in milliseconds. A page waits for a request, nobody for a call.
SLOW_CALL_MS = 5000
SLOW_WEB_MS = 1000

#: hour, kind, name, operation, 1 for a rehearsal, and what was counted.
Row = Tuple[str, str, str, str, int, Dict[str, Any]]


def _nothing() -> Dict[str, Any]:
    return {'calls': 0, 'failed': 0, 'slow': 0, 'total_ms': 0, 'max_ms': 0, 'answers': {},
            'outcomes': {}, 'spread': {}, 'took': {}}


def _daily(kind: str, name: str, operation: str) -> Optional[Tuple[str, str, str]]:
    """Under which service, event and kind a count is kept for good."""
    if kind == CALL:
        return name, 'call', operation
    if kind == WEB:
        return 'web', 'request', name
    if kind == LOGIN:
        return 'remote_login', 'login', name
    if kind == DATABASE:
        return 'database', 'database.waited', name
    return None  # A job's runs are kept as `job.finished`


class Meters:
    def __init__(self, clock=time.time):
        self.clock = clock
        self._lock = threading.Lock()
        self._totals: Dict[Tuple[str, str, str, str, int], Dict[str, Any]] = {}
        #: Services that do not answer now: since when, how often asked, why.
        self._down: Dict[str, Dict[str, Any]] = {}

    def add(self, kind: str, name: str, answer: str, ms: Optional[int], *, failed: bool, slow: bool,
            operation: str = '', outcome: Optional[str] = None, why: str = '') -> None:
        """
        `outcome` and `why` are fixed words: how the one who asked sees the answer.
        `ms` None: how long it took is not known, and no 0 is added up for it.
        """
        outcome = outcome or (FAILED if failed else OK)
        key = self._key(kind, name, operation)
        with self._lock:
            row = self._totals.setdefault(key, _nothing())
            row['calls'] += 1
            row['failed'] += int(failed)
            row['slow'] += int(slow)
            row['total_ms'] += ms or 0
            row['max_ms'] = max(row['max_ms'], ms or 0)
            took = measures.one(ms)
            for column, word in (('answers', answer),
                                 ('outcomes', measures.joined((outcome, why)))):
                row[column][word] = row[column].get(word, 0) + 1
            measures.add_spread(row['spread'], took.spread)
            row['took'][(outcome, why)] = row['took'].get((outcome, why), measures.Sum()).plus(took)

    def note(self, kind: str, name: str, answer: str, times: int, operation: str = '') -> None:
        """Something about calls that are counted already."""
        with self._lock:
            row = self._totals.get(self._key(kind, name, operation))
            if row is not None:
                row['answers'][answer] = row['answers'].get(answer, 0) + times

    def _key(self, kind: str, name: str, operation: str) -> Tuple[str, str, str, str, int]:
        """A practice sync's calls are real calls, and never count as real use."""
        return (self._hour(), kind, printable(name), printable(operation),
                int(context.current().rehearsal or test_mode_enabled()))

    def _hour(self) -> str:
        return datetime.fromtimestamp(self.clock(), timezone.utc).strftime(
            '%Y-%m-%dT%H:00:00+00:00')

    def take(self) -> List[Row]:
        """Everything counted since the last time, and start again from nothing."""
        with self._lock:
            taken, self._totals = self._totals, {}
        for (_, kind, name, operation, _), row in taken.items():
            kept = _daily(kind, name, operation)
            row['daily'] = [(*kept, *how, took) for how, took in row['took'].items()] if kept else []
        return [(*key, row) for key, row in taken.items()]

    def give_back(self, rows: List[Row]) -> None:
        """Totals that could not be saved, added to what was counted meanwhile."""
        with self._lock:
            for *key, more in rows:
                row = self._totals.setdefault(tuple(key), _nothing())
                for name in ('calls', 'failed', 'slow', 'total_ms'):
                    row[name] += more[name]
                row['max_ms'] = max(row['max_ms'], more['max_ms'])
                for name in ('answers', 'outcomes', 'spread'):
                    measures.add_spread(row[name], more[name])
                for how, took in more['took'].items():
                    row['took'][how] = row['took'].get(how, measures.Sum()).plus(took)

    # --------------------------------------------------------- outside services

    def called(self, service: str, *, ok: bool, status: Optional[int], ms: int,
               error: Optional[str], operation: str = '', said_no: str = '') -> bool:
        """
        One question to an outside service. True when it is news: worth a line.

        "Failed" means the service: no answer, a server error, a refused key, asked
        too often. A 404 is an answer.

        `said_no`: the fixed word for a good HTTP answer that is a no all the same.
        `operation`: what was asked, without names and numbers (`transport.py`).
        """
        failed = not ok and (status is None or status >= 500 or status in (401, 403, 429))
        why = said_no if ok else reasons.of_status(status, error)
        self.add(CALL, service, str(status or 'no answer'), ms, failed=failed,
                 slow=ms >= SLOW_CALL_MS, operation=operation, why=why,
                 outcome=FAILED if failed or why == 'login_refused' else SKIPPED if why else OK)
        if context.current().rehearsal:
            return not ok  # a practice sync, or a form with details nobody saved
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
           error: Optional[str] = None, operation: str = '', said_no: str = '') -> bool:
    """See `Meters.called`."""
    try:
        return meters.called(service or 'integrations', ok=ok, status=status, ms=ms, error=error,
                             operation=operation, said_no=said_no)
    except Exception:  # noqa: BLE001 - counting never breaks the call
        logger.exception('Could not count a call to %s', service)
        return not ok


#: How a login on the remote server went.
ACCEPTED, REFUSED, NO_CONNECTION, UNKNOWN = 'accepted', 'refused', 'no_connection', 'unknown'


def how_it_went(connected: bool, kind: Optional[str]) -> str:
    """The word for a login of `SSHManager`. `kind`: its `last_error_kind`."""
    if connected:
        return ACCEPTED
    return {'network': NO_CONNECTION, 'auth': REFUSED, 'host_key': REFUSED}.get(kind or '', UNKNOWN)


def logged_in(what: str, answer: str, *, seconds: Optional[float] = None) -> None:
    """
    One login on the remote server: `what` asked for it. rsync over SSH is one each.
    A try that never reached the server is counted too, and is no login.
    """
    ms = None if seconds is None else round(1000 * max(0.0, seconds))
    why = {ACCEPTED: '', REFUSED: 'login_refused', NO_CONNECTION: 'no_answer'}.get(answer, UNKNOWN)
    meters.add(LOGIN, what, answer, ms, failed=answer in (REFUSED, NO_CONNECTION), why=why,
               slow=(ms or 0) >= SLOW_CALL_MS, outcome=SKIPPED if answer == UNKNOWN else None)


def ran(job: str, outcome: str, ms: int) -> None:
    """One run of a job on the clock, also when it leaves no record."""
    meters.add(JOB, job, outcome, ms, failed=outcome == FAILED, slow=False, outcome=outcome)


def waited_for_database(what: str, ms: int, *, refused: bool) -> None:
    """A statement that waited, or was refused after it. Called by `models/database.py`."""
    meters.add(DATABASE, what, 'refused' if refused else 'answered', ms, failed=refused,
               slow=ms >= SLOW_WEB_MS, why='database_busy' if refused else '')


def asked_again(service: str, times: int, operation: str = '') -> None:
    """One question that was only answered, or given up, after `times` more tries."""
    if times > 0:
        meters.note(CALL, service, 'asked again', times, operation)


def requested(method: str, rule: str, status: int, ms: int,
              said: Optional[str] = None) -> None:
    """
    One request from the browser. Only changes, faults and slow ones get a line:
    an open page asks for its news every few seconds.
    """
    slow = ms >= SLOW_WEB_MS
    meters.add(WEB, f'{method} {rule}', str(status), ms, failed=status >= 500, slow=slow,
               outcome=FAILED if status >= 500 else SKIPPED if status >= 400 else OK,
               why=reasons.of_status(status) if status >= 400 else '')
    if status >= 500:
        event(logger, 'web.failed', f'{method} {rule} ended in an error', FAILED,
              reason=said or f'Answer {status}',
              facts={'request': f'{method} {rule}', 'status': status, 'took_ms': ms})
    elif slow or method not in ('GET', 'HEAD', 'OPTIONS'):
        logger.info('%s %s -> %s (%s ms%s)', method, rule, status, ms, ', slow' if slow else '',
                    extra={'service': 'web', 'facts': {'status': status, 'took_ms': ms}})
