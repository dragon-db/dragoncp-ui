#!/usr/bin/env python3
"""
Records a program can read: one shape for what every background job decided.

DragonCP works alone. Nobody watches a sync or a backup run, so afterwards the
records are the only witness. A sentence in a log is enough for a person and
not enough for a program: counting how often something happened means matching
wording, and wording changes.

So one record is always the same five things:

    event     a fixed name from the feature's catalogue ("move.kept")
    job       the run it belongs to
    outcome   ok | failed | skipped
    reason    why, whenever it is not ok
    facts     the names and numbers, as data

plus the sentence a person reads. Every job also ends with one closing record
that compares what was planned with what really happened (`expected_vs_actual`).

This module is the format and nothing else. Each feature keeps its own table
and writes through its own store; the Backup Engine is the first to use it
(`services/backup_engine/`), and the Sync Engine follows.

The rule for new code: no decision without a record, including "nothing done,
because...". A feature that only acts when things go well leaves no proof that
it ran.
"""

import logging
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

OK = 'ok'
FAILED = 'failed'
SKIPPED = 'skipped'
OUTCOMES = (OK, FAILED, SKIPPED)

#: The severity each outcome is written with. Never guessed from the wording.
_LEVELS = {OK: 'info', SKIPPED: 'info', FAILED: 'error'}

#: Facts longer than this are cut in the log line. The table keeps them whole.
_LOG_VALUE_LIMIT = 120


class UnknownEvent(ValueError):
    """An event name that is not in the catalogue. Names are fixed on purpose."""


@dataclass(frozen=True)
class Event:
    #: The fixed name: "<what>.<what happened>", lower case.
    name: str
    #: The stage of the job it is written under.
    stage: str
    #: What it means, for whoever reads the report.
    description: str

    def as_dict(self) -> Dict[str, str]:
        return {'name': self.name, 'stage': self.stage, 'description': self.description}


class Catalogue:
    """Every event a feature can write. A name outside it is refused."""

    def __init__(self, feature: str, events: Iterable[Event]):
        self.feature = feature
        self._events: Dict[str, Event] = {}
        for event in events:
            if event.name in self._events:
                raise ValueError(f"Event {event.name!r} is listed twice")
            self._events[event.name] = event

    def __contains__(self, name: str) -> bool:
        return name in self._events

    def get(self, name: str) -> Event:
        found = self._events.get(name)
        if found is None:
            raise UnknownEvent(f"{name!r} is not an event of {self.feature}")
        return found

    def names(self) -> List[str]:
        return list(self._events)

    def as_list(self) -> List[Dict[str, str]]:
        return [event.as_dict() for event in self._events.values()]


def check_outcome(outcome: str, reason: Optional[str]) -> None:
    """An outcome is one of three, and anything but ok says why."""
    if outcome not in OUTCOMES:
        raise ValueError(f"Not an outcome: {outcome!r}")
    if outcome != OK and not (reason or '').strip():
        raise ValueError(f"A {outcome} record has to say why")


def level_for(outcome: str) -> str:
    return _LEVELS.get(outcome, 'info')


def readable(value: Any) -> Any:
    """
    The same text, with every byte that is not valid UTF-8 shown as "�".

    A file name on disk is bytes and need not be UTF-8. Python carries such a
    name in a form that opens the file but cannot be stored, sent or printed.
    This is for what people and the database read; the path used on disk is
    always the original one. Lists and dictionaries are done all the way down.
    """
    if isinstance(value, str):
        try:
            value.encode('utf-8')
            return value
        except UnicodeEncodeError:
            pass
        try:
            return value.encode('utf-8', 'surrogateescape').decode('utf-8', 'replace')
        except UnicodeEncodeError:
            return value.encode('utf-8', 'replace').decode('utf-8')
    if isinstance(value, dict):
        return {readable(key): readable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(readable(item) for item in value) if type(value) in (list, tuple) \
            else value
    return value


def _short(value: Any) -> str:
    text = readable(str(value))
    if len(text) > _LOG_VALUE_LIMIT:
        text = text[:_LOG_VALUE_LIMIT - 1] + '…'
    return text.replace('\n', ' ')


def log_line(feature: str, job_id: str, event: str, outcome: str,
             reason: Optional[str] = None, facts: Optional[Dict[str, Any]] = None) -> str:
    """
    The same record as one line for the log file.

        [backup bkr_ab12] move.kept outcome=ok files=3 bytes=1024

    The job id and the event name are always first, so a search for either
    finds every line of a run or every time a behaviour happened.
    """
    parts = [f"[{feature} {job_id}]", event, f"outcome={outcome}"]
    if reason:
        parts.append(f"reason={_short(reason)!r}")
    for key, value in (facts or {}).items():
        if isinstance(value, (dict, list, tuple, set)):
            parts.append(f"{key}={len(value)}")
        elif value is not None:
            parts.append(f"{key}={_short(value)}")
    return ' '.join(parts)


def write_log(logger: logging.Logger, feature: str, job_id: str, event: str, outcome: str,
              reason: Optional[str] = None, facts: Optional[Dict[str, Any]] = None) -> None:
    """Send the line to the log file with the severity the outcome really has."""
    level = {'info': logging.INFO, 'error': logging.ERROR}.get(level_for(outcome), logging.INFO)
    try:
        logger.log(level, log_line(feature, job_id, event, outcome, reason, facts))
    except Exception:  # noqa: BLE001 - a log line never breaks the job it describes
        pass


def expected_vs_actual(expected: int, actual: int, failed: int = 0,
                       skipped: int = 0) -> Dict[str, Any]:
    """
    The closing sum of a job.

    `expected` is what the plan said would happen, `actual` what was found done
    afterwards. They match when every planned file is accounted for: done,
    failed for a stated reason, or left alone for a stated reason.
    """
    expected, actual = int(expected or 0), int(actual or 0)
    failed, skipped = int(failed or 0), int(skipped or 0)
    return {
        'expected': expected,
        'actual': actual,
        'failed': failed,
        'skipped': skipped,
        'accounted_for': actual + failed + skipped == expected,
        'matches': actual == expected and not failed,
    }


def coverage(catalogue: Catalogue, tallies: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Per event: how often it ran here, how each time ended, and which never ran.

    `tallies` are rows of {event, outcome, n, first_at, last_at} read from the
    feature's own table. Events in the catalogue with no rows are listed with
    zeros: "never run on this machine" is an answer, and the one a release
    check most needs.
    """
    out: Dict[str, Dict[str, Any]] = {
        name: {**catalogue.get(name).as_dict(), 'runs': 0, OK: 0, FAILED: 0, SKIPPED: 0,
               'first_at': None, 'last_at': None, 'never_run': True}
        for name in catalogue.names()
    }
    for row in tallies:
        entry = out.get(row.get('event'))
        if entry is None:
            continue
        count = int(row.get('n') or 0)
        entry['runs'] += count
        if row.get('outcome') in OUTCOMES:
            entry[row['outcome']] += count
        first, last = row.get('first_at'), row.get('last_at')
        if first and (entry['first_at'] is None or first < entry['first_at']):
            entry['first_at'] = first
        if last and (entry['last_at'] is None or last > entry['last_at']):
            entry['last_at'] = last
        entry['never_run'] = entry['runs'] == 0
    return list(out.values())
