#!/usr/bin/env python3
"""
rsync's flat staging output -> the identity tree.

rsync writes displaced files at their destination-relative path into one
staging folder per transfer. That is the shape rsync gives us and it is not
worth fighting; this runs afterwards and files each one under the slot it
belongs to.

Three properties make this safe enough to run unattended after every transfer:

  * it only ever touches files that are ALREADY out of the library, so a
    failure here cannot damage media,
  * it is a rename within one filesystem, instant regardless of file size:
    the staging folder and the tree are both inside the Backups folder,
    whichever disk the library is on,
  * it is idempotent. If it dies part-way the staging folder still holds
    whatever is left, and the next run finishes the job.

Anything it cannot identify goes to `_unsorted/` with its original relative
path rather than being dropped or guessed at.
"""

import logging
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Set, Tuple

from security import PathTraversalError
from services import records, transfer_resume

from . import files as file_facts
from .identity import (
    SlotIdentity,
    is_media,
    library_for_media_type,
    new_capture_id,
    parse_capture_id,
)
from .layout import BackupLayout, BackupPathNotConfigured, utc_now

logger = logging.getLogger(__name__)

# Files rsync leaves behind that are not displaced media.
_FRAGMENT_DIRS = transfer_resume.FRAGMENT_DIRS


@dataclass
class SortedCapture:
    """One capture the sorter produced, ready to be indexed."""
    capture_id: str
    identity: Optional[SlotIdentity]
    kind: str                       # 'slot' | 'extras' | 'unsorted'
    library: str
    title: str
    path: str
    captured_at: datetime
    source_transfer_id: str
    reason: str
    files: List[Dict] = field(default_factory=list)
    #: Which run made it and which part of DragonCP asked (the Backup Engine).
    run_id: Optional[str] = None
    origin: Optional[str] = None
    #: For a file a restore swapped out: which version took its place.
    swap: Optional[Dict] = None
    pinned: bool = False

    @property
    def total_size(self) -> int:
        return sum(f.get('file_size', 0) for f in self.files)


@dataclass
class SortResult:
    captures: List[SortedCapture] = field(default_factory=list)
    unsorted_count: int = 0
    skipped: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    #: Files that could not be moved into the tree: {'source', 'error'}. They
    #: are still where they were.
    unmoved: List[Dict] = field(default_factory=list)

    @property
    def total_size(self) -> int:
        return sum(c.total_size for c in self.captures)


class BackupSorter:
    """Turns one transfer's staging folder into captures in the tree."""

    def __init__(self, config, layout: Optional[BackupLayout] = None):
        self.config = config
        self.layout = layout or BackupLayout(config)

    # ---- entry point ------------------------------------------------------

    def sort_transfer(self, transfer: Dict, reason: str = 'sync_replace',
                      moment: Optional[datetime] = None,
                      keep_fragments: bool = False,
                      context: Optional[Dict] = None,
                      keep_unfinished: bool = False) -> SortResult:
        """
        Sort everything a transfer displaced.

        `transfer` needs `transfer_id`, `media_type` and `dest_path`. The
        destination is what turns a staging-relative path back into a
        library-relative one, which is what identity is derived from.

        `keep_fragments` leaves the half-copied pieces (and so the staging
        folder) in place: the copy failed or was cancelled, and a retry
        continues from them.

        `context` is what the Backup Engine knows and the path does not: the
        run (`run_id`) and which part of DragonCP asked (`origin`). It goes
        into each version's manifest.

        `keep_unfinished` leaves the folder standing while it holds a file
        DragonCP was cut off in the middle of writing.
        """
        result = SortResult()
        transfer_id = transfer.get('transfer_id') or ''
        if not transfer_id:
            result.errors.append('Transfer has no id; nothing sorted')
            return result

        try:
            staging = self.layout.staging_dir(transfer_id)
        except BackupPathNotConfigured as error:
            result.errors.append(str(error))
            return result

        if not os.path.isdir(staging):
            return result

        library = library_for_media_type(transfer.get('media_type'))
        dest_path = transfer.get('dest_path') or ''
        dest_relative = self._destination_relative(library, dest_path)

        entries = self._entries(staging, library, dest_relative, dest_path)
        filed = self.file_entries(entries, transfer_id, reason, library=library,
                                  moment=moment, context=context)
        result.captures = filed.captures
        result.unsorted_count = filed.unsorted_count
        result.errors.extend(filed.errors)
        result.unmoved = filed.unmoved

        self._cleanup_staging(staging, result, keep_fragments, keep_unfinished)
        return result

    def file_entries(self, entries: List[Dict], source_ref: str, reason: str,
                     library: Optional[str] = None,
                     moment: Optional[datetime] = None,
                     context: Optional[Dict] = None) -> SortResult:
        """
        Put files into the tree as versions, grouped by the media they belong to.

        The one way a file enters the tree, whoever is asking. Each entry is a
        file that already has to leave where it is:

            source        where it is right now (absolute)
            library       movies | shows | anime, or '' when unknown
            library_path  the path it has (or had) inside that library
            keep_as       the path to keep it under when nothing can place it

        Files of one movie or one episode land in one version folder. A file
        that belongs to a title but to no episode goes to that title's extras.
        A file nothing can place goes to Unidentified, never dropped.

        One call can make many versions. They share a base id because they
        share a cause, and each gets its own, because the id is what the index
        keys on.
        """
        result = SortResult()
        context = context or {}
        capture_id = str(new_capture_id(source_ref, moment))
        taken: Set[str] = set()

        groups: Dict[SlotIdentity, List[Dict]] = {}
        extras: Dict[Tuple[str, str], List[Dict]] = {}
        unknown: List[Dict] = []
        for entry in entries:
            entry = self._complete(entry, library)
            identity = entry.get('identity')
            if identity is not None and identity.slot is not None:
                groups.setdefault(identity.slot, []).append(entry)
            elif identity is not None and identity.title and identity.level in (
                    file_facts.LEVEL_SEASON, file_facts.LEVEL_TITLE):
                extras.setdefault((identity.library, identity.title), []).append(entry)
            else:
                unknown.append(entry)

        def made(capture: Optional[SortedCapture]) -> None:
            if capture is None:
                return
            capture.run_id = context.get('run_id')
            capture.origin = context.get('origin')
            capture.swap = context.get('swap')
            capture.pinned = bool(context.get('pinned'))
            self._write_manifest(capture, context)
            result.captures.append(capture)
            if capture.kind == 'unsorted':
                result.unsorted_count += len(capture.files)

        for identity, members in groups.items():
            made(self._write_group(identity, members, capture_id, source_ref, reason,
                                   taken, result))
        for (extras_library, title), members in extras.items():
            made(self._write_extras(extras_library, title, members, capture_id,
                                    source_ref, reason, taken, result))
        if unknown:
            made(self._write_unsorted(unknown, capture_id, source_ref, reason,
                                      library, taken, result))
        return result

    @staticmethod
    def _complete(entry: Dict, library: Optional[str]) -> Dict:
        """Fill in what an entry does not carry: its identity, size and names."""
        entry = dict(entry)
        entry.setdefault('library', library or '')
        # A name that is not valid UTF-8 is kept under its readable form: the
        # index and the manifest are text, and the name they hold has to be
        # the name in Backups. `source` stays exactly what is on disk.
        for key in ('library_path', 'filename', 'keep_as', 'original_path'):
            if key in entry:
                entry[key] = records.readable(entry[key])
        library_path = entry.get('library_path') or ''
        if 'identity' not in entry:
            entry['identity'] = (file_facts.describe(entry['library'], library_path)
                                 if entry['library'] and library_path else None)
        entry.setdefault('filename', records.readable(
            os.path.basename(library_path or entry['source'])))
        entry.setdefault('keep_as', library_path or entry['filename'])
        if 'file_size' not in entry:
            entry['file_size'], entry['modified_time'] = file_facts.stat_facts(entry['source'])
        entry.setdefault('is_media', is_media(entry['filename']))
        entry.setdefault('original_path', '')
        return entry

    def _write_manifest(self, capture: SortedCapture, context: Dict) -> None:
        """
        Write down, inside the version, what each file is and where it came from.

        A version without a manifest is still a version: the folder it sits in
        names its library, title, season and episode. The manifest adds what a
        folder name cannot hold. Failing to write it never loses a file.
        """
        identity = capture.identity
        manifest = {
            'version_id': capture.capture_id,
            'kind': capture.kind,
            # Always with decimals: these are sorted as text, and "05Z" comes after
            # "05.400Z".
            'captured_at': capture.captured_at.isoformat(
                timespec='microseconds').replace('+00:00', 'Z'),
            'reason': capture.reason,
            'origin': capture.origin,
            'run_id': capture.run_id,
            'source_ref': capture.source_transfer_id,
            'library': capture.library or None,
            'title': capture.title or None,
            'season': identity.season if identity else None,
            'episode': identity.episode if identity else None,
            'year': identity.year if identity else None,
            'title_ref': context.get('title_ref'),
            'files': [file_facts.manifest_file_entry(
                kept['relative_path'], kept.get('identity'),
                kept.get('file_size', 0), kept.get('modified_time', 0))
                for kept in capture.files],
        }
        for key in ('swap', 'pinned', 'actor'):
            if context.get(key) is not None:
                manifest[key] = context[key]
        try:
            file_facts.write_manifest(capture.path, manifest)
        except OSError as error:
            logger.warning(f"Could not write the manifest of {capture.capture_id}: {error}")

    # ---- grouping ---------------------------------------------------------

    def _destination_relative(self, library: Optional[str], dest_path: str) -> Optional[str]:
        """
        Where the transfer's destination sits inside its library root.

        A season transfer lands on "<base>/Example Show/Season 01" and a series
        transfer on "<base>/Example Show". Prefixing this onto each staging
        path reconstructs the library-relative path the file used to have,
        which is what identity needs. Without it a season transfer's files look
        like bare filenames with no series attached.

        '' means the destination IS the library folder. None means it is not
        inside the library at all (or nothing says where it is), and then no
        file is given a place in that library: a restore would put it
        somewhere it never was.
        """
        if not library or not dest_path:
            return None
        # One lookup, and an unknown library is answered rather than raised.
        # Two chained subscripts meant anything outside the three libraries
        # aborted the whole sort with a KeyError, which for displaced media is
        # the worst possible way to fail.
        key = {
            'movies': 'MOVIE_DEST_PATH',
            'shows': 'TVSHOW_DEST_PATH',
            'anime': 'ANIME_DEST_PATH',
        }.get(library)
        base = self.config.get(key) if key else ''
        if not base:
            return None
        try:
            relative = os.path.relpath(os.path.realpath(dest_path), os.path.realpath(base))
        except ValueError:
            return None
        if relative == '.':
            return ''
        # Only the segment "..": a title may begin with dots of its own.
        if relative == '..' or relative.startswith('..' + os.sep):
            return None
        return relative.replace(os.sep, '/')

    def _entries(self, staging: str, library: Optional[str], dest_relative: Optional[str],
                 dest_path: str) -> List[Dict]:
        """
        Every displaced file in a staging folder, with the library path it had.

        Sidecars are identified the same way media files are: a subtitle named
        "Example Show - S01E01 - Title.srt" carries the same episode code as the
        video, so it lands in the same version without any pairing heuristics.
        """
        entries: List[Dict] = []
        for root, dirs, filenames in os.walk(staging):
            # rsync's partial directory, and the folder a resume starts from,
            # hold in-flight fragments of files that are still arriving, not
            # displaced copies. Indexing them as backups was listing
            # half-downloads as recoverable media.
            dirs[:] = [d for d in dirs if d not in _FRAGMENT_DIRS]

            for filename in filenames:
                full = os.path.join(root, filename)
                if os.path.islink(full) or file_facts.is_unfinished(filename):
                    continue
                staging_relative = os.path.relpath(full, staging).replace(os.sep, '/')
                entry = self._describe(full, staging_relative, dest_path)
                entry['library'] = library or ''
                # No place inside the library is claimed for a file that was
                # never in it.
                entry['library_path'] = '' if (not library or dest_relative is None) else (
                    f"{dest_relative}/{staging_relative}" if dest_relative
                    else staging_relative)
                entry['keep_as'] = staging_relative
                entries.append(entry)
        return entries

    @staticmethod
    def _describe(full_path: str, staging_relative: str, dest_path: str) -> Dict:
        try:
            stat = os.stat(full_path)
            size, mtime = stat.st_size, int(stat.st_mtime)
        except OSError:
            size, mtime = 0, 0
        return {
            'source': full_path,
            'staging_relative': staging_relative,
            'filename': os.path.basename(staging_relative),
            'original_path': (
                os.path.join(dest_path, staging_relative).replace(os.sep, '/')
                if dest_path else ''
            ),
            'file_size': size,
            'modified_time': mtime,
            'is_media': is_media(os.path.basename(staging_relative)),
        }

    # ---- writing ----------------------------------------------------------

    def _write_group(self, identity: SlotIdentity, entries: List[Dict],
                     capture_id: str, transfer_id: str, reason: str,
                     taken: Set[str], result: SortResult) -> Optional[SortedCapture]:
        try:
            parent = self.layout.slot_dir(identity)
        except (ValueError, OSError, PathTraversalError) as error:
            # Cannot place it — treat as unsorted rather than losing it.
            logger.warning(f"Backup sorter could not place {identity.display}: {error}")
            return self._write_unsorted(
                entries, capture_id, transfer_id, reason, identity.library, taken, result,
            )

        os.makedirs(parent, exist_ok=True)
        capture_path, actual_id = self.layout.unique_capture_dir(parent, capture_id, taken)
        moved = self._move_all(entries, capture_path, True, result)
        if not moved:
            return None

        return SortedCapture(
            capture_id=actual_id,
            identity=identity,
            kind='slot',
            library=identity.library,
            title=identity.title,
            path=capture_path,
            captured_at=self._captured_at(actual_id),
            source_transfer_id=transfer_id,
            reason=reason,
            files=moved,
        )

    def _write_extras(self, library: str, title: str, entries: List[Dict],
                      capture_id: str, transfer_id: str, reason: str,
                      taken: Set[str], result: SortResult) -> Optional[SortedCapture]:
        try:
            parent = os.path.dirname(self.layout.extras_dir(library, title, capture_id))
        except (OSError, ValueError, PathTraversalError) as error:
            logger.warning(f"Backup sorter could not place extras for {title}: {error}")
            return self._write_unsorted(
                entries, capture_id, transfer_id, reason, library, taken, result,
            )

        os.makedirs(parent, exist_ok=True)
        capture_path, actual_id = self.layout.unique_capture_dir(parent, capture_id, taken)
        moved = self._move_all(entries, capture_path, False, result)
        if not moved:
            return None

        return SortedCapture(
            capture_id=actual_id,
            identity=None,
            kind='extras',
            library=library,
            title=title,
            path=capture_path,
            captured_at=self._captured_at(actual_id),
            source_transfer_id=transfer_id,
            reason=reason,
            files=moved,
        )

    def _write_unsorted(self, entries: List[Dict], capture_id: str, transfer_id: str,
                        reason: str, library: Optional[str],
                        taken: Set[str], result: SortResult) -> Optional[SortedCapture]:
        try:
            parent = self.layout.unsorted_root()
        except (OSError, ValueError, PathTraversalError) as error:
            logger.warning(f"Backup sorter could not write the unsorted bucket: {error}")
            result.unmoved.extend({'source': e['source'], 'error': str(error)} for e in entries)
            return None

        os.makedirs(parent, exist_ok=True)
        capture_path, actual_id = self.layout.unique_capture_dir(parent, capture_id, taken)
        # Unsorted files keep their original relative path, so they are
        # recoverable by hand and can be re-sorted once the parser improves.
        moved = self._move_all(entries, capture_path, False, result)
        if not moved:
            return None

        return SortedCapture(
            capture_id=actual_id,
            identity=None,
            kind='unsorted',
            library=library or '',
            title='',
            path=capture_path,
            captured_at=self._captured_at(actual_id),
            source_transfer_id=transfer_id,
            reason=reason,
            files=moved,
        )

    def _move_all(self, entries: List[Dict], capture_path: str,
                  flatten: bool, result: SortResult) -> List[Dict]:
        """
        Move files into a capture folder.

        `flatten` puts every file directly in the capture (a slot's files all
        belong to one episode, so their directory nesting carries no
        information). Extras and the unsorted bucket keep nesting, because
        there the path is the only clue left about what the file was.

        A file that cannot be moved stays where it was and is listed in
        `result.unmoved`; the rest still move.
        """
        moved: List[Dict] = []
        for entry in entries:
            relative = entry['filename'] if flatten else entry['keep_as']
            target = os.path.join(capture_path, relative)
            try:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                if os.path.exists(target):
                    target = self._deduplicate(target)
                    relative = os.path.relpath(target, capture_path).replace(os.sep, '/')
                # A rename when both are on one disk, a checked copy otherwise.
                method = file_facts.move_file(entry['source'], target)
            except OSError as error:
                logger.warning(records.readable(
                    f"Backup sorter could not move {entry['source']}: {error}"))
                result.unmoved.append({'source': entry['source'], 'error': str(error)})
                continue
            identity = entry.get('identity')
            moved.append({
                'relative_path': relative.replace(os.sep, '/'),
                'original_path': entry['original_path'],
                'file_size': entry['file_size'],
                'modified_time': entry['modified_time'],
                'is_media': entry['is_media'],
                'library_path': entry.get('library_path') or '',
                'role': identity.role if identity else file_facts.role_of(entry['filename']),
                'season_number': identity.season if identity else None,
                'episode_number': identity.episode if identity else None,
                'identity': identity,
                'source': entry['source'],
                'kept_at': target,
                'method': method,
            })
        if not moved and os.path.isdir(capture_path):
            try:
                os.rmdir(capture_path)
            except OSError:
                pass
        return moved

    @staticmethod
    def _deduplicate(target: str) -> str:
        """Two files with one name inside one capture — keep both."""
        stem, extension = os.path.splitext(target)
        counter = 2
        while os.path.exists(f"{stem} ({counter}){extension}"):
            counter += 1
        return f"{stem} ({counter}){extension}"

    @staticmethod
    def _captured_at(capture_id: str) -> datetime:
        parsed = parse_capture_id(capture_id)
        return parsed[0] if parsed else utc_now()

    def _cleanup_staging(self, staging: str, result: SortResult,
                         keep_fragments: bool = False,
                         keep_unfinished: bool = False) -> None:
        """
        Remove the staging folder once it holds nothing worth keeping.

        A file left directly in staging means the sort did not finish, and that
        folder is deliberately preserved for the next run to pick up.

        Half-copied pieces (`.rsync-partial`, `.resume`) are in-flight
        fragments. After a copy that finished they are spent and go with the
        folder. After one that failed or was cancelled (`keep_fragments`) they
        are what a retry continues from, so they and the folder stay; until
        2.4.5 they were removed here, and every retry sent the file again from
        its first byte. Ones nobody comes back for are removed after
        `transfer_resume.KEEP_DAYS` (`BackupsService.sweep_stale_fragments`).
        """
        if not os.path.isdir(staging):
            return

        if keep_fragments and transfer_resume.has_fragments(staging):
            return
        transfer_resume.discard_fragments(staging)

        leftovers = []
        unfinished = False
        for root, dirs, files in os.walk(staging):
            leftovers.extend(os.path.join(root, f) for f in files
                             if not file_facts.is_unfinished(f))
            unfinished = unfinished or any(file_facts.is_unfinished(f) for f in files)

        if leftovers:
            result.skipped.extend(
                os.path.relpath(p, staging) for p in leftovers
            )
            return
        if unfinished and keep_unfinished:
            return

        try:
            shutil.rmtree(staging)
        except OSError as error:
            result.errors.append(f"Could not remove staging folder: {error}")
