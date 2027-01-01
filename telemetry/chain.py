#!/usr/bin/env python3
"""
The whole story behind one id: a sync, its copy, the webhooks, backups and messages.

Records are kept in three places (`docs/areas/logs-and-records.md`). This puts those of
one chain in the order they happened. It reads by id, so it is quick on a large table.
"""

import json
from typing import Any, Callable, Dict, List, Set

from telemetry import services

Rows = Callable[..., List[Dict[str, Any]]]
#: More than any real chain has. A track edit of a long show comes closest.
MOST = 1000
MOST_IDS = 200
MOST_ROUNDS = 3


def _marks(ids) -> str:
    return ', '.join('?' for _ in ids)


def _related(rows: Rows, start: str) -> Set[str]:
    """Every id that belongs to the same chain."""
    ids = {start}
    # The first job of the chain, then what it caused.
    for row in rows('SELECT DISTINCT trace FROM app_event WHERE job = ? LIMIT ?', (start, MOST_IDS)):
        ids.update(filter(None, [row['trace']]))
    # Again while it finds more: a backup knows its copy, and only the sync knows both.
    for _ in range(MOST_ROUNDS):
        before = len(ids)
        _add_neighbours(rows, ids)
        if len(ids) == before or len(ids) >= MOST_IDS:
            break
    return set(sorted(ids)[:MOST_IDS]) | {start}


def _add_neighbours(rows: Rows, ids: Set[str]) -> None:
    for table, columns in (('sync_run', ('run_id', 'transfer_id')),
                           ('backup_run', ('run_id', 'transfer_id', 'sync_run_id'))):
        known = sorted(ids)[:MOST_IDS]
        where = ' OR '.join(f'{column} IN ({_marks(known)})' for column in columns)
        for row in rows(f"SELECT {', '.join(columns)} FROM {table} WHERE {where} LIMIT ?",
                        (*(known * len(columns)), MOST_IDS)):
            ids.update(value for value in row.values() if value)


def chain(rows: Rows, start: str) -> List[Dict[str, Any]]:
    """The records of a chain, oldest first."""
    ids = sorted(_related(rows, start))
    marks = _marks(ids)
    found = rows(
        'SELECT at, service, event, outcome, reason, message, job, facts FROM app_event '
        f'WHERE trace IN ({marks}) OR job IN ({marks}) ORDER BY id LIMIT ?', (*ids, *ids, MOST))
    for table, service in (('sync_run_event', 'sync'), ('backup_run_event', 'backup')):
        found += [{**row, 'service': service} for row in rows(
            f'SELECT created_at AS at, event, outcome, reason, message, run_id AS job, '
            f'data AS facts FROM {table} WHERE run_id IN ({marks}) ORDER BY id LIMIT ?',
            (*ids, MOST))]
    found.sort(key=lambda row: row['at'][:23])
    return [_entry(row) for row in found[:MOST]]


def _entry(row: Dict[str, Any]) -> Dict[str, Any]:
    outcome = row['outcome'] or 'ok'
    reason = row['reason'] if row['reason'] and row['reason'] not in row['message'] else None
    try:
        facts = json.loads(row['facts']) if row['facts'] else None
    except ValueError:
        facts = None
    return {**row, 'outcome': outcome, 'reason': reason, 'facts': facts,
            'tag': services.get(row['service']).tag}
