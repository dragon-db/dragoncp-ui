#!/usr/bin/env python3
"""
What the transfer server writes down: every action on it, which route a copy got
and why, and when its answer changes.

Only records. Nothing here decides anything.
"""

import logging
import time
from functools import wraps
from typing import Callable, Optional

import telemetry

logger = logging.getLogger(__name__)

#: `stop` says this when another DragonCP still copies through the server.
ELSEWHERE = 'another DragonCP is copying through it, and will stop it'


def told(name: str, message: str) -> Callable:
    """A method that answers (done, what happened): one record, also when it raises."""
    def wrap(function: Callable) -> Callable:
        @wraps(function)
        def run(self, *args, **kwargs):
            began = time.monotonic()

            def say(outcome: str, said: str) -> None:
                telemetry.event(
                    logger, name, message, outcome,
                    reason=None if outcome == telemetry.OK else said,
                    level=logging.WARNING if outcome == telemetry.FAILED else None,
                    facts={'answer': said, 'took_ms': round(1000 * (time.monotonic() - began))})

            try:
                done, said = function(self, *args, **kwargs)
            except Exception as error:
                say(telemetry.FAILED, str(error) or type(error).__name__)
                raise
            say(telemetry.OK if done else
                telemetry.SKIPPED if said == ELSEWHERE else telemetry.FAILED, said)
            return done, said
        return run
    return wrap


def route_chosen(why_not: str, wanted: bool) -> None:
    """Which way a copy goes. `wanted`: the fast route is on, so SSH is second best."""
    if not why_not:
        telemetry.event(logger, 'route.chosen', 'Goes over the fast transfer server',
                        facts={'route': 'fast'})
    else:
        telemetry.event(logger, 'route.chosen', 'Goes over SSH',
                        telemetry.SKIPPED if wanted else telemetry.OK, reason=why_not,
                        facts={'route': 'ssh', 'fast_route_on': wanted})


def answer_changed(before: Optional[str], now: str, detail: str) -> None:
    if before != now:
        telemetry.event(logger, 'fast_server.answer', f'The transfer server is now: {now}',
                        facts={'before': before, 'now': now, 'detail': detail})
