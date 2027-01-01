#!/usr/bin/env python3
"""
The two records most background jobs need: one for each thing they did, and one
at the end with the sum.
"""

import logging
from typing import Any, Optional

from telemetry.recorder import FAILED, OK, SKIPPED, event

_DONE = {'done', 'deleted', 'rehearsed', 'success', 'restored'}
_FAILED = {'failed', 'error'}
#: Says no more than the outcome: the sentence beside it is asked for the kind of reason.
_PLAIN = {'skipped', *_FAILED}


def job_step(log: logging.Logger, name: str, message: str, status: str, why: str = '',
             job: Optional[str] = None, rehearsal: bool = False, **facts: Any) -> None:
    """One file, folder or title of a job. `status` is the job's own word for it."""
    outcome = OK if status in _DONE else FAILED if status in _FAILED else SKIPPED
    event(log, name, message, outcome, reason=None if outcome == OK else why or status, job=job,
          level=logging.WARNING if outcome == FAILED else None, rehearsal=rehearsal,
          code=None if status in _PLAIN else status, facts={'status': status, 'said': why, **facts})


def job_ended(log: logging.Logger, name: str, message: str, *, done: int, failed: int = 0,
              skipped: int = 0, why: str = '', job: Optional[str] = None,
              rehearsal: bool = False, **facts: Any) -> None:
    """The sum. Failed when anything failed, skipped when nothing was done."""
    outcome = FAILED if failed else OK if done or not (skipped or why) else SKIPPED
    event(log, name, message, outcome, job=job, rehearsal=rehearsal,
          reason=None if outcome == OK else why or f'{failed} failed, {skipped} skipped',
          facts={'done': done, 'failed': failed, 'skipped': skipped, 'said': why, **facts})
