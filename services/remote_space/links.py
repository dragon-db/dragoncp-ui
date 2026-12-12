#!/usr/bin/env python3
"""
Remote space: how much of a remote folder a download still holds.

Sonarr and Radarr import a torrent's files as hard links, so the episode in
the library and the copy the torrent client seeds are one set of bytes with
two names. Deleting the library's name frees nothing until the torrent goes
too. A file's link count says which it is: 1 means the library holds the only
name and a delete frees it now; more means something else still holds it.

Two reads, both one command over the shared browse session (never a login of
their own, never a retry):

  * the walk: every file under the library folders, summed per title folder
    and season. Run when an admin presses Check again.
  * the stat: exactly the files of the seasons and films in a review, and
    again after a delete to confirm they are gone.
"""

import re
import shlex
from typing import Any, Dict, Iterable, List, Optional, Tuple

from services.local_library import season_of_folder

#: Files directly in a title's folder, or in a folder that is not a season.
NO_SEASON = '-'

_ROOT_MARK = 'ROOT'


def walk_command(roots: Iterable[str]) -> str:
    """One command listing every file under the library folders.

    Each folder's output starts with a marker naming it, so paths can be read
    relative to the right one. Fields are tab-separated and records end in a
    NUL, so no file name can break the parse.
    """
    parts = []
    for root in roots:
        quoted = shlex.quote(root.rstrip('/') or '/')
        parts.append(f"printf '{_ROOT_MARK}\\t%s\\0' {quoted}; "
                     f"find {quoted} -type f -printf '%n\\t%s\\t%P\\0' 2>/dev/null")
    return '; '.join(parts)


def parse_walk(payload: str) -> Dict[str, Dict[str, List[int]]]:
    """{title folder: {season: [files, bytes, bytes something else still holds]}}."""
    out: Dict[str, Dict[str, List[int]]] = {}
    root = ''
    for record in (payload or '').split('\0'):
        if not record:
            continue
        fields = record.split('\t', 2)
        if fields[0] == _ROOT_MARK and len(fields) >= 2:
            root = fields[1].rstrip('/')
            continue
        if len(fields) != 3 or not root:
            continue
        try:
            links, size = int(fields[0]), int(fields[1])
        except ValueError:
            continue
        pieces = fields[2].split('/')
        if len(pieces) < 2:
            continue  # a file loose in the library folder belongs to no title
        season = NO_SEASON
        if len(pieces) >= 3:
            number = season_of_folder(pieces[1])
            if number is not None:
                season = str(number)
        bucket = out.setdefault(f"{root}/{pieces[0]}", {}).setdefault(season, [0, 0, 0])
        bucket[0] += 1
        bucket[1] += size
        if links > 1:
            bucket[2] += size
    return out


def held_bytes(links: Dict[str, Any], folder: str, season: Optional[int]) -> Optional[int]:
    """Bytes of one season (or of a whole film folder) something else still holds.

    None when the walk has not seen that folder: not read yet, or new since.
    """
    seasons = (links or {}).get((folder or '').rstrip('/'))
    if not isinstance(seasons, dict):
        return None
    if season is None:
        return sum(int(bucket[2]) for bucket in seasons.values() if len(bucket) >= 3)
    bucket = seasons.get(str(season))
    if not bucket or len(bucket) < 3:
        return None
    return int(bucket[2])


def stat_commands(paths: Iterable[str], per_command: int = 150) -> List[str]:
    """Commands that read link count and size of exact paths, a few at a time."""
    todo = [p for p in paths if p]
    commands = []
    for start in range(0, len(todo), per_command):
        chunk = ' '.join(shlex.quote(p) for p in todo[start:start + per_command])
        commands.append(f"stat --printf='%h\\t%s\\t%d:%i\\t%n\\0' -- {chunk} "
                        f"2>/dev/null; true")
    return commands


_FILE_ID = re.compile(r'^\d+:\d+$')


def _stat_records(payload: str) -> Iterable[Tuple[int, int, str, str]]:
    """(link count, size, file id, path) of each record; the id is '' when absent."""
    for record in (payload or '').split('\0'):
        fields = record.split('\t', 3)
        if len(fields) == 4 and not _FILE_ID.match(fields[2]):
            fields = [fields[0], fields[1], '', f"{fields[2]}\t{fields[3]}"]
        elif len(fields) == 3:
            fields = [fields[0], fields[1], '', fields[2]]
        if len(fields) != 4:
            continue
        try:
            yield int(fields[0]), int(fields[1]), fields[2], fields[3]
        except ValueError:
            continue


def parse_stat(payload: str) -> Dict[str, Tuple[int, int]]:
    """{path: (link count, size)} for every path that exists."""
    return {path: (links, size) for links, size, _, path in _stat_records(payload)}


def parse_file_ids(payload: str) -> Dict[str, str]:
    """{path: 'device:inode'} for every path that exists.

    Two names with the same id are one file: that is how a library file is
    matched to the download that still holds it.
    """
    return {path: file_id for _, _, file_id, path in _stat_records(payload) if file_id}
