#!/usr/bin/env python3
"""
Saying that a sync replaced an edited file (2.4.5).

Edit tracks changes a file on the media server; the remote server keeps the
file as it was. When a newer file for that episode or film arrives, the sync
replaces the edited copy like any other file and keeps it in Backups. The edit
is not carried over to the new file, and until 2.4.5 nobody was told.

Two places say it, with the same words: the sync's own Discord message (which
becomes a warning) and a Notifications alert. The words are built here so the
two cannot drift apart. `items` are what
`MediaFilesService.edits_replaced_by` returns.
"""

from typing import Any, Dict, List, Sequence

#: Files named in one message; the rest are counted.
LISTED = 5

HOW_TO_REAPPLY = 'Re-apply: Explore (Local) → the file → Edit tracks → Re-apply last edit.'


def for_transfer(transfer_id: str) -> List[Dict[str, Any]]:
    """The edited files a transfer replaced, or [] when file history is not running."""
    from services.media_files import recorder
    files = recorder()
    if files is None or not transfer_id:
        return []
    try:
        return list(files.edits_replaced_by(transfer_id) or [])
    except Exception:  # noqa: BLE001 - a warning must never fail a sync
        return []


def describe(item: Dict[str, Any]) -> str:
    """“x.mkv: tracks edited 2026-11-15 by admin (names tidied).”"""
    text = item.get('name') or item.get('old_name') or 'A file'
    when = str(item.get('edited_at') or '')[:10]
    who = item.get('edited_by') or ''
    edit = 'tracks edited'
    if when:
        edit += f" {when}"
    if who and who != 'system':
        edit += f" by {who}"
    what = str(item.get('edit_summary') or '').strip().rstrip('.')
    if what:
        edit += f" ({what})"
    return f"{text}: {edit}."


def lines(items: Sequence[Dict[str, Any]]) -> List[str]:
    """One line per file, then where the edited copies are and how to redo the edit."""
    items = list(items or [])
    out = [describe(item) for item in items[:LISTED]]
    if len(items) > LISTED:
        out.append(f"… and {len(items) - LISTED} more")
    kept = sum(1 for item in items if item.get('in_backups'))
    if kept == len(items):
        out.append('The edited copy is in Backups.' if kept == 1
                   else 'The edited copies are in Backups.')
    elif kept:
        out.append(f"{kept} of the edited copies are in Backups.")
    out.append(HOW_TO_REAPPLY)
    return out


def count_text(count: int) -> str:
    return '1 edited file' if count == 1 else f"{count} edited files"
