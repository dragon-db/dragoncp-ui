#!/usr/bin/env python3
"""
What is actually on the disk, which is the only honest answer to "do we have it".

The library view first derived its answer from the `transfers` table, and that
was wrong in a way that made the whole screen untrustworthy: a transfer log says
what *this installation fetched*, not what is present. Files put there before
this application existed, fetched by hand, restored from a backup, or synced by
a different instance sharing the same disk all read as "never synced" while
sitting in the library the whole time.

On the machine this was written for that gap is not marginal. The library holds
381 folders; the development database records 12 transfers.

So presence is read from the filesystem, and the transfer log is demoted to what
it is actually good for — saying *when* and *how* something arrived.

Matching a service title to a folder
------------------------------------
The folder name is the title with the characters a filesystem cannot hold taken
out, and the sanitising is not even self-consistent — one colon became " - ",
another was dropped entirely:

    Example Show: The Sequel   ->   Example Show - The Sequel (2024)
    Another: Story             ->   Another Story (2021)

Reconstructing one from the other is therefore hopeless. Both sides are instead
reduced to letters and digits alone, which survives every sanitising rule seen
here, and the answer is written to `media_title.local_folder` so the match is
made once rather than guessed at every read.

A name can be two titles, such as two films a remake apart. The stored folder
and the year in the folder name keep them apart. When neither does, `locate`
names the folders in doubt instead of picking one: a wrong pick would call a
title "here" that is not, and that is what a remote delete goes by.

Counting episodes, not files
----------------------------
Sonarr's per-season `episodeFileCount` counts *episodes* that have a file, so a
double episode in one file counts twice. Comparing that with a count of files
here made a season of double episodes look half missing. The scan therefore
also reads the SxxEyy code out of every file name and counts distinct episodes,
the same way Explore does, and remembers which file holds which episode so a
single title can be checked without walking the disk again.
"""

import os
import re
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from models.media_title import MATCH_ADMIN
from services import edited_ledger
from services.explore.identity import MEDIA_EXTENSIONS as VIDEO_EXTENSIONS
from services.explore.identity import parse_episode_keys

#: Rescanned at most this often. A library walk is a few hundred `scandir` calls
#: — cheap, but not worth doing on every row of a rendering page.
CACHE_SECONDS = 60

_YEAR_SUFFIX = re.compile(r'\s*\((\d{4})\)\s*$')
_SEASON = re.compile(r'^(?:season|series)\s*(\d+)$|^s(\d+)$', re.IGNORECASE)


def normalise(title: str) -> str:
    """A title reduced to what survives being written to a disk.

    Letters and digits only, folded to lower case. Punctuation goes because the
    sanitising rules disagree about it; spacing goes with it, since removing a
    colon sometimes leaves two spaces and sometimes one.
    """
    if not title:
        return ''
    without_year = _YEAR_SUFFIX.sub('', str(title))
    return ''.join(ch for ch in without_year.lower() if ch.isalnum())


def year_of(folder_name: str) -> Optional[int]:
    """The year a folder name ends with, when it has one."""
    match = _YEAR_SUFFIX.search(folder_name or '')
    if not match:
        return None
    try:
        return int(match.group(1))
    except (TypeError, ValueError):
        return None


def season_number(folder_name: str) -> Optional[int]:
    """The season a subfolder names, or None if it names none."""
    match = _SEASON.match((folder_name or '').strip())
    if not match:
        return None
    digits = match.group(1) or match.group(2)
    try:
        return int(digits)
    except (TypeError, ValueError):
        return None


def season_of_folder(folder_name: str) -> Optional[int]:
    """Like `season_number`, and "Specials" is season 0, as Sonarr models it.

    Kept apart from `season_number` because the per-season file counts the
    auto-scanner reads have never included Specials, and changing what an
    existing field counts would change what the scanner does.
    """
    number = season_number(folder_name)
    if number is None and (folder_name or '').strip().lower() == 'specials':
        return 0
    return number


def episode_keys(file_name: str, folder_season: Optional[int]) -> Tuple[Tuple[int, int], ...]:
    """The (season, episode) pairs a media file holds, read from its name.

    A double episode ("S01E01E02") holds two. A name with no SxxEyy code falls
    back to an absolute number inside its season folder, which is how
    un-renamed anime is named; anything else holds none and is counted as one
    file of unknown episode by the caller.
    """
    return tuple((key.season, key.episode)
                 for key in parse_episode_keys(file_name, season_hint=folder_season))


def has_episode_code(file_name: str) -> bool:
    """Whether a name carries an SxxEyy code rather than only an absolute number."""
    return bool(parse_episode_keys(file_name))


def _place(row: Dict[str, Any]) -> Tuple[str, str]:
    """(library, folder name) of a title row or a scanned folder."""
    return row.get('media_type') or '', row.get('local_folder') or row.get('folder') or ''


def _fit(year: Any, folder_year: Any) -> int:
    """2 when a title's year is the folder's, 1 when either has none, 0 when they differ."""
    if not year or not folder_year:
        return 1
    return 2 if int(year) == int(folder_year) else 0


class Titles:
    """The titles one service lists: who else a folder here could belong to.

    `local_rows` are the folders no service lists; one a person gave a TMDB
    entry to is only ever that entry's.
    """

    def __init__(self, rows: Iterable[Dict[str, Any]] = (),
                 local_rows: Iterable[Dict[str, Any]] = ()):
        self._by_name: Dict[str, List[Dict[str, Any]]] = {}
        self._holders: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for row in rows:
            self._by_name.setdefault(normalise(row.get('title') or ''), []).append(row)
            self.learned(row)
        self._picked = {_place(row): row['tmdb_id'] for row in local_rows
                        if row.get('tmdb_id') and row.get('tmdb_matched_by') == MATCH_ADMIN}

    def learned(self, row: Dict[str, Any]) -> None:
        """A title now has a folder of its own."""
        if row.get('local_folder'):
            self._holders[_place(row)] = row

    @staticmethod
    def _replaced(row: Dict[str, Any], name: str, year: Any) -> bool:
        """Whether a row is this very title under an id the service has dropped."""
        return (not row.get('present_in_service', 1)
                and normalise(row.get('title') or '') == name
                and _fit(year, row.get('year')) > 0)

    def is_anothers(self, folder: Dict[str, Any], own: Dict[str, Any],
                    title: str, year: Any) -> bool:
        """Whether a folder is known to be another title's."""
        place, name = _place(folder), normalise(title)
        holder = self._holders.get(place) or self._holders.get(('', place[1]))
        if holder is not None and holder.get('id') != own.get('id') \
                and not self._replaced(holder, name, year):
            return True
        picked = self._picked.get(place)
        return bool(picked and own.get('tmdb_id') and picked != own['tmdb_id'])

    def match(self, title: str, year: Any, folders: Sequence[Dict[str, Any]],
              own: Optional[Dict[str, Any]] = None,
              places: Optional[Set[Tuple[str, str]]] = None
              ) -> Tuple[List[Dict[str, Any]], bool]:
        """(which of these folders of its name are the title's, whether that is in doubt).

        A folder with the title's year goes before one with no year, and one
        with another year is never it. It is in doubt when another title of the
        same name with no folder of its own has as good a claim, or when the
        folders left differ in year. `places` are the folders on the disk: a
        title whose stored folder is not among them has none.
        """
        own, name = own or {}, normalise(title)
        free = [f for f in folders if not self.is_anothers(f, own, title, year)]
        best = max((_fit(year, f.get('year')) for f in free), default=0)
        if not best:
            return [], False
        rivals = []
        for row in self._by_name.get(name, []):
            homeless = not row.get('local_folder') or (
                places is not None and _place(row) not in places)
            if homeless and row.get('id') != own.get('id') \
                    and not self._replaced(row, name, year):
                rivals.append((row, max(_fit(row.get('year'), f.get('year')) for f in free)))
        mine, doubt = [], False
        for folder in free:
            if _fit(year, folder.get('year')) < best:
                continue
            # A rival with a better folder of its own does not want this one.
            claims = [_fit(row.get('year'), folder.get('year')) for row, top in rivals
                      if _fit(row.get('year'), folder.get('year')) == top]
            if max(claims, default=0) > best:
                continue
            doubt = doubt or max(claims, default=0) == best
            mine.append(folder)
        return mine, doubt or len({f.get('year') for f in mine}) > 1


class LocalLibrary:
    """The destination folders, walked and cached."""

    def __init__(self, config):
        self.config = config
        #: (every folder by its path, the same by normalised name, their places)
        self._cache: Optional[Tuple[Dict[str, Any], Dict[str, List[Dict[str, Any]]],
                                    Set[Tuple[str, str]]]] = None
        self._cached_at = 0.0
        self._lock = threading.Lock()

    def roots(self) -> List[Dict[str, str]]:
        """Where each library lives, skipping any that is unset or missing."""
        wanted = (
            ('movies', 'MOVIE_DEST_PATH'),
            ('tvshows', 'TVSHOW_DEST_PATH'),
            ('anime', 'ANIME_DEST_PATH'),
        )
        found = []
        for media_type, key in wanted:
            path = ''
            try:
                path = (self.config.get(key) or '').strip()
            except Exception:  # noqa: BLE001 - unreadable reads as not set
                path = ''
            if path and os.path.isdir(path):
                found.append({'media_type': media_type, 'path': path})
        return found

    def scan(self, force: bool = False) -> Dict[str, Any]:
        """Every title folder, keyed by its path."""
        return self._walked(force)[0]

    def _walked(self, force: bool = False) -> Tuple[Dict[str, Any],
                                                    Dict[str, List[Dict[str, Any]]],
                                                    Set[Tuple[str, str]]]:
        """The last walk. Names are indexed because every caller asks "is this
        particular title here", once per title of a page."""
        with self._lock:
            fresh = self._cache is not None and (time.time() - self._cached_at) < CACHE_SECONDS
            if fresh and not force:
                return self._cache

            folders: Dict[str, Any] = {}
            names: Dict[str, List[Dict[str, Any]]] = {}
            for root in self.roots():
                try:
                    entries = list(os.scandir(root['path']))
                except OSError:
                    continue
                for entry in entries:
                    if not entry.is_dir() or entry.name.startswith('.'):
                        continue
                    key = normalise(entry.name)
                    if not key:
                        continue
                    record = self._read_title(entry, root['media_type'])
                    folders[record['path']] = record
                    names.setdefault(key, []).append(record)

            places = {_place(record) for record in folders.values()}
            # A title can know its folder before it knows the library.
            places |= {('', name) for _media_type, name in places}
            self._cache = folders, names, places
            self._cached_at = time.time()
            return self._cache

    def _read_title(self, entry, media_type: str) -> Dict[str, Any]:
        """One title folder: its seasons, and how many media files and episodes each holds.

        `seasons` and `file_count` keep the meaning they have always had —
        media files per season folder, Specials not included — because the
        auto-scanner decides what to fetch from them. Everything added for the
        episode comparison sits in fields of its own.
        """
        seasons: Dict[int, int] = {}
        season_folders: Dict[int, str] = {}
        folder_files: Dict[int, int] = {}
        episodes: Dict[int, set] = {}
        unidentified: Dict[int, int] = {}
        episode_files: Dict[Tuple[int, int], List[str]] = {}
        loose_files = 0
        loose_media: List[Dict[str, Any]] = []
        nested: Dict[int, List[Dict[str, Any]]] = {}
        nested_loose: List[Dict[str, Any]] = []
        try:
            for child in os.scandir(entry.path):
                if child.is_dir():
                    number = season_of_folder(child.name)
                    if number is None:
                        # A film keeps its file in its own folder; one in a
                        # folder below that is stranded, like an episode.
                        if media_type == 'movies':
                            nested_loose.extend(_media_below(child.path, child.name))
                        continue
                    names, below = self._season_media(child.path)
                    if below:
                        stranded = nested.setdefault(number, [])
                        for found in below:
                            found['relative_path'] = f"{child.name}/{found['relative_path']}"
                            found['keys'] = list(episode_keys(found['name'], number))
                            stranded.append(found)
                    if season_number(child.name) is not None:
                        seasons[number] = len(names)
                    # Two folders for one season ("Season 1" beside "Season 01")
                    # are both read; the fuller one names the season.
                    if len(names) > folder_files.get(number, -1):
                        season_folders[number] = child.name
                        folder_files[number] = len(names)
                    for name in names:
                        keys = episode_keys(name, number)
                        if not keys:
                            unidentified[number] = unidentified.get(number, 0) + 1
                            continue
                        for key in keys:
                            episodes.setdefault(key[0], set()).add(key[1])
                            episode_files.setdefault(key, []).append(f"{child.name}/{name}")
                elif _is_media(child.name):
                    loose_files += 1
                    # Sizes only for files sitting in the title folder itself —
                    # a film. Statting every episode of every series on each
                    # rescan would cost more than the whole rest of the walk.
                    loose_media.append({'name': child.name, 'size': _size_of(child)})
        except OSError:
            pass

        # A file whose name carries no episode still holds one: counted as one
        # rather than none, so an oddly named season does not read as empty.
        episodes_here = {number: len(found) for number, found in episodes.items()}
        for number, count in unidentified.items():
            episodes_here[number] = episodes_here.get(number, 0) + count

        return {
            'folder': entry.name,
            'path': entry.path,
            'media_type': media_type,
            'year': year_of(entry.name),
            'seasons': seasons,
            'loose_files': loose_files,
            'file_count': loose_files + sum(seasons.values()),
            'season_folders': season_folders,
            'episodes_here': episodes_here,
            'episode_files': episode_files,
            'loose_media': loose_media,
            # Media files a folder too deep, where a media server cannot see
            # them (`Season 01/ep.mkv/ep.mkv`). Kept apart: `seasons`,
            # `file_count` and `episodes_here` count what is visible, and the
            # auto-scanner decides from them.
            'nested_files': nested,
            'nested_loose': nested_loose,
        }

    @staticmethod
    def _season_media(path: str) -> Tuple[List[str], List[Dict[str, Any]]]:
        """A season folder in one pass: its media file names, and any media
        file in a folder below it."""
        names: List[str] = []
        below: List[Dict[str, Any]] = []
        try:
            for child in os.scandir(path):
                if child.is_file() and _is_media(child.name):
                    names.append(child.name)
                elif child.is_dir():
                    below.extend(_media_below(child.path, child.name))
        except OSError:
            pass
        return names, below

    @staticmethod
    def _media_names(path: str) -> List[str]:
        names: List[str] = []
        try:
            for child in os.scandir(path):
                if child.is_file() and _is_media(child.name):
                    names.append(child.name)
        except OSError:
            pass
        return names

    @staticmethod
    def _count_media(path: str) -> int:
        return len(LocalLibrary._media_names(path))

    def files_of(self, record: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Every media file of one title folder, read fresh, with sizes.

        What the per-episode comparison is built from. Not cached: it is one
        folder, read when a person opens that title, and a cached answer could
        miss the episode that landed a minute ago — the very thing they opened
        it to check.
        """
        if not record or not record.get('path'):
            return None
        try:
            children = list(os.scandir(record['path']))
        except OSError:
            return None

        files: List[Dict[str, Any]] = []
        loose: List[Dict[str, Any]] = []
        nested_loose: List[Dict[str, Any]] = []
        season_folders: Dict[int, List[str]] = {}
        for child in sorted(children, key=lambda c: c.name):
            try:
                if child.is_dir():
                    number = season_of_folder(child.name)
                    if number is None:
                        if record.get('media_type') == 'movies':
                            for found in _media_below(child.path, child.name):
                                nested_loose.append(dict(found, nested=True))
                        continue
                    season_folders.setdefault(number, []).append(child.name)
                    for item in sorted(os.scandir(child.path), key=lambda c: c.name):
                        if item.is_dir():
                            for found in _media_below(item.path, item.name):
                                files.append({
                                    'name': found['name'],
                                    'relative_path': f"{child.name}/{found['relative_path']}",
                                    'folder': child.name,
                                    'folder_season': number,
                                    'size': found['size'],
                                    'keys': list(episode_keys(found['name'], number)),
                                    'coded': has_episode_code(found['name']),
                                    'nested': True,
                                })
                            continue
                        if not item.is_file() or not _is_media(item.name):
                            continue
                        files.append({
                            'name': item.name,
                            'relative_path': f"{child.name}/{item.name}",
                            'folder': child.name,
                            'folder_season': number,
                            'size': _size_of(item),
                            'keys': list(episode_keys(item.name, number)),
                            'coded': has_episode_code(item.name),
                        })
                elif child.is_file() and _is_media(child.name):
                    loose.append({'name': child.name, 'relative_path': child.name,
                                  'size': _size_of(child)})
            except OSError:
                continue

        return {
            'path': record['path'],
            'folder': record.get('folder'),
            'media_type': record.get('media_type'),
            'season_folders': season_folders,
            'files': files,
            'loose': loose,
            # A film's media file in a folder below its own: here, but not
            # where a media server looks.
            'nested_loose': nested_loose,
        }

    def find(self, title: str, year: Optional[int] = None,
             folder: str = '') -> Optional[Dict[str, Any]]:
        """The folder holding a title, or None when it is not here or cannot be told."""
        return self.locate(title, year, folder)[0]

    def locate(self, title: str, year: Optional[int] = None, folder: str = '',
               own: Optional[Dict[str, Any]] = None, titles: Optional[Titles] = None,
               libraries: Sequence[str] = ()) -> Tuple[Optional[Dict[str, Any]], List[str]]:
        """(the folder holding a title, the folders in doubt when that cannot be told).

        A folder already recorded on the title wins outright: it was learned
        from a transfer that actually used it, or from a match nothing else
        contested. `own` is the title's row, `titles` the service's others,
        `libraries` the ones its titles can live in.
        """
        _folders, names, places = self._walked()
        own, titles = own or {}, titles or Titles()

        def called(name: str) -> List[Dict[str, Any]]:
            return [record for record in names.get(normalise(name), [])
                    if not libraries or record['media_type'] in libraries]

        def fullest(records: List[Dict[str, Any]]) -> Dict[str, Any]:
            # One title in two libraries, or in two spellings: a folder that
            # holds files, then the library it is known in.
            return max(records, key=lambda record: (
                record['file_count'] > 0, record['media_type'] == own.get('media_type'),
                record['file_count']))

        stored = [record for record in called(folder) if record['folder'] == folder
                  and not titles.is_anothers(record, own, title, year)]
        if stored:
            return fullest(stored), []
        # The stored folder may have been renamed since, only in its spelling
        # or by losing its year.
        for name, its_year in ((folder, year_of(folder) or year), (title, year)):
            mine, doubt = titles.match(name, its_year, called(name), own, places)
            if mine:
                return (None, sorted(record['folder'] for record in mine)) if doubt \
                    else (fullest(mine), [])
        return None, []


def _media_below(path: str, prefix: str) -> List[Dict[str, Any]]:
    """Every media file anywhere under `path`, named relative to its parent.

    For folders that should hold no media at all: inside a season folder, or
    inside a film's folder. Only reached when such a folder exists, which in a
    tidy library is never.
    """
    found: List[Dict[str, Any]] = []
    for dirpath, _dirnames, filenames in os.walk(path):
        for name in sorted(filenames):
            if not _is_media(name):
                continue
            full = os.path.join(dirpath, name)
            try:
                size = _measured(full, os.stat(full))
            except OSError:
                size = 0
            relative = os.path.relpath(full, path).replace(os.sep, '/')
            found.append({'name': name, 'relative_path': f"{prefix}/{relative}", 'size': size})
    return found


def _is_media(name: str) -> bool:
    return os.path.splitext(name or '')[1].lower() in VIDEO_EXTENSIONS


def _measured(path: str, st) -> int:
    """A media file's size as the service knows the file.

    That is its size on disk, except for a file whose tracks were edited here:
    it is measured at its size before the edit, so the comparison with Sonarr
    or Radarr reads it as the file it was made from (2.4.5,
    `services/edited_ledger.py`). Without this an edited film read "Out of
    sync" for good.
    """
    return edited_ledger.as_arrived(path, int(st.st_size), st.st_mtime)


def _size_of(entry) -> int:
    try:
        return _measured(entry.path, entry.stat())
    except OSError:
        return 0


#: Season folder -> (its modification time, its media files' sizes).
_SIZES: Dict[str, Tuple[Tuple[int, int], List[int]]] = {}
_SIZES_LIMIT = 4096


def media_sizes_in(path: str) -> Optional[List[int]]:
    """The size of every media file directly inside one folder, or None.

    For the Library list's check of a season against the service's own size
    for it. Kept by the folder's modification time — adding, removing or
    renaming a file changes it, and rsync always renames a finished file into
    place (no `--inplace`) — so a list redrawn every few seconds costs one stat
    per season rather than one per episode.
    """
    try:
        # With the edit record's generation: an edit in place does not touch
        # the folder, and its record is written after the file is.
        stamp = (os.stat(path).st_mtime_ns, edited_ledger.generation())
    except OSError:
        return None
    cached = _SIZES.get(path)
    if cached is not None and cached[0] == stamp:
        return list(cached[1])
    sizes: List[int] = []
    try:
        for child in os.scandir(path):
            if child.is_file() and _is_media(child.name):
                sizes.append(_measured(child.path, child.stat()))
    except OSError:
        return None
    if len(_SIZES) >= _SIZES_LIMIT:
        _SIZES.clear()
    _SIZES[path] = (stamp, sizes)
    return list(sizes)


def size_of_path(path: str) -> Optional[int]:
    """One file's size as the service knows it (see `_measured`), or None."""
    try:
        return _measured(path, os.stat(path))
    except OSError:
        return None
