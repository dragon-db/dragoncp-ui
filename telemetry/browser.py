#!/usr/bin/env python3
"""
What broke in an open page, told by the page itself (`frontend/src/services/browser-errors.ts`).

Everything in it was written by a browser, so nothing is taken over as it comes:
each text is cut, and more than `PER_MINUTE` a minute are counted only.
"""

import logging
import threading
import time
from collections import deque
from typing import Any, Dict

from telemetry.recorder import FAILED, event, tally

logger = logging.getLogger(__name__)

NAME = 'browser.error'
#: The whole message. The route refuses a longer one before it is read.
MAX_BYTES = 8 * 1024
PER_MINUTE = 20
KINDS = {'error': 'Something broke in the page',
         'promise': 'Something the page waited for broke',
         'screen': 'A screen could not be drawn'}
_LONGEST = {'message': 300, 'stack': 2000, 'page': 200, 'version': 20, 'browser': 200}

_lock = threading.Lock()
_lately: "deque[float]" = deque(maxlen=PER_MINUTE)


def reported(sent: Dict[str, Any]) -> bool:
    """Write down one error. False when it was only counted."""
    now = time.monotonic()
    with _lock:
        full = len(_lately) == PER_MINUTE and now - _lately[0] < 60
        if not full:
            _lately.append(now)
    if full:
        tally(NAME, 'web', FAILED)
        return False
    said = {name: str(sent.get(name) or '').strip()[:longest]
            for name, longest in _LONGEST.items()}
    kind = sent.get('kind') if sent.get('kind') in KINDS else 'error'
    width = sent.get('width')
    event(logger, NAME, KINDS[kind], FAILED, reason=said['message'] or 'No message', facts={
        'kind': kind, 'page': said['page'].split('?')[0].split('#')[0],
        'page_version': said['version'], 'browser': said['browser'],
        'width': width if isinstance(width, int) else None, 'stack': said['stack']})
    return True
