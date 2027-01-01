#!/usr/bin/env python3
"""
The one thread that writes records to the database.

`event()` is what the rest of the app calls. It writes a log line and hands the
record over; it never waits, never raises, and never touches the database itself.
A copy goes on at the same speed whether the database is slow, locked or gone.

  * The queue holds `QUEUE_SIZE` records. When it is full the new one is dropped
    and counted, and the count is written as soon as there is room again.
  * One transaction a second at most. Details and daily totals are saved in the
    same one, so they always agree.
  * A write that fails is tried again with the same records.

What can be lost: about the last second before a kill, and what did not fit.
"""

import json
import logging
import queue
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from env_flags import test_mode_enabled
from telemetry import context
from telemetry.events import KINDS
from telemetry.redact import clean_facts, clean_text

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


class Recorder:
    """Queues records and writes them in batches."""

    def __init__(self, store, version: str, *, meters=None, clock=time.time,
                 queue_size: int = QUEUE_SIZE):
        self.store = store
        self.version = version
        self.clock = clock
        self.dropped = 0
        self._told = 0
        self._queue: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=queue_size)
        self._held: List[Dict[str, Any]] = []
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

    def put(self, row: Dict[str, Any]) -> None:
        try:
            self._queue.put_nowait(row)
        except queue.Full:
            self.dropped += 1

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
        self.flush()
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
                self._tell_dropped()
                if not self._held:
                    return True
                try:
                    self.store.add(self._held)
                except Exception as error:  # noqa: BLE001 - tried again with the same records
                    if not self._failing:
                        self._failing = True
                        logger.warning('Records cannot be saved now, trying again: %s', error)
                    return False
                self._held = []
                if self._failing:
                    self._failing = False
                    logger.info('Records are saved again')

    def save_totals(self) -> None:
        """Add what was counted to the hourly totals. What fails is kept for the next try."""
        with self._totals_lock:
            self._totals_at = self.clock()
            rows = self.meters.take() if self.meters is not None else []
            if not rows:
                return
            try:
                self.store.add_meters(rows)
            except Exception as error:  # noqa: BLE001 - counted again with the next minute
                self.meters.give_back(rows)
                logger.warning('The hourly totals could not be saved now: %s', error)

    def _tell_dropped(self) -> None:
        lost = self.dropped - self._told
        if lost and len(self._held) < BATCH:
            self._told = self.dropped
            self._held.append(self.row('records.lost', f'{lost} records did not fit in the queue',
                                       service='app', outcome=FAILED,
                                       reason='More came in than could be written',
                                       facts={'records': lost}))

    # ----------------------------------------------------------------- shape

    def row(self, name: str, message: str, *, service: str, outcome: str = OK,
            reason: Optional[str] = None, facts: Optional[Dict[str, Any]] = None,
            job: Optional[str] = None, trace: Optional[str] = None,
            rehearsal: bool = False, detail: bool = True) -> Dict[str, Any]:
        """One record as it is stored. `detail` False: only counted in the totals."""
        return {
            'at': datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(
                timespec='milliseconds'),
            'version': self.version, 'service': service, 'event': name, 'outcome': outcome,
            'reason': clean_text(reason)[:MAX_MESSAGE] if reason else None,
            'message': clean_text(message)[:MAX_MESSAGE],
            'facts': _facts_text(facts), 'job': job, 'trace': trace,
            'rehearsal': int(rehearsal), 'detail': detail,
        }


def _facts_text(facts: Optional[Dict[str, Any]]) -> Optional[str]:
    if not facts:
        return None
    text = json.dumps(clean_facts(facts), ensure_ascii=False, default=str)
    if len(text) <= MAX_FACTS:
        return text
    # Cut whole facts, never the text: half an object cannot be read back.
    kept: Dict[str, Any] = {}
    for key, value in clean_facts(facts).items():
        if isinstance(value, (dict, list)):
            kept[f'{key}_count'] = len(value)
        else:
            kept[key] = value if not isinstance(value, str) else value[:200]
    text = json.dumps(kept, ensure_ascii=False)
    return text if len(text) <= MAX_FACTS else json.dumps({'too_long': True})


_recorder: Optional[Recorder] = None


def configure(recorder: Optional[Recorder]) -> None:
    """Where records go. None (tests, scripts): log lines only."""
    global _recorder
    _recorder = recorder


def active() -> Optional[Recorder]:
    return _recorder


def event(log: logging.Logger, name: str, message: str, outcome: str = OK, *,
          reason: Optional[str] = None, facts: Optional[Dict[str, Any]] = None,
          job: Optional[str] = None, trace: Optional[str] = None, service: Optional[str] = None,
          level: Optional[int] = None, rehearsal: bool = False) -> None:
    """
    Something was decided or done: one log line and one record.

    `level` is only for a failure that is not the end, such as a try that will be
    repeated: pass `logging.WARNING`. Never raises.
    """
    try:
        kind = KINDS.get(name)
        if kind is None or outcome not in OUTCOMES or (outcome != OK and not reason):
            # Found by the tests. On a running server the work matters more.
            log.error('Badly written record %r (%s): %s', name, outcome, message, stacklevel=2)
            return
        scope = context.current()
        job = job or scope.job
        trace = trace or scope.trace or job
        service = service or kind.service
        if level is None:
            level = logging.ERROR if outcome == FAILED else logging.INFO
        said = f'{message}: {reason}' if reason and reason not in message else message
        log.log(level, said, stacklevel=2, extra={
            'service': service, 'event': name, 'outcome': outcome, 'reason': reason,
            'facts': facts, 'job': job, 'trace': trace})
        if _recorder is not None:
            _recorder.put(_recorder.row(
                name, message, service=service, outcome=outcome, reason=reason, facts=facts,
                job=job, trace=trace,
                rehearsal=bool(rehearsal) or scope.rehearsal or test_mode_enabled()))
    except Exception:  # noqa: BLE001 - a record never breaks the work it describes
        log.exception('Could not write the record %r', name)


def tally(name: str, service: str, outcome: str, *, rehearsal: bool = False) -> None:
    """
    Count a record that is kept elsewhere: a sync's and a backup's own tables.
    Those rows can be deleted with their run. The daily totals stay.
    """
    if _recorder is None:
        return
    try:
        _recorder.put(_recorder.row(name, '', service=service, outcome=outcome,
                                    rehearsal=(rehearsal or context.current().rehearsal
                                               or test_mode_enabled()),
                                    detail=False))
    except Exception:  # noqa: BLE001 - counting never breaks the work
        logger.exception('Could not count %r', name)
