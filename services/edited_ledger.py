#!/usr/bin/env python3
"""
Which files on the media server are exactly what a track edit left (2.4.5).

Edit tracks changes a file here; the remote server and Sonarr / Radarr still
hold the file as it was. Everything that compares the two by size then reads
an edited file as a different file: the Library tab said "Out of sync", the
safety check said the sync "would update" it. Both are wrong, because the real
copy leaves an edited file alone (`rsync --update` skips a local file that is
newer than the remote one).

This is the one answer they share: given a file's path, size and modified
time, the size it had **before its first edit** when it is still exactly what
an edit left, otherwise the size it has. Comparing at that size makes the
edited file read as the file it was made from.

**Following a rename.** An edit is recorded against the path the file had
then. It is also linked to the file's row in the file history
(`media_edit.media_file_id`), and that row moves with the file when a rename
is recorded. So the record is looked up where the file is now; a rename keeps
size and modified time, so the match still holds.

**Cheap on purpose.** The Library list is redrawn every few seconds and
measures every season. The record is small (one row per edited file), so it is
read whole and kept for `FRESH_SECONDS`; a lookup is a dictionary read.
`generation` goes up when a re-read finds something changed, for callers that
keep their own results (`local_library.media_sizes_in`).

Registered at start-up like the file history's recorder; None until then, and
every caller treats None as "nothing is edited".
"""

import logging
import os
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

log = logging.getLogger('dragoncp.edited')

FRESH_SECONDS = 20.0

_ledger = None


def configure(ledger) -> None:
    global _ledger
    _ledger = ledger


def ledger():
    """The EditedLedger, or None when none is registered."""
    return _ledger


def as_arrived(path: str, size: int, mtime: Any) -> int:
    """`size`, or the size before the edit when `path` is what an edit left."""
    current = _ledger
    if current is None:
        return size
    try:
        return current.as_arrived(path, size, mtime)
    except Exception:  # noqa: BLE001 - a comparison must never fail on this
        log.debug('Could not read the edit record for %s', path, exc_info=True)
        return size


def generation() -> int:
    current = _ledger
    return current.generation if current is not None else 0


def edited_among(folder: str, names: Iterable[str]) -> List[str]:
    """Which of these files in `folder` are exactly what a track edit left."""
    current = _ledger
    if current is None:
        return []
    found = []
    for name in names:
        try:
            if current.is_edited(os.path.join(folder, name)):
                found.append(name)
        except Exception:  # noqa: BLE001
            log.debug('Could not read the edit record for %s', name, exc_info=True)
    return found


class EditedLedger:
    def __init__(self, rows: Callable[[], List[Dict[str, Any]]],
                 roots: Callable[[], Dict[str, str]], *,
                 fresh_seconds: float = FRESH_SECONDS,
                 clock: Callable[[], float] = time.monotonic):
        """
        `rows()` is the edit record, newest first: dicts with `library`,
        `path`, `size_after`, `mtime_after`, `origin_size`
        (`TrackEditService.ledger_rows`, which has already put each edit where
        its file is now). `roots()` maps a library to its folder on this disk.
        """
        self._rows = rows
        self._roots = roots
        self._fresh = fresh_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._read_at: Optional[float] = None
        self._files: Dict[str, Tuple[int, int, int]] = {}
        self.generation = 0

    def forget(self) -> None:
        """An edit, an undo or a rename just happened: read the record again."""
        with self._lock:
            self._read_at = None

    def _current(self) -> Dict[str, Tuple[int, int, int]]:
        now = self._clock()
        with self._lock:
            if self._read_at is not None and now - self._read_at < self._fresh:
                return self._files
            try:
                roots = {library: os.path.normpath(root)
                         for library, root in (self._roots() or {}).items() if root}
                files: Dict[str, Tuple[int, int, int]] = {}
                for row in self._rows() or []:
                    root = roots.get(row.get('library'))
                    if not root or not row.get('path') or not row.get('origin_size'):
                        continue
                    full = os.path.normpath(os.path.join(root, row['path']))
                    # Newest first: the first row for a path is its last edit.
                    files.setdefault(full, (int(row['size_after'] or 0),
                                            int(row['mtime_after'] or 0),
                                            int(row['origin_size'])))
            except Exception:  # noqa: BLE001 - keep what we had, try again later
                log.exception('Could not read the track edit record')
                self._read_at = now
                return self._files
            if files != self._files:
                self._files = files
                self.generation += 1
            self._read_at = now
            return self._files

    def as_arrived(self, path: str, size: int, mtime: Any) -> int:
        edit = self._current().get(os.path.normpath(path))
        if edit is None:
            return size
        try:
            stamp = int(mtime)
        except (TypeError, ValueError):
            return size
        return edit[2] if (int(size), stamp) == edit[:2] else size

    def is_edited(self, path: str) -> bool:
        """The file at `path` is, this moment, exactly what an edit left."""
        edit = self._current().get(os.path.normpath(path))
        if edit is None:
            return False
        try:
            st = os.stat(path)
        except OSError:
            return False
        return (int(st.st_size), int(st.st_mtime)) == edit[:2]
