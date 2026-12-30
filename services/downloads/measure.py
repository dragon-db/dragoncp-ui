#!/usr/bin/env python3
"""
The remote measurement: every file under the library folders and the download
clients' folders, read in one command.

For each file it records how many names it has (its link count) and an id that
is the same for every name of one file. That answers three questions the
clients cannot:

  * which downloads does the library still use? (a library file and a
    download file with the same id are one set of bytes),
  * how much would removing a download free? (only the files with no other
    name),
  * where did the space go? (each file counted once, by the folder it is in).

One command over the shared browse session, run at low priority, at most every
six hours by the scheduler and once per ten minutes by hand. A measurement
that did not finish is thrown away: a file missing from half a list is not a
file that is gone. One that finished without reading every folder is kept and
says so (`unread`), and nothing may be removed on the strength of it.
"""

import posixpath
import shlex
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from services.local_library import season_of_folder

ROOT_MARK = 'ROOT'
STATE_MARK = 'STATE'
END_MARK = 'END'

#: Every folder under it was read.
WHOLE = 'WHOLE'
#: It is not there, and the folder above it can be read to say so.
ABSENT = 'ABSENT'
#: Something in it, or on the way to it, could not be read.
PARTLY = 'PARTLY'

LIBRARY = 'library'
DOWNLOADS = 'downloads'

#: A download folder this shallow is somebody's whole account, not a folder
#: of downloads: `/home` or `/home/name`.
MIN_DEPTH = 3

#: One file: (path inside its folder, size, bytes on disk, names, id, changed at).
File = Tuple[str, int, int, int, str, float]


def clean(path: Any) -> str:
    """A folder as a plain full path, or '' when it is not one."""
    text = str(path or '').strip()
    if not text.startswith('/') or '\0' in text or '\n' in text:
        return ''
    normal = posixpath.normpath(text)
    return '' if normal in ('/', '.') else normal


def inside(path: str, folder: str) -> bool:
    """Whether `path` is `folder` or somewhere under it."""
    return path == folder or path.startswith(folder.rstrip('/') + '/')


def depth(path: str) -> int:
    return len([part for part in path.split('/') if part])


def plan_roots(library: Dict[str, str], client_folders: Dict[str, Iterable[str]]
               ) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    """The folders to measure, and the client folders left out, with why.

    A client folder is left out when it is the library, holds the library, or
    is so shallow that it is the whole account: everything in such a folder
    would look like a download nobody uses.
    """
    roots: List[Dict[str, Any]] = []
    skipped: List[Dict[str, str]] = []
    library_paths: List[str] = []
    for media_type, path in library.items():
        path = clean(path)
        if path and path not in library_paths:
            library_paths.append(path)
            roots.append({'path': path, 'kind': LIBRARY, 'media_type': media_type,
                          'owners': []})

    wanted: Dict[str, List[str]] = {}
    for client, folders in client_folders.items():
        for folder in folders:
            path = clean(folder)
            if not path:
                continue
            if depth(path) < MIN_DEPTH:
                skipped.append({'path': path, 'client': client,
                                'why': 'It is too near the top of the disk to be only downloads.'})
                continue
            if any(inside(path, lib) or inside(lib, path) for lib in library_paths):
                skipped.append({'path': path, 'client': client,
                                'why': 'It is, or holds, a library folder.'})
                continue
            wanted.setdefault(path, [])
            if client not in wanted[path]:
                wanted[path].append(client)

    tops = [path for path in sorted(wanted, key=len)
            if not any(other != path and inside(path, other) for other in wanted)]
    for top in tops:
        owners: List[str] = []
        for path, clients in wanted.items():
            if inside(path, top):
                owners.extend(c for c in clients if c not in owners)
        roots.append({'path': top, 'kind': DOWNLOADS, 'media_type': '',
                      'owners': sorted(owners)})
    return roots, skipped


def command(roots: Iterable[str]) -> str:
    """One command listing every file under the given folders.

    Each folder's output starts with a marker naming it and ends with one
    saying whether all of it was read; the last record says the command reached
    its end. Fields are tab-separated and records end in a NUL, so no file name
    can break the parse.

    `find` ends with an error when a folder cannot be read. A file that goes
    away while it looks is not one (`-ignore_readdir_race`): downloads move all
    the time.
    """
    parts = ["I=$(command -v ionice >/dev/null 2>&1 && echo 'ionice -c3')"]
    for root in roots:
        quoted = shlex.quote(root.rstrip('/') or '/')
        parts.append(
            f"printf '{ROOT_MARK}\\t%s\\0' {quoted}; P={quoted}; S={PARTLY}; "
            f"if [ -e \"$P\" ] || [ -L \"$P\" ]; then "
            f"nice -n 19 $I find {quoted} -ignore_readdir_race -type f "
            f"-printf '%n\\t%D:%i\\t%s\\t%b\\t%T@\\t%P\\0' 2>/dev/null && S={WHOLE}; "
            # Up to the nearest folder that is there: only one that can be
            # looked into proves that the path is not.
            f"else while [ -n \"$P\" ] && [ ! -e \"$P\" ]; do P=${{P%/*}}; done; "
            f"[ -x \"${{P:-/}}\" ] && S={ABSENT}; fi; "
            f"printf '{STATE_MARK}\\t%s\\0' \"$S\"")
    parts.append(f"printf '{END_MARK}\\0'")
    return '; '.join(parts)


def parse(payload: str) -> Tuple[Dict[str, List[File]], bool, Dict[str, str]]:
    """({folder: its files}, whether the command reached its end, {folder: how
    much of it was read}). A folder that did not say counts as read partly."""
    out: Dict[str, List[File]] = {}
    states: Dict[str, str] = {}
    root = ''
    complete = False
    for record in (payload or '').split('\0'):
        if not record:
            continue
        if record == END_MARK:
            complete = True
            continue
        fields = record.split('\t', 5)
        if fields[0] == ROOT_MARK and len(fields) >= 2:
            root = record.split('\t', 1)[1].rstrip('/') or '/'
            out.setdefault(root, [])
            states.setdefault(root, PARTLY)
            continue
        if fields[0] == STATE_MARK and len(fields) == 2 and root:
            states[root] = fields[1]
            continue
        if len(fields) != 6 or not root:
            continue
        try:
            names, size, blocks = int(fields[0]), int(fields[2]), int(fields[3])
            changed = float(fields[4])
        except ValueError:
            continue
        out[root].append((fields[5], size, blocks * 512, names, fields[1], changed))
    return out, complete, states


def unread_roots(roots: Iterable[Dict[str, Any]], states: Dict[str, str]) -> List[str]:
    """The measured folders whose files are not all known.

    A client's folder that is not there holds nothing: clients make some of
    theirs only when they need them. A library folder that is not there is a
    wrong path or a missing disk.
    """
    fine = {LIBRARY: (WHOLE,), DOWNLOADS: (WHOLE, ABSENT)}
    return [root['path'] for root in roots
            if states.get(root['path'], PARTLY) not in fine[root['kind']]]


@dataclass
class Measure:
    """One finished measurement."""

    at: str
    roots: List[Dict[str, Any]]
    files: Dict[str, List[File]]
    skipped: List[Dict[str, str]] = field(default_factory=list)
    #: The measured folders that could not be read whole.
    unread: List[str] = field(default_factory=list)
    #: {file id: (library, title folder path, season or None, full path, size)}
    _library: Optional[Dict[str, Tuple[str, str, Optional[int], str, int]]] = None

    def as_dict(self) -> Dict[str, Any]:
        return {'v': 1, 'at': self.at, 'roots': self.roots, 'skipped': self.skipped,
                'unread': self.unread,
                'files': {root: [list(row) for row in rows]
                          for root, rows in self.files.items()}}

    @classmethod
    def from_dict(cls, data: Any) -> Optional['Measure']:
        if not isinstance(data, dict) or data.get('v') != 1 or not data.get('at'):
            return None
        files: Dict[str, List[File]] = {}
        try:
            for root, rows in (data.get('files') or {}).items():
                files[str(root)] = [(str(r[0]), int(r[1]), int(r[2]), int(r[3]), str(r[4]),
                                     float(r[5])) for r in rows]
        except (TypeError, ValueError, IndexError):
            return None
        return cls(at=str(data['at']), roots=list(data.get('roots') or []), files=files,
                   skipped=list(data.get('skipped') or []),
                   unread=[str(path) for path in data.get('unread') or []])

    def download_roots(self) -> List[Dict[str, Any]]:
        return [root for root in self.roots if root.get('kind') == DOWNLOADS]

    def library_roots(self) -> List[Dict[str, Any]]:
        return [root for root in self.roots if root.get('kind') == LIBRARY]

    def library_files(self) -> Dict[str, Tuple[str, str, Optional[int], str, int]]:
        """Every library file that has another name somewhere, by its id."""
        if self._library is None:
            found: Dict[str, Tuple[str, str, Optional[int], str, int]] = {}
            for root in self.library_roots():
                base = root['path']
                for rel, size, _disk, names, file_id, _changed in self.files.get(base, []):
                    if names < 2:
                        continue
                    pieces = rel.split('/')
                    if len(pieces) < 2:
                        continue
                    season = season_of_folder(pieces[1]) if len(pieces) >= 3 else None
                    found[file_id] = (root.get('media_type') or '', f"{base}/{pieces[0]}",
                                      season, f"{base}/{rel}", size)
            self._library = found
        return self._library

    def link_folders(self) -> Dict[str, Dict[str, List[int]]]:
        """{title folder: {season: [files, bytes, bytes another name still holds]}}.

        The shape the Remote space list has read since 2.4.0.
        """
        out: Dict[str, Dict[str, List[int]]] = {}
        for root in self.library_roots():
            base = root['path']
            for rel, size, _disk, names, _file_id, _changed in self.files.get(base, []):
                pieces = rel.split('/')
                if len(pieces) < 2:
                    continue
                season = '-'
                if len(pieces) >= 3:
                    number = season_of_folder(pieces[1])
                    if number is not None:
                        season = str(number)
                bucket = out.setdefault(f"{base}/{pieces[0]}", {}).setdefault(season, [0, 0, 0])
                bucket[0] += 1
                bucket[1] += size
                if names > 1:
                    bucket[2] += size
        return out
