#!/usr/bin/env python3
"""
Is anyone watching a file a sync is about to replace? (2.4.5)

An upgrade moves the old version of an episode out of the library. When a TV
was playing that old file, playback broke and Jellyfin logged errors for every
progress report that named an item it no longer had. So before a file is
replaced, Jellyfin is asked what is playing, and the file is left alone while
someone is watching it.

One question is asked: Jellyfin's session list, the same one the Now playing
tab reads. It does not need Record plays, and it does not need a page open.

**Matching a session to a file.** Jellyfin runs in a container and names a
file by the container's path (`/data/tvshows/Example Show/Season 01/x.mkv`),
which is not the path on this disk. What the two share is everything below the
library folder, so a file is being watched when the playing path ends with the
file's path below its library folder (`Example Show/Season 01/x.mkv`). A file
outside every library folder is matched on its last two names. A false match
only makes a sync wait. A stream whose path cannot be placed is not seen.

**Paused counts as watching.** A paused player still has the file open and
will ask for more of it. A session that has stopped is no longer listed with
an item, and then the file is free.

**Three answers besides "being watched":** nobody is (`clear`); Jellyfin is
switched off, not set up, or the switch for this is off (`off`: nobody is
asked and nothing waits); Jellyfin did not answer (`unknown`: the caller
decides, and says so). Jellyfin is on the media server; none of this reaches
the remote server.
"""

import logging
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Sequence

from services.jellyfin.sessions import streams_from_sessions

log = logging.getLogger('dragoncp.jellyfin')

CLEAR = 'clear'
WATCHED = 'watched'
OFF = 'off'
UNKNOWN = 'unknown'


@dataclass
class Verdict:
    state: str
    #: One per stream on an affected file: file, title, user, device, paused.
    streams: List[Dict[str, Any]] = field(default_factory=list)
    #: Why nobody was asked, or why Jellyfin could not say.
    reason: str = ''

    @property
    def watched(self) -> bool:
        return self.state == WATCHED

    @property
    def files(self) -> List[str]:
        """The affected files being watched, as given, once each."""
        seen: List[str] = []
        for stream in self.streams:
            if stream['path'] not in seen:
                seen.append(stream['path'])
        return seen

    def who(self, limit: int = 3) -> str:
        """“x.mkv” by alex on Living Room TV (paused); and 2 more."""
        parts = []
        for stream in self.streams[:limit]:
            text = f"“{os.path.basename(stream['path'])}”"
            if stream.get('user'):
                text += f" by {stream['user']}"
            if stream.get('device'):
                text += f" on {stream['device']}"
            if stream.get('paused'):
                text += ' (paused)'
            parts.append(text)
        more = len(self.streams) - limit
        if more > 0:
            parts.append(f"and {more} more")
        return '; '.join(parts)


def _parts(path: str) -> List[str]:
    return [part for part in (path or '').replace('\\', '/').split('/') if part]


def _ends_with(playing: List[str], tail: List[str]) -> bool:
    return bool(tail) and len(playing) >= len(tail) and playing[-len(tail):] == tail


def _contains(playing: List[str], run: List[str]) -> bool:
    """`run` appears in `playing` as whole folder names, with a file after it."""
    if not run:
        return False
    for start in range(0, len(playing) - len(run)):
        if playing[start:start + len(run)] == run:
            return True
    return False


class PlaybackGuard:
    def __init__(self, adapter: Callable[[], Any], roots: Callable[[], List[str]]):
        self._adapter = adapter
        self._roots = roots

    # ------------------------------------------------------------ the question

    def watching(self, files: Sequence[str] = (), folder: str = '') -> Verdict:
        """Which of `files`, or anything inside `folder`, is being watched now.

        `files` are full paths on this disk. `folder` is for a sync that does
        not know which files it will replace: then any file playing from
        inside that folder counts.
        """
        files = [path for path in files if path]
        if not files and not folder:
            return Verdict(CLEAR)
        adapter = self._adapter()
        if adapter is None:
            return Verdict(OFF, reason='Jellyfin is switched off or not set up')
        if not adapter.hold_while_playing():
            return Verdict(OFF, reason='“Wait while a file is being watched” is switched off')
        try:
            ok, sessions, error = adapter.sessions()
        except Exception as problem:  # noqa: BLE001
            ok, sessions, error = False, [], str(problem)
        if not ok:
            return Verdict(UNKNOWN, reason=error or 'Could not reach Jellyfin')

        tails = [(path, self._below_library(path)) for path in files]
        inside = self._below_library(folder) if folder else []
        found: List[Dict[str, Any]] = []
        for stream in streams_from_sessions(sessions):
            playing = _parts(self._path_of(adapter, stream))
            if not playing:
                continue
            match = next((path for path, tail in tails if _ends_with(playing, tail)), None)
            if match is None and inside and _contains(playing, inside):
                match = os.path.join(folder, playing[-1])
            if match is None:
                continue
            item = stream.get('item') or {}
            found.append({
                'path': match,
                'title': item.get('series') or item.get('title') or '',
                'user': (stream.get('user') or {}).get('name') or '',
                'device': (stream.get('device') or {}).get('name') or '',
                'paused': bool(stream.get('paused')),
            })
        return Verdict(WATCHED, streams=found) if found else Verdict(CLEAR)

    # --------------------------------------------------------------- matching

    def _below_library(self, path: str) -> List[str]:
        """The names of `path` below its library folder: what Jellyfin's path shares."""
        full = os.path.normpath(path)
        try:
            roots = [os.path.normpath(root) for root in (self._roots() or []) if root]
        except Exception:  # noqa: BLE001 - then matched by its last two names
            roots = []
        inside = [root for root in roots if full.startswith(root + os.sep)]
        if inside:
            return _parts(full[len(max(inside, key=len)):])
        # Not in a library folder: its own name and its folder's.
        return _parts(full)[-2:]

    @staticmethod
    def _path_of(adapter, stream: Dict[str, Any]) -> str:
        """The file a stream is playing, as Jellyfin names it."""
        item = stream.get('item') or {}
        path = item.get('path') or ''
        if path or not item.get('id'):
            return path
        # Jellyfin left the path out of the session; ask for the item itself.
        try:
            return adapter.item_path(item['id']) or ''
        except Exception:  # noqa: BLE001 - one stream we cannot place
            log.debug('Could not read the path of a playing item', exc_info=True)
            return ''
