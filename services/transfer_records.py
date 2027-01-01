#!/usr/bin/env python3
"""
What a copy writes down: which copy a thread works for, and how each run ended.

Only records. Nothing here decides anything about a copy, and nothing here raises.
"""

import logging
import re
import time
from functools import wraps
from typing import Any, Callable, Dict, Iterable, List, Optional

import telemetry
import timeutil
from telemetry import context, meters

logger = logging.getLogger(__name__)

_OUTCOMES = {'completed': telemetry.OK, 'failed': telemetry.FAILED}


def for_copy(function: Callable) -> Callable:
    """
    A method whose first argument is a transfer's id: what it logs belongs to that
    copy, and to the sync the copy is for. The sync that called wins over the one on
    the row, because a Retry gives an old transfer a new sync.
    """
    @wraps(function)
    def run(self, transfer_id, *args, **kwargs):
        sync_run_id, practice = None, False
        try:
            sync_run_id, practice = self.transfer_model.whose(transfer_id)
        except Exception:  # noqa: BLE001 - only a line's label; the work reads the row itself
            pass
        trace = kwargs.get('sync_run_id') or context.current().trace or sync_run_id
        with telemetry.working_on(
                job=transfer_id, trace=trace or transfer_id,
                rehearsal=bool(kwargs.get('is_simulation') or practice)):
            return function(self, transfer_id, *args, **kwargs)
    return run


_SIZE = r':\s*([\d,]+(?:\.\d+)?)([KMGTP]?)'
_LITERAL = re.compile(rf'^Literal data{_SIZE} bytes', re.I)
_RECEIVED = re.compile(rf'^Total bytes received{_SIZE}', re.I)
_FILES = re.compile(r'^Number of regular files transferred:\s*([\d,]+)')
#: We sent it a signal: a pause, a cancel, a stop.
_STOPPED = {20, -15, -9}
_UNITS = {'': 1, 'K': 10 ** 3, 'M': 10 ** 6, 'G': 10 ** 9, 'T': 10 ** 12, 'P': 10 ** 15}


def _size(found: 're.Match[str]') -> int:
    return round(float(found.group(1).replace(',', '')) * _UNITS[found.group(2).upper()])


class Pass:
    """
    One rsync of a copy, as it told it itself. A copy is up to three: the half-copied
    files, the rest, and either of them again over SSH. The transfer's row has the
    figures of the last one only, so they are never read from there.
    """

    def __init__(self, route: Optional[str]):
        self.route = route
        self.began = time.monotonic()
        self.seconds: Optional[float] = None
        self.exit_code: Optional[int] = None
        #: What rsync's counter said last: the files it went through. Of a file that was
        #: half there it counts the whole, also what it did not have to send.
        self.file_bytes: Optional[int] = None
        #: The two sums it gives at the end, when it gets there.
        self.literal: Optional[int] = None
        #: With `--human-readable`, which every copy has, rsync writes 1,234,567 as 1.23M.
        self.exact = False
        self.network: Optional[int] = None
        self.files: Optional[int] = None

    def heard(self, line: str, progress: Optional[Dict[str, Any]]) -> None:
        """A line of its output. Every one, also after a stop."""
        if progress is not None:
            self.file_bytes = max(self.file_bytes or 0, progress.get('bytes_transferred') or 0)
        elif (found := _LITERAL.match(line)):
            self.literal, self.exact = _size(found), not found.group(2)
        elif (found := _RECEIVED.match(line)):
            self.network = _size(found)
        elif (found := _FILES.match(line)):
            self.files = int(found.group(1).replace(',', ''))

    @property
    def bytes(self) -> Optional[int]:
        """
        What this pass brought: its own sum, or else what its counter said. Another pass
        may bring the same again, so two of these are not added up without `good`.
        """
        return self.file_bytes if self.literal is None else self.literal

    @property
    def good(self) -> bool:
        return self.exit_code == 0

    def ended(self, exit_code: Optional[int], transfer_id: str) -> None:
        if self.seconds is not None:
            return
        self.seconds, self.exit_code = time.monotonic() - self.began, exit_code
        good = self.good
        telemetry.event(
            logger, 'copy.pass', f'One pass of rsync ended ({self.route})',
            telemetry.OK if good else telemetry.SKIPPED, level=logging.DEBUG, job=transfer_id,
            reason=None if good else 'Nobody saw it end' if exit_code is None
            else f'rsync exit {exit_code}',
            code='cancelled' if exit_code in _STOPPED else 'copy_failed', facts={
                'route': self.route, 'exit_code': exit_code, 'seconds': round(self.seconds, 1),
                'bytes': self.bytes, 'bytes_exact': self.exact, 'file_bytes': self.file_bytes, 'network_bytes': self.network,
                'files': self.files, 'mb_per_second': _speed(self.bytes, self.seconds)})


def _speed(moved: Optional[int], seconds: float) -> Optional[float]:
    return round(moved / 1e6 / seconds, 1) if moved and seconds >= 1 else None


def could_not_start(transfer_id: str, reason: str) -> None:
    telemetry.event(logger, 'copy.could_not_start', 'The copy could not start', telemetry.FAILED,
                    reason=reason, job=transfer_id)


def started(transfer_id: str, attempt: Any, route: str, *, continued: int, kind: str) -> None:
    telemetry.event(logger, 'copy.started', f'rsync runs ({route})', job=transfer_id, facts={
        'route': route, 'kind': kind, 'run_number': getattr(attempt, 'number', None),
        'half_copied_files': continued, 'pid': getattr(getattr(attempt, 'process', None), 'pid', None)})


def ended(attempt: Any) -> None:
    """
    One record for each run, whatever ended it. All from memory, because this runs
    before the slot and the folder are given to the next copy.

    Passes that ended well bring different files, so they are added up. What a pass that
    broke off brought is kept apart: the next one may use it or fetch it again, and
    rsync does not say which. Then how much the copy brought lies between
    `good_pass_bytes` and that plus `failed_pass_bytes`. `bytes` is there only when it
    is exact to the byte, and rsync rounds its sums from 1,000 bytes on.
    """
    try:
        for one in attempt.passes:
            one.ended(None, attempt.transfer_id)  # cut off: nobody saw its exit code
        outcome = _OUTCOMES.get(attempt.outcome, telemetry.SKIPPED)
        facts: Dict[str, Any] = {
            'state': attempt.outcome,
            'route': 'local' if attempt.is_simulation else
            attempt.passes[-1].route if attempt.passes else attempt.route,
            'fell_back_to_ssh': attempt.fell_back, 'exit_codes': attempt.exit_codes,
            'seconds': round(max(0.0, time.time() - attempt.started_at), 1),
            'passes': len(attempt.passes) or None, 'run_number': attempt.number,
            'found_after_restart': attempt.found_running,
            'seconds_since_asked': _waited(attempt.asked_at)}
        if attempt.found_running:
            # Its output goes nowhere, so how much came after the restart is not known.
            facts['bytes_before_restart'] = attempt.bytes_before_restart
        else:
            good = [one for one in attempt.passes if one.good]
            broke = [one for one in attempt.passes if not one.good]
            exact = not broke and all(one.exact for one in good)
            facts.update({
                'bytes': _sum(one.literal for one in good) if exact else None,
                'good_pass_bytes': _sum(one.bytes for one in good),
                'only_rounded': not exact and not broke
                and all(one.literal is not None for one in good),
                'failed_pass_bytes': _sum(one.bytes for one in broke),
                'failed_passes': len(broke), 'files': _sum(one.files for one in good),
                'mb_per_second': _speed(_sum(one.bytes for one in good),
                                        sum(one.seconds for one in good))})
        telemetry.event(
            logger, 'copy.ended', f'The copy ended: {attempt.outcome}', outcome,
            reason=None if outcome == telemetry.OK else attempt.message or attempt.outcome,
            code=attempt.outcome if outcome == telemetry.SKIPPED else None,
            job=attempt.transfer_id, rehearsal=attempt.is_simulation, facts=facts)
    except Exception:  # noqa: BLE001 - the copy has ended either way
        logger.exception('Could not write how a copy ended')


def _sum(values: Iterable[Optional[int]]) -> Optional[int]:
    """None when a pass did not say it: a part is not the sum. Of no pass at all it is 0."""
    values = list(values)
    return None if None in values else sum(values)


def _waited(asked_at: Any) -> Optional[int]:
    """From the first time this transfer was written down until now."""
    since = timeutil.epoch(asked_at)
    return round(max(0.0, time.time() - since)) if since else None


#: rsync's own exit codes that it can only reach with the other side on the line.
_TALKED = {0, 11, 13, 22, 23, 24, 25, 30}
_RECEIVED_SO_FAR = re.compile(r'\((\d[\d,.]*[KMGTP]?) bytes received so far\)')
_NO_CONNECTION = re.compile(
    r'^ssh: (?:connect to host|Could not resolve)|^kex_exchange_identification:|'
    r'^Connection (?:closed|reset|timed out)|Connection (?:timed out|refused)|No route to host|'
    r'Network is unreachable')


def login_answer(return_code: int, lines: List[str], refused: bool, copied: bool) -> str:
    """
    How the login of one rsync over SSH went, as far as it can be known.

    `copied`: rsync reported progress. An exit code of 255 is ssh's, and says only that
    the connection ended: before the login, or hours after it.
    """
    if refused:
        return meters.REFUSED
    received = [found.group(1) for line in lines if (found := _RECEIVED_SO_FAR.search(line))]
    if copied or return_code in _TALKED or any(count != '0' for count in received):
        return meters.ACCEPTED
    if any(_NO_CONNECTION.search(line) for line in lines):
        return meters.NO_CONNECTION
    return meters.UNKNOWN
