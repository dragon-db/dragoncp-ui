#!/usr/bin/env python3
"""
The one thread that writes records to the database.

`event()` is what the rest of the app calls. It writes a log line and hands the
record over; it never waits, never raises, and never touches the database itself.
A copy goes on at the same speed whether the database is slow, locked or gone.

  * What a record needs from the database is read here too, by this thread:
    `event_later`, or a `rehearsal` that has to be looked up.
  * The queue holds `QUEUE_SIZE` records. When it is full the new one is dropped.
  * One transaction a second at most. Details and daily totals are saved in the
    same one, so they always agree.
  * A write that fails because the database is busy, full or gone is tried again with
    the same records. A record the database can never take is set aside alone, so it
    does not hold up the others.

What was dropped or set aside is counted, with why, and the count is a record itself.
What can be lost in silence: about the last second before a kill.
"""

import json
import logging
import queue
import sqlite3
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Union

from env_flags import test_mode_enabled
from telemetry import context, measures, reasons
from telemetry.events import KINDS
from telemetry.redact import clean_facts, clean_text, printable

logger = logging.getLogger(__name__)

OK = 'ok'
FAILED = 'failed'
SKIPPED = 'skipped'
OUTCOMES = (OK, FAILED, SKIPPED)

QUEUE_SIZE = 5000
BATCH = 300
#: How long records may wait for company before they are written.
GATHER_SECONDS = 1.0
#: After a failed write.
RETRY_SECONDS = 5.0
#: How often the hourly totals are saved.
TOTALS_SECONDS = 60.0
MAX_MESSAGE = 600
MAX_FACTS = 4000
#: Kinds of one thing per record name. More than this is no list of fixed words.
MOST_KINDS = 300

#: The record itself is at fault, so trying it again cannot help. Every other error is
#: the database's, and passes.
_ITS_OWN_FAULT = (ValueError, TypeError, KeyError, AttributeError, OverflowError,
                  sqlite3.InterfaceError, sqlite3.ProgrammingError, sqlite3.IntegrityError,
                  sqlite3.DataError)
NO_ROOM, UNREADABLE = 'queue_full', 'unreadable'
_WHY_LOST = {NO_ROOM: 'More came in than could be written',
             UNREADABLE: 'The database cannot hold what was in them'}

Row = Dict[str, Any]


class Recorder:
    """Queues records and writes them in batches."""

    def __init__(self, store, version: str, *, meters=None, clock=time.time,
                 queue_size: int = QUEUE_SIZE):
        self.store = store
        self.version = version
        self.clock = clock
        #: Records that were never saved, by why.
        self.lost: "Counter[str]" = Counter()
        self._told: "Counter[str]" = Counter()
        self._lost_lock = threading.Lock()
        self._kinds: Dict[str, set] = {}
        #: A record, or `{'build': ...}`: a function that gives one when its turn comes.
        self._queue: "queue.Queue[Row]" = queue.Queue(maxsize=queue_size)
        self._held: List[Row] = []
        self._write_lock = threading.Lock()
        #: `stop` waits for totals that are being saved, so none come back after it.
        self._totals_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._failing = False
        #: Gives and takes back the hourly totals: `telemetry/meters.py`.
        self.meters = meters
        self._totals_at = clock()

    # ---------------------------------------------------------------- taking

    def put(self, row: Row) -> None:
        try:
            self._queue.put_nowait(row)
        except queue.Full:
            self._lose(NO_ROOM)

    def _lose(self, why: str) -> None:
        with self._lost_lock:
            self.lost[why] += 1

    @property
    def dropped(self) -> int:
        return sum(self.lost.values())

    @property
    def waiting(self) -> int:
        return self._queue.qsize() + len(self._held)

    # --------------------------------------------------------------- writing

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name='records', daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Write what waits and end the thread. Called once, while the app stops."""
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)
        if not self.flush():
            logger.error('%s records could not be saved before the stop', self.waiting)
        self.save_totals()

    def _loop(self) -> None:
        while not self._stop.is_set():
            if self.clock() - self._totals_at >= TOTALS_SECONDS:
                self.save_totals()
            if not self._held:
                try:
                    first = self._queue.get(timeout=GATHER_SECONDS)
                except queue.Empty:
                    continue
                with self._write_lock:
                    self._held.append(first)
                self._stop.wait(GATHER_SECONDS)
            if not self.flush():
                self._stop.wait(RETRY_SECONDS)

    def flush(self) -> bool:
        """Write everything that waits. False when the database did not take it."""
        with self._write_lock:
            while True:
                while len(self._held) < BATCH:
                    try:
                        self._held.append(self._queue.get_nowait())
                    except queue.Empty:
                        break
                self._tell_lost()
                if not self._held:
                    return True
                try:
                    self._save_held()
                except Exception as error:  # noqa: BLE001 - tried again with the same records
                    if not self._failing:
                        self._failing = True
                        logger.warning('Records cannot be saved now, trying again: %s', error)
                    return False
                if self._failing:
                    self._failing = False
                    logger.info('Records are saved again')

    def _save_held(self) -> None:
        """Save what is held. Raises when the database did not take it now."""
        self._build_held()
        if not self._held:
            return
        try:
            self.store.add(self._held)
            self._held = []
        except _ITS_OWN_FAULT:
            # One of them is bad and the whole batch came back. One at a time finds it.
            while self._held:
                try:
                    self.store.add(self._held[:1])
                except _ITS_OWN_FAULT as error:
                    self._set_aside(self._held[0], error)
                del self._held[0]

    def _build_held(self) -> None:
        """Turn what still has to be looked up into records, in its place."""
        for index, row in enumerate(self._held):
            if 'build' not in row:
                continue
            try:
                self._held[index] = row['build']() or {}
            except sqlite3.OperationalError:
                raise
            except Exception as error:  # noqa: BLE001 - its own fault, whatever it is
                self._set_aside(row, error)
                self._held[index] = {}
        self._held = [row for row in self._held if row]

    def _set_aside(self, row: Row, error: Exception) -> None:
        self._lose(UNREADABLE)
        logger.warning('The record %r was given up: %s', row.get('event'), type(error).__name__)

    def save_totals(self) -> None:
        """Add what was counted to the hourly totals. What fails is kept for the next try."""
        with self._totals_lock:
            self._totals_at = self.clock()
            rows = self.meters.take() if self.meters is not None else []
            if not rows:
                return
            try:
                self.store.add_meters(rows, self.version)
            except Exception as error:  # noqa: BLE001 - counted again with the next minute
                self.meters.give_back(rows)
                logger.warning('The hourly totals could not be saved now: %s', error)

    def _tell_lost(self) -> None:
        with self._lost_lock:
            lost = self.lost - self._told
        for why, count in lost.items():
            if len(self._held) >= BATCH:
                return
            self._told[why] += count
            self._held.append(self.row(
                'records.lost', f'{count} records were lost', service='app', outcome=FAILED,
                reason=_WHY_LOST[why], code=why, rehearsal=test_mode_enabled(),
                facts={'records': count, 'why': why}))

    # ----------------------------------------------------------------- shape

    def row(self, name: str, message: str, *, service: str, outcome: str = OK,
            reason: Optional[str] = None, facts: Optional[Dict[str, Any]] = None,
            job: Optional[str] = None, trace: Optional[str] = None,
            rehearsal: bool = False, detail: bool = True, code: Optional[str] = None,
            once: Optional[str] = None, at: Optional[float] = None) -> Row:
        """
        One record as it is stored.

        `detail` False: only counted in the totals. `code`: the fixed word for the
        reason (`reasons.py`). `once`: the job this can be true of only once; a later
        record of the same name for it takes the place of this one.
        """
        kind, numbers = measures.of(name, facts)
        return {
            'at': datetime.fromtimestamp(self.clock() if at is None else at, timezone.utc)
            .isoformat(timespec='milliseconds'),
            'version': self.version, 'service': service, 'event': name, 'outcome': outcome,
            'reason': _stored(reason) if reason else None, 'message': _stored(message),
            'facts': _facts_text(facts), 'job': _stored(job), 'trace': _stored(trace),
            'rehearsal': int(rehearsal), 'detail': detail,
            'kind': self._known_kind(name, kind), 'numbers': numbers,
            'why': '' if outcome == OK else reasons.kind_of(reason, code), 'once': once,
        }

    def _known_kind(self, name: str, kind: str) -> str:
        """`kind`, unless this name has more of them than any list of fixed words."""
        known = self._kinds.setdefault(name, set())
        if kind in known or len(known) < MOST_KINDS:
            known.add(kind)
            return kind
        return measures.OTHER


def _stored(text: Optional[str]) -> Optional[str]:
    return None if text is None else printable(clean_text(str(text))[:MAX_MESSAGE])


def _facts_text(facts: Optional[Dict[str, Any]]) -> Optional[str]:
    if not facts:
        return None
    clean = clean_facts(facts)
    text = json.dumps(clean, ensure_ascii=False, default=str)
    if len(text) > MAX_FACTS:
        # Cut whole facts, never the text: half an object cannot be read back.
        kept: Dict[str, Any] = {}
        for key, value in clean.items():
            if isinstance(value, (dict, list)):
                kept[f'{key}_count'] = len(value)
            else:
                kept[key] = value if not isinstance(value, str) else value[:200]
        text = json.dumps(kept, ensure_ascii=False)
        if len(text) > MAX_FACTS:
            text = json.dumps({'too_long': True})
    return printable(text)


_recorder: Optional[Recorder] = None


def configure(recorder: Optional[Recorder]) -> None:
    """Where records go. None (tests, scripts): log lines only."""
    global _recorder
    _recorder = recorder


def active() -> Optional[Recorder]:
    return _recorder


#: Yes, no, or a function that has to ask the database. That one runs in the writer's thread.
Practice = Union[bool, Callable[[], bool]]


def event(log: logging.Logger, name: str, message: str, outcome: str = OK, *,
          reason: Optional[str] = None, facts: Optional[Dict[str, Any]] = None,
          job: Optional[str] = None, trace: Optional[str] = None, service: Optional[str] = None,
          level: Optional[int] = None, rehearsal: bool = False, code: Optional[str] = None,
          once: Optional[str] = None) -> None:
    """
    Something was decided or done: one log line and one record.

    `level` is only for a failure that is not the end, such as a try that will be
    repeated: pass `logging.WARNING`. `code` and `once`: see `Recorder.row`. Never raises.
    """
    try:
        row = _say(log, context.current(), name, message, outcome, reason=reason, facts=facts,
                   job=job, trace=trace, service=service, level=level, rehearsal=rehearsal,
                   code=code, once=once)
        if row is not None:
            _recorder.put(row)
    except Exception:  # noqa: BLE001 - a record never breaks the work it describes
        log.exception('Could not write the record %r', name)


def event_later(log: logging.Logger, name: str, build: Callable[[], Optional[Dict[str, Any]]],
                **known: Any) -> None:
    """
    `event`, for a record that needs more from the database than the caller has.

    `build` runs in the writer's thread and gives the rest of what `event` takes, or
    None for no record after all. While the database is busy it is asked again. Put
    into `known` what can change before then. The time is the time of this call.
    """
    scope, recorder = context.current(), _recorder
    at = time.time() if recorder is None else recorder.clock()

    def made() -> Optional[Row]:
        more = build()
        return None if more is None else _say(log, scope, name, **{**known, **more}, at=at)

    try:
        if recorder is None:
            made()
        else:
            recorder.put({'event': name, 'build': made})
    except Exception:  # noqa: BLE001 - as above
        log.exception('Could not write the record %r', name)


def _say(log: logging.Logger, scope: context.Scope, name: str, message: str = '',
         outcome: str = OK, *, reason: Optional[str] = None,
         facts: Optional[Dict[str, Any]] = None, job: Optional[str] = None,
         trace: Optional[str] = None, service: Optional[str] = None, level: Optional[int] = None,
         rehearsal: bool = False, code: Optional[str] = None, once: Optional[str] = None,
         at: Optional[float] = None) -> Optional[Row]:
    """Write the log line and give the record, if anybody takes records."""
    kind = KINDS.get(name)
    if kind is None or outcome not in OUTCOMES or (outcome != OK and not reason):
        # Found by the tests. On a running server the work matters more.
        log.error('Badly written record %r (%s): %s', name, outcome, message, stacklevel=3)
        return None
    job = job or scope.job
    trace = trace or scope.trace or job
    service = service or kind.service
    practice = bool(rehearsal) or scope.rehearsal
    if level is None:
        level = logging.ERROR if outcome == FAILED else logging.INFO
    said = f'{message}: {reason}' if reason and reason not in message else message
    log.log(level, said, stacklevel=3, extra={
        'service': service, 'event': name, 'outcome': outcome, 'reason': reason,
        'facts': facts, 'job': job, 'trace': trace, 'rehearsal': practice})
    if _recorder is None:
        return None
    return _recorder.row(
        name, message, service=service, outcome=outcome, reason=reason, facts=facts, job=job,
        trace=trace, rehearsal=practice or test_mode_enabled(), code=code, once=once,
        at=at)


def tally(name: str, service: str, outcome: str, *, rehearsal: Practice = False,
          facts: Optional[Dict[str, Any]] = None, reason: Optional[str] = None,
          code: Optional[str] = None, once: Optional[str] = None) -> None:
    """
    Count a record that is kept elsewhere: a sync's and a backup's own tables.
    Those rows can be deleted with their run. The daily totals stay. Of `facts`
    only what `measures.MEASURED` names is used.
    """
    recorder = _recorder
    if recorder is None:
        return
    try:
        known = context.current().rehearsal or test_mode_enabled()
        at = None if known or not callable(rehearsal) else recorder.clock()

        def made(practice: bool) -> Row:
            return recorder.row(name, '', service=service, outcome=outcome, rehearsal=practice,
                                facts=facts, reason=reason, code=code, once=once, detail=False,
                                at=at)
        if known or not callable(rehearsal):
            recorder.put(made(bool(known or rehearsal)))
        else:
            recorder.put({'event': name, 'build': lambda: made(bool(rehearsal()))})
    except Exception:  # noqa: BLE001 - counting never breaks the work
        logger.exception('Could not count %r', name)
