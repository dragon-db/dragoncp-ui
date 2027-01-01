#!/usr/bin/env python3
"""
Reading the log for programs (`dragoncp_backend.jsonl`), from its end.

The Logs page asks every few seconds, so a question stops at `MOST_BYTES`, and a line
is taken apart only when its raw text can match. The answer says how far back it looked.
"""

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Dict, Iterator, List, Optional, Tuple

from telemetry import services

MOST_BYTES = 12 * 1024 * 1024
_CHUNK = 256 * 1024

LEVELS = ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')
#: What a choice on the Logs page shows.
_AT_LEAST = {'ERROR': ('ERROR', 'CRITICAL'), 'WARNING': ('WARNING', 'ERROR', 'CRITICAL'),
             'ALL': LEVELS}
_AT = re.compile(rb'^\{"at": "([^"]+)"')


@dataclass
class Found:
    #: Oldest first.
    entries: List[Dict[str, Any]] = field(default_factory=list)
    #: The time of the oldest line that was looked at.
    since: Optional[str] = None
    #: False when older lines exist that were not looked at.
    everything: bool = True


def files(newest: Path) -> List[Path]:
    """The file and the older parts it was cut into, newest first."""
    older = sorted((int(path.suffix[1:]), path) for path in newest.parent.glob(f'{newest.name}.*')
                   if path.suffix[1:].isdigit())
    return [path for path in (newest, *(path for _, path in older)) if path.is_file()]


def _all_backwards(newest: Path) -> Iterator[bytes]:
    """
    Every line of the log, from the last to the first.

    All parts are opened before the first is read: the log is cut while this reads, and
    then each part has the next one's name.
    """
    handles: List[BinaryIO] = []
    seen = set()
    try:
        for path in files(newest):
            try:
                handle = path.open('rb')
            except FileNotFoundError:
                continue  # The oldest part was thrown away a moment ago
            handles.append(handle)
        for handle in handles:
            status = os.fstat(handle.fileno())
            if (status.st_dev, status.st_ino) not in seen:
                seen.add((status.st_dev, status.st_ino))
                yield from backwards(handle)
    finally:
        for handle in handles:
            handle.close()


def backwards(handle: BinaryIO) -> Iterator[bytes]:
    """The lines of an open file from the last to the first."""
    position = handle.seek(0, 2)
    rest = b''
    while position > 0:
        size = min(_CHUNK, position)
        position -= size
        handle.seek(position)
        lines = (handle.read(size) + rest).split(b'\n')
        rest = lines.pop(0)
        for line in reversed(lines):
            if line:
                yield line
    if rest:
        yield rest


def read(newest: Path, *, level: str = 'ERROR', service: str = '', search: str = '',
         job: str = '', limit: int = 200, most_bytes: int = MOST_BYTES) -> Found:
    """The newest lines that match. `job` finds a job's own lines and those of its chain."""
    wanted = _AT_LEAST.get(level, (level,))
    levels = {f'"level": "{name}"'.encode() for name in wanted} if level != 'ALL' else set()
    speaker = f'"service": "{service}"'.encode() if service else b''
    needle, job_bytes = search.strip().lower(), json.dumps(job).encode() if job else b''
    found, looked, last = Found(), 0, b''
    for line in _all_backwards(newest):
        if looked >= most_bytes or len(found.entries) >= limit:
            found.everything = False
            break
        looked += len(line) + 1
        last = line
        if (speaker and speaker not in line) or (job_bytes and job_bytes not in line) \
                or (levels and not any(name in line for name in levels)):
            continue
        entry = _entry(line)
        if entry is None or entry['level'] not in wanted \
                or (service and entry['service'] != service) \
                or (job and job not in (entry.get('job'), entry.get('trace'))) \
                or (needle and needle not in _searched(entry)):
            continue
        found.entries.append(entry)
    found.entries.reverse()
    at = _AT.match(last)
    found.since = at.group(1).decode() if at else None
    return found


def _entry(line: bytes) -> Optional[Dict[str, Any]]:
    try:
        entry = json.loads(line)
    except ValueError:
        return None  # The process was killed in the middle of this line
    if not isinstance(entry, dict) or not {'at', 'level', 'message'} <= entry.keys():
        return None
    entry['service'] = entry.get('service') or 'app'
    entry['tag'] = services.get(entry['service']).tag
    return entry


def _searched(entry: Dict[str, Any]) -> str:
    error = entry.get('error') or {}
    return '\n'.join(str(part) for part in (
        entry['message'], entry['tag'], entry.get('job'), entry.get('trace'), entry.get('event'),
        entry.get('reason'), entry.get('source'), error.get('trace'),
        json.dumps(entry['facts'], ensure_ascii=False) if entry.get('facts') else '')
        if part).lower()


def headers(newest: Path, since: str, most_bytes: int) -> Iterator[Tuple[bytes, bool]]:
    """
    Raw lines written after `since` (a time as the log writes it), newest first, for
    counting. The second value is True on the last one when older lines were left out.
    """
    looked = 0
    for line in _all_backwards(newest):
        looked += len(line) + 1
        at = _AT.match(line)
        if at and at.group(1).decode() < since:
            return
        stop = looked >= most_bytes
        yield line, stop
        if stop:
            return
