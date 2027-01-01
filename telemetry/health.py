#!/usr/bin/env python3
"""
How the app and its machine are doing, read every few minutes.

It asks only this machine: never the remote server and no outside service. Memory
is split into the app's own and the file cache, because a copy of 20 GB fills the
cache and looks like a leak when the two are added up.

It also notices, at a start, that the run before did not stop in the ordinary way.
"""

import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import psutil

import timeutil
from telemetry.meters import meters
from telemetry.recorder import FAILED, OK, Recorder, event

logger = logging.getLogger(__name__)

JOB_NAME = 'health_check'
CLEAN_JOB_NAME = 'records_cleanup'
EVERY_SECONDS = 300
CLEAN_EVERY_SECONDS = 24 * 3600
MB = 1024 * 1024


class HealthWatch:
    def __init__(self, store, recorder: Recorder, *, db_path: str,
                 copies: Callable[[], Dict[str, int]] = dict,
                 live_connections: Callable[[], int] = lambda: 0,
                 lost_lines: Callable[[], int] = lambda: 0,
                 cgroup: Path = Path('/sys/fs/cgroup')):
        self.store = store
        self.recorder = recorder
        self.db_path = db_path
        self.copies = copies
        self.live_connections = live_connections
        self.lost_lines = lost_lines
        self.cgroup = cgroup
        self._process = psutil.Process()
        self._told_lost = 0

    # --------------------------------------------------------------- reading

    def read(self) -> Dict[str, Any]:
        """Every number that could be read now. One that fails is left out."""
        numbers: Dict[str, Any] = {}

        def take(source: Callable[[], Dict[str, Any]]) -> None:
            try:
                numbers.update(source())
            except Exception as error:  # noqa: BLE001 - the other numbers are still worth having
                logger.debug('A health number could not be read: %s', error)

        take(self._app)
        take(self._file_cache)
        take(self._machine)
        take(lambda: {'database_mb': _mb(os.path.getsize(self.db_path))})
        take(self.copies)
        take(lambda: {'live_connections': self.live_connections()})
        take(lambda: {'records_waiting': self.recorder.waiting,
                      'records_dropped': self.recorder.dropped,
                      'log_lines_lost': self.lost_lines(),
                      'services_not_answering': len(meters.not_answering())})
        return numbers

    def _app(self) -> Dict[str, Any]:
        with self._process.oneshot():
            memory = self._process.memory_full_info()
            return {
                'app_memory_mb': _mb(memory.rss),
                'app_swap_mb': _mb(memory.swap),
                # Since the last reading; 100 is one processor core.
                'app_cpu_percent': round(self._process.cpu_percent(), 1),
                'app_threads': self._process.num_threads(),
                'app_open_files': self._process.num_fds(),
                'app_up_hours': round((time.time() - self._process.create_time()) / 3600, 1),
            }

    def _file_cache(self) -> Dict[str, Any]:
        """The file cache counted against our service. It includes what rsync wrote."""
        group = Path('/proc/self/cgroup').read_text().strip().split('::', 1)[1]
        for line in (self.cgroup / group.lstrip('/') / 'memory.stat').read_text().splitlines():
            name, _, value = line.partition(' ')
            if name == 'file':
                return {'file_cache_mb': _mb(int(value))}
        return {}

    @staticmethod
    def _machine() -> Dict[str, Any]:
        memory, swap = psutil.virtual_memory(), psutil.swap_memory()
        return {'machine_memory_percent': memory.percent,
                'machine_free_mb': _mb(memory.available),
                'machine_swap_percent': swap.percent,
                'machine_load': round(os.getloadavg()[0], 2)}

    # ------------------------------------------------------------------ jobs

    def run(self) -> Dict[str, Any]:
        numbers = self.read()
        self.store.add_health(datetime.now(timezone.utc), numbers, self.recorder.version)
        lost = self.lost_lines() - self._told_lost
        if lost > 0:
            self._told_lost += lost
            event(logger, 'records.lost', f'{lost} log lines could not be written', FAILED,
                  reason='The log files could not be written', facts={'lines': lost})
        return {'ok': True, 'summary': f"The app uses {numbers.get('app_memory_mb', '?')} MB, "
                                       f"{numbers.get('machine_free_mb', '?')} MB free here"}

    def scheduler_jobs(self):
        from services.scheduler import Job  # `services` loads everything; not at the top
        return [
            Job(JOB_NAME, 'Health check', 'Notes the memory, load and queue length of DragonCP.',
                interval=lambda: EVERY_SECONDS, run=self.run),
            Job(CLEAN_JOB_NAME, 'Clean up old records',
                'Removes old log records. The daily totals are kept.',
                interval=lambda: CLEAN_EVERY_SECONDS, run=self.clean, first_run_delay=600),
        ]

    def clean(self) -> Dict[str, Any]:
        removed = self.store.clean(datetime.now(timezone.utc))
        if any(removed.values()):
            event(logger, 'records.cleaned', 'Old log records removed', facts=removed)
        return {'ok': True, 'summary': f'Removed {sum(removed.values())} old records'}

    # ----------------------------------------------------------------- start

    def started(self, version: str) -> None:
        """Say that the app runs again, and how the run before it ended."""
        try:
            before = self.store.last('app.started')
            stopped = self.store.last('app.stopped')
            seen = self.store.last_sign_of_life()
        except Exception as error:  # noqa: BLE001 - a start never fails over its own record
            logger.warning('Could not read how the last run ended: %s', error)
            before = stopped = seen = None
        facts: Dict[str, Any] = {'process': os.getpid()}
        #: False: nothing was written, so it was killed.
        said_goodbye: Optional[bool] = None
        if before:
            said_goodbye = bool(stopped and stopped['id'] > before['id'])
            away = timeutil.epoch(seen)
            facts['away_seconds'] = round(time.time() - away) if away else None
            facts['version_before'] = before['version']
            facts['stopped_cleanly'] = said_goodbye and stopped['outcome'] == OK
        if said_goodbye is False:
            event(logger, 'app.crashed', 'The last run ended without stopping', FAILED,
                  reason='It was killed, it crashed, or the machine went down',
                  level=logging.WARNING, facts={'last_seen_at': seen, 'version': before['version']})
        event(logger, 'app.started', f'DragonCP {version} started', facts=facts)


def _mb(size: int) -> float:
    return round(size / MB, 1)
