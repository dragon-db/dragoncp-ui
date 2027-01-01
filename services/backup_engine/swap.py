#!/usr/bin/env python3
"""
Restore and Undo: a kept version and the library file swap places.

Restoring version B of an episode does two moves, in this order:

    1. the file the library holds now moves into Backups, as a new version A
       ("Swapped out by a restore")
    2. B's files move from Backups into the library

Nothing is copied when both are on one disk, so a restore is instant and
needs no free space. One version went in and one came out: the number of kept
versions does not change, which is why no auto-delete follows a restore.

Undo is the same swap the other way round, read from the restore's own file
list: B returns to Backups under its old date, reason and pin, and A's files
return to the library. It is offered only while the library still holds
exactly the file the restore put there.

If any move fails, every move already made is taken back, newest first. A
restore either happens whole or changes nothing.
"""

import filecmp
import logging
import os
import shutil
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from activity_log import OUTCOME_FAILED, OUTCOME_OK, record as activity
from actor import Actor, acting_as, current_actor
from models.backup_run import ITEM_DONE, ITEM_FAILED
from security import PathTraversalError, assert_path_within_bounds, validate_relative_path
from services import records
from services.backups import files as file_facts
from services.backups.identity import (
    episodes_in_name, episodes_of_version, is_media, is_sidecar, parse_capture_id,
)
from services.backups.indexer import CARRIED_FIELDS, GONE, HOLDS, UNKNOWN
from services.backups.layout import LIBRARIES, UNSORTED_DIR
from services.explore.identity import EpisodeKey, season_number_from_folder
from services.media_files import recorder as media_files_recorder
from telemetry import carry

from . import stages as S
from .index import LINK_HAND_COPY, LINK_SAME
from .intake import KEEP

logger = logging.getLogger(__name__)

PLACE = 'place'
RETURN = 'return'

#: What the file history says of a restore and of an undo.
RESTORED_LINE = 'Restored from Backups'
UNDONE_LINE = 'A restore was undone'

OCCUPANT = 'occupant'
SIDECAR = 'sidecar'
IN_THE_WAY = 'in_the_way'

#: Run option, written once every file of a swap has moved and before anybody is
#: told so. A run that carries it is never reversed, only written down.
ALL_MOVED = 'all_moved'

_WHY = {
    OCCUPANT: 'the file the library holds now',
    SIDECAR: 'a subtitle or info file that belongs to it',
    IN_THE_WAY: 'a file with the same name',
}


class NotYet(Exception):
    """An interrupted swap cannot be settled now. It stays open and is tried again."""


@dataclass
class Place:
    """One file of a kept version and the exact place it goes back to."""
    capture_id: str
    relative_path: str            # inside the version
    source: str                   # absolute, in Backups
    target: str                   # absolute, in the library
    size: int
    is_media: bool
    role: str
    library: str
    library_path: str             # the target, inside its library
    #: The caller named this exact place, so only the file standing there leaves.
    named: bool = False
    replaces: Optional[str] = None
    replaces_size: int = 0

    def as_dict(self) -> Dict[str, Any]:
        return {'capture_id': self.capture_id, 'relative_path': self.relative_path,
                'target': self.target, 'library_path': self.library_path,
                'replaces': self.replaces, 'replaces_size': self.replaces_size,
                'file_size': self.size, 'is_media': self.is_media, 'role': self.role}


@dataclass
class VersionPlan:
    capture_id: str
    capture: Optional[Dict[str, Any]] = None
    display: str = ''
    target_dir: str = ''
    places: List[Place] = field(default_factory=list)
    displaced: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    #: What the admin should know when the two sides hold different episodes.
    episode_notes: List[str] = field(default_factory=list)
    blocked: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        capture = self.capture or {}
        return {
            'capture_id': self.capture_id, 'display': self.display,
            'slot_display': self.display, 'library': capture.get('library') or '',
            'title': capture.get('title') or '', 'kind': capture.get('kind'),
            'captured_at': capture.get('captured_at'), 'reason': capture.get('reason'),
            'target_dir': self.target_dir,
            'operations': [dict(place.as_dict(), display=self.display)
                           for place in self.places],
            'displaced': self.displaced, 'warnings': self.warnings + self.episode_notes,
            'blocked': self.blocked,
            'total_size': sum(place.size for place in self.places),
            'replaces_count': sum(1 for place in self.places if place.replaces),
        }


@dataclass
class SwapPlan:
    versions: List[VersionPlan] = field(default_factory=list)
    blocked: Optional[str] = None

    @property
    def places(self) -> List[Place]:
        return [place for version in self.versions for place in version.places]

    @property
    def displaced(self) -> List[Dict[str, Any]]:
        return [entry for version in self.versions for entry in version.displaced]

    @property
    def label(self) -> str:
        named = [version.display for version in self.versions if version.display]
        if not named:
            return 'a kept version'
        if len(named) == 1:
            return named[0]
        return f"{named[0]} and {len(named) - 1} more"


class SwapMixin:
    """Restore and Undo."""

    # ------------------------------------------------------------------ the plan

    def plan_restore(self, capture_ids, files: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """
        Exactly what a restore would do, without doing any of it.

        The same plan backs the preview and the run, so what is approved is
        what happens.
        """
        return self._public_plan(self._swap_plan(self._ids(capture_ids), files))

    @staticmethod
    def _ids(capture_ids) -> List[str]:
        if isinstance(capture_ids, str):
            capture_ids = [capture_ids]
        return [i for i in dict.fromkeys(capture_ids or []) if isinstance(i, str) and i]

    def _public_plan(self, plan: SwapPlan) -> Dict[str, Any]:
        places = plan.places
        versions = [dict(version.as_dict(), same_as_library=self._is_same(version))
                    for version in plan.versions]
        first = versions[0] if versions else {}
        same = all(file_facts.same_disk(place.source, place.target) for place in places)
        return {
            # The first version's facts are repeated at the top, which is what
            # a one-version preview reads.
            'capture_id': first.get('capture_id'), 'slot_display': plan.label,
            'library': first.get('library') or '', 'target_dir': first.get('target_dir') or '',
            'operations': [op for version in versions for op in version['operations']],
            'warnings': [w for version in versions for w in version['warnings']],
            'blocked': plan.blocked,
            'total_size': sum(place.size for place in places),
            'replaces_count': sum(1 for place in places if place.replaces),
            'versions': versions,
            'displaced': plan.displaced,
            'instant': bool(places) and same,
            'method': 'rename' if same else 'copy',
        }

    def _is_same(self, version: VersionPlan) -> bool:
        """Whether the library holds this very file: a restore would change nothing."""
        return version.capture is not None and not version.blocked and \
            self.link_of(version.capture)['state'] in (LINK_SAME, LINK_HAND_COPY)

    def _swap_plan(self, ids: List[str], files: Optional[Sequence[str]] = None,
                   place_at: Optional[Dict[str, str]] = None) -> SwapPlan:
        plan = SwapPlan()
        if not ids:
            plan.blocked = 'Nothing was chosen to restore.'
            return plan
        selected = self._selection(files) if len(ids) == 1 else None
        for capture_id in ids:
            plan.versions.append(self._version_plan(
                capture_id, selected, place_at if len(ids) == 1 else None))

        targets: Dict[str, str] = {}
        slots: Dict[str, frozenset] = {}
        for version in plan.versions:
            if version.blocked:
                continue
            capture = version.capture or {}
            # Every episode the version holds counts: a double episode and a
            # kept copy of its second half cannot both go back.
            own = capture.get('slot_key') or ''
            episodes = sorted(self._episodes_of(capture))
            keys = [f"{own.rsplit('|', 1)[0]}|{episode}"
                    for episode in episodes] or ([own] if own else [])
            # Counted by the title itself and by where it lands as well, not
            # only by what its folder was called when it was kept: after a
            # title is renamed, the older versions of an episode sit under
            # another name and still go back to the same title. The season
            # folder alone is not enough either: the title may keep its
            # episodes somewhere else now than when the version was kept.
            if capture.get('kind') == 'slot':
                movie = capture.get('library') == 'movies'
                same_title = []
                if capture.get('media_title_id') is not None:
                    same_title.append(f"title {capture.get('library')} "
                                      f"{capture['media_title_id']}")
                root = self.library_root(capture.get('library') or '')
                folder = self.title_folder(capture)
                if root and folder:
                    same_title.append(os.path.normpath(os.path.join(root, folder)))
                # The library's own top folder is nobody's title: files kept
                # loose in it belong to different movies.
                if version.target_dir and (not root or os.path.normpath(version.target_dir)
                                           != os.path.normpath(root)):
                    same_title.append(os.path.normpath(version.target_dir))
                for where in dict.fromkeys(same_title):
                    if episodes:
                        keys += [f"{where}|{episode}" for episode in episodes]
                    elif movie:
                        keys.append(f"{where}|")
            holds = frozenset(str(episode) for episode in episodes)
            clash = next((key for key in keys if key in slots), None)
            if clash and (clash == own or slots[clash] == holds):
                version.blocked = (f"Two versions of {version.display} were chosen. "
                                   f"Only one can be in the library: pick one.")
                continue
            if clash:
                version.blocked = (f"Two of the chosen versions hold "
                                   f"{clash.rsplit('|', 1)[-1]}. Only one can be in the "
                                   f"library: pick one.")
                continue
            slots.update({key: holds for key in keys})
            for place in version.places:
                target = os.path.normpath(place.target)
                if targets.get(target, version.capture_id) != version.capture_id:
                    version.blocked = (f"{os.path.basename(target)} would be written by "
                                       f"two of the chosen versions. Pick one.")
                    break
                targets[target] = version.capture_id

        claimed: set = set()
        for version in plan.versions:
            if not version.blocked:
                self._find_displaced(version, set(targets), claimed)
        self._note_episodes(plan)

        blocked = [version for version in plan.versions if version.blocked]
        if blocked:
            plan.blocked = blocked[0].blocked if len(plan.versions) == 1 else (
                f"{blocked[0].display or blocked[0].capture_id}: {blocked[0].blocked}")
        return plan

    @staticmethod
    def _selection(files: Optional[Sequence[str]]) -> Optional[set]:
        if files is None:
            return None
        cleaned = set()
        for entry in files:
            if isinstance(entry, str) and validate_relative_path(entry):
                cleaned.add(entry.strip().lstrip('/').replace('\\', '/'))
        return cleaned

    def version_display(self, capture: Dict[str, Any]) -> str:
        """A version's name on the screen."""
        if capture.get('kind') == 'slot':
            return self.slot_identity(capture).display
        if capture.get('kind') == 'extras':
            return f"{capture.get('title') or 'A title'}: artwork and info files"
        return 'Unidentified files'

    def _version_plan(self, capture_id: str, selected: Optional[set],
                      place_at: Optional[Dict[str, str]] = None) -> VersionPlan:
        version = VersionPlan(capture_id=capture_id)
        capture = self.captures.get(capture_id)
        if not capture:
            version.blocked = 'This version is no longer in Backups.'
            return version
        version.capture = capture
        version.display = self.version_display(capture)

        # `status` answers one question: are the files still on disk.
        if capture.get('status') not in (None, '', 'present'):
            version.blocked = 'The files of this version are gone from the Backups folder.'
            return version
        library = capture.get('library') or ''
        root = self.library_root(library)
        if not root:
            version.blocked = ('These files were never matched to a library, so there is '
                               'nowhere to put them back. Take them from the Backups folder '
                               'by hand.' if not library else
                               'No folder is set for this library, so there is nowhere to '
                               'restore to.')
            return version
        if not self._library_online(root, fresh=True):
            # A missing or empty library folder is what an unmounted disk
            # looks like. Restoring would create the folder again and put the
            # file where the real library hides it once the disk is back.
            # A title that is missing from a library that can be read is
            # another matter: that folder is created by the restore.
            version.blocked = ('The library folder cannot be read right now (it is missing '
                               'or empty, as when its disk is offline), so nothing was '
                               'restored. Try again when the library is back.')
            return version
        try:
            capture_path = self.layout.absolute(capture['capture_path'])
        except Exception:  # noqa: BLE001 - traversal, or no Backups folder set
            version.blocked = 'This version is outside the Backups folder.'
            return version
        if not os.path.isdir(capture_path):
            version.blocked = 'The folder of this version is missing from Backups.'
            return version

        title_folder = self.title_folder(capture)
        title_dir = os.path.join(root, title_folder) if title_folder else None
        for row in self.captures.files(capture_id):
            relative = row['relative_path']
            if selected is not None and relative not in selected:
                continue
            source = os.path.join(capture_path, relative)
            if not os.path.isfile(source):
                version.warnings.append(f"Missing from the Backups folder: {relative}")
                continue
            named = (place_at or {}).get(relative)
            target = named or self._target_of(capture, row, root, title_dir)
            if target is None:
                version.warnings.append(
                    f"No known place in the library for {os.path.basename(relative)}; "
                    f"it stays in Backups.")
                continue
            version.places.append(Place(
                capture_id=capture_id, relative_path=relative, source=source, target=target,
                # The size on disk, not the one in the index: a rollback proves
                # with it that the right file is back.
                size=file_facts.stat_facts(source)[0], is_media=bool(row.get('is_media')),
                named=bool(named),
                role=row.get('role') or file_facts.role_of(relative), library=library,
                library_path=os.path.relpath(target, root).replace(os.sep, '/')))

        if not version.places:
            version.blocked = (
                'Nothing to restore for the chosen files.' if selected is not None else
                'These files were never matched to a place in the library, so there is '
                'nowhere to put them back. Take them from the Backups folder by hand.')
            return version
        videos = [place for place in version.places if place.is_media]
        version.target_dir = os.path.dirname((videos or version.places)[0].target)
        return version

    def _target_of(self, capture: Dict[str, Any], row: Dict[str, Any], root: str,
                   title_dir: Optional[str]) -> Optional[str]:
        """
        Where one kept file belongs in the library today.

        The path it had is used when it is known, re-rooted on the folder the
        title has now (a renamed title is followed) and on the season folder
        as it is spelled on disk ("Season 1" and "Season 01" are one season).
        """
        name = os.path.basename(row['relative_path'])
        library_path = (row.get('library_path') or '').strip('/')
        if library_path and validate_relative_path(library_path):
            parts = library_path.split('/')
            if len(parts) == 1:
                return os.path.join(root, parts[0])
            base = title_dir or os.path.join(root, parts[0])
            below = parts[1:]
            if len(below) >= 2:
                season = season_number_from_folder(below[0])
                if season is not None:
                    below[0] = self._season_folder(base, season, below[0])
            return os.path.join(base, *below)

        if capture.get('kind') != 'slot' or not title_dir:
            return None
        season = capture.get('season_number')
        if capture.get('library') == 'movies' or season is None:
            return os.path.join(title_dir, name)
        return os.path.join(title_dir, self._season_folder(title_dir, season, None), name)

    @staticmethod
    def _season_folder(title_dir: str, season: int, spelled: Optional[str]) -> str:
        """The folder of a season as it is named on disk, or the usual name."""
        if spelled and os.path.isdir(os.path.join(title_dir, spelled)):
            return spelled
        try:
            names = sorted(os.listdir(title_dir))
        except OSError:
            names = []
        for name in names:
            if season_number_from_folder(name) == season and \
                    os.path.isdir(os.path.join(title_dir, name)):
                return name
        return spelled or ('Specials' if season == 0 else f"Season {season:02d}")

    # -------------------------------------------------- what the library holds now

    def _episodes_of(self, capture: Dict[str, Any]) -> Set[EpisodeKey]:
        """Every episode a version holds. Two for a double episode, none for a movie."""
        return episodes_of_version(capture, self.captures.files(capture.get('capture_id') or ''))

    def occupants(self, capture: Dict[str, Any], folder: str,
                  episodes: Optional[Set[EpisodeKey]] = None) -> List[Dict[str, Any]]:
        """
        The files in `folder` that are this movie or this episode right now.

        One folder is read and its files are matched by episode number. A file
        belongs when it shares any episode with the version: a double episode
        in the library is in the place of both of its halves. `episodes` asks
        about those episodes only. For a movie the whole folder is the movie.
        """
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            return []
        library = capture.get('library')
        season = capture.get('season_number')
        wanted = episodes or (self._episodes_of(capture) if library != 'movies' else set())
        found: List[Dict[str, Any]] = []
        for name in names:
            path = os.path.join(folder, name)
            if not os.path.isfile(path):
                continue
            media = is_media(name)
            if not media and not is_sidecar(name):
                continue
            if library != 'movies':
                if not wanted & episodes_in_name(name, season):
                    continue
            size, mtime = file_facts.stat_facts(path)
            found.append({'path': path, 'name': name, 'size': size, 'mtime': mtime,
                          'is_media': media})
        return found

    def current_file(self, capture: Dict[str, Any],
                     episodes: Optional[Set[EpisodeKey]] = None,
                     target: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """
        The video the library holds for a version's movie or episode, if any:
        the one a restore of the version would swap with (`_swaps_with`).

        `episodes` narrows a version of a double episode to the one asked
        about. `target` is where the version's video would go back to; it is
        worked out here when not given.
        """
        root = self.library_root(capture.get('library') or '')
        title_folder = self.title_folder(capture)
        if not root or not title_folder or capture.get('kind') != 'slot':
            return None
        title_dir = os.path.join(root, title_folder)
        season = capture.get('season_number')
        folder = title_dir if capture.get('library') == 'movies' or season is None else \
            os.path.join(title_dir, self._season_folder(title_dir, season, None))
        videos = [o for o in self.occupants(capture, folder, episodes) if o['is_media']]
        if not videos:
            return None
        if target is None:
            target = self._video_target(capture, root, title_dir)
        best = self._swaps_with(capture, videos, target)
        if best is None:
            return None
        return {'path': best['path'], 'name': best['name'], 'size': best['size'],
                'mtime': best['mtime'], 'directory': folder,
                'library_path': os.path.relpath(best['path'], root).replace(os.sep, '/')}

    def _video_target(self, capture: Dict[str, Any], root: str,
                      title_dir: Optional[str]) -> Optional[str]:
        """Where a version's (largest) video goes back to, or None."""
        videos = sorted((f for f in self.captures.files(capture.get('capture_id') or '')
                         if f.get('is_media')), key=lambda f: -(f.get('file_size') or 0))
        return self._target_of(capture, videos[0], root, title_dir) if videos else None

    def _swaps_with(self, capture: Dict[str, Any], found: List[Dict[str, Any]],
                    target: Optional[str]) -> Optional[Dict[str, Any]]:
        """
        The one library video a version's video takes the place of, or None.

        One rule for Restore, for "swaps with" on the screens and for
        Compare, so all three name the same file. An episode's videos are all
        that episode, so the first stands for them. A movie folder can hold
        other videos on purpose (a trailer, another cut): there only the
        video with the version's own name, or the only video, is the movie.
        """
        occupant = self._match_occupant(found, target or '')
        if occupant is None and capture.get('library') != 'movies':
            occupant = next((o for o in found if o['is_media']), None)
        return occupant

    @staticmethod
    def _match_occupant(occupants: List[Dict[str, Any]], target: str) -> Optional[Dict[str, Any]]:
        """
        Which video in the library a restored video takes the place of.

        The same path wins, then the same name; otherwise the one video there
        is, which is what catches an upgrade that renamed the file. A video
        only ever replaces a video, so restoring a subtitle cannot remove an
        episode.
        """
        videos = [o for o in occupants if o['is_media']]
        for occupant in videos:
            if os.path.normpath(occupant['path']) == os.path.normpath(target):
                return occupant
        for occupant in videos:
            if occupant['name'] == os.path.basename(target):
                return occupant
        return videos[0] if len(videos) == 1 else None

    @staticmethod
    def _sidecars_of(video: str) -> List[str]:
        """
        Subtitles, .nfo and thumbnails named after a video, in its folder.

        The same rule a sync uses: a file belongs to the video whose name it
        starts with, and to the longer name when two videos fit.
        """
        folder, name = os.path.dirname(video), os.path.basename(video)
        stem = os.path.splitext(name)[0]
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            return []
        rivals = [os.path.splitext(n)[0] for n in names
                  if n != name and is_media(n) and len(os.path.splitext(n)[0]) > len(stem)]
        found = []
        for other in names:
            path = os.path.join(folder, other)
            if other == name or is_media(other) or not os.path.isfile(path):
                continue
            other_stem = os.path.splitext(other)[0]
            if not (other.startswith(stem + '.') or other_stem == stem + '-thumb'):
                continue
            if any(other.startswith(rival + '.') or other_stem == rival + '-thumb'
                   for rival in rivals):
                continue
            found.append(path)
        return found

    @staticmethod
    def _unreadable(folder: str) -> bool:
        """
        Whether a folder, or the nearest one above it that is there, cannot be
        looked into. One that does not exist yet is fine: the restore makes it.
        """
        while True:
            try:
                os.listdir(folder)
                return False
            except FileNotFoundError:
                parent = os.path.dirname(folder)
                if parent == folder:
                    return False
                folder = parent
            except OSError:
                return True

    def _find_displaced(self, version: VersionPlan, targets: set, claimed: set) -> None:
        """The library files a version's return moves into Backups."""
        root = self.library_root((version.capture or {}).get('library') or '') or ''
        for folder in {os.path.dirname(place.target) for place in version.places}:
            if self._unreadable(folder):
                # Read as empty, the restored file would land beside the one
                # that is there now.
                version.blocked = (f'The library folder "{os.path.basename(folder)}" cannot '
                                   'be read right now, so what is in it is not known and '
                                   'nothing was restored.')
                return

        def add(path: str, why: str, because: str) -> None:
            path = os.path.normpath(path)
            if path in claimed or not os.path.isfile(path):
                return
            claimed.add(path)
            size, _mtime = file_facts.stat_facts(path)
            version.displaced.append({
                'path': path, 'name': os.path.basename(path), 'size': size, 'why': why,
                'why_text': _WHY[why], 'because': because,
                'library_path': os.path.relpath(path, root).replace(os.sep, '/') if root else '',
                'same_name': path in targets})

        if (version.capture or {}).get('kind') == 'slot':
            found = [o for o in self.occupants(version.capture, version.target_dir)
                     if o['is_media']]
            videos = [place for place in version.places if place.is_media]
            stems = {os.path.splitext(os.path.basename(place.target))[0] for place in videos}
            movie = (version.capture or {}).get('library') == 'movies'
            for place in videos:
                occupant = self._swaps_with(version.capture, found, place.target)
                if occupant is None:
                    if len(found) > 1:
                        version.warnings.append(
                            'More than one video is in the folder and none has this name, '
                            'so the restored file is placed beside them.')
                    continue
                place.replaces, place.replaces_size = occupant['path'], occupant['size']
                # Every library video that shares an episode leaves, or that
                # episode would be in the library twice. A movie folder can
                # hold other videos on purpose, so there only the match leaves.
                for leaving in ([occupant] if movie or place.named else
                                [occupant] + [o for o in found if o is not occupant]):
                    add(leaving['path'], OCCUPANT, place.target)
                    if os.path.splitext(leaving['name'])[0] not in stems:
                        for sidecar in self._sidecars_of(leaving['path']):
                            add(sidecar, SIDECAR, place.target)
        for place in version.places:
            if os.path.lexists(place.target):
                if not place.replaces:
                    place.replaces = place.target
                    place.replaces_size = file_facts.stat_facts(place.target)[0]
                add(place.target, IN_THE_WAY, place.target)

    def _note_episodes(self, plan: SwapPlan) -> None:
        """
        Say it in words when a version and the files it swaps with do not hold
        the same episodes. The one that matters most: a library file with two
        episodes leaves for a version with one, and an episode goes with it.
        """
        swaps = [version for version in plan.versions
                 if not version.blocked and (version.capture or {}).get('kind') == 'slot'
                 and (version.capture or {}).get('library') != 'movies'
                 and any(place.is_media for place in version.places)]
        leaving = {entry['path'] for version in plan.versions for entry in version.displaced}
        # What each folder holds once everything has gone back.
        after: Dict[str, Set[EpisodeKey]] = {}
        for version in swaps:
            folder = os.path.normpath(version.target_dir)
            season = (version.capture or {}).get('season_number')
            if folder not in after:
                try:
                    names = os.listdir(folder)
                except OSError:
                    names = []
                after[folder] = {key for name in names if is_media(name)
                                 and os.path.join(folder, name) not in leaving
                                 for key in episodes_in_name(name, season)}
            after[folder] |= self._episodes_of(version.capture)
        for version in swaps:
            season = (version.capture or {}).get('season_number')
            mine = self._episodes_of(version.capture)
            held = {entry['name']: episodes_in_name(entry['name'], season)
                    for entry in version.displaced if is_media(entry['name'])}
            if len(mine) > 1 and any(episodes != mine for episodes in held.values()):
                version.episode_notes.append(
                    f"This version is one file with {self._episode_words(mine)}. It takes the "
                    f"place of {self._plural(len(held), 'file')} in the library: "
                    f"{', '.join(sorted(held))}.")
            for name, episodes in sorted(held.items()):
                lost = episodes - after[os.path.normpath(version.target_dir)]
                if lost:
                    version.episode_notes.append(
                        f"{name} also holds {self._episode_words(lost)}, and this version does "
                        f"not. After the restore {self._episode_words(lost)} is no longer in "
                        f"the library; the file that has it is kept in Backups.")

    @staticmethod
    def _episode_words(episodes: Iterable[EpisodeKey]) -> str:
        """'S01E01', or 'S01E01 and S01E02'."""
        words = [str(key) for key in sorted(episodes)]
        return ' and '.join([', '.join(words[:-1]), words[-1]] if len(words) > 1 else words)

    # ------------------------------------------------------------------ restore

    def restore(self, capture_ids, files: Optional[Sequence[str]] = None,
                ignore_playback: bool = False, actor: Optional[Actor] = None, *,
                place_at: Optional[Dict[str, str]] = None, caller_holds: bool = False,
                history: bool = True) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Put one or more kept versions back into the library.

        Refuses, and does not wait, when the folder is busy or a file it would
        replace is being watched; the answer names the file and the viewer, and
        `ignore_playback` is the person saying "restore anyway".

        For a feature that restores as part of its own work (undoing a track
        edit): `place_at` names where a file goes when that is not where it
        came from (file name in the version -> path in the library, one
        version only), `caller_holds` says the caller has already locked the
        folder, and `history` False leaves the file-history line to the caller.

        Returns (ok, message, details). `details` always carries the plan and,
        once a run exists, its `run_id` and `state`.
        """
        ids = self._ids(capture_ids)
        actor = actor or current_actor()
        plan = self._swap_plan(ids, files, place_at)
        payload = self._public_plan(plan)
        if not ids:
            return False, plan.blocked or 'Nothing was chosen to restore.', payload

        first = (plan.versions[0].capture or {}) if plan.versions else {}
        one_title = len({(v.capture or {}).get('title') for v in plan.versions}) == 1
        one_season = len({(v.capture or {}).get('season_number') for v in plan.versions}) == 1
        handle = self._open(
            S.RESTORE, plan.label,
            f"Restore asked for {plan.label}: {self._plural(len(plan.places), 'file')} from "
            f"{self._plural(len(ids), 'version')}.",
            actor=actor, library=first.get('library') or None,
            title=first.get('title') if one_title else None,
            season=first.get('season_number') if one_title and one_season else None,
            media_title_id=first.get('media_title_id') if one_title else None,
            source_ref=ids[0] if len(ids) == 1 else None,
            options={'capture_ids': ids, 'files': list(files) if files else None,
                     'ignore_playback': bool(ignore_playback), 'history': bool(history)})
        payload['run_id'] = handle.id

        def stop(why: str, state: str = S.REFUSED_STATE, **extra):
            self._close(handle, state, why)
            return False, why, dict(payload, state=state, **extra)

        # ---- identify -------------------------------------------------------
        handle.stage(S.IDENTIFY, S.RUNNING)
        why = self._cannot_swap(plan)
        if why:
            handle.record('identify.refused', why, records.FAILED, why)
            handle.stage(S.IDENTIFY, S.REFUSED, why)
            return stop(why)
        items = self._write_plan(handle, plan)
        handle.stage(S.IDENTIFY, S.PASSED, self._plan_sentence(plan))

        # ---- guard ----------------------------------------------------------
        handle.stage(S.GUARD, S.RUNNING)
        leaving = [entry['path'] for entry in plan.displaced]
        if handle.rehearsal:
            state, sentence, _streams = self._watching(leaving)
            handle.record('guard.playback', sentence,
                          records.OK if state == 'clear' else records.SKIPPED,
                          None if state == 'clear' else sentence)
            for item in items:
                handle.left(item, 'test mode: rehearsed, not moved')
            handle.record('guard.test_mode', 'Test mode: nothing is moved.', records.SKIPPED,
                          'test mode', planned=len(items))
            message = f"Test mode: rehearsed a restore of {plan.label}; nothing was moved."
            self._close(handle, S.REHEARSED, message)
            self._tell_swap('backup.restore',
                            f"Rehearsed a restore of {plan.label} (test mode, nothing written)",
                            handle, plan.label, actor, True, dry_run=True)
            return True, message, dict(payload, state=S.REHEARSED, rehearsed=True, dry_run=True)

        claimed = self._claim(ids, handle.id)
        if claimed:
            handle.stage(S.GUARD, S.REFUSED, claimed)
            return stop(claimed)
        try:
            if caller_holds:
                busy = None
                handle.record('guard.folder', 'The folder is held by whoever asked for this.',
                              records.SKIPPED, 'held by the caller')
            else:
                busy = self._hold(handle, self._folders_of(plan))
            if busy:
                handle.stage(S.GUARD, S.REFUSED, busy)
                self._unclaim(handle.id)
                return stop(busy)
            # Planned again now that nothing else can write here. Another
            # restore of the same episode may have ended since the first plan,
            # and the file it put there is the one that has to leave.
            first_plan, plan = plan, self._swap_plan(ids, files, place_at)
            payload = dict(self._public_plan(plan), run_id=handle.id)
            why = self._cannot_swap(plan)
            if not why and not caller_holds and not self._holds_all(handle, plan):
                why = 'The library folder changed while this was starting. Try again.'
            if why:
                self._unclaim(handle.id)
                handle.record('identify.refused', why, records.FAILED, why)
                handle.stage(S.GUARD, S.REFUSED, why)
                return stop(why)
            if self._plan_shape(plan) != self._plan_shape(first_plan):
                self.store.drop_items(handle.id)
                items = self._write_plan(handle, plan, 'The library changed before the '
                                         'folder was locked, so this was planned again. ')
                self.store.set_stage(handle.id, S.IDENTIFY, S.PASSED, self._plan_sentence(plan))
            leaving = [entry['path'] for entry in plan.displaced]
            refusal = self._ask_playback(handle, leaving, ignore_playback)
            if refusal is not None:
                self._unclaim(handle.id)
                sentence, streams = refusal
                handle.stage(S.GUARD, S.REFUSED, sentence)
                return stop(sentence, playback='watched', watching=streams)
            same = payload['instant']
            handle.record(
                'guard.disk',
                'Backups and the library are on one disk: every move is a rename.' if same
                else 'Backups is on another disk: each file is copied, checked, then removed.',
                method=payload['method'])
            handle.stage(S.GUARD, S.PASSED, 'Folder locked, nobody watching: safe to swap.')
            self.store.merge_options(handle.id, consumed=self._snapshots(
                {version.capture_id: version.capture or {} for version in plan.versions}))
        except Exception as error:  # noqa: BLE001 - nothing has moved yet
            self._unclaim(handle.id)
            return stop(f"The restore could not start: {error}", S.FAILED_STATE)

        def work():
            try:
                with acting_as(actor):
                    return self._swap_in(handle, plan, items, actor, payload)
            except Exception as error:  # noqa: BLE001 - the files have moved by now
                return self._swap_not_written(handle, plan.label, error, payload)
            finally:
                self._unclaim(handle.id)

        if same:
            return work()
        threading.Thread(target=carry(work, job=handle.id), daemon=True,
                         name=f"restore-{handle.id}").start()
        return True, f"Restoring {plan.label}. Copying between disks takes a while.", dict(
            payload, state=S.RUNNING_STATE, running=True)

    def _claim(self, keys: Sequence[str], run_id: str) -> Optional[str]:
        """
        Take versions (and, for an undo, the restore it undoes) for one run.

        A swap and a delete both ask here first, so neither can touch a
        version while the other works on it. Returns None, or the sentence
        that says what is using it; then nothing is taken.
        """
        with self._swap_lock:
            holder = next((self._swapping[key] for key in keys
                           if self._swapping.get(key, run_id) != run_id), None)
            if holder is None:
                for key in keys:
                    self._swapping[key] = run_id
                return None
        kind = (self.store.get(holder) or {}).get('kind')
        if kind == S.UNDO:
            return 'An undo is using this right now. Wait for it to finish.'
        if kind in (S.AUTO_DELETE, S.MANUAL_DELETE):
            return 'This version is being deleted right now.'
        return 'This is already being restored. Wait for it to finish.'

    def _unclaim(self, run_id: str) -> None:
        """Give back everything a run took."""
        with self._swap_lock:
            for key in [key for key, holder in self._swapping.items() if holder == run_id]:
                del self._swapping[key]

    # ------------------------------------------------- the plan, checked and written

    def _cannot_swap(self, plan: SwapPlan) -> Optional[str]:
        """Why this plan must not run, or None."""
        if plan.blocked:
            return plan.blocked
        allowed = self.config.get_destination_paths()
        try:
            if not allowed:
                raise PathTraversalError('no library folders are set')
            for place in plan.places:
                assert_path_within_bounds(place.target, allowed)
        except PathTraversalError:
            return 'The place this would be restored to is outside the library folders.'
        return None

    @staticmethod
    def _folders_of(plan: SwapPlan) -> List[str]:
        return sorted({os.path.dirname(place.target) for place in plan.places}
                      | {os.path.dirname(entry['path']) for entry in plan.displaced})

    def _holds_all(self, handle, plan: SwapPlan) -> bool:
        """Whether the folders this run locked cover every folder the plan touches."""
        if self.queue is None:
            return True
        held = [folder for _hold_id, folder in handle.holds]
        return set(self._topmost(held + self._folders_of(plan))) <= set(held)

    @staticmethod
    def _plan_shape(plan: SwapPlan) -> Tuple[Any, Any]:
        """Which files a plan moves, for telling whether a second plan differs."""
        return ([(place.source, place.target) for place in plan.places],
                [(entry['path'], entry['size']) for entry in plan.displaced])

    def _plan_sentence(self, plan: SwapPlan) -> str:
        return (f"{self._plural(len(plan.places), 'file')} to put back, "
                f"{self._plural(len(plan.displaced), 'file')} to keep in their place.")

    def _write_plan(self, handle, plan: SwapPlan, opening: str = '') -> List[Dict[str, Any]]:
        """Write a restore's files and what each version replaces. Returns the lines."""
        items = handle.plan(self._swap_items(plan))
        for version in plan.versions:
            handle.record(
                'identify.target',
                f"{opening}{version.display} goes back into "
                f"{os.path.basename(version.target_dir) or version.target_dir}"
                + (f", taking the place of {self._plural(len(version.displaced), 'file')}."
                   if version.displaced else ', where nothing is in its place.'),
                version=version.capture_id, folder=version.target_dir,
                files=[place.library_path for place in version.places][:50],
                replaces=[entry['library_path'] for entry in version.displaced][:50])
            for warning in version.warnings:
                handle.record('identify.unidentified', warning, records.SKIPPED, warning)
            for note in version.episode_notes:
                handle.record('identify.episodes', note, version=version.capture_id)
        return items

    def _ask_playback(self, handle, files: Sequence[str],
                      ignore: bool) -> Optional[Tuple[str, List[Dict[str, Any]]]]:
        """Ask who is watching. Returns (refusal, streams) or None to go on."""
        state, sentence, streams = self._watching(files)
        if state == 'watched' and not ignore:
            handle.record('guard.playback', sentence + ' Nothing was changed.',
                          records.FAILED, 'being watched', watching=streams)
            return (sentence + ' Try again when they have finished, or choose to go '
                    'ahead anyway.', streams)
        if state == 'watched':
            handle.record('guard.playback', sentence + ' The admin chose to go ahead anyway.',
                          watching=streams, overridden=True)
        elif state == 'clear':
            handle.record('guard.playback', sentence, files=len(files))
        else:
            handle.record('guard.playback', sentence, records.SKIPPED, sentence)
        return None

    def _swap_items(self, plan: SwapPlan) -> List[Dict[str, Any]]:
        """Every file a restore touches, as lines: what leaves first, then what returns."""
        lines: List[Dict[str, Any]] = []
        for version in plan.versions:
            for entry in version.displaced:
                lines.append(self._keep_item(entry['path'], KEEP, data={
                    'version': version.capture_id, 'why': entry['why'],
                    'because': entry['because'], 'same_name': entry['same_name']}))
            for place in version.places:
                identity = file_facts.describe(place.library, place.library_path)
                lines.append({
                    'action': PLACE, 'from_path': place.source, 'to_path': place.target,
                    'capture_id': place.capture_id, 'size': place.size, 'role': place.role,
                    'library': place.library, 'library_path': place.library_path,
                    'title': identity.title, 'season_number': identity.season,
                    'episode_number': identity.episode,
                    'data': {'relative': place.relative_path, 'replaces': place.replaces,
                             'where': identity.where, 'level': identity.level}})
        return lines

    def _snapshots(self, captures: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        """
        What each version about to leave Backups was, so an Undo, or a rollback
        after a restart, can put it back the same.
        """
        out: Dict[str, Any] = {}
        for capture_id, capture in captures.items():
            try:
                manifest = file_facts.read_manifest(self.layout.absolute(capture['capture_path']))
            except Exception:  # noqa: BLE001 - undone without its note; the files matter
                manifest = None
            out[capture_id] = {
                'row': capture, 'manifest': manifest,
                'files': self.captures.files(capture_id),
                'slot_keys': self.captures.slot_keys_for(capture_id),
                'display': self.version_display(capture),
            }
        return out

    def _swap_in(self, handle, plan: SwapPlan, items: List[Dict[str, Any]], actor: Actor,
                 payload: Dict[str, Any]) -> Tuple[bool, str, Dict[str, Any]]:
        """Move, File, Verify and Finish of a restore. Whole, or not at all."""
        keeps = [item for item in items if item['action'] == KEEP]
        places = [item for item in items if item['action'] == PLACE]
        moved: List[Dict[str, Any]] = []       # in the order they were moved
        made: List[Any] = []                   # swap versions created
        snapshots: Dict[str, Any] = {}

        def fail(why: str) -> Tuple[bool, str, Dict[str, Any]]:
            text = self._swap_failed(handle, items, moved, snapshots, 'restore', why)
            self._tell_swap('backup.restore', f"Failed to restore {plan.label} from Backups",
                            handle, plan.label, actor, False, error=why)
            return False, text, dict(payload, state=S.FAILED_STATE)

        try:
            snapshots = (self.store.get(handle.id) or {}).get('options', {}).get('consumed') or {}
            handle.stage(S.MOVE, S.RUNNING)
            for version in plan.versions:
                mine = [item for item in keeps if item['data'].get('version') == version.capture_id
                        and os.path.isfile(item['from_path'])]
                if mine:
                    snapshot = snapshots.get(version.capture_id) or {}
                    row = snapshot.get('row') or {}
                    context = dict(self._context(handle), swap={
                        'for': version.capture_id, 'restore_run': handle.id,
                        'restored': {key: row.get(key) for key in (
                            'captured_at', 'reason', 'origin', 'source_transfer_id',
                            'pinned', 'capture_path')}})
                    with self._filing():
                        filed = self.sorter.file_entries(
                            [self._entry_for(item) for item in mine],
                            S.REF_FOR_KIND[S.RESTORE], S.REASON_RESTORE, context=context)
                    by_source = {os.path.normpath(item['from_path']): item for item in mine}
                    # Remembered before anything is written down: a database
                    # that fails now must not make a moved file unknown.
                    left_library = []
                    for swapped in filed.captures:
                        made.append(swapped)
                        for kept in swapped.files:
                            item = by_source.get(os.path.normpath(kept['source']))
                            if item is None:
                                continue
                            item.update(to_path=kept['kept_at'], capture_id=swapped.capture_id)
                            moved.append(item)
                            left_library.append((item, kept))
                    self._claim([swapped.capture_id for swapped in filed.captures], handle.id)
                    for item, kept in left_library:
                        handle.done(item, to_path=kept['kept_at'], capture_id=item['capture_id'],
                                    method=kept.get('method'), size=kept.get('file_size'))
                    for swapped in filed.captures:
                        handle.record(
                            'move.kept',
                            f"Swapped out of the library into Backups: "
                            f"{self._plural(len(swapped.files), 'file')} of {version.display}.",
                            version=swapped.capture_id, files=len(swapped.files),
                            bytes=swapped.total_size, **{'for': version.capture_id})
                    if filed.unmoved:
                        problem = filed.unmoved[0]
                        handle.record('move.failed',
                                      f"Could not move {os.path.basename(problem['source'])} "
                                      f"into Backups: {problem['error']}", records.FAILED,
                                      problem['error'])
                        return fail(f"{os.path.basename(problem['source'])} could not be "
                                    f"moved into Backups ({problem['error']})")
                for item in places:
                    if item['capture_id'] != version.capture_id:
                        continue
                    try:
                        method = file_facts.move_file(item['from_path'], item['to_path'])
                    except OSError as error:
                        handle.failed(item, str(error))
                        handle.record('move.failed',
                                      f"Could not put {os.path.basename(item['to_path'])} "
                                      f"back: {error}", records.FAILED, str(error),
                                      file=item.get('library_path'))
                        return fail(f"{os.path.basename(item['to_path'])} could not be "
                                    f"put back ({error})")
                    moved.append(item)
                    size, mtime = file_facts.stat_facts(item['to_path'])
                    handle.done(item, method=method, placed_size=size, placed_mtime=mtime)
                handle.record(
                    'move.placed', f"Back in the library: {version.display}.",
                    version=version.capture_id,
                    files=[place.library_path for place in version.places][:50],
                    bytes=sum(place.size for place in version.places))
            handle.stage(S.MOVE, S.PASSED,
                         f"{self._plural(len(places), 'file')} put back, "
                         f"{self._plural(len(keeps), 'file')} swapped into Backups.")
            self.store.merge_options(handle.id, **{ALL_MOVED: True})
        except Exception as error:  # noqa: BLE001 - never leave a half swap behind
            return fail(str(error))

        # ---- file -----------------------------------------------------------
        handle.stage(S.FILE, S.RUNNING)
        out = {'errors': [], 'files': 0, 'versions': 0, 'bytes': 0, 'unsorted': 0}
        self._index_versions(handle, made, out, own_stage=False)
        for version in plan.versions:
            self._version_left(handle, version.capture_id, version.display)
        wants_history = (self.store.get(handle.id) or {}).get('options', {}).get('history', True)
        if wants_history:
            self._history(handle, self._history_lines(items), actor, RESTORED_LINE)
        else:
            handle.record('file.history', 'The file history line is written by the feature '
                          'that asked for this.', records.SKIPPED, 'written by the caller')
        handle.stage(S.FILE, S.FAILED if out['errors'] else S.PASSED,
                     'The swap is written down.' if not out['errors'] else
                     f"The swap happened, but the index could not be written: {out['errors'][0]}")

        # ---- verify, finish -------------------------------------------------
        verified = self._verify(handle, self._swap_checks(self.store.items(handle.id)))
        handle.stage(S.FINISH, S.RUNNING)
        handle.record('finish.auto_delete',
                      'Auto-delete is not run: one version went in and one came out.',
                      records.SKIPPED, 'the number of kept versions did not change')
        self._scan_jellyfin(handle, sorted({os.path.dirname(place.target)
                                            for place in plan.places}))
        ok = verified and not out['errors']
        message = (f"Restored {plan.label}." if ok else
                   f"Restored {plan.label}, with problems: see this run.")
        self._tell_swap('backup.restore', f"Restored {plan.label} from Backups", handle,
                        plan.label, actor, ok, files=len(places), swapped_out=len(keeps),
                        versions=[v.capture_id for v in plan.versions],
                        swapped_into=[v.capture_id for v in made])
        handle.stage(S.FINISH, S.PASSED, 'Done.')
        run = self._close(handle, S.COMPLETED if ok else S.PARTIAL, message,
                          sum(place.size for place in plan.places))
        return True, message, dict(payload, state=run.get('state'),
                                   swapped_into=[v.capture_id for v in made],
                                   undo=self.undo_state(run))

    def _take_back(self, handle, moved: List[Dict[str, Any]]) -> None:
        """
        Undo the moves of a swap that failed, newest first.

        Every file is tried, whatever happens to the one before it and
        whatever the database says: the files matter more than their lines.
        """
        unwritten: List[Dict[str, Any]] = []

        def note(write, item: Dict[str, Any], reason: str, **fields) -> None:
            try:
                write(item, reason, **fields)
            except Exception as error:  # noqa: BLE001 - tried once more below
                logger.warning(f"Could not write down what happened to {item['from_path']}: {error}")
                unwritten.append(item)

        homes = [item['from_path'] for item in moved]
        for item in reversed(moved):
            try:
                # A restored file that could not leave the library (a line
                # above this one) is still there. The old file of that episode
                # stays in Backups then: two files for one episode is worse.
                other = self._newer_in_its_place(item['from_path'], homes)
                if other:
                    raise OSError(other.rstrip('.'))
                file_facts.move_file(item['to_path'], item['from_path'])
            except OSError as error:
                note(handle.failed, item, f"could not be put back: {error}")
                handle.record('move.put_back',
                              f"Could not put {os.path.basename(item['from_path'])} back "
                              f"({error}). It is at {item['to_path']}.", records.FAILED,
                              str(error), file=item.get('library_path'), at=item['to_path'])
                continue
            note(handle.left, item, 'put back: the swap did not finish', capture_id=(
                item.get('capture_id') if item['action'] != KEEP else None))
            handle.record('move.put_back',
                          f"Put back where it was: {os.path.basename(item['from_path'])}",
                          file=item.get('library_path'))
        for item in unwritten:
            try:
                handle.item(item, state=item['state'], reason=item['reason'],
                            capture_id=item.get('capture_id'))
            except Exception:  # noqa: BLE001 - said above; the disk is checked next
                pass

    def _swap_failed(self, handle, items: List[Dict[str, Any]], moved: List[Dict[str, Any]],
                     snapshots: Dict[str, Any], what: str, why: str) -> str:
        """
        A move failed: put every file back, look at the disk, and close the run
        with what the disk shows. Returns the closing sentence.
        """
        # A filing that broke off half way may have moved a file without
        # telling: look for the ones that are gone from the library.
        known = {id(item) for item in moved}
        run = {'run_id': handle.id, 'created_at': handle.opened}
        for item in items:
            if item['action'] == KEEP and id(item) not in known and \
                    not os.path.lexists(item['from_path']):
                found = self._find_kept(run, item)
                if found:
                    item['to_path'] = found
                    moved.append(item)
        self._take_back(handle, moved)
        try:
            self._index_as_on_disk(handle, items, snapshots)
        except Exception as error:  # noqa: BLE001 - the index can be rebuilt
            logger.warning(f"Could not update the index after a failed {what}: {error}")
        text = f"The {what} did not happen: {why}. " + self._back_words(items)
        self._close_whatever(handle, S.FAILED_STATE, text, S.MOVE)
        return text

    def _swap_not_written(self, handle, label: str, error: Exception,
                          payload: Dict[str, Any]) -> Tuple[bool, str, Dict[str, Any]]:
        """The files swapped places, and writing it down failed after that."""
        # Every file moved and the run is marked so. What is missing is only
        # written records, and the same code that finishes such a run after a
        # restart can write them now. Closing it "partial" at once would take
        # the Undo away over a database error that lasted a second.
        for wait in (0.5, 2.0):
            time.sleep(wait)
            try:
                run = self.store.get(handle.id) or {}
                if not (run.get('options') or {}).get(ALL_MOVED) \
                        or run.get('state') not in S.LIVE_STATES:
                    break
                closed = self.finish_interrupted(handle, run)
                state = (closed or {}).get('state') or S.COMPLETED
                return True, (closed or {}).get('outcome_message') or '', \
                    dict(payload, state=state)
            except Exception as problem:  # noqa: BLE001 - tried again, then said plainly
                logger.warning(f"Could not finish writing down {handle.id}: {problem}")
        text = (f"The files of {label} were swapped, but not everything could be written "
                f"down: {error}. Check the index on the Backups page.")
        try:
            self._index_as_on_disk(handle, self.store.items(handle.id),
                                   self._known_versions(self.store.get(handle.id) or {}))
        except Exception as problem:  # noqa: BLE001 - the index can be rebuilt
            logger.warning(f"Could not update the index after a swap: {problem}")
        self._close_whatever(handle, S.PARTIAL, text)
        return True, text, dict(payload, state=S.PARTIAL)

    def _close_whatever(self, handle, state: str, text: str,
                        failed_stage: Optional[str] = None) -> None:
        """
        Close a run although the database may be the thing that is failing.

        Tried a few times. If it still cannot be written, the folder is freed
        all the same, and the run is closed as soon as the database works: when
        the next run opens, at the next pickup, or at the next start.
        """
        for wait in (0, 0.3, 1.5):
            time.sleep(wait)
            try:
                if failed_stage:
                    handle.stage(failed_stage, S.FAILED, text)
                self._close(handle, state, text)
                return
            except Exception as error:  # noqa: BLE001
                logger.warning(f"Could not close the backup run {handle.id}: {error}")
        self._release(handle)
        self._unclosed.append((handle, state, text, 0))

    # ------------------------------------------------ what is where, after a failure

    @staticmethod
    def _not_back(items: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Look at the disk: the files of a swap that are NOT where they started.

        Each answer has the line, the file's name and where the file is now
        (`at` is None when it was not found).
        """
        homes = {os.path.normpath(item['from_path']) for item in items}
        wrong = []
        for item in items:
            home, away = item['from_path'], item.get('to_path')
            at_away = bool(away) and os.path.isfile(away)
            entry = {'item': item, 'name': os.path.basename(home),
                     'at': away if at_away else None}
            if not os.path.isfile(home):
                wrong.append(entry)
            elif item.get('size') and file_facts.stat_facts(home)[0] != item['size']:
                wrong.append(entry)
            elif at_away and os.path.normpath(away) not in homes and \
                    file_facts.stat_facts(away)[0] == item.get('size'):
                wrong.append(entry)            # a second copy was left behind
        return wrong

    def _back_words(self, items: Sequence[Dict[str, Any]]) -> str:
        """The end of a failed swap in words, from the disk and nothing else."""
        wrong = self._not_back(items)
        if not wrong:
            return 'Everything was put back as it was.'
        named = '; '.join(
            f"{entry['name']} is at {entry['at']}" if entry['at'] else
            f"{entry['name']} was not found where it was" for entry in wrong[:3])
        return (f"{self._plural(len(wrong), 'file')} could not be put back: {named}."
                + (' The rest are listed in this run.' if len(wrong) > 3 else ''))

    @staticmethod
    def _version_dir(path: Optional[str]) -> Optional[str]:
        """The version folder a path inside Backups belongs to, or None."""
        folder = os.path.dirname(path or '')
        while folder and folder != os.path.dirname(folder):
            if parse_capture_id(os.path.basename(folder)):
                return folder
            folder = os.path.dirname(folder)
        return None

    def _made_by(self, run: Dict[str, Any], item: Dict[str, Any]) -> Iterator[str]:
        """
        The version folders a restore may have made for one library file.

        Read from the disk, because the run can have stopped between moving
        the file and writing down where it went. Newest first.
        """
        identity = file_facts.describe(item.get('library') or '', item.get('library_path') or '')
        try:
            if identity.slot is not None:
                parent = self.layout.slot_dir(identity.slot)
            elif identity.title and identity.level in (
                    file_facts.LEVEL_SEASON, file_facts.LEVEL_TITLE):
                parent = os.path.dirname(
                    self.layout.extras_dir(identity.library, identity.title, 'x'))
            else:
                parent = self.layout.unsorted_root()
            names = sorted(os.listdir(parent), reverse=True)
        except (OSError, ValueError, PathTraversalError):
            return
        try:
            opened = datetime.fromisoformat(run.get('created_at') or '')
        except ValueError:                     # without its start nothing can be told apart
            return
        for name in names:
            parsed = parse_capture_id(name)
            # A folder name holds milliseconds, the run holds microseconds.
            if not parsed or parsed[1] != S.REF_FOR_KIND[S.RESTORE] or \
                    parsed[0] < opened - timedelta(seconds=1):
                continue
            folder = os.path.join(parent, name)
            manifest = file_facts.read_manifest(folder)
            if manifest is not None and manifest.get('run_id') != run['run_id']:
                continue
            yield folder

    def _find_kept(self, run: Dict[str, Any], item: Dict[str, Any]) -> Optional[str]:
        """Where a library file went in Backups, when the run never wrote it down."""
        name = os.path.basename(item['from_path'])
        stem = os.path.splitext(name)[0]
        for folder in self._made_by(run, item):
            for relative, full in file_facts.version_files(folder):
                kept = os.path.basename(relative)
                if kept != name and not kept.startswith(stem + ' ('):
                    continue
                if not item.get('size') or file_facts.stat_facts(full)[0] == item['size']:
                    return full
        return None

    def _index_as_on_disk(self, handle, items: Sequence[Dict[str, Any]],
                          snapshots: Dict[str, Any]) -> None:
        """
        Make the index say what Backups really holds, for every version a
        broken-off swap touched. A file that is still in Backups is never left
        out of the list, and an emptied version is not left in it.
        """
        base = self.layout.base_or_none()
        if not base or not os.path.isdir(base):
            return                             # the drive is away: that proves nothing
        folders: Dict[str, List[Dict[str, Any]]] = {}
        for item in items:
            folder = self._version_dir(item['to_path'] if item['action'] in (KEEP, RETURN)
                                       else item['from_path'])
            if folder:
                folders.setdefault(folder, []).append(item)
        for folder, lines in folders.items():
            try:
                self._index_one_as_on_disk(handle, folder, lines, snapshots)
            except Exception as error:  # noqa: BLE001 - one version must not hide the next
                handle.record('file.version', f"Could not list what is in {folder}: {error}",
                              records.FAILED, str(error), folder=folder)

    def _index_one_as_on_disk(self, handle, folder: str, lines: Sequence[Dict[str, Any]],
                              snapshots: Dict[str, Any]) -> None:
        capture_id = os.path.basename(folder)
        state = self._folder_state_of(folder)
        if state == UNKNOWN:
            handle.record('file.version', f"Could not read {folder} in full, so its entry in "
                                          f"the list was left as it is.", records.SKIPPED,
                          'not readable', version=capture_id, folder=folder)
            return
        names = {relative for relative, _full in file_facts.version_files(folder)}
        if state == GONE or not names:
            if os.path.isdir(folder):
                shutil.rmtree(folder, ignore_errors=True)
            self.layout.prune_empty_dirs(folder)
            if self.captures.get(capture_id):
                self._save_pin(handle, capture_id)
                self.captures.delete(capture_id)
            return
        if self.captures.get(capture_id) and file_facts.read_manifest(folder) is not None and \
                names == {f['relative_path'] for f in self.captures.files(capture_id)}:
            return                             # nothing about it changed
        if snapshots.get(capture_id):
            self._version_back(handle, capture_id, snapshots[capture_id])
            return
        if file_facts.read_manifest(folder) is None:
            file_facts.write_manifest(folder, self._manifest_from_lines(handle, folder, lines))
        self.indexer.index_path(self.layout.relative(folder))
        handle.record('file.version',
                      f"Listed in Backups: {self._plural(len(names), 'file')} of a swap that "
                      f"did not finish.", version=capture_id, folder=folder,
                      files=sorted(names)[:50])

    def _known_versions(self, run: Dict[str, Any]) -> Dict[str, Any]:
        """
        What a restore or an undo knows about the versions on both its sides:
        its own snapshots, and for an undo those of the restore it undoes.
        """
        options = run.get('options') or {}
        restore = self.store.get(options['restore_run']) if options.get('restore_run') else None
        return {**(((restore or {}).get('options') or {}).get('consumed') or {}),
                **(options.get('consumed') or {})}

    def _manifest_from_lines(self, handle, folder: str,
                             lines: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        """A manifest for a version whose filing was cut off before it was written."""
        by_name = {os.path.basename(line.get('to_path') or ''): line for line in lines}
        files = []
        for relative, full in file_facts.version_files(folder):
            line = by_name.get(os.path.basename(relative))
            identity = file_facts.describe(line['library'], line['library_path']) \
                if line and line.get('library') and line.get('library_path') else None
            files.append(file_facts.manifest_file_entry(
                relative, identity, *file_facts.stat_facts(full)))
        return {'version_id': os.path.basename(folder), 'reason': S.REASON_RESTORE,
                'origin': handle.kind, 'run_id': handle.id, 'files': files}

    # --------------------------------------------- a swap a restart cut in two

    def _swap_lines(self, run_id: str) -> List[Dict[str, Any]]:
        return [item for item in self.store.items(run_id)
                if item['action'] in (KEEP, PLACE, RETURN)]

    @staticmethod
    def _library_folders(items: Sequence[Dict[str, Any]]) -> List[str]:
        """The library folders a swap's files belong in."""
        return sorted({os.path.dirname(item['to_path'] if item['action'] == PLACE
                                       else item['from_path']) for item in items})

    @staticmethod
    def _in_place(items: Sequence[Dict[str, Any]]) -> bool:
        """
        Look at the disk: whether every file of a swap is where the swap was to
        put it, with nothing left where it came from.
        """
        ends = {os.path.normpath(item['to_path']) for item in items if item.get('to_path')}
        return all(
            item.get('to_path') and os.path.isfile(item['to_path'])
            and (not item.get('size') or
                 file_facts.stat_facts(item['to_path'])[0] == item['size'])
            and (os.path.normpath(item['from_path']) in ends
                 or not os.path.lexists(item['from_path']))
            for item in items)

    def _out_of_reach(self, items: Sequence[Dict[str, Any]]) -> Optional[str]:
        """
        Why the disk cannot say what became of a swap, or None when it can.

        An empty mount point counts: that is what a disk that is not mounted
        looks like, and a file moved "back" there would land on the wrong disk.
        """
        def names(folder: Optional[str]) -> Optional[List[str]]:
            try:
                return os.listdir(folder) if folder else None
            except OSError:
                return None

        base = self.layout.base_or_none()
        kept = names(base)
        if kept is None or (
                not {*LIBRARIES, UNSORTED_DIR} & set(kept)
                and not all(os.path.isfile(item['to_path'] if item['action'] == PLACE
                                           else item['from_path']) for item in items)):
            return 'The Backups folder cannot be read. Its disk is probably not mounted.'
        for library in sorted({item['library'] for item in items if item.get('library')}):
            mine = [item for item in items if item.get('library') == library]
            if not names(self.library_root(library)) and not all(
                    item['action'] == PLACE and os.path.isfile(item['from_path'])
                    for item in mine):
                return (f"The library folder for {library} cannot be read. Its disk is "
                        f"probably not mounted.")
        return None

    def roll_back_interrupted(self, handle, run: Dict[str, Any]) -> Optional[str]:
        """
        DragonCP stopped in the middle of a restore or an undo: put every file
        back where it was before it. Returns the closing sentence.

        When every file had already moved, the swap is done and only its
        records are missing. Then it is finished instead, and closed here:
        the answer is None. Raises `NotYet` when a disk cannot be read or a
        copy is writing into the folder; nothing has been changed then.

        The run's file lines say what was planned, the disk says what really
        happened: a file can have moved with its line still saying `planned`.
        Nothing is ever written over. A file that cannot go back stays where
        it is, its line says where, and if that is Backups it is listed there.
        """
        items = self._swap_lines(run['run_id'])
        opening = 'Interrupted by a restart. '
        if not items:
            text = opening + 'It had not started on any file.'
            self._tell_rolled_back(handle, run, text)
            return text
        away_disk = self._out_of_reach(items)
        if away_disk:
            raise NotYet(away_disk)
        made: List[str] = []
        for item in items:
            if item['action'] == KEEP:
                made.extend(self._made_by(run, item))
                if not (item.get('to_path') and os.path.isfile(item['to_path'])):
                    item['to_path'] = self._find_kept(run, item) or item.get('to_path')

        if (run.get('options') or {}).get(ALL_MOVED) or self._in_place(items):
            self.finish_interrupted(handle, run, items)
            return None

        def away(item: Dict[str, Any]) -> bool:
            return bool(item.get('to_path')) and os.path.isfile(item['to_path'])

        # Library files that never left. Where one of them stands, the file
        # that was to take its place cannot have arrived.
        unmoved = {os.path.normpath(item['from_path']) for item in items
                   if item['action'] in (KEEP, RETURN) and not away(item)}
        to_move = [item for item in items if away(item) and not (
            item['action'] == PLACE and os.path.normpath(item['to_path']) in unmoved)]
        if to_move and not handle.holds:
            busy = self._hold(handle, self._library_folders(items), before_queued=True)
            if busy:
                raise NotYet(busy)
        homes = [item['from_path'] for item in items]
        for item in reversed(items):
            if item in to_move:
                self._bring_home(handle, item, homes)
            else:
                handle.left(item, 'it had not moved yet')
        for item in items:
            # Half a copy between disks. Its whole original is back or never left.
            part = (item.get('to_path') or '') + file_facts.PART_SUFFIX
            if item.get('to_path') and os.path.isfile(part) and os.path.isfile(item['from_path']):
                os.remove(part)
        for folder in made:
            if os.path.isdir(folder) and self._folder_state_of(folder) == GONE:
                shutil.rmtree(folder, ignore_errors=True)
                self.layout.prune_empty_dirs(folder)
        self._index_as_on_disk(handle, items, self._known_versions(run))
        undone = self.store.get((run.get('options') or {}).get('restore_run') or '')
        if undone and undone['options'].get('undone_by') == run['run_id']:
            self.store.merge_options(undone['run_id'], undone_by=None)

        for entry in self._not_back(items):
            if entry['item'].get('state') != ITEM_FAILED:
                handle.failed(entry['item'],
                              f"it is at {entry['at']}" if entry['at'] else
                              'it was not found where it was, nor where it was going')
        text = opening + ('No file had moved yet.' if not to_move and not self._not_back(items)
                          else self._back_words(items))
        if to_move:
            handle.stage(S.MOVE, S.FAILED, text)
            self._scan_jellyfin(handle, self._library_folders(to_move))
        self._tell_rolled_back(handle, run, text)
        return text

    @staticmethod
    def _actor_of(run: Dict[str, Any]) -> Actor:
        return Actor(run.get('requested_by_kind') or 'system',
                     run.get('requested_by_name') or 'system',
                     run.get('requested_by_account_id'))

    def _tell_rolled_back(self, handle, run: Dict[str, Any], text: str) -> None:
        """Activity: the restore or undo did not happen, as for one that failed."""
        label = run.get('label') or 'a kept version'
        action, summary = (
            ('backup.restore', f"Failed to restore {label} from Backups")
            if run['kind'] == S.RESTORE else
            ('backup.undo', f"Failed to undo the restore of {label}"))
        self._tell_swap(action, summary, handle, label, self._actor_of(run), False, error=text)

    def finish_interrupted(self, handle, run: Dict[str, Any],
                           items: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """
        Write down and close a restore or an undo whose files had all moved.

        The same records the end of the swap writes, each one only when it is
        not there yet, so this can run again after it was stopped itself. It
        moves no file. What a later sync or a delete changed since stays as it
        is: the disk is read again for everything that is written.
        """
        if items is None:
            items = self._swap_lines(run['run_id'])
            away_disk = self._out_of_reach(items)
            if away_disk:
                raise NotYet(away_disk)
        options = run.get('options') or {}
        restoring = run['kind'] == S.RESTORE
        label = run.get('label') or 'a kept version'
        actor = self._actor_of(run)
        written = {event['event'] for event in self.store.events(run['run_id'])
                   if event['outcome'] != records.FAILED}
        in_place = self._in_place(items)
        if in_place and not options.get(ALL_MOVED):
            # First of all: from here on this swap is finished, never reversed.
            # Without the mark, a later start that finds the files changed
            # again (a sync upgraded the episode) would take it for half done.
            self.store.merge_options(run['run_id'], **{ALL_MOVED: True})
        placed = [item for item in items if item['action'] == PLACE]
        left = [item for item in items if item['action'] != PLACE]

        for item in items:
            if item['state'] == ITEM_DONE or not in_place:
                continue
            size, mtime = file_facts.stat_facts(item['to_path'])
            facts: Dict[str, Any] = {'placed_size': size, 'placed_mtime': mtime}
            if item['action'] == KEEP:
                facts = {'size': size, 'capture_id': os.path.basename(
                    self._version_dir(item['to_path']) or '') or None}
            handle.done(item, to_path=item['to_path'], method=(
                file_facts.RENAMED if file_facts.same_disk(item['from_path'], item['to_path'])
                else file_facts.COPIED), **facts)
        if not options.get(ALL_MOVED):
            handle.stage(S.MOVE, S.PASSED, 'Every file had moved before the restart.')

        # ---- file -----------------------------------------------------------
        handle.stage(S.FILE, S.RUNNING)
        problems: List[str] = []
        known = self._known_versions(run)
        came_from = list(dict.fromkeys(i['capture_id'] for i in placed if i['capture_id']))
        if restoring:
            for capture_id in came_from:
                self._version_left(handle, capture_id,
                                   (known.get(capture_id) or {}).get('display') or label)
            for folder in dict.fromkeys(self._version_dir(item['to_path']) for item in left):
                problem = self._list_swapped_out(handle, folder, left) if folder else None
                if problem:
                    problems.append(problem)
        else:
            for capture_id in dict.fromkeys(i['capture_id'] for i in left):
                if any(os.path.isfile(i['to_path']) for i in left
                       if i['capture_id'] == capture_id):
                    problem = self._version_back(handle, capture_id, known.get(capture_id) or {})
                    if problem:
                        problems.append(problem)
            for capture_id in came_from:
                self._refresh_version(capture_id)
            self.store.merge_options(options['restore_run'], undone_by=run['run_id'])
        if 'file.history' not in written and options.get('history', True):
            self._history(handle, [
                line for line in self._history_lines(items)
                if self._still_as_placed(line[0], placed)], actor,
                RESTORED_LINE if restoring else UNDONE_LINE)
        handle.stage(S.FILE, S.FAILED if problems else S.PASSED,
                     problems[0] if problems else 'The swap is written down.')

        # ---- verify, finish -------------------------------------------------
        verified = True
        if in_place:
            verified = self._verify(handle, self._swap_checks(self.store.items(run['run_id'])))
        else:
            why = 'Files were changed again since, so there is nothing left to compare.'
            handle.record('verify.result', why, records.SKIPPED, 'changed since')
            handle.stage(S.VERIFY, S.SKIPPED, why)
        handle.stage(S.FINISH, S.RUNNING)
        if 'finish.auto_delete' not in written:
            handle.record('finish.auto_delete',
                          'Auto-delete is not run: one version went in and one came out.',
                          records.SKIPPED, 'the number of kept versions did not change')
        self._scan_jellyfin(handle, self._library_folders(items))
        ok = verified and not problems
        if 'finish.told' not in written:
            detail = {'files': len(placed), 'swapped_out': len(left), 'versions': came_from} \
                if restoring else {'files': len(items), 'restore_run': options['restore_run']}
            self._tell_swap('backup.restore' if restoring else 'backup.undo',
                            f"Restored {label} from Backups" if restoring else
                            f"Undid the restore of {label}", handle, label, actor, ok, **detail)
        handle.stage(S.FINISH, S.PASSED, 'Done.')
        message = ((f"Restored {label}." if restoring else
                    f"Undone: {label} is as it was before the restore.")
                   + ' Every file had moved, but DragonCP was stopped before it was all written '
                     'down. That is done now.'
                   + ('' if ok else ' There were problems: see this run.'))
        closed = self._close(handle, S.COMPLETED if ok else S.PARTIAL, message,
                             sum(i.get('size') or 0 for i in (placed if restoring else items)))
        if not restoring:
            self._emit(options['restore_run'])
        return closed

    @staticmethod
    def _still_as_placed(path: str, placed: Sequence[Dict[str, Any]]) -> bool:
        """Whether the library file at this path is the very one the swap put there."""
        return any(item['to_path'] == path and file_facts.stat_facts(path) ==
                   (item.get('placed_size'), item.get('placed_mtime')) for item in placed)

    def _list_swapped_out(self, handle, folder: str,
                          lines: Sequence[Dict[str, Any]]) -> Optional[str]:
        """List a version a restore made, unless it is listed. Returns the problem, or None."""
        capture_id = os.path.basename(folder)
        files = file_facts.version_files(folder)
        if not files:
            self._refresh_version(capture_id)      # deleted since
            return None
        if self.captures.get(capture_id):
            return None
        if file_facts.read_manifest(folder) is None:
            file_facts.write_manifest(folder, self._manifest_from_lines(handle, folder, lines))
        if self.indexer.index_path(self.layout.relative(folder)) is None:
            why = f"Version {capture_id} is in Backups but could not be indexed."
            handle.record('file.version', why, records.FAILED, 'not indexed', version=capture_id)
            return why
        handle.record('file.version', f"Written down: {self._plural(len(files), 'file')} "
                      f"swapped out by the restore.", version=capture_id,
                      files=[name for name, _full in files][:50])
        return None

    def _bring_home(self, handle, item: Dict[str, Any],
                    homes: Sequence[str] = ()) -> None:
        """
        Move one file of an interrupted swap back to where it started.

        `homes` are the places every file of this swap started at. A library
        video of the same episode that is none of them was put there since: by
        a later restore, by a sync, or it is the restored file that could not
        leave. Then this one stays where it is, in Backups, and the run says
        so. Putting it back would leave two files for one episode.
        """
        home, at = item['from_path'], item['to_path']
        name = os.path.basename(home)

        def stuck(why: str) -> None:
            handle.failed(item, f"{why} It is at {at}.", to_path=at)
            handle.record('move.put_back', f"Could not put {name} back. {why} It is at {at}.",
                          records.FAILED, why, file=item.get('library_path'), at=at)

        try:
            if os.path.lexists(home):
                size = file_facts.stat_facts(home)[0]
                if size == file_facts.stat_facts(at)[0] and filecmp.cmp(home, at, shallow=False):
                    # Between disks the copy is finished before the original
                    # goes. It stopped in between: the original never left.
                    os.remove(at)
                    handle.left(item, 'it had not left: a finished copy of it was removed')
                    handle.record('move.put_back', f"Still where it was: {name}. The copy made "
                                  f"of it was removed.", file=item.get('library_path'))
                    return None
                if item['action'] == PLACE:
                    # Something else stands at the target; the file is at home.
                    return handle.left(item, 'it had not moved yet')
                return stuck('Another file has its place now.')
            size, mtime = file_facts.stat_facts(at)
            changed = ((size, mtime) != (item['placed_size'], item['placed_mtime'])
                       if item['state'] == ITEM_DONE and item.get('placed_size') is not None
                       else bool(item.get('size')) and size != item['size'])
            if changed:
                return stuck('The file there has changed since.')
            other = self._newer_in_its_place(home, homes)
            if other:
                return stuck(other)
            file_facts.move_file(at, home)
        except OSError as error:
            return stuck(f"{error}.")
        handle.left(item, 'put back after a restart', to_path=at, capture_id=(
            item.get('capture_id') if item['action'] != KEEP else None))
        handle.record('move.put_back', f"Put back where it was: {name}",
                      file=item.get('library_path'))
        return None

    def _newer_in_its_place(self, home: str, homes: Sequence[str]) -> Optional[str]:
        """Why a file must not go back to `home`: the library holds another for it. Or None."""
        try:
            other = self._another_copy(home, ignore=homes)
        except Exception:  # noqa: BLE001 - not being able to look is not a reason to add a file
            return 'The library could not be read to see what it holds for it now.'
        if not other:
            return None
        return (f"The library holds {os.path.basename(other)} for it now, so it stays in "
                f"Backups.")

    def _save_pin(self, handle, capture_id: str) -> None:
        """
        Remember a leaving version's pin as it is now, for the Undo. It can have
        been pinned or unpinned while its files were on the way.
        """
        row = self.captures.get(capture_id) or {}
        consumed = ((self.store.get(handle.id) or {}).get('options') or {}).get('consumed') or {}
        kept = consumed.get(capture_id)
        if not kept or (kept.get('row') or {}).get('pinned') == row.get('pinned'):
            return
        consumed[capture_id] = dict(kept, row=dict(kept.get('row') or {}, pinned=row['pinned']))
        self.store.merge_options(handle.id, consumed=consumed)

    def _version_left(self, handle, capture_id: str, display: str) -> None:
        """A restored version's folder is empty now: remove it and its index row."""
        row = self.captures.get(capture_id)
        if not row:
            return
        try:
            path = self.layout.absolute(row['capture_path'])
        except Exception:  # noqa: BLE001 - outside Backups: not ours to touch
            return
        state = self._folder_state_of(path)
        if state == UNKNOWN:
            # Could not look. The files that were not restored may well be in
            # it, so nothing is removed and the row stays for a check to read.
            handle.record('file.version_gone',
                          f"{display} is in the library now. The rest of that version could "
                          f"not be read just now, so it stays listed in Backups.",
                          records.SKIPPED, 'not readable', version=capture_id)
            return
        left = file_facts.version_files(path) if state == HOLDS else []
        if left:
            try:
                self.indexer.reindex_capture(capture_id)
            except Exception as error:  # noqa: BLE001
                logger.warning(f"Could not re-read version {capture_id}: {error}")
            handle.record('file.version_gone',
                          f"{display} is in the library now; {self._plural(len(left), 'file')} "
                          f"of that version stay in Backups.", version=capture_id,
                          left=len(left))
            return
        shutil.rmtree(path, ignore_errors=True)
        self.layout.prune_empty_dirs(path)
        self._save_pin(handle, capture_id)
        self.captures.delete(capture_id)
        handle.record('file.version_gone',
                      f"{display} left Backups: it is in the library now.", version=capture_id)

    @staticmethod
    def _history_lines(items: Sequence[Dict[str, Any]]) -> List[Tuple[Any, ...]]:
        """What `_history` writes for the files of a restore or of an undo."""
        went_to = {os.path.normpath(item['from_path']): item.get('capture_id') for item in items
                   if item['action'] in (KEEP, RETURN) and item['state'] == ITEM_DONE}
        lines = []
        for item in items:
            if item['action'] != PLACE or item['role'] != file_facts.ROLE_VIDEO:
                continue
            data = item.get('data') or {}
            # An undo's line is made from the restore's: it names what it came back for.
            replaced = data.get('because') if 'of' in data else data.get('replaces')
            lines.append((item['to_path'], item['capture_id'], replaced,
                          went_to.get(os.path.normpath(replaced or ''))))
        return lines

    def _history(self, handle, restored: Sequence[Tuple[str, Optional[str], Optional[str],
                                                        Optional[str]]],
                 actor: Actor, summary: str) -> None:
        """The file history: (path, version it came from, file it replaced, where that went)."""
        files = media_files_recorder()
        if files is None or not restored:
            handle.record('file.history', 'No file history line was needed.', records.SKIPPED,
                          'no video file' if files is not None else 'file history is not set up')
            return
        written = 0
        for path, capture_id, replaced, displaced_to in restored:
            try:
                if files.restored(path, actor=actor, backup_capture_id=capture_id,
                                  replaced=replaced, displaced_to=displaced_to,
                                  summary=summary) is not None:
                    written += 1
            except Exception as error:  # noqa: BLE001 - a line, never the restore
                handle.record('file.history', f"Could not write the file history: {error}",
                              records.FAILED, str(error), file=path)
        handle.record('file.history', f"File history updated for {written} video file(s).",
                      files=written)

    @staticmethod
    def _swap_checks(items: Sequence[Dict[str, Any]]):
        targets = {os.path.normpath(item['to_path']) for item in items
                   if item['action'] == PLACE and item.get('to_path')}
        for item in items:
            if item['state'] != ITEM_DONE:
                continue
            there = bool(item.get('to_path')) and os.path.isfile(item['to_path'])
            if item['action'] == PLACE:
                yield item, there, 'the file is not in the library'
            elif item['action'] == RETURN:
                yield item, there, 'the version is not back in Backups'
            elif item['action'] == KEEP:
                yield item, there, 'the swapped-out file is not in Backups'
            if there and item['action'] in (KEEP, RETURN) and \
                    os.path.normpath(item['from_path']) not in targets:
                yield (item, not os.path.lexists(item['from_path']),
                       'the old file is still in the library')

    def _tell_swap(self, action: str, summary: str, handle, label: str, actor: Actor,
                   ok: bool, **detail) -> None:
        try:
            activity(action, summary, target_type='backup_run', target_id=handle.id,
                     target_label=label, detail=dict(detail, backup_run=handle.id),
                     outcome=OUTCOME_OK if ok else OUTCOME_FAILED, actor=actor)
            if handle.kind and (self.store.get(handle.id) or {}).get('state') in S.LIVE_STATES:
                handle.record('finish.told', 'Written to Activity.')
        except Exception as error:  # noqa: BLE001 - a note, never the swap
            logger.warning(f"Could not write the restore to Activity: {error}")

    # --------------------------------------------------------------------- undo

    def undo_state(self, run: Dict[str, Any]) -> Dict[str, Any]:
        """
        Whether a restore can still be undone, and if not, why in one sentence.

        Undo is offered only while the library still holds exactly the file
        the restore put there and the version it swapped out is still in
        Backups. A later sync, an edit or a delete ends the offer.
        """
        options = run.get('options') or {}

        def no(why: str) -> Dict[str, Any]:
            return {'available': False, 'reason': why, 'undone_by': options.get('undone_by')}

        if run.get('kind') != S.RESTORE:
            return no('Only a restore can be undone.')
        if options.get('undone_by'):
            return no('This restore was already undone.')
        if run.get('state') == S.REHEARSED:
            return no('This was only a rehearsal (test mode). Nothing was moved, so there '
                      'is nothing to undo.')
        if run.get('state') != S.COMPLETED:
            return no('This restore did not finish, so there is nothing to undo.')
        items = self.store.items(run['run_id'])
        places = [i for i in items if i['action'] == PLACE and i['state'] == ITEM_DONE]
        keeps = [i for i in items if i['action'] == KEEP and i['state'] == ITEM_DONE]
        if not places:
            return no('This restore moved no file.')
        targets = {os.path.normpath(i['to_path']) for i in places}
        for item in places:
            name = os.path.basename(item['to_path'])
            if not os.path.isfile(item['to_path']):
                return no(f"{name} is no longer in the library.")
            size, mtime = file_facts.stat_facts(item['to_path'])
            if size != item.get('placed_size') or mtime != item.get('placed_mtime'):
                return no(f"{name} has changed since the restore (a later sync or an edit).")
            if os.path.lexists(item['from_path']):
                return no('Its old place in Backups is taken.')
        for item in keeps:
            name = os.path.basename(item['from_path'])
            if not item.get('to_path') or not os.path.isfile(item['to_path']):
                return no('The version the restore swapped out is no longer in Backups.')
            if os.path.lexists(item['from_path']) and \
                    os.path.normpath(item['from_path']) not in targets:
                return no(f"A new file is where {name} used to be.")
        twice = self._back_twice(run, places, keeps)
        if twice:
            return no(twice)
        return {'available': True, 'reason': '', 'undone_by': None,
                'returns': len(places), 'comes_back': len(keeps)}

    def _back_twice(self, run: Dict[str, Any], places: Sequence[Dict[str, Any]],
                    keeps: Sequence[Dict[str, Any]]) -> Optional[str]:
        """
        Why an undo would leave an episode in the library twice, or None.

        The file that comes back may hold more than the file that leaves: a
        double episode swapped out for a single one. If the other episode was
        downloaded again since, under any name, bringing the double back puts
        it there a second time. Every episode of every returning video is
        looked for among the files that stay.
        """
        if run.get('library') == 'movies':
            return None
        leaving = {os.path.normpath(item['to_path']) for item in places}
        back = {os.path.normpath(item['from_path']) for item in keeps}
        for item in keeps:
            name = os.path.basename(item['from_path'])
            if not is_media(name) or (item.get('library') or run.get('library')) == 'movies':
                continue
            season = item.get('season_number')
            if season is None:
                season = run.get('season_number')
            mine = episodes_in_name(name, season)
            if not mine:
                continue
            folder = os.path.dirname(item['from_path'])
            try:
                names = sorted(os.listdir(folder))
            except FileNotFoundError:
                continue                        # the folder is made again by the undo
            except OSError:
                return (f"The folder {name} goes back to cannot be read right now, so it "
                        f"cannot be told what is in it. Try again later.")
            for other in names:
                full = os.path.normpath(os.path.join(folder, other))
                if full in leaving or full in back or not is_media(other):
                    continue
                shared = mine & episodes_in_name(other, season)
                if shared:
                    return (f"{self._episode_words(shared)} is in the library again, as "
                            f"{other}. Undoing would bring back {name}, which holds it "
                            f"too, and it would be there twice.")
        return None

    def undo(self, run_id: str, ignore_playback: bool = False,
             actor: Optional[Actor] = None) -> Tuple[bool, str, Dict[str, Any]]:
        """Swap a restore back: every file returns to where it was before it."""
        restore_run = self.store.get(run_id)
        if not restore_run:
            return False, 'That restore is not in the records.', {}
        actor = actor or current_actor()
        label = restore_run.get('label') or 'a restore'
        state = self.undo_state(restore_run)
        handle = self._open(
            S.UNDO, label, f"Undo asked for the restore of {label}.", actor=actor,
            library=restore_run.get('library'), title=restore_run.get('title'),
            season=restore_run.get('season_number'),
            media_title_id=restore_run.get('media_title_id'), source_ref=run_id,
            parent_run_id=run_id, options={'restore_run': run_id,
                                           'ignore_playback': bool(ignore_playback)})
        payload: Dict[str, Any] = {'run_id': handle.id, 'restore_run': run_id}

        def stop(why: str, run_state: str = S.REFUSED_STATE, **extra):
            self._close(handle, run_state, why)
            return False, why, dict(payload, state=run_state, **extra)

        # ---- identify -------------------------------------------------------
        handle.stage(S.IDENTIFY, S.RUNNING)
        before = self.store.items(run_id)
        planned: List[Dict[str, Any]] = []
        for item in before:
            if item['state'] != ITEM_DONE or item['action'] not in (PLACE, KEEP):
                continue
            shared = {key: item.get(key) for key in (
                'capture_id', 'library', 'library_path', 'title', 'season_number',
                'episode_number', 'role', 'size')}
            planned.append(dict(
                shared, action=RETURN if item['action'] == PLACE else PLACE,
                from_path=item['to_path'], to_path=item['from_path'],
                data=dict(item.get('data') or {}, of=item['id'])))
        # What goes back to Backups first, then what comes back to the library.
        planned.sort(key=lambda line: 0 if line['action'] == RETURN else 1)
        items = handle.plan(planned)
        returns = [i for i in items if i['action'] == RETURN]
        comes_back = [i for i in items if i['action'] == PLACE]
        text = (f"{self._plural(len(returns), 'file')} to return to Backups, "
                f"{self._plural(len(comes_back), 'file')} to bring back to the library.")
        handle.stage(S.IDENTIFY, S.PASSED, text)
        handle.record('identify.files', text, count=len(items),
                      files=[{'file': i.get('library_path'), 'does': i['action']}
                             for i in items][:100])

        # ---- guard ----------------------------------------------------------
        handle.stage(S.GUARD, S.RUNNING)
        if not state['available']:
            handle.record('guard.undo', state['reason'], records.FAILED, state['reason'])
            handle.stage(S.GUARD, S.REFUSED, state['reason'])
            return stop(state['reason'])
        handle.record('guard.undo', 'The library still holds exactly what the restore put there.')
        leaving = [i['from_path'] for i in returns]
        if handle.rehearsal:
            for item in items:
                handle.left(item, 'test mode: rehearsed, not moved')
            handle.record('guard.test_mode', 'Test mode: nothing is moved.', records.SKIPPED,
                          'test mode', planned=len(items))
            message = f"Test mode: rehearsed undoing the restore of {label}; nothing was moved."
            self._close(handle, S.REHEARSED, message)
            return True, message, dict(payload, state=S.REHEARSED, rehearsed=True, dry_run=True)

        # The restore, and every version on both sides of the swap: a delete
        # must not take one while it is being copied.
        claimed = self._claim(
            [run_id, *{item['capture_id'] for item in items if item['capture_id']}], handle.id)
        if claimed:
            handle.stage(S.GUARD, S.REFUSED, claimed)
            return stop(claimed)
        try:
            folders = sorted({os.path.dirname(i['from_path']) for i in returns}
                             | {os.path.dirname(i['to_path']) for i in comes_back})
            busy = self._hold(handle, folders)
            if busy:
                self._unclaim(handle.id)
                handle.stage(S.GUARD, S.REFUSED, busy)
                return stop(busy)
            # Asked again now that nothing else can write here: another restore
            # or a sync may have changed the library since the first answer.
            restore_run = self.store.get(run_id) or restore_run
            state = self.undo_state(restore_run)
            if not state['available']:
                self._unclaim(handle.id)
                handle.record('guard.undo', state['reason'], records.FAILED, state['reason'])
                handle.stage(S.GUARD, S.REFUSED, state['reason'])
                return stop(state['reason'])
            refusal = self._ask_playback(handle, leaving, ignore_playback)
            if refusal is not None:
                self._unclaim(handle.id)
                sentence, streams = refusal
                handle.stage(S.GUARD, S.REFUSED, sentence)
                return stop(sentence, playback='watched', watching=streams)
            same = all(file_facts.same_disk(i['from_path'], i['to_path']) for i in items)
            handle.record(
                'guard.disk',
                'Backups and the library are on one disk: every move is a rename.' if same
                else 'Backups is on another disk: each file is copied, checked, then removed.',
                method='rename' if same else 'copy')
            handle.stage(S.GUARD, S.PASSED, 'Folder locked, nobody watching: safe to swap back.')
            leaving_backups = {item['capture_id']: self.captures.get(item['capture_id'])
                               for item in comes_back if item['capture_id']}
            self.store.merge_options(handle.id, consumed=self._snapshots(
                {key: row for key, row in leaving_backups.items() if row}))
        except Exception as error:  # noqa: BLE001 - nothing has moved yet
            self._unclaim(handle.id)
            return stop(f"The undo could not start: {error}", S.FAILED_STATE)

        def work():
            try:
                with acting_as(actor):
                    return self._swap_back(handle, restore_run, returns, comes_back, actor,
                                           payload)
            except Exception as error:  # noqa: BLE001 - the files have moved by now
                return self._swap_not_written(handle, label, error, payload)
            finally:
                self._unclaim(handle.id)

        if same:
            return work()
        threading.Thread(target=carry(work, job=handle.id), daemon=True,
                         name=f"undo-{handle.id}").start()
        return True, f"Undoing the restore of {label}. Copying between disks takes a while.", \
            dict(payload, state=S.RUNNING_STATE, running=True)

    def _swap_back(self, handle, restore_run: Dict[str, Any], returns: List[Dict[str, Any]],
                   comes_back: List[Dict[str, Any]], actor: Actor,
                   payload: Dict[str, Any]) -> Tuple[bool, str, Dict[str, Any]]:
        label = restore_run.get('label') or 'a restore'
        moved: List[Dict[str, Any]] = []
        snapshots = (restore_run.get('options') or {}).get('consumed') or {}

        def fail(why: str) -> Tuple[bool, str, Dict[str, Any]]:
            text = self._swap_failed(handle, returns + comes_back, moved, snapshots, 'undo', why)
            self._tell_swap('backup.undo', f"Failed to undo the restore of {label}", handle,
                            label, actor, False, error=why)
            return False, text, dict(payload, state=S.FAILED_STATE)

        try:
            handle.stage(S.MOVE, S.RUNNING)
            for item in returns + comes_back:
                try:
                    method = file_facts.move_file(item['from_path'], item['to_path'])
                except OSError as error:
                    handle.failed(item, str(error))
                    handle.record('move.failed',
                                  f"Could not move {os.path.basename(item['from_path'])}: "
                                  f"{error}", records.FAILED, str(error),
                                  file=item.get('library_path'))
                    return fail(f"{os.path.basename(item['from_path'])} could not be moved "
                                f"({error})")
                moved.append(item)
                size, mtime = file_facts.stat_facts(item['to_path'])
                handle.done(item, method=method, placed_size=size, placed_mtime=mtime)
            if returns:
                handle.record('move.kept',
                              f"Returned to Backups: {self._plural(len(returns), 'file')}.",
                              files=[i.get('library_path') for i in returns][:50])
            if comes_back:
                handle.record('move.placed',
                              f"Back in the library: {self._plural(len(comes_back), 'file')}.",
                              files=[i.get('library_path') for i in comes_back][:50])
            handle.stage(S.MOVE, S.PASSED,
                         f"{self._plural(len(returns), 'file')} returned to Backups, "
                         f"{self._plural(len(comes_back), 'file')} back in the library.")
            self.store.merge_options(handle.id, **{ALL_MOVED: True})
        except Exception as error:  # noqa: BLE001 - never leave a half swap behind
            return fail(str(error))

        # ---- file -----------------------------------------------------------
        handle.stage(S.FILE, S.RUNNING)
        problems: List[str] = []
        for capture_id in dict.fromkeys(i['capture_id'] for i in returns):
            problem = self._version_back(handle, capture_id, snapshots.get(capture_id) or {})
            if problem:
                problems.append(problem)
        for capture_id in dict.fromkeys(i['capture_id'] for i in comes_back if i['capture_id']):
            self._refresh_version(capture_id)
            handle.record('file.version_gone',
                          'The version the restore had swapped out is back in the library.',
                          version=capture_id)
        self._history(handle, self._history_lines(returns + comes_back), actor, UNDONE_LINE)
        handle.stage(S.FILE, S.FAILED if problems else S.PASSED,
                     'The swap back is written down.' if not problems else problems[0])

        # ---- verify, finish -------------------------------------------------
        verified = self._verify(handle, self._swap_checks(self.store.items(handle.id)))
        handle.stage(S.FINISH, S.RUNNING)
        handle.record('finish.auto_delete',
                      'Auto-delete is not run: one version went in and one came out.',
                      records.SKIPPED, 'the number of kept versions did not change')
        self._scan_jellyfin(handle, sorted({os.path.dirname(i['from_path']) for i in returns}
                                           | {os.path.dirname(i['to_path']) for i in comes_back}))
        self.store.merge_options(restore_run['run_id'], undone_by=handle.id)
        ok = verified and not problems
        message = (f"Undone: {label} is as it was before the restore." if ok else
                   'Undone, with problems: see this run.')
        self._tell_swap('backup.undo', f"Undid the restore of {label}", handle, label, actor,
                        ok, restore_run=restore_run['run_id'], files=len(returns) + len(comes_back))
        handle.stage(S.FINISH, S.PASSED, 'Done.')
        run = self._close(handle, S.COMPLETED if ok else S.PARTIAL, message,
                          sum(i.get('size') or 0 for i in returns + comes_back))
        self._emit(restore_run['run_id'])
        return True, message, dict(payload, state=run.get('state'))

    def _version_back(self, handle, capture_id: str, snapshot: Dict[str, Any]) -> Optional[str]:
        """
        A version returned to Backups: write it down as it was before the
        restore, with its old date, reason and pin.
        """
        row = dict(snapshot.get('row') or {})
        # A restore of some of its files leaves the version in the list, where
        # it can be pinned or unpinned since. That is newer than the snapshot.
        listed = self.captures.get(capture_id)
        if listed:
            row['pinned'] = listed.get('pinned')
        relative = row.get('capture_path')
        if not relative:
            why = f"Version {capture_id} is back in Backups but its record could not be rebuilt."
            handle.record('file.version', why, records.FAILED, 'no record of the version')
            return why
        try:
            path = self.layout.absolute(relative)
            manifest = snapshot.get('manifest') or {
                'version_id': capture_id, 'kind': row.get('kind'),
                'captured_at': row.get('captured_at'), 'reason': row.get('reason'),
                'origin': row.get('origin'), 'run_id': row.get('run_id'),
                'source_ref': row.get('source_transfer_id'), 'library': row.get('library'),
                'title': row.get('title'), 'season': row.get('season_number'),
                'episode': row.get('episode_number'), 'year': row.get('release_year'),
                'title_ref': self.title_ref(row.get('media_title_id')),
                'files': [{'name': f['relative_path'], 'size': f.get('file_size') or 0,
                           'mtime': f.get('modified_time') or 0,
                           'library': row.get('library'),
                           'library_path': f.get('library_path'), 'role': f.get('role'),
                           'season': f.get('season_number'), 'episode': f.get('episode_number')}
                          for f in snapshot.get('files') or []],
            }
            manifest['pinned'] = 1 if row.get('pinned') else 0
            file_facts.write_manifest(path, manifest)
            record = self.indexer.index_path(
                relative, {key: row.get(key) for key in CARRIED_FIELDS})
        except Exception as error:  # noqa: BLE001 - the files are back; the index is rebuildable
            why = f"Version {capture_id} is back in Backups but could not be indexed: {error}"
            handle.record('file.version', why, records.FAILED, str(error), version=capture_id)
            return why
        if record is None:
            why = f"Version {capture_id} is back in Backups but could not be indexed."
            handle.record('file.version', why, records.FAILED, 'not indexed', version=capture_id)
            return why
        handle.record('file.version',
                      f"{snapshot.get('display') or capture_id} is a kept version again, "
                      f"with its old date" + (' and pin.' if row.get('pinned') else '.'),
                      version=capture_id, captured_at=row.get('captured_at'),
                      reason=row.get('reason'))
        return None
