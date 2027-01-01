#!/usr/bin/env python3
"""
What a copy writes down: which copy a thread works for, and how each run ended.

Only records. Nothing here decides anything about a copy, and nothing here raises.
"""

import logging
import time
from functools import wraps
from typing import Any, Callable, Dict, Optional

import telemetry
import timeutil
from telemetry import context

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
        row: Dict[str, Any] = {}
        try:
            row = self.transfer_model.get(transfer_id) or {}
        except Exception:  # noqa: BLE001 - only a line's label; the work reads the row itself
            pass
        trace = kwargs.get('sync_run_id') or context.current().trace or row.get('sync_run_id')
        with telemetry.working_on(
                job=transfer_id, trace=trace or transfer_id,
                rehearsal=bool(kwargs.get('is_simulation') or row.get('is_simulation'))):
            return function(self, transfer_id, *args, **kwargs)
    return run


def could_not_start(transfer_id: str, reason: str) -> None:
    telemetry.event(logger, 'copy.could_not_start', 'The copy could not start', telemetry.FAILED,
                    reason=reason, job=transfer_id)


def started(transfer_id: str, attempt: Any, route: str, *, continued: int, kind: str) -> None:
    telemetry.event(logger, 'copy.started', f'rsync runs ({route})', job=transfer_id, facts={
        'route': route, 'kind': kind, 'run_number': getattr(attempt, 'number', None),
        'half_copied_files': continued, 'pid': getattr(getattr(attempt, 'process', None), 'pid', None)})


def ended(attempt: Any, row: Optional[Dict[str, Any]]) -> None:
    """One record for each run of rsync, whatever ended it."""
    try:
        row = row or {}
        seconds = max(0.0, time.time() - attempt.started_at)
        counted = max(0.0, time.time() - getattr(attempt, 'counted_from', attempt.started_at))
        moved = row.get('bytes_transferred') or 0
        outcome = _OUTCOMES.get(attempt.outcome, telemetry.SKIPPED)
        telemetry.event(
            logger, 'copy.ended', f'The copy ended: {attempt.outcome}', outcome,
            reason=None if outcome == telemetry.OK else attempt.message or attempt.outcome,
            job=attempt.transfer_id, rehearsal=attempt.is_simulation, facts={
                'state': attempt.outcome,
                'route': 'local' if attempt.is_simulation else row.get('transport'),
                'fell_back_to_ssh': attempt.fell_back, 'exit_codes': attempt.exit_codes,
                'seconds': round(seconds, 1), 'bytes': moved, 'bytes_total': row.get('total_bytes'),
                'mb_per_second': round(moved / 1e6 / counted, 1) if moved and counted >= 1 else None,
                'run_number': attempt.number, 'found_after_restart': attempt.found_running,
                'seconds_since_asked': _waited(row)})
    except Exception:  # noqa: BLE001 - the copy has ended either way
        logger.exception('Could not write how a copy ended')


def _waited(row: Dict[str, Any]) -> Optional[int]:
    """From the first time this transfer was written down until now."""
    since = timeutil.epoch(row.get('created_at'))
    return round(max(0.0, time.time() - since)) if since else None
