#!/usr/bin/env python3
"""
The last thing DragonCP writes before it stops.

`stopping` runs once, whoever calls first: the gunicorn hook in
`deploy/gunicorn.conf.py`, which knows why, or the end of the process. A start
that finds no such record knows the run before it was killed (`telemetry/health.py`).
"""

import atexit
import logging
import threading
import time
from typing import Optional

from telemetry.recorder import FAILED, OK, Recorder, event

logger = logging.getLogger(__name__)

_once = threading.Lock()
_version = ''
_recorder: Optional[Recorder] = None
_started = time.time()


def on_stop(version: str, recorder: Recorder) -> None:
    """Called at the start. After logging is set up, so this runs before logging ends."""
    global _version, _recorder
    _version, _recorder = version, recorder
    atexit.register(stopping)


def stopping(why: str = 'The process ended', broken: bool = False) -> None:
    if _recorder is None or not _once.acquire(blocking=False):
        return
    event(logger, 'app.stopped', f'DragonCP {_version} stopped', FAILED if broken else OK,
          reason=why if broken else None, facts={'why': why, 'up_seconds': round(time.time() - _started)})
    _recorder.stop()
