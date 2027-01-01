#!/usr/bin/env python3
"""
One log line in its two forms: a readable one, and one for programs.

The readable file is for a person:

    2026-12-30 14:02:11 | WARNING  | Integration: Sonarr | run_ab12 | No answer after 10 s

The second file holds the same line as one JSON object, with everything a
program needs: the service, the job, the event name, the facts and the full
error. The two are written from the same record, so they never disagree.

`Annotate` runs in the thread that wrote the line, because only there are the
scope and the error known. The files are written by another thread.
"""

import json
import logging
import re
import sys
from datetime import datetime
from typing import Any, Dict, Optional

from telemetry import context, services
from telemetry.redact import clean_facts, clean_text

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
#: The end of a long error is the part that names the fault.
MAX_TRACE = 12000

_plain = logging.Formatter()


def service_of(record: logging.LogRecord, scope: context.Scope) -> str:
    """
    Who is speaking: what the line says itself, else the file it was written in,
    else, for a shared file, whoever is using it.
    """
    said = getattr(record, 'service', None)
    if said:
        return said
    return (services.service_of_path(record.pathname)
            or services.service_of_logger(record.name)
            or scope.service or 'app')


def _error_of(record: logging.LogRecord) -> Optional[Dict[str, Any]]:
    """
    The error behind a line. A warning written while an error is being handled
    names that error too, so nobody has to remember `exc_info`. It is marked
    `handled`: the code expected it, and it is background, not a fault.
    """
    info = record.exc_info
    handled = not info
    if not info and record.levelno >= logging.WARNING:
        info = sys.exc_info()
    if not info or info is True or info[0] is None:
        return None
    try:
        trace = clean_text(_plain.formatException(info))
    except Exception:  # noqa: BLE001 - an error that cannot be printed still has a type
        trace = ''
    error: Dict[str, Any] = {'type': info[0].__name__, 'trace': trace[-MAX_TRACE:]}
    if handled:
        error['handled'] = True
    return error


class Annotate(logging.Filter):
    """Cleans a record and writes on it who is speaking and about which job."""

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, 'dcp', None) is None:
            try:
                self._annotate(record)
            except Exception as error:  # noqa: BLE001 - logging calls this unguarded: a raise would reach the work
                record.msg = f'A log line could not be written: {type(error).__name__}'
                record.args = ()
                record.exc_info = record.exc_text = record.stack_info = None
                record.dcp = {'service': 'app'}
        return True

    def _annotate(self, record: logging.LogRecord) -> None:
        scope = context.current()
        try:
            said = record.getMessage()
        except Exception:  # noqa: BLE001 - the wrong number of values: show both parts
            said = f'{record.msg} {record.args!r}'
        record.msg = clean_text(_ANSI.sub('', said))
        record.args = ()
        error = _error_of(record)
        facts = getattr(record, 'facts', None)
        practice = getattr(record, 'rehearsal', None) or scope.rehearsal
        reason = getattr(record, 'reason', None)
        job = getattr(record, 'job', None) or scope.job
        record.dcp = {
            'service': service_of(record, scope),
            'job': job,
            'trace': getattr(record, 'trace', None) or scope.trace or job,
            'event': getattr(record, 'event', None),
            'outcome': getattr(record, 'outcome', None),
            'rehearsal': True if practice else None,
            'reason': clean_text(str(reason)) if reason else None,
            'facts': clean_facts(facts) if facts else None,
            'error': error,
        }
        # Only a line that asked for it shows the whole error to a person.
        record.exc_text = error['trace'] if record.exc_info and error else None
        record.exc_info = None
        if record.stack_info:
            record.stack_info = clean_text(_ANSI.sub('', record.stack_info))


class TextFormatter(logging.Formatter):
    """The readable form."""

    def format(self, record: logging.LogRecord) -> str:
        said = getattr(record, 'dcp', None) or {}
        moment = datetime.fromtimestamp(record.created).strftime('%Y-%m-%d %H:%M:%S')
        parts = [moment, f'{record.levelname:<8}', services.get(said.get('service')).tag]
        if said.get('job'):
            parts.append(said['job'])
        parts.append(record.getMessage())
        text = ' | '.join(parts)
        for more in (record.exc_text, record.stack_info):
            if more:
                text = f'{text}\n{more}'
        return _printable(text)


class JsonFormatter(logging.Formatter):
    """The form for programs: one object per line, empty fields left out."""

    def __init__(self, version: str = '', test_mode: bool = False):
        super().__init__()
        self.version = version
        self.test_mode = test_mode

    def format(self, record: logging.LogRecord) -> str:
        said = getattr(record, 'dcp', None) or {}
        entry: Dict[str, Any] = {
            'at': datetime.fromtimestamp(record.created).astimezone()
            .isoformat(timespec='milliseconds'),
            'level': record.levelname,
            'service': said.get('service') or 'app',
            'message': record.getMessage(),
            'version': self.version or None,
            'test_mode': self.test_mode or None,
            'rehearsal': said.get('rehearsal') or self.test_mode or None,
            'source': _source(record),
            'thread': record.threadName,
            **{key: said.get(key) for key in (
                'event', 'outcome', 'reason', 'job', 'trace', 'facts', 'error')},
        }
        return _printable(json.dumps(
            {key: value for key, value in entry.items() if value is not None},
            ensure_ascii=False, default=str))


def _source(record: logging.LogRecord) -> str:
    """The file and line that spoke. For a library, its logger's name."""
    own = services.own_path(record.pathname)
    return f'{own}:{record.lineno}' if own else record.name


def _printable(text: str) -> str:
    """A file name that is not valid UTF-8 must not cost the line."""
    return text.encode('utf-8', 'replace').decode('utf-8')
