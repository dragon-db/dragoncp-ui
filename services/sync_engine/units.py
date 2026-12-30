#!/usr/bin/env python3
"""
Identify: what a sync is about, and where it copies from and to.

One answer for every way a sync starts, so a webhook, a manual press and a
restart of the same season land on the same folder — and therefore in the
same batch and behind the same lock. The destination is what identifies a
unit: it is what the queue locks on, and two requests that would write the
same folder are the same piece of work.
"""

import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence


class IdentifyError(ValueError):
    """The request does not name something this installation can sync."""


@dataclass
class Unit:
    """One thing to sync: a season folder, a whole series, or a movie folder."""

    media_type: str
    source_path: str
    dest_path: str
    folder_name: str
    season_name: Optional[str] = None
    season_number: Optional[int] = None
    title: str = ''
    operation_type: str = 'folder'
    #: Identifiers the services know this title by (tvdb_id, tmdb_id, series_id).
    ids: Dict[str, Any] = field(default_factory=dict)
    #: Why the destination is not simply the remote folder's name, as a
    #: sentence for the Identify stage. Empty when it is.
    note: str = ''

    @property
    def unit_key(self) -> str:
        return unit_key(self.dest_path)

    @property
    def label(self) -> str:
        """How a person would name it: "Example Show — Season 01"."""
        name = self.title or self.folder_name or os.path.basename(self.dest_path.rstrip('/'))
        if self.season_name:
            return f"{name} — {self.season_name}"
        return name

    def as_dict(self) -> Dict[str, Any]:
        return {
            'media_type': self.media_type, 'source_path': self.source_path,
            'dest_path': self.dest_path, 'folder_name': self.folder_name,
            'season_name': self.season_name, 'season_number': self.season_number,
            'title': self.title, 'operation_type': self.operation_type,
            'unit_key': self.unit_key,
        }


def unit_key(path: str) -> str:
    """A destination path in the one form two requests can be compared in.

    The same normalisation the queue applies to its locks, so "same batch" and
    "same lock" can never disagree about whether two paths are the same folder.
    """
    if not path:
        return ''
    cleaned = str(path).rstrip('/\\')
    if not os.path.isabs(cleaned):
        cleaned = os.path.abspath(cleaned)
    cleaned = os.path.normpath(cleaned)
    if os.name == 'nt':
        cleaned = cleaned.lower()
    return cleaned


def overlaps(path_a: str, path_b: str) -> bool:
    """Whether two destinations touch: the same folder, or one inside the other.

    A whole-series copy writes every season folder, so it collides with a copy
    of any one of them; two different seasons of the same show do not.
    """
    a, b = unit_key(path_a), unit_key(path_b)
    if not a or not b:
        return False
    if a == b:
        return True
    return a.startswith(b + os.sep) or b.startswith(a + os.sep)


def series_source_path(notification: Dict[str, Any]) -> str:
    """Where a series webhook's files live on the remote server.

    The season path taken from the episode file's own location is the truth;
    rebuilding "Season NN" under the series path is the fallback, and the whole
    series path the last resort — the same order the old trigger used.
    """
    season_path = notification.get('season_path')
    series_path = notification.get('series_path')
    season_number = notification.get('season_number')
    if season_path:
        return season_path
    if series_path and season_number is not None:
        try:
            return f"{series_path.rstrip('/')}/Season {int(season_number):02d}"
        except (TypeError, ValueError):
            return series_path
    if series_path:
        return series_path
    raise IdentifyError('The webhook names neither a season folder nor a series folder')


def from_series_notification(notification: Dict[str, Any], path_service) -> Unit:
    """The season a Sonarr webhook is about."""
    media_type = notification.get('media_type') or 'tvshows'
    if media_type == 'series':
        media_type = 'tvshows'
    source = series_source_path(notification)
    try:
        dest = path_service.get_destination_path(source, media_type)
    except ValueError as error:
        raise IdentifyError(str(error)) from error
    folder_name, season_name = path_service.extract_folder_components(source, media_type)
    season_number = notification.get('season_number')
    try:
        season_number = int(season_number) if season_number is not None else None
    except (TypeError, ValueError):
        season_number = None
    ids = {k: notification.get(k) for k in ('tvdb_id', 'series_id', 'tmdb_id', 'imdb_id')
           if notification.get(k) not in (None, '')}
    return Unit(
        media_type=media_type, source_path=source, dest_path=dest,
        folder_name=folder_name, season_name=season_name,
        season_number=season_number,
        title=notification.get('series_title') or folder_name, ids=ids,
    )


def from_movie_notification(notification: Dict[str, Any], path_service) -> Unit:
    """The movie folder a Radarr webhook is about."""
    source = notification.get('folder_path') or ''
    if not source:
        raise IdentifyError('The webhook does not say which folder the movie is in')
    try:
        dest = path_service.get_destination_path(source, 'movies')
    except ValueError as error:
        raise IdentifyError(str(error)) from error
    folder_name = os.path.basename(source.rstrip('/'))
    title = notification.get('title') or folder_name
    year = notification.get('year')
    if year and str(year) not in title:
        title = f"{title} ({year})"
    ids = {k: notification.get(k) for k in ('tmdb_id', 'imdb_id')
           if notification.get(k) not in (None, '')}
    return Unit(media_type='movies', source_path=source, dest_path=dest,
                folder_name=folder_name, title=title, ids=ids)


def _folders_in(path: str) -> List[str]:
    try:
        return sorted(e.name for e in os.scandir(path)
                      if e.is_dir() and not e.name.startswith('.'))
    except OSError:
        return []


def settle_destination(unit: Unit, library_root: str, known_folder: str = '',
                       claimed: Optional[Callable[[], Iterable[str]]] = None,
                       guess: bool = True) -> Unit:
    """Point a webhook's unit at the folder this disk already keeps the title in.

    A webhook names the folder as the remote server spells it. This disk may
    keep the same title under another spelling ("Example Show" here, "Example
    Show (2019)" there), and copying by the remote name would start a second
    folder beside the first. So, in this order:

      1. the folder the title index has for this title (matched by its Sonarr
         or Radarr id, never by name), when it is on disk;
      2. a folder with exactly the remote name;
      3. the one folder whose name is the same once case, punctuation and a
         trailing year are set aside, when the years do not disagree and no
         other Sonarr or Radarr title holds it (`claimed`). Left out when the
         caller knows the name stands for more than one title (`guess`);
      4. otherwise a new folder, named as on the remote server.

    The season folder gets the same care: an existing folder for that season
    number ("Season 1") is used rather than a second one ("Season 01").

    The source is never changed, and neither is anything when the library
    folder cannot be read.
    """
    from security import assert_path_within_bounds, validate_path_component
    from services.explore.identity import season_number_from_folder
    from services.local_library import normalise, year_of

    root = (library_root or '').rstrip('/')
    remote_folder = unit.folder_name
    if not root or not remote_folder or not os.path.isdir(root):
        return unit

    chosen, how = remote_folder, ''
    if (known_folder and known_folder != remote_folder
            and validate_path_component(known_folder)
            and os.path.isdir(os.path.join(root, known_folder))):
        chosen, how = known_folder, 'index'
    elif guess and not os.path.isdir(os.path.join(root, remote_folder)):
        wanted, year = normalise(remote_folder), year_of(remote_folder)
        taken = set(claimed() or ()) if claimed is not None else set()
        same = [name for name in _folders_in(root)
                if wanted and normalise(name) == wanted and name not in taken
                and not (year and year_of(name) and year_of(name) != year)]
        if len(same) == 1:
            chosen, how = same[0], 'name'

    season = unit.season_name
    season_how = ''
    if season:
        series_dir = os.path.join(root, chosen)
        number = unit.season_number
        if number is None:
            number = season_number_from_folder(season)
        if number is not None and not os.path.isdir(os.path.join(series_dir, season)):
            same = [name for name in _folders_in(series_dir)
                    if season_number_from_folder(name) == number]
            if len(same) == 1:
                season, season_how = same[0], 'season'

    if not how and not season_how:
        return unit

    dest = os.path.join(root, chosen, season) if season else os.path.join(root, chosen)
    try:
        assert_path_within_bounds(dest, [root])
    except Exception:  # noqa: BLE001 - keep the plain destination rather than guess
        return unit

    notes = []
    if how == 'index':
        notes.append(f"This disk already keeps this title in “{chosen}” (matched by its "
                     f"{'Radarr' if unit.media_type == 'movies' else 'Sonarr'} id), so it is "
                     f"copied there, not into a second folder named “{remote_folder}” as on "
                     f"the remote server.")
    elif how == 'name':
        notes.append(f"This disk already has “{chosen}”, the same name as the remote "
                     f"server’s “{remote_folder}” apart from case, punctuation or the year, "
                     f"so it is copied there and no second folder is made.")
    if season_how:
        notes.append(f"The season goes into “{season}”, the folder this disk already has "
                     f"for it (the remote server calls it “{unit.season_name}”).")
    unit.dest_path = dest
    unit.folder_name = chosen
    # The names the sync shows and stores are the ones it copies into.
    unit.season_name = season
    unit.note = ' '.join(notes)
    return unit


def from_paths(media_type: str, source_path: str, dest_path: str, folder_name: str = '',
               season_name: Optional[str] = None, title: str = '',
               operation_type: str = 'folder', season_number: Optional[int] = None,
               allowed_roots: Optional[Sequence[str]] = None,
               ids: Optional[Dict[str, Any]] = None) -> Unit:
    """A unit named directly — a manual sync, Explore, a restart, a simulation.

    `allowed_roots`, when given, is the destination boundary: a path outside it
    is refused here rather than discovered by rsync. An empty list refuses every
    path; only None (a simulation) skips the check.
    """
    if not source_path or not dest_path:
        raise IdentifyError('Both a source and a destination folder are needed')
    if allowed_roots is not None:
        from security import PathTraversalError, assert_path_within_bounds
        try:
            assert_path_within_bounds(dest_path, list(allowed_roots))
        except PathTraversalError as error:
            raise IdentifyError('The destination is outside the configured library '
                                'folders') from error
    if season_number is None and season_name:
        digits = ''.join(ch for ch in season_name if ch.isdigit())
        season_number = int(digits) if digits else None
    folder = folder_name or os.path.basename(dest_path.rstrip('/'))
    if season_name and not folder_name:
        folder = os.path.basename(os.path.dirname(dest_path.rstrip('/')))
    return Unit(media_type=media_type or '', source_path=source_path, dest_path=dest_path,
                folder_name=folder, season_name=season_name,
                season_number=season_number, title=title or folder,
                operation_type=operation_type or 'folder', ids=dict(ids or {}))
