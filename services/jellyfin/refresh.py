#!/usr/bin/env python3
"""
Telling Jellyfin that files arrived (2.4.5).

Jellyfin finds new files at its next scheduled scan, which can be hours away.
When DragonCP has put files into a library folder (a sync, an upload, an edit
of a video file) it asks Jellyfin to scan that one library, the way "Scan
library" does in Jellyfin's own dashboard: look for new and changed files, fill
in what is missing, replace nothing.

Which library: Jellyfin usually runs in a container and sees the library
folders under other paths than DragonCP writes to, so the two are paired by
folder. A Jellyfin library matches a DragonCP library folder when one of its
folders is the same path, or has the same last name once case and punctuation
are set aside ("tv_shows" and "tvshows"). One match is used; none or two is
not guessed at, and the scan is not asked for.

Several requests for one library within a few seconds become one scan: a
season arriving as six syncs asks once, ten seconds after the last of them and
never later than a minute after the first.

Never in the way of what asked: `request()` only reads Jellyfin's library list
(kept for ten minutes) and returns; the scan request itself is sent later from
a timer. A Jellyfin that is down is said in the answer and nothing else
happens. In test mode nothing is asked of Jellyfin's scanner at all.

Jellyfin is on the media server; none of this reaches the remote server.
"""

import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

import telemetry
from env_flags import test_mode_enabled
from telemetry import context

log = logging.getLogger('dragoncp.jellyfin')

#: How long a library must have been left alone before its scan is asked for.
QUIET_SECONDS = 10.0
#: A scan is never held back longer than this after the first request for it.
MAX_WAIT_SECONDS = 60.0
#: How long Jellyfin's list of libraries is kept. Their ids do not change.
LIBRARIES_FRESH_SECONDS = 600.0

#: Called when the scan was asked for: (it was accepted, one sentence).
OnResult = Callable[[bool, str], None]


@dataclass
class Answer:
    """What `request()` decided, in one sentence fit for a log or a stage."""
    asked: bool
    message: str
    library: str = ''
    #: False when nobody wanted a scan: Jellyfin is off, or the switch is.
    #: Then there is nothing worth telling the person who uploaded or edited.
    wanted: bool = True


def _plain(name: str) -> str:
    return re.sub(r'[^a-z0-9]', '', (name or '').lower())


def _norm(path: str) -> str:
    return os.path.normpath(path) if path else ''


def match_library(root: str, libraries: List[Dict[str, Any]]
                  ) -> Tuple[Optional[Dict[str, Any]], str]:
    """The Jellyfin library for one DragonCP library folder, or None and why."""
    root = _norm(root)
    same_path = [lib for lib in libraries
                 if any(_norm(folder) == root for folder in lib.get('folders') or [])]
    if len(same_path) == 1:
        return same_path[0], ''
    wanted = _plain(os.path.basename(root))
    same_name = [lib for lib in libraries
                 if wanted and any(_plain(os.path.basename(_norm(folder))) == wanted
                                   for folder in lib.get('folders') or [])]
    candidates = same_path or same_name
    if len(candidates) == 1:
        return candidates[0], ''
    folder = os.path.basename(root)
    if not candidates:
        return None, f'no Jellyfin library has a folder named like "{folder}"'
    names = ', '.join(f'"{lib.get("name")}"' for lib in candidates)
    return None, f'more than one Jellyfin library has a folder named like "{folder}" ({names})'


class LibraryRefresher:
    def __init__(self, adapter: Callable[[], Any], roots: Callable[[], List[str]], *,
                 test_mode: Callable[[], bool] = test_mode_enabled,
                 clock: Callable[[], float] = time.monotonic,
                 timer: Callable[..., Any] = threading.Timer):
        self._adapter = adapter
        self._roots = roots
        self._test_mode = test_mode
        self._clock = clock
        self._timer = timer
        self._lock = threading.Lock()
        #: library id -> {'name', 'first_at', 'timer', 'callbacks'}
        self._pending: Dict[str, Dict[str, Any]] = {}
        self._libraries: Optional[List[Dict[str, Any]]] = None
        self._libraries_at = 0.0

    # ------------------------------------------------------------ asking

    def request(self, local_path: str, on_result: Optional[OnResult] = None) -> Answer:
        """Ask for the library holding `local_path` to be scanned soon.

        Returns what was decided. When a scan is on its way, `on_result` is
        called once it has been asked for, from another thread.
        """
        answer = self._request(local_path, on_result)
        telemetry.event(
            log, 'jellyfin.told', 'Files arrived in a library',
            telemetry.OK if answer.asked else telemetry.SKIPPED,
            reason=None if answer.asked else answer.message,
            facts={'library': answer.library, 'wanted': answer.wanted, 'said': answer.message})
        return answer

    def _request(self, local_path: str, on_result: Optional[OnResult]) -> Answer:
        adapter = self._adapter()
        if adapter is None:
            return Answer(False, 'Jellyfin was not told: it is switched off or not set up.',
                          wanted=False)
        if not adapter.refresh_after_sync():
            return Answer(False, 'Jellyfin was not told: "Scan the library when files '
                                 'arrive" is switched off.', wanted=False)
        root = self._root_of(local_path)
        if root is None:
            return Answer(False, 'Jellyfin was not told: this is not inside Movies, '
                                 'Series or Anime.')
        library, why = self._library_for(adapter, root)
        if library is None:
            return Answer(False, f'Jellyfin was not told: {why}.')
        name = library.get('name') or 'the library'
        if self._test_mode():
            return Answer(False, f'Test mode: Jellyfin would be asked to scan "{name}".',
                          name)
        self._schedule(library['id'], name, on_result)
        return Answer(True, f'Jellyfin will be asked to scan "{name}" in a moment.', name)

    # ---------------------------------------------------------- matching

    def _all_roots(self) -> List[str]:
        try:
            return [_norm(root) for root in (self._roots() or []) if root]
        except Exception:  # noqa: BLE001 - "cannot tell" is "not in a library"
            return []

    def _root_of(self, local_path: str) -> Optional[str]:
        """The library folder `local_path` is in, the deepest when they nest."""
        path = _norm(local_path)
        if not path:
            return None
        inside = [root for root in self._all_roots()
                  if path == root or path.startswith(root + os.sep)]
        return max(inside, key=len) if inside else None

    def _list(self, adapter, fresh: bool = False
              ) -> Tuple[Optional[List[Dict[str, Any]]], str]:
        with self._lock:
            known = self._libraries
            recent = (self._clock() - self._libraries_at) < LIBRARIES_FRESH_SECONDS
        if known is not None and recent and not fresh:
            return known, ''
        try:
            ok, libraries, error = adapter.libraries()
        except Exception as problem:  # noqa: BLE001
            ok, libraries, error = False, [], str(problem)
        if not ok:
            return None, error or 'Could not reach Jellyfin'
        with self._lock:
            self._libraries = libraries
            self._libraries_at = self._clock()
        return libraries, ''

    def _library_for(self, adapter, root: str) -> Tuple[Optional[Dict[str, Any]], str]:
        libraries, error = self._list(adapter)
        if libraries is None:
            return None, error
        library, why = match_library(root, libraries)
        if library is None:
            # A library added or renamed since the list was read.
            libraries, error = self._list(adapter, fresh=True)
            if libraries is None:
                return None, error
            library, why = match_library(root, libraries)
        return library, why

    # ------------------------------------------------------------ sending

    def _schedule(self, library_id: str, name: str, on_result: Optional[OnResult]) -> None:
        with self._lock:
            now = self._clock()
            entry = self._pending.get(library_id)
            if entry is None:
                entry = {'name': name, 'first_at': now, 'timer': None, 'callbacks': [],
                         'jobs': set()}
                self._pending[library_id] = entry
            elif entry['timer'] is not None:
                entry['timer'].cancel()
            entry['jobs'].add(context.current().job or '')
            if on_result is not None:
                entry['callbacks'].append(on_result)
            latest = entry['first_at'] + MAX_WAIT_SECONDS
            delay = max(0.0, min(QUIET_SECONDS, latest - now))
            timer = self._timer(delay, telemetry.afresh(self._send), args=(library_id, entry))
            try:
                timer.daemon = True
            except Exception:  # noqa: BLE001 - a test's timer may not take it
                pass
            entry['timer'] = timer
        timer.start()

    def _send(self, library_id: str, entry: Dict[str, Any]) -> None:
        with self._lock:
            if self._pending.get(library_id) is not entry:
                return  # another request took this one's place
            del self._pending[library_id]
            callbacks = list(entry['callbacks'])
        name = entry['name']
        adapter = self._adapter()
        if adapter is None:
            ok, error = False, 'it has been switched off'
        else:
            try:
                ok, error = adapter.refresh_library(library_id)
            except Exception as problem:  # noqa: BLE001
                ok, error = False, str(problem)
        if ok:
            message = f'Jellyfin is scanning "{name}" for new files.'
        else:
            message = f'Jellyfin did not start scanning "{name}": {error}.'
            with self._lock:
                # It may have been removed or made again under a new id.
                self._libraries = None
        telemetry.event(
            log, 'jellyfin.scan_asked', message, telemetry.OK if ok else telemetry.FAILED,
            reason=None if ok else error or 'No reason was given',
            level=None if ok else logging.WARNING,
            facts={'library': name, 'asked_for_by': sorted(filter(None, entry['jobs'])),
                   'asked_for_by_count': len(entry['jobs']),
                   'waited_seconds': round(self._clock() - entry['first_at'], 1)})
        for callback in callbacks:
            try:
                callback(ok, message)
            except Exception:  # noqa: BLE001 - what asked may be long gone
                log.debug('A Jellyfin scan result had nowhere to go', exc_info=True)


# ---------------------------------------------------------------------------
# The one refresher the app runs, for what is not a sync: an upload, an edit.
# The sync engine is handed it directly.
# ---------------------------------------------------------------------------

_shared: Optional[LibraryRefresher] = None


def configure(refresher: Optional[LibraryRefresher]) -> None:
    global _shared
    _shared = refresher


def files_arrived(local_path: str) -> Optional[Answer]:
    """Files were put at `local_path`: ask Jellyfin to scan that library.

    None when there is no refresher. Never raises: what just happened on disk
    is done whatever Jellyfin says.
    """
    refresher = _shared
    if refresher is None:
        return None
    try:
        return refresher.request(local_path)
    except Exception:  # noqa: BLE001
        log.exception('Could not ask Jellyfin for a library scan')
        return None
