#!/usr/bin/env python3
"""
What this thread is working on, so every line it writes can say so.

    with telemetry.working_on(job=run_id):
        ...                             # each line in here carries the run's id

A scope holds four things:

  service   who is speaking, for a file every integration shares
  job       the run being worked on: a sync, a copy, a backup, a track edit
  trace     the first job of the chain. A copy started inside a sync has its
            own job and the sync's trace, so one search shows the whole story
  rehearsal a practice sync, which never counts as real use

A new thread and a pool's worker start empty. What helps the same job is handed
over with `carry`. What begins a job of its own is handed over with `afresh`: the
next copy is started by the thread that ends the last one, and must not be logged
as part of it. `tests/test_telemetry.py` refuses a thread, timer or pool call in
the server's code with neither. The few loops that serve many runs are named there.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import wraps
from typing import Any, Callable, Optional


@dataclass(frozen=True)
class Scope:
    service: Optional[str] = None
    job: Optional[str] = None
    trace: Optional[str] = None
    #: A practice sync. What it does never counts as real use.
    rehearsal: bool = False


_EMPTY = Scope()
_scope: ContextVar[Scope] = ContextVar('dragoncp_scope', default=_EMPTY)


def current() -> Scope:
    return _scope.get()


@contextmanager
def working_on(job: Optional[str] = None, service: Optional[str] = None,
               trace: Optional[str] = None, rehearsal: bool = False):
    """
    Everything logged inside belongs to this job, this service, or both.

    What is left out stays as it was. The trace is the outermost job unless a
    caller knows better: a copy that starts from the queue names its sync.
    """
    before = _scope.get()
    token = _scope.set(replace(
        before,
        service=service or before.service,
        job=job or before.job,
        trace=trace or before.trace or job or before.job,
        rehearsal=rehearsal or before.rehearsal))
    try:
        yield
    finally:
        _scope.reset(token)


def carry(target: Callable[..., Any], job: Optional[str] = None) -> Callable[..., Any]:
    """
    `target`, run with the scope of whoever handed it over. For threads and pools.
    `job`: it works on this one, begun by whoever handed it over.
    """
    scope = _scope.get()
    if job:
        scope = replace(scope, job=job, trace=scope.trace or scope.job or job)
    return adopt(scope, target)


def afresh(target: Callable[..., Any]) -> Callable[..., Any]:
    """`target`, run with no scope: it is a job of its own and says so itself."""
    return adopt(_EMPTY, target)


def adopt(scope: Scope, target: Callable[..., Any]) -> Callable[..., Any]:
    """`target`, run with this scope."""
    # A thread is named after what it runs, and the log and the tests read that name.
    @wraps(target)
    def run(*args, **kwargs):
        token = _scope.set(scope)
        try:
            return target(*args, **kwargs)
        finally:
            _scope.reset(token)

    return run
