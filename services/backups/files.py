#!/usr/bin/env python3
"""
What a file IS, where it belongs, and how it is moved.

Three small things the Backup Engine (`services/backup_engine/`) stands on:

  describe()   a library file -> which library, its exact path inside it, and
               the media it belongs to: a movie, or a series > season >
               episode. Also what kind of file it is (video, subtitle,
               metadata, artwork).

  manifest     a small JSON file written inside every kept version. It holds
               what `describe()` found for each file, why the version exists
               and which run made it. The Backups folder is the source of
               truth and the database is an index over it, so the facts that
               a folder name cannot carry live here, on disk, beside the files.

  move_file()  one file from A to B. A rename when both are on the same disk
               (instant, no second copy); a checked copy when they are not.

Episode parsing is not redone here: `identity.py` and
`services/explore/identity.py` already own it.
"""

import errno
import json
import os
import stat
import shutil
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .identity import (
    SlotIdentity,
    identify,
    is_media,
    library_for_media_type,
    media_type_for_library,
    title_of,
)
from services.explore.identity import season_number_from_folder, split_library_path

#: Written inside every version folder. Dot-prefixed, and skipped by everything
#: that lists, counts, restores or sizes a version's files.
MANIFEST_NAME = '.dragoncp-version.json'
MANIFEST_VERSION = 1

ROLE_VIDEO = 'video'
ROLE_SUBTITLE = 'subtitle'
ROLE_METADATA = 'metadata'
ROLE_ARTWORK = 'artwork'
ROLE_OTHER = 'other'

_SUBTITLE_EXTENSIONS = frozenset({'.srt', '.ass', '.ssa', '.sub', '.idx', '.vtt', '.sup'})
_METADATA_EXTENSIONS = frozenset({'.nfo', '.xml', '.txt'})
_ARTWORK_EXTENSIONS = frozenset({'.jpg', '.jpeg', '.png', '.webp', '.tbn', '.gif'})

#: What a file belongs to.
LEVEL_MOVIE = 'movie'
LEVEL_EPISODE = 'episode'
LEVEL_SEASON = 'season'
LEVEL_TITLE = 'title'
LEVEL_UNKNOWN = 'unknown'

_LIBRARY_KEYS = {
    'movies': 'MOVIE_DEST_PATH',
    'shows': 'TVSHOW_DEST_PATH',
    'anime': 'ANIME_DEST_PATH',
}

RENAMED = 'rename'
COPIED = 'copy'

#: The name a copy between disks is written under until it is whole.
PART_SUFFIX = '.dragoncp-part'


def role_of(filename: str) -> str:
    """Video, subtitle, metadata, artwork, or other. Read from the name."""
    if is_media(filename):
        return ROLE_VIDEO
    extension = os.path.splitext(filename)[1].lower()
    if extension in _SUBTITLE_EXTENSIONS:
        return ROLE_SUBTITLE
    if extension in _METADATA_EXTENSIONS:
        return ROLE_METADATA
    if extension in _ARTWORK_EXTENSIONS:
        return ROLE_ARTWORK
    return ROLE_OTHER


def library_root(config, library: str) -> Optional[str]:
    """The folder a library lives in on this machine, or None when unset."""
    key = _LIBRARY_KEYS.get(library or '')
    if not key:
        return None
    return (config.get(key) or '').strip() or None


def locate(config, absolute_path: str) -> Optional[Tuple[str, str, str]]:
    """
    (library, path inside it, library root) for an absolute path, or None.

    None means the path is not inside any configured library, and the engine
    refuses to touch it.
    """
    if not absolute_path:
        return None
    full = os.path.normpath(os.path.abspath(absolute_path))
    for library in _LIBRARY_KEYS:
        root = library_root(config, library)
        if not root:
            continue
        base = os.path.normpath(os.path.abspath(root))
        if full.startswith(base + os.sep):
            relative = os.path.relpath(full, base).replace(os.sep, '/')
            if relative and relative != '..' and not relative.startswith('../'):
                return library, relative, base
    return None


@dataclass(frozen=True)
class FileIdentity:
    """One file, placed: its library, its path, and the media it belongs to."""
    library: str                       # movies | shows | anime
    library_path: str                  # "Example Show/Season 01/Example Show - S01E01.mkv"
    title: str                         # the title folder, as on disk
    role: str
    level: str
    season: Optional[int] = None
    episode: Optional[int] = None
    #: Every episode the file holds: [[1, 1], [1, 2]] for a double episode.
    episodes: Tuple[Tuple[int, int], ...] = ()
    year: Optional[str] = None
    #: The slot it stacks in, when it is a movie or an episode. None for a
    #: season poster, a series .nfo, or a file nothing can place.
    slot: Optional[SlotIdentity] = field(default=None, compare=False)

    @property
    def media_type(self) -> Optional[str]:
        return media_type_for_library(self.library)

    @property
    def name(self) -> str:
        return os.path.basename(self.library_path)

    @property
    def where(self) -> str:
        """The media it belongs to, in words: 'Example Show > Season 1 > Episode 3'."""
        if self.level == LEVEL_MOVIE:
            return self.title
        parts = [self.title] if self.title else []
        if self.season is not None:
            parts.append('Specials' if self.season == 0 else f"Season {self.season}")
        if self.episode is not None:
            last = self.episodes[-1][1] if len(self.episodes) > 1 else None
            parts.append(f"Episode {self.episode}" + (f"-{last}" if last else ''))
        return ' > '.join(parts) or self.library_path

    def as_dict(self) -> Dict[str, Any]:
        return {
            'library': self.library,
            'media_type': self.media_type,
            'library_path': self.library_path,
            'title': self.title,
            'role': self.role,
            'level': self.level,
            'season': self.season,
            'episode': self.episode,
            'episodes': [list(pair) for pair in self.episodes],
            'year': self.year,
            'where': self.where,
        }


def describe(library: str, library_path: str) -> FileIdentity:
    """
    Work out what a file is from its path inside its library.

    Never fails: a file nothing can place comes back with level `unknown`, and
    the caller keeps it in the Unidentified area instead of guessing.
    """
    library_path = (library_path or '').replace('\\', '/').strip('/')
    name = os.path.basename(library_path)
    role = role_of(name)
    title, season_path, _filename = split_library_path(library_path)

    slot = identify(library, library_path) if library else None
    if slot is not None:
        if slot.is_movie:
            return FileIdentity(library=library, library_path=library_path,
                                title=slot.title, role=role, level=LEVEL_MOVIE,
                                year=slot.year, slot=slot)
        return FileIdentity(
            library=library, library_path=library_path, title=slot.title, role=role,
            level=LEVEL_EPISODE, season=slot.season, episode=slot.episode,
            episodes=tuple((key.season, key.episode) for key in slot.keys), slot=slot)

    folder_title = title_of(library, library_path) if library else None
    if folder_title:
        season_folder = season_path.split('/')[0] if season_path else None
        season = season_number_from_folder(season_folder)
        return FileIdentity(
            library=library, library_path=library_path, title=folder_title, role=role,
            level=LEVEL_SEASON if season is not None else LEVEL_TITLE, season=season)

    return FileIdentity(library=library or '', library_path=library_path,
                        title=title or '', role=role, level=LEVEL_UNKNOWN)


def describe_path(config, absolute_path: str) -> Optional[FileIdentity]:
    """`describe()` for an absolute path. None when it is outside every library."""
    found = locate(config, absolute_path)
    if found is None:
        return None
    library, relative, _root = found
    return describe(library, relative)


def library_for(media_type: Optional[str]) -> Optional[str]:
    return library_for_media_type(media_type)


# ---------------------------------------------------------------------------
# The manifest
# ---------------------------------------------------------------------------

def manifest_path(version_dir: str) -> str:
    return os.path.join(version_dir, MANIFEST_NAME)


def is_manifest(name: str) -> bool:
    return os.path.basename(name) == MANIFEST_NAME


def is_unfinished(name: str) -> bool:
    """
    A file DragonCP was still writing when it stopped: half a copy between
    disks, or half a manifest. The whole original is somewhere else, so it is
    never a kept file.
    """
    name = os.path.basename(name)
    return name.endswith(PART_SUFFIX) or name == MANIFEST_NAME + '.tmp'


def write_manifest(version_dir: str, manifest: Dict[str, Any]) -> None:
    """
    Write a version's manifest, whole or not at all.

    Written to a temporary name and renamed, so a crash never leaves half a
    file where the next reader expects JSON.
    """
    payload = dict(manifest)
    payload['manifest'] = MANIFEST_VERSION
    target = manifest_path(version_dir)
    temporary = target + '.tmp'
    with open(temporary, 'w', encoding='utf-8') as handle:
        json.dump(payload, handle, indent=1, sort_keys=True, default=str)
        handle.write('\n')
    os.replace(temporary, target)


def read_manifest(version_dir: str) -> Optional[Dict[str, Any]]:
    """A version's manifest, or None when it has none or it cannot be read."""
    try:
        with open(manifest_path(version_dir), 'r', encoding='utf-8') as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def manifest_file_entry(name_in_version: str, identity: Optional[FileIdentity],
                        size: int, mtime: int) -> Dict[str, Any]:
    """One file's line in a manifest."""
    entry: Dict[str, Any] = {'name': name_in_version, 'size': int(size or 0),
                             'mtime': int(mtime or 0)}
    if identity is not None:
        entry.update({
            'library': identity.library,
            'library_path': identity.library_path,
            # Written down as the file was kept, not worked out afterwards.
            'path_source': 'recorded',
            'role': identity.role,
            'level': identity.level,
            'season': identity.season,
            'episode': identity.episode,
            'episodes': [list(pair) for pair in identity.episodes],
        })
    else:
        entry['role'] = role_of(name_in_version)
    return entry


# ---------------------------------------------------------------------------
# Moving one file
# ---------------------------------------------------------------------------

def same_disk(one: str, other: str) -> bool:
    """Whether two paths are on one disk, so a move between them is a rename."""
    def device(path: str) -> Optional[int]:
        probe = path
        while probe and not os.path.exists(probe):
            parent = os.path.dirname(probe)
            if parent == probe:
                return None
            probe = parent
        try:
            return os.stat(probe).st_dev
        except OSError:
            return None
    first, second = device(one), device(other)
    return first is not None and first == second


def move_file(source: str, target: str) -> str:
    """
    Move one file. Returns RENAMED or COPIED.

    A rename when both ends are on one disk. Otherwise the file is copied to a
    temporary name beside the target, its size is checked, it is renamed into
    place, and only then is the source removed: at no moment is there no whole
    copy. Refuses to write over an existing file; the caller decides what
    happens to whatever is in the way.

    Raises OSError and leaves the source where it was.
    """
    if os.path.lexists(target):
        raise FileExistsError(errno.EEXIST, 'Something is already there', target)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    try:
        os.rename(source, target)
        return RENAMED
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise

    temporary = target + PART_SUFFIX
    try:
        shutil.copy2(source, temporary)
        if os.path.getsize(temporary) != os.path.getsize(source):
            raise OSError(errno.EIO, 'The copy is shorter than the original', target)
        os.rename(temporary, target)
    except OSError:
        try:
            if os.path.exists(temporary):
                os.remove(temporary)
        except OSError:
            pass
        raise
    try:
        os.remove(source)
    except OSError:
        # The source stays, so the copy goes: two copies would look like two
        # files, and the caller is told that nothing moved.
        try:
            os.remove(target)
        except OSError:
            pass
        raise
    return COPIED


def stat_facts(path: str) -> Tuple[int, int]:
    """(size, modified time) of a file, or (0, 0) when it cannot be read."""
    try:
        stat = os.stat(path)
        return stat.st_size, int(stat.st_mtime)
    except OSError:
        return 0, 0


def prune_empty_folders(start: str, stop_at: str) -> int:
    """
    Remove folders a move left empty, from `start` up to (not including) `stop_at`.

    Only empty folders go (`rmdir` refuses anything else). Returns how many.
    """
    removed = 0
    root = os.path.realpath(stop_at)
    current = os.path.realpath(start)
    while current != root and current.startswith(root + os.sep):
        try:
            os.rmdir(current)
        except OSError:
            break
        removed += 1
        current = os.path.dirname(current)
    return removed


def version_files(version_dir: str) -> List[Tuple[str, str]]:
    """(name inside the version, absolute path) for each real file in a version."""
    return read_version(version_dir)[0]


def read_version(version_dir: str) -> Tuple[List[Tuple[str, str]], bool]:
    """
    A version's real files, and whether the whole folder could be read.

    `os.walk` swallows a folder it cannot list, so "no files" alone does not
    mean "empty": it can also mean "could not look". Anything that removes an
    index entry or a folder because a version is empty must ask this, and act
    only when the second answer is True.
    """
    found: List[Tuple[str, str]] = []
    unread: List[OSError] = []
    for root, _dirs, names in os.walk(version_dir, onerror=unread.append):
        for name in names:
            if is_manifest(name) or is_unfinished(name):
                continue
            full = os.path.join(root, name)
            # Looked at, not only named. A folder that lists but cannot be
            # entered hands out names it cannot stat (and `os.walk` takes its
            # sub-folders for files); a failing disk does the same. Such a
            # version was not read, whatever names turned up.
            try:
                facts = os.lstat(full)
            except OSError as error:
                unread.append(error)
                continue
            if stat.S_ISLNK(facts.st_mode):
                continue
            if stat.S_ISDIR(facts.st_mode):
                unread.append(OSError(f"{full}: listed as a file, is a folder"))
                continue
            found.append((os.path.relpath(full, version_dir).replace(os.sep, '/'), full))
    return sorted(found), not unread


def folder_has_files(folder: str) -> Optional[bool]:
    """
    Whether anything but folders lies under `folder`: True, False, or None
    when part of it could not be read (so it cannot be called empty).
    """
    unread: List[OSError] = []
    for _root, _dirs, names in os.walk(folder, onerror=unread.append):
        if names:
            return True
    return None if unread else False
