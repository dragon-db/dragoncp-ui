#!/usr/bin/env python3
"""
Rebuild the index by walking the tree.

The tree is the source of truth, so this needs no transfer record, no prior
index and no luck. That is the whole point: the previous recovery action
reconstructed a transfer id from a folder name and imported the backup with an
empty destination when that failed, which is why webhook-created backups could
be listed and never restored.

Some things are NOT derivable from a path: why a version exists, which run
made it, the exact library path each file had, whether it is pinned. Since
2.4.6 each version folder holds a small manifest with those facts
(`files.py`), written by the Backup Engine, and the index is filled from it.
A version from before that has no manifest: its facts are carried over from
the existing index, and the folder name gives the rest. Losing a pin to a
routine rebuild would quietly re-expose the one copy someone marked as worth
keeping.
"""

import os
import re
import time
from dataclasses import dataclass, field, replace
from typing import Callable, Dict, List, Optional, Set, Tuple

from services.explore.identity import parse_episode_keys

from . import files as file_facts
from .identity import (
    LIBRARIES,
    SlotIdentity,
    is_media,
    parse_capture_id,
    parse_movie_identity,
)
from .layout import (
    EXTRAS_DIR, UNSORTED_DIR, BackupLayout, CaptureLocation, recently_touched,
)


#: The reference a restore writes into the capture id it creates. Everything
#: else puts a transfer id there.
RESTORE_SOURCE_REF = 'restore'
#: The reference a track edit writes (media tools: the original of a file
#: rewritten to drop subtitles, kept before the new one takes its place).
TRACK_EDIT_SOURCE_REF = 'tracks'

#: The reference a delete in Explore's Local view writes (the file manager:
#: what an admin deleted from a library, kept so it can be put back).
FILE_MANAGER_SOURCE_REF = 'fmremove'
#: The reference an Explore repair writes (the copy it removed).
REPAIR_SOURCE_REF = 'repair'
#: The reference "Back up now" writes (a copy an admin asked for).
MANUAL_SOURCE_REF = 'byhand'

DEFAULT_REASON = 'sync_replace'

# What the disk says about one version's folder (`folder_state`).
HOLDS, GONE, UNKNOWN = 'holds', 'gone', 'unknown'
RESTORE_REASON = 'restore_swap'
TRACK_EDIT_REASON = 'track_edit'
FILE_MANAGER_REASON = 'file_manager_delete'
REPAIR_REASON = 'explore_repair'
MANUAL_REASON = 'manual_backup'

#: Facts a manifest-less version keeps from the index across a re-read.
CARRIED_FIELDS = (
    'pinned', 'reason', 'source_transfer_id', 'restored_at', 'restored_by_kind',
    'restored_by_name', 'restored_by_account_id', 'media_title_id', 'run_id',
    'origin', 'swap', 'checked_at',
)


def reason_from(location: CaptureLocation) -> str:
    """
    Why a capture exists, worked out from its folder name.

    Derived from the path rather than remembered in a column, because the tree
    is the source of truth and the database is an index over it — a reason that
    only existed in a row would be invented afresh as "replaced by a sync" every
    time somebody rebuilt.

    That is not hypothetical: the capture a RESTORE creates — the copy of what
    you just replaced, and therefore the one to restore if you want to undo —
    was being labelled as though an ordinary sync had displaced it. The one
    version a person is most likely to go looking for was the one the list
    described wrongly.
    """
    ref = (location.source_ref or '').strip().lower()
    if ref == RESTORE_SOURCE_REF:
        return RESTORE_REASON
    if ref == TRACK_EDIT_SOURCE_REF:
        return TRACK_EDIT_REASON
    if ref == FILE_MANAGER_SOURCE_REF:
        return FILE_MANAGER_REASON
    if ref == REPAIR_SOURCE_REF:
        return REPAIR_REASON
    if ref == MANUAL_SOURCE_REF:
        return MANUAL_REASON
    return DEFAULT_REASON


@dataclass
class RebuildResult:
    indexed: int = 0
    files: int = 0
    total_size: int = 0
    unsorted: int = 0
    removed: int = 0
    #: Capture folders renamed because their name was already in use elsewhere
    #: in the tree. Should be zero on a tree written by the current sorter.
    repaired: int = 0
    errors: List[str] = field(default_factory=list)
    #: Set when nothing was done because the Backups folder holds none of its
    #: folders while the index lists this many versions: an admin has to say
    #: the folder really is empty before the index is emptied to match.
    needs_confirm: int = 0

    def as_dict(self) -> Dict:
        return {
            'needs_confirm': self.needs_confirm,
            'indexed': self.indexed,
            'files': self.files,
            'total_size': self.total_size,
            'unsorted': self.unsorted,
            'removed': self.removed,
            'repaired': self.repaired,
            'errors': self.errors,
        }


class BackupIndexer:
    """Keeps the index in step with the tree."""

    def __init__(self, layout: BackupLayout, capture_model,
                 title_resolver: Optional[Callable[..., Optional[int]]] = None):
        self.layout = layout
        self.captures = capture_model
        #: (library, title folder, manifest's title reference) -> the title
        #: table's id, or None. Set by the Backup Engine; without it a version
        #: is still indexed, only not linked to its title.
        self.title_resolver = title_resolver

    # ---- one capture ------------------------------------------------------

    def index_location(self, location: CaptureLocation,
                       carried: Optional[Dict] = None) -> Optional[Dict]:
        """Index one capture folder. Returns the record written, or None."""
        manifest = file_facts.read_manifest(location.path) or {}
        files, readable = self._read_files(location, manifest)
        if not files or not readable:
            # A folder that was only partly read is not written down: the row
            # would list fewer files than the version holds, and everything
            # that judges the version (the restore link, "same as the library
            # file", a delete) would judge the short list. Whatever row it has
            # stays as it is until the folder can be read in full.
            return None

        carried = carried or {}
        # A pin is the admin's word, and the index hears it first; the
        # manifest is only asked when the index has never seen this version.
        pinned = carried['pinned'] if 'pinned' in carried else manifest.get('pinned', 0)
        # The facts carried in were read when the walk began. A pin set since
        # then is in the row right now, and it wins.
        current = self.captures.get(location.capture_id)
        if current is not None:
            pinned = current.get('pinned')
        record = {
            'capture_id': location.capture_id,
            'library': location.library or None,
            'title': location.title or None,
            'season_number': location.season,
            'episode_number': location.episode,
            'release_year': None,
            'slot_key': None,
            'capture_path': location.relative_path,
            'captured_at': location.captured_at.isoformat(
                timespec='microseconds').replace('+00:00', 'Z'),
            'source_transfer_id': manifest.get('source_ref') or carried.get('source_transfer_id'),
            'source_ref': location.source_ref,
            'reason': manifest.get('reason') or carried.get('reason') or reason_from(location),
            'kind': location.kind,
            'file_count': len(files),
            'total_size': sum(f['file_size'] for f in files),
            'pinned': 1 if pinned else 0,
            'status': 'present',
            'restored_at': carried.get('restored_at'),
            # Carried with the timestamp, not separately: a rebuild that
            # kept 'when' but dropped 'who' would leave the version list
            # saying it was restored by nobody.
            'restored_by_kind': carried.get('restored_by_kind'),
            'restored_by_name': carried.get('restored_by_name'),
            'restored_by_account_id': carried.get('restored_by_account_id'),
            'run_id': manifest.get('run_id') or carried.get('run_id'),
            'origin': manifest.get('origin') or carried.get('origin'),
            'swap': manifest.get('swap') or carried.get('swap'),
            'checked_at': carried.get('checked_at'),
            'media_title_id': self._title_id(location, manifest, carried),
        }

        slot_keys: List[str] = []
        if location.kind == 'slot':
            identity = self._identity_for(location, files)
            record['slot_key'] = identity.slot_key
            record['release_year'] = identity.year
            slot_keys = list(identity.all_slot_keys)

        self.captures.upsert(record, files, slot_keys)
        return record

    def _title_id(self, location: CaptureLocation, manifest: Dict,
                  carried: Dict) -> Optional[int]:
        """Which row of the title table this version belongs to, if known."""
        if self.title_resolver is not None and location.library and location.title:
            try:
                found = self.title_resolver(location.library, location.title,
                                            manifest.get('title_ref'))
            except Exception:  # noqa: BLE001 - a link, never the reason indexing fails
                found = None
            if found is not None:
                return found
        return carried.get('media_title_id')

    def _identity_for(self, location: CaptureLocation, files: List[Dict]) -> SlotIdentity:
        """
        Rebuild the slot identity, including any extra episodes.

        The path gives one episode. A double-episode file gives two, and the
        second is only visible in the filename — so the names inside the
        capture are parsed as well, and the capture ends up reachable from both
        slots rather than only the one it is filed under.
        """
        if location.library == 'movies':
            title, year = parse_movie_identity(location.title)
            return SlotIdentity(library='movies', title=location.title, year=year)

        keys = []
        for entry in files:
            if not entry['is_media']:
                continue
            filename = os.path.basename(entry['relative_path'])
            keys.extend(parse_episode_keys(filename, location.season))

        # Deduplicate while keeping the path's own episode first, so the
        # capture's primary slot always matches the folder it lives in.
        ordered = []
        for key in keys:
            if key not in ordered:
                ordered.append(key)
        ordered.sort(key=lambda k: (k.season != location.season, k.episode != location.episode))

        return SlotIdentity(
            library=location.library,
            title=location.title,
            season=location.season,
            episode=location.episode,
            keys=tuple(ordered),
        )

    def _read_files(self, location: CaptureLocation,
                    manifest: Optional[Dict] = None) -> Tuple[List[Dict], bool]:
        """
        The files in a version folder, each with what the manifest says it is,
        and whether the whole folder could be read.

        The disk decides WHICH files there are; the manifest only describes
        them. A file the manifest does not list is still indexed, and a line
        for a file that is gone is ignored.
        """
        described = {entry.get('name'): entry
                     for entry in (manifest or {}).get('files') or []
                     if isinstance(entry, dict)}
        previous = self._previous_files(location.capture_id)
        files: List[Dict] = []
        on_disk, readable = file_facts.read_version(location.path)
        for relative, full in on_disk:
            size, mtime = file_facts.stat_facts(full)
            filename = os.path.basename(relative)
            facts = described.get(relative) or {}
            before = previous.get(relative) or {}
            files.append({
                'relative_path': relative,
                # The absolute path it had, when the index already knew it.
                # New versions carry `library_path` instead, which stays right
                # when a library folder is moved.
                'original_path': before.get('original_path') or '',
                'file_size': size,
                'modified_time': mtime,
                'is_media': is_media(filename),
                'library_path': facts.get('library_path') or before.get('library_path'),
                # Where that path came from. The manifest's word wins; a path
                # the manifest holds without saying is one the engine wrote
                # down as it kept the file.
                'path_source': (facts.get('path_source')
                                or ('recorded' if facts.get('library_path') else None)
                                or before.get('path_source')),
                # A link into this database's media file index, and the
                # fingerprint: both stay valid only while the file itself is
                # unchanged.
                'media_file_id': before.get('media_file_id'),
                'quick_hash': (before.get('quick_hash')
                               if (before.get('file_size'), before.get('modified_time'))
                               == (size, mtime) else None),
                'role': facts.get('role') or before.get('role') or file_facts.role_of(filename),
                'season_number': (facts['season'] if 'season' in facts
                                  else before.get('season_number', location.season)),
                'episode_number': (facts['episode'] if 'episode' in facts
                                   else before.get('episode_number', location.episode)),
            })
        return files, readable

    def _previous_files(self, capture_id: str) -> Dict[str, Dict]:
        """What the index already holds for a version's files, by name."""
        try:
            return {row['relative_path']: row for row in self.captures.files(capture_id)}
        except Exception:  # noqa: BLE001 - a missing table or row is simply nothing
            return {}

    def location_for(self, relative_path: str) -> Optional[CaptureLocation]:
        """
        Describe one version folder from its path alone, without walking the tree.

            movies/<title>/<id>
            shows/<title>/<season folder>/S01E02/<id>
            shows/<title>/_extras/<id>
            _unsorted/<id>

        None when the path is not a version folder.
        """
        parts = [p for p in (relative_path or '').replace('\\', '/').split('/') if p]
        if len(parts) < 2:
            return None
        parsed = parse_capture_id(parts[-1])
        if not parsed:
            return None
        captured_at, source_ref = parsed
        try:
            path = self.layout.absolute('/'.join(parts))
        except Exception:  # noqa: BLE001 - outside the Backups folder
            return None

        def found(library, title, season, episode, kind):
            return CaptureLocation(
                capture_id=parts[-1], captured_at=captured_at, source_ref=source_ref,
                library=library, title=title, season=season, episode=episode,
                path=path, relative_path='/'.join(parts), kind=kind)

        if parts[0] == UNSORTED_DIR and len(parts) == 2:
            return found('', '', None, None, 'unsorted')
        if parts[0] not in LIBRARIES:
            return None
        if len(parts) == 4 and parts[2] == EXTRAS_DIR:
            return found(parts[0], parts[1], None, None, 'extras')
        if parts[0] == 'movies' and len(parts) == 3:
            return found('movies', parts[1], None, None, 'slot')
        if len(parts) == 5:
            match = re.match(r'^S(\d{2,4})E(\d{2,4})$', parts[3])
            if match:
                return found(parts[0], parts[1], int(match.group(1)), int(match.group(2)), 'slot')
        return None

    def index_path(self, relative_path: str, carried: Optional[Dict] = None) -> Optional[Dict]:
        """Index the one version at this path. Reads one folder, not the tree."""
        location = self.location_for(relative_path)
        if location is None or not os.path.isdir(location.path):
            return None
        return self.index_location(location, carried)

    # ---- the whole tree ---------------------------------------------------

    def rebuild(self, repair: bool = True, accept_empty: bool = False) -> RebuildResult:
        """
        Regenerate the entire index from disk.

        Safe to run at any time and idempotent — running it twice leaves the
        same index. It deletes no media and moves nothing, with one exception:
        a capture folder whose name is already in use elsewhere in the tree is
        renamed, because the name is the capture's identity and two folders
        sharing one means only one of them can be indexed. See `_make_unique`.

        `repair=False` never renames: the second folder is reported and left
        as it is. That is what test mode uses, because the beta shares this
        folder with the live server and must change nothing in it.

        A Backups folder that cannot be read is not an empty one. When the
        folder is missing, the index is left exactly as it is, so a disk that
        is offline for a moment does not cost every pin and every reason. The
        same goes for a folder that is there but holds none of its own folders
        while versions are listed: that is what an empty mount point looks
        like. Only `accept_empty`, which an admin gives after being told so,
        empties the index to match it.
        """
        result = RebuildResult()
        base = self.layout.base_or_none()
        if not base or not os.path.isdir(base):
            result.errors.append(
                'The Backups folder cannot be read right now, so the index was left '
                'as it is.')
            return result

        listed = {row['capture_id']: row.get('capture_path')
                  for row in self.captures.recent(limit=1_000_000)}
        if listed and not accept_empty and not any(
                os.path.isdir(os.path.join(base, name)) for name in (*LIBRARIES, UNSORTED_DIR)):
            result.needs_confirm = len(listed)
            result.errors.append(
                f"The Backups folder holds none of its folders, but {len(listed)} kept "
                f"version(s) are listed. Its disk is probably not mounted, so the index "
                f"was left as it is.")
            return result

        carried = self._carry_forward()
        seen = set()
        claimed: Set[str] = set()
        #: Captures whose folder is on disk but which could not be read this
        #: time round. Their rows are left alone rather than deleted — a
        #: transient read error must not cost someone their pin.
        kept: Set[str] = set()

        # When two folders carry one id, the one the index lists is read
        # first: it is the version the pin, the reason and the restore history
        # were written for. The other is renamed, or reported.
        locations = sorted(self.layout.scan(), key=lambda found: (
            listed.get(found.capture_id) != found.relative_path))
        for location in locations:
            if location.capture_id in claimed:
                if not repair:
                    result.errors.append(
                        f"{location.relative_path}: shares a backup id with another "
                        'folder. It was left as it is and is not listed.')
                    continue
                repaired = self._make_unique(location, claimed, result)
                if repaired is None:
                    kept.add(location.capture_id)
                    continue
                location = repaired
            claimed.add(location.capture_id)

            try:
                record = self.index_location(location, carried.get(location.capture_id))
            except Exception as error:  # noqa: BLE001 - one bad folder must not stop the scan
                result.errors.append(f"{location.relative_path}: {error}")
                kept.add(location.capture_id)
                continue
            if not record:
                # The folder is there but holds no files, so there is nothing to
                # restore from it. Its row goes, like any other capture whose
                # files are gone.
                continue
            seen.add(location.capture_id)
            result.indexed += 1
            result.files += record['file_count']
            result.total_size += record['total_size']
            if location.kind == 'unsorted':
                result.unsorted += 1

        # Anything indexed but no longer on disk is gone; the index must say so
        # rather than offering a restore that would fail at the first read.
        # Anything merely unreadable this time keeps its row and its metadata.
        for capture_id in set(carried) - seen - kept:
            row = self.captures.get(capture_id)
            if row is not None and not self.folder_is_gone(row.get('capture_path'),
                                                           empty_base_ok=True):
                # The walk did not see it, but it is there: a folder above it
                # could not be read, or it was filed while the walk ran. Its
                # row, with its pin and its reason, stays.
                result.errors.append(
                    f"{row.get('capture_path')}: could not be read this time, so its "
                    'entry was left as it is.')
                continue
            if self.captures.delete(capture_id):
                result.removed += 1

        return result

    def folder_is_gone(self, capture_path: Optional[str], settle_seconds: float = 0,
                       empty_base_ok: bool = False) -> bool:
        """Whether a version's files are really gone from the Backups folder."""
        return self.folder_state(capture_path, settle_seconds, empty_base_ok) == GONE

    def folder_state(self, capture_path: Optional[str], settle_seconds: float = 0,
                     empty_base_ok: bool = False) -> str:
        """
        What the disk says about one version's folder: `HOLDS` (it has files),
        `GONE` (it is absent, or it can be read and holds no file), or
        `UNKNOWN` (it could not be judged).

        "The walk did not find it" is not enough to drop an index entry or to
        count a version out. A folder that cannot be read, a folder above it
        that cannot be read or entered, and a disk error all look like "not
        there" to a plain existence test. Here a folder is gone only when the
        folder above it could be listed and does not name it, and empty only
        when every folder inside it could be listed.

        `settle_seconds` leaves an empty folder as `UNKNOWN` while it is that
        fresh: a restore in flight has moved the files out and may yet move
        them back.
        """
        try:
            path = self.layout.absolute(capture_path or '')
            base = self.layout.base(for_writing=False)
        except Exception:  # noqa: BLE001 - no Backups folder, or a path outside it
            return UNKNOWN
        try:
            found = os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            found = None
        except OSError:
            return UNKNOWN                  # a disk error is not an answer
        if found is not None:
            if not os.path.isdir(path) or os.path.islink(path):
                return UNKNOWN
            files, readable = file_facts.read_version(path)
            if not readable:
                # Even when some names turned up: a version that is half read
                # is not known to hold what the index says it holds.
                return UNKNOWN
            if files:
                return HOLDS
            if time.time() - found.st_mtime < settle_seconds:
                return UNKNOWN
            return GONE
        if not os.path.isdir(base):
            return UNKNOWN                  # the Backups folder is missing: offline
        if not empty_base_ok and not any(
                os.path.isdir(os.path.join(base, name)) for name in (*LIBRARIES, UNSORTED_DIR)):
            # None of the folders that hold versions is there. That is what a
            # disk that is not mounted looks like: an empty mount point. Only
            # "Rebuild index", which an admin presses knowingly, believes it.
            return UNKNOWN
        # Climb to the first folder above it that exists. It must list its
        # names, and the next step down must not be among them: a name that is
        # listed but cannot be looked at is there, not gone.
        child, parent = path, os.path.dirname(path)
        while True:
            try:
                os.lstat(parent)
                break
            except (FileNotFoundError, NotADirectoryError):
                if os.path.dirname(parent) == parent:
                    return UNKNOWN
                child, parent = parent, os.path.dirname(parent)
            except OSError:
                return UNKNOWN
        try:
            names = os.listdir(parent)
        except OSError:
            return UNKNOWN
        if os.path.basename(child) in names:
            return UNKNOWN
        return GONE

    def _make_unique(self, location: CaptureLocation, claimed: Set[str],
                     result: RebuildResult) -> Optional[CaptureLocation]:
        """
        Rename a capture folder whose name is already in use elsewhere.

        The folder name IS the capture's identity in the index, so two folders
        sharing one means the second's row replaces the first's and one of them
        becomes unlistable and unrestorable while its files sit on disk. An
        earlier sorter minted one id per transfer and reused it for every
        episode it displaced, so such pairs exist on disks written before that
        was fixed.

        Renaming inside the backup disk is instant and loses nothing, so the
        tree's invariant is repaired rather than reported and left broken. A
        rename that fails is reported and the folder left alone — never
        indexed over the top of the other one.

        A folder something wrote to in the last few minutes is left alone too.
        The backup disk can be shared by another instance whose transfers this
        one cannot see, and renaming a folder mid-write would strand whatever
        was still arriving. Same rule the migration applies, for the same
        reason.
        """
        if recently_touched(location.path):
            result.errors.append(
                f"{location.relative_path}: shares a backup id with another folder, "
                'but something wrote to it in the last few minutes, so it was left '
                'alone. Run this again once the disk is idle.'
            )
            return None

        parent = os.path.dirname(location.path)

        # Strip any existing "__2" disambiguator so repeated repairs do not
        # stack suffix upon suffix.
        parts = location.capture_id.split('__')
        stem = '__'.join(parts[:2]) if len(parts) > 2 else location.capture_id

        suffix = 1
        candidate = stem
        while candidate in claimed or os.path.exists(os.path.join(parent, candidate)):
            suffix += 1
            candidate = f"{stem}__{suffix}"

        target = os.path.join(parent, candidate)
        try:
            os.rename(location.path, target)
        except OSError as error:
            result.errors.append(
                f"{location.relative_path}: shares a backup id with another folder "
                f"and could not be renamed ({error}), so it was not indexed"
            )
            return None

        result.repaired += 1
        return replace(
            location,
            capture_id=candidate,
            path=target,
            relative_path=self.layout.relative(target),
        )

    def _carry_forward(self) -> Dict[str, Dict]:
        """Facts the path cannot hold, keyed by capture id."""
        carried: Dict[str, Dict] = {}
        for row in self.captures.recent(limit=1_000_000):
            carried[row['capture_id']] = {key: row.get(key) for key in CARRIED_FIELDS}
        return carried

    def reindex_capture(self, capture_id: str) -> Optional[Dict]:
        """
        Re-read one capture from disk. Used after files change underneath it.

        Goes straight to the folder the index names. Until 2.4.6 this walked
        the whole Backups folder to find one version, on every single keep.
        """
        existing = self.captures.get(capture_id) or {}
        carried = {key: existing.get(key) for key in CARRIED_FIELDS} if existing else None
        if existing.get('capture_path'):
            record = self.index_path(existing['capture_path'], carried)
            if record is not None:
                return record
        for location in self.layout.scan():
            if location.capture_id == capture_id:
                return self.index_location(location, carried)
        return None
