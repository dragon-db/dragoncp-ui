#!/usr/bin/env python3
"""
What the browser asked for and what it was told.

Counted for every request (`meters.requested`). A refusal, "Another run is in
progress", is a decision like any other, so it gets a record with its sentence.
Every part of the app answers in the same two shapes, which is why this one place
is enough.
"""

import logging
from typing import Any, Optional

from telemetry.meters import requested
from telemetry.recorder import SKIPPED, event

logger = logging.getLogger(__name__)

#: A longer answer is a list or a page, never a refusal.
LONGEST = 20_000
READS = ('GET', 'HEAD', 'OPTIONS')


def answered(request: Any, response: Any, ms: int) -> None:
    """Called after every request. Never raises."""
    try:
        # The rule and not the address: an address can hold a title.
        rule = request.url_rule.rule if request.url_rule else '(unknown)'
        said = _refusal(request.method, response)
        requested(request.method, rule, response.status_code, ms, said)
        # The sign-in's own refusals are counted and no more.
        if said and response.status_code < 500 and response.status_code not in (401, 403):
            event(logger, 'web.refused', f'{request.method} {rule} was refused', SKIPPED,
                  reason=said, service=_part_of(request),
                  facts={'request': f'{request.method} {rule}',
                         'status': response.status_code, 'took_ms': ms})
    except Exception:  # noqa: BLE001 - the answer is ready and must go out
        logger.exception('Could not write down a request')


def _refusal(method: str, response: Any) -> Optional[str]:
    """The sentence a change was refused with, or a read that failed."""
    status = response.status_code
    if method in READS and status < 500:
        return None
    if response.direct_passthrough or not response.is_json \
            or (response.content_length or 0) > LONGEST:
        return None
    said = response.get_json(silent=True)
    if not isinstance(said, dict):
        return None
    if status < 400 and said.get('success') is not False and said.get('status') != 'error':
        return None
    return str(said.get('error') or said.get('message') or f'Answer {status}')


def _part_of(request: Any) -> Optional[str]:
    """The service whose routes these are: blueprints are named after their file."""
    from telemetry.services import PROJECT_ROOT, service_of_path
    # The whole path: the server can be started from any folder.
    return (service_of_path(str(PROJECT_ROOT / 'routes' / f'{request.blueprint}.py'))
            if request.blueprint else None)
