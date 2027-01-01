#!/usr/bin/env python3
"""
The index and its links.

The Backups folder is the truth; the index is what the screens read. This file
keeps the two in step and answers, for every kept version, the one question a
kept file exists for: can it go back, and where to.

    check()             compare the folder with the index, fill in what is missing
    link_of()           one version's restore link, worked out from the library
    index_view()        every kept version and file with its link (the Index tab)
    review()            what has no restore link, and what is no version at all
    leftovers()         things in the Backups folder that belong to no version
    remove_leftovers()  delete chosen leftovers, as a run

Two DragonCPs share one Backups folder and each has its own index. So the
check reads the folder and writes only to this one's database. It is safe in
test mode: the one thing it writes to disk (a missing manifest) is skipped
there, like every other write.

A restore link is never stored. It depends on what the library holds right
now, and a stored answer would be wrong the moment a sync, a rename or a
delete changed the library. It is worked out when it is asked for.
"""

import logging
import os
import stat
import shutil
import time
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from actor import AUTO_BACKUP, Actor, current_actor
from env_flags import test_mode_enabled
from models.backup_run import ITEM_DONE
from security import validate_relative_path
from services import records
from services.backups import files as file_facts
from services.backups.identity import (
    LIBRARIES, episodes_of_version, media_type_for_library, parse_capture_id,
)
from services.backups.indexer import GONE
from services.backups.layout import (
    MANUAL_COPIES_DIR, PLANS_DIR, STAGING_DIR, TRACK_EDITS_DIR, UNSORTED_DIR,
    recently_touched, utc_now,
)
from services.media_files import fingerprint
from services.sizes import size_words

from . import stages as S

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Restore links
# ---------------------------------------------------------------------------

LINK_REPLACES = 'replaces'
LINK_EMPTY = 'slot_empty'
LINK_TITLE_FILES = 'title_files'
LINK_SAME = 'same_as_library'
LINK_HAND_COPY = 'hand_copy'
LINK_TITLE_GONE = 'title_gone'
LINK_UNIDENTIFIED = 'unidentified'
LINK_OFFLINE = 'library_offline'

#: A version with a clean place to go back to.
GROUP_OK = 'ok'
#: No clean place to go back to: an admin should look at it.
GROUP_REVIEW = 'review'
#: Restorable, but keeping it saves nothing.
GROUP_RECLAIM = 'reclaim'
#: Cannot be judged right now.
GROUP_UNKNOWN = 'unknown'

#: state -> (label, what it means, group, can it be restored)
LINKS: Dict[str, Tuple[str, str, str, Optional[bool]]] = {
    LINK_REPLACES: (
        'Restorable: swaps with the library file',
        'The library holds another file for it. A restore swaps the two.',
        GROUP_OK, True),
    LINK_EMPTY: (
        'Restorable: the library has no file',
        'The title is in the library but has no file for this one now. A restore '
        'puts it back.',
        GROUP_OK, True),
    LINK_TITLE_FILES: (
        'Restorable: title files',
        'Artwork or info files of a title that is in the library.',
        GROUP_OK, True),
    LINK_SAME: (
        'Same as the library file',
        'The library already holds this exact file. Keeping it saves nothing.',
        GROUP_RECLAIM, True),
    LINK_HAND_COPY: (
        'Your copy of the library file',
        'You backed this file up by hand and the library file has not changed since. '
        'It is not offered for removal.',
        GROUP_OK, True),
    LINK_TITLE_GONE: (
        'Title is not in the library',
        "The title's folder is no longer in the library. A restore would create "
        'the folder again.',
        GROUP_REVIEW, True),
    LINK_UNIDENTIFIED: (
        'Not matched to any title',
        'Nothing could match these files to a movie or an episode, so there is no '
        'place to restore them to.',
        GROUP_REVIEW, False),
    LINK_OFFLINE: (
        'Library cannot be read',
        'The library folder is not set or cannot be read right now, so this '
        'cannot be judged.',
        GROUP_UNKNOWN, None),
}

FLAG_NO_VIDEO = 'no_video'
FLAG_PATH_GUESSED = 'path_guessed'
FLAG_NO_TITLE_LINK = 'no_title_link'

FLAGS = {
    FLAG_NO_VIDEO: 'Holds no video, only subtitles, artwork or info files.',
    FLAG_PATH_GUESSED: 'Where it goes back to was worked out from its folder, not '
                       'written down when it was kept.',
    FLAG_NO_TITLE_LINK: 'The title is not in the media index, so a renamed folder '
                        'would not be followed.',
}

# ---------------------------------------------------------------------------
# Leftovers: things in the Backups folder that belong to no version
# ---------------------------------------------------------------------------

LEFT_EMPTY_VERSION = 'empty_version'
LEFT_EMPTY_FOLDER = 'empty_folder'
LEFT_LOOSE = 'loose_file'
LEFT_OLD_PIECES = 'old_pieces'
LEFT_TRAY = 'unfiled_tray'
LEFT_EMPTY_TRAY = 'empty_tray'
LEFT_PLAN = 'plan_files'
LEFT_UNLISTED = 'unlisted_version'

LEFTOVER_LABELS = {
    LEFT_EMPTY_VERSION: 'Version folder with no files',
    LEFT_EMPTY_FOLDER: 'Empty folder',
    LEFT_LOOSE: 'File or folder outside any version',
    LEFT_OLD_PIECES: 'Half-copied pieces of an old copy',
    LEFT_TRAY: 'Tray with files waiting to be filed',
    LEFT_EMPTY_TRAY: 'Empty tray',
    LEFT_PLAN: 'Explore plan files',
    LEFT_UNLISTED: 'Version folder that could not be listed',
}

#: Top-level folders of older copies, from before each copy had its own tray.
OLD_PIECE_DIRS = ('.rsync-partial', '.partials')
#: A finished Explore download keeps its plan files this long, in case it is
#: tried again. The same number of days a failed copy keeps its pieces.
PLAN_KEEP_DAYS = 7
UNREAD = 'It could not be read just now, so it cannot be called empty.'
#: A quiet check (one nobody asked for) at most this often.
QUIET_CHECK_SECONDS = 60.0
#: A folder younger than this may be one the other DragonCP is still writing.
SETTLING_SECONDS = 60.0
#: How long the restore links worked out for one page load are reused.
LINKS_FRESH_SECONDS = 15.0

#: The most titles one page of the Backups list holds.
TITLES_PAGE_MAX = 500


def _is_version_name(name: str) -> bool:
    return parse_capture_id(name) is not None


class IndexMixin:
    """The engine's index: the check, the restore links, the review list."""

    # ------------------------------------------------------------- the check

    def check(self, actor: Optional[Actor] = None, asked: bool = False,
              deep: bool = True) -> Dict[str, Any]:
        """
        Compare the Backups folder with the index and fill in what is missing.

        1. A version folder the index does not list is added.
        2. An index entry whose folder is gone is dropped, and named.
        3. A version whose files changed on disk is read again.
        4. Links are filled in: the title, each file's place in the library,
           the media file it stands behind, and (`deep`) its fingerprint.
        5. A version folder with no manifest gets one. Never in test mode.

        It is written down as a run when a person asked for it or when it
        changed something. A quiet check that finds everything in step leaves
        no run, so opening the page does not fill the list.
        """
        # Never queue behind a running check: its answer is seconds away and
        # the caller is told one is running.
        if not self._check_lock.acquire(blocking=False):
            return dict(self._last_check or {}, busy=True)
        try:
            return self._check(actor, asked, deep)
        finally:
            self._check_lock.release()

    def check_quietly(self) -> Dict[str, Any]:
        """
        The check a page load triggers: at most once a minute, no fingerprints,
        and never an error for the page to trip over.
        """
        if time.monotonic() - self._checked_monotonic < QUIET_CHECK_SECONDS:
            return self._last_check or {}
        try:
            return self.check(asked=False, deep=False)
        except Exception as error:  # noqa: BLE001 - the page still opens
            logger.warning(f"Backups index check failed: {error}")
            return self._last_check or {}

    def last_check(self) -> Dict[str, Any]:
        return dict(self._last_check or {})

    def _check(self, actor: Optional[Actor], asked: bool, deep: bool) -> Dict[str, Any]:
        started = time.monotonic()
        out: Dict[str, Any] = {
            'ok': True, 'checked_at': utc_now().isoformat().replace('+00:00', 'Z'),
            'added': [], 'dropped': [], 'reread': [], 'not_listed': [],
            'links': {'titles': 0, 'paths': 0, 'media_files': 0, 'fingerprints': 0},
            'manifests': 0, 'versions': 0, 'run_id': None,
            'test_mode': test_mode_enabled(),
        }
        base = self.layout.base_or_none()
        if not base or not os.path.isdir(base):
            out.update(ok=False, why='The Backups folder is not set or cannot be read '
                                     'right now. The index was left as it is.')
            return self._checked(out, started, actor, asked)

        rows = {row['capture_id']: row for row in self.captures.recent(limit=1_000_000)}
        on_disk: Dict[str, Any] = {}
        for location in self.layout.scan():
            first = on_disk.get(location.capture_id)
            if first is not None:
                # Two folders with one id. The one the index already lists
                # keeps the entry, with its pin; the other is named.
                listed = (rows.get(location.capture_id) or {}).get('capture_path')
                keep, other = ((location, first) if location.relative_path == listed
                               else (first, location))
                on_disk[location.capture_id] = keep
                out['not_listed'].append({
                    'path': other.relative_path,
                    'why': 'It has the same id as another version folder.'})
                continue
            on_disk[location.capture_id] = location
        # A version a restore, an undo or a delete is working on right now is
        # theirs: its folder is half empty on purpose.
        busy = set(getattr(self, '_swapping', {}) or {})

        if rows and not on_disk:
            # Every version gone at once is far more likely a disk that is not
            # mounted than 400 deletes nobody recorded. Only "Rebuild index",
            # which an admin presses knowingly, empties the index.
            out.update(ok=False, why=f"The Backups folder holds no version at all, but the "
                                     f"index lists {len(rows)}. It looks offline or emptied "
                                     f"by hand, so the index was left as it is. Use "
                                     f"“Rebuild index” if the folder really is empty.")
            return self._checked(out, started, actor, asked)

        now = time.time()
        listed = self.captures.all_files()
        for capture_id, location in on_disk.items():
            if capture_id in busy:
                continue
            row = rows.get(capture_id)
            same = None
            if row is not None and row.get('capture_path') == location.relative_path:
                same = self._same_files(location.path, listed.get(capture_id) or [])
                if same:
                    continue
            if self._still_settling(location.path, now):
                # Being written this minute, here or by the other DragonCP,
                # which files it itself. The next check reads it.
                continue
            if same is None and row is not None \
                    and row.get('capture_path') == location.relative_path:
                # Part of the folder could not be looked at. What the list
                # says about it stays until all of it can be read.
                out['not_listed'].append({
                    'path': location.relative_path,
                    'why': 'Its folder could not be read this time.'})
                continue
            carried = None
            if row is not None:
                carried = {key: row.get(key) for key in self._carried_fields()}
            try:
                record = self.indexer.index_location(location, carried)
            except Exception as error:  # noqa: BLE001 - one bad folder, not the check
                out['not_listed'].append({'path': location.relative_path, 'why': str(error)})
                continue
            if record is None:
                if row is None:
                    continue
                # "No files" can also mean "could not look". Only a folder
                # that was read and is empty loses its entry; the folder
                # itself is then listed as a leftover.
                if self.indexer.folder_state(location.relative_path) == GONE:
                    self.captures.delete(capture_id)
                    out['dropped'].append(self._dropped_line(row, 'its folder holds no file'))
                else:
                    out['not_listed'].append({
                        'path': location.relative_path,
                        'why': 'Its folder could not be read this time.'})
                continue
            line = {'version': capture_id, 'what': self.version_display(record),
                    'path': location.relative_path, 'size': record.get('total_size') or 0}
            (out['reread'] if row is not None else out['added']).append(line)

        for capture_id, row in rows.items():
            if capture_id in on_disk or capture_id in busy:
                continue
            if not self.indexer.folder_is_gone(row.get('capture_path'), SETTLING_SECONDS):
                # The walk missed it but it is there: a folder above it could
                # not be read, or it was filed while the walk ran. The entry,
                # with its pin and its reason, stays.
                if not self._still_settling(self._path_of(row), now):
                    out['not_listed'].append({
                        'path': row.get('capture_path'),
                        'why': 'Its folder is there but could not be read this time.'})
                continue
            self.captures.delete(capture_id)
            empty = os.path.isdir(self._path_of(row) or '')
            out['dropped'].append(self._dropped_line(
                row, 'its folder holds no file' if empty else 'its folder is not in Backups'))

        out['links'] = self._fill_links(deep)
        if not test_mode_enabled():
            out['manifests'] = self._write_missing_manifests()
        self.captures.mark_checked(out['checked_at'])
        out['versions'] = int(self.captures.totals().get('capture_count') or 0)
        return self._checked(out, started, actor, asked)

    @staticmethod
    def _remove_empty_tree(folder: str) -> None:
        """
        Remove a folder that holds nothing but folders (and a version's own
        info file). Never a media file: `rmdir` refuses a folder with anything
        in it, so this cannot delete what it did not see.
        """
        unread: List[OSError] = []
        for root, dirs, names in os.walk(folder, topdown=False, onerror=unread.append):
            if unread:
                raise OSError('part of it could not be read')
            for name in names:
                if not file_facts.is_manifest(name):
                    raise OSError('it is not empty any more')
            for name in names:
                os.unlink(os.path.join(root, name))
            for name in dirs:
                full = os.path.join(root, name)
                if os.path.islink(full):
                    raise OSError('it holds a link')
                os.rmdir(full)
        if unread:
            raise OSError('part of it could not be read')
        os.rmdir(folder)

    def _path_of(self, row: Dict[str, Any]) -> str:
        try:
            return self.layout.absolute(row.get('capture_path') or '')
        except Exception:  # noqa: BLE001 - outside Backups: no path to show
            return ''

    @staticmethod
    def _carried_fields() -> Tuple[str, ...]:
        from services.backups.indexer import CARRIED_FIELDS
        return CARRIED_FIELDS

    def _dropped_line(self, row: Dict[str, Any], why: str) -> Dict[str, Any]:
        return {'version': row['capture_id'], 'what': self.version_display(row),
                'path': row.get('capture_path'), 'size': row.get('total_size') or 0,
                'pinned': bool(row.get('pinned')), 'why': why}

    @staticmethod
    def _same_files(version_dir: str, listed: Sequence[Dict[str, Any]]) -> Optional[bool]:
        """
        Whether a version folder still holds the files the index lists for
        it: the same names, each with the same size and the same date. None
        when the folder could not be read in full, which is neither yes nor no.

        File by file, not by count and total size: a kept file renamed inside
        its folder has the same count and the same bytes, and a restore looks
        for it under the name in the list.
        """
        on_disk, readable = file_facts.read_version(version_dir)
        if not readable:
            return None
        facts = {}
        for relative, full in on_disk:
            try:
                stat = os.stat(full)
            except OSError:
                return None
            facts[relative] = (stat.st_size, int(stat.st_mtime))
        return facts == {entry['relative_path']: (entry.get('file_size') or 0,
                                                   entry.get('modified_time') or 0)
                         for entry in listed}

    @staticmethod
    def _still_settling(version_dir: str, now: float) -> bool:
        try:
            return now - os.path.getmtime(version_dir) < SETTLING_SECONDS
        except OSError:
            return True

    def _checked(self, out: Dict[str, Any], started: float, actor: Optional[Actor],
                 asked: bool) -> Dict[str, Any]:
        """Remember the result and, when it is worth a line, write the run."""
        out['took_ms'] = int((time.monotonic() - started) * 1000)
        changed = bool(out['added'] or out['dropped'] or out['reread'] or out['manifests']
                       or any(out['links'].values()))
        out['changed'] = changed
        out['in_step'] = out['ok'] and not out['not_listed']
        out['summary'] = self._check_summary(out)
        # Filling in a detail of a version the engine itself just filed is not
        # news: only a list that differed from the folder is worth a line.
        differed = bool(out['added'] or out['dropped'] or out['reread'] or out['manifests'])
        if asked or differed or not out['ok']:
            # A failed quiet check is written once, not once a minute.
            if out['ok'] or asked or (self._last_check or {}).get('ok', True):
                out['run_id'] = self._check_run(out, actor, asked)
        self._last_check = out
        self._checked_monotonic = time.monotonic()
        if changed:
            self.forget_links()
        return out

    def _check_summary(self, out: Dict[str, Any]) -> str:
        if not out['ok']:
            return out.get('why') or 'The check could not run.'
        parts = []
        if out['added']:
            parts.append(f"{self._plural(len(out['added']), 'version')} added to the index")
        if out['dropped']:
            parts.append(f"{self._plural(len(out['dropped']), 'version')} taken off the list "
                         f"(the files are no longer in Backups)")
        if out['reread']:
            parts.append(f"{self._plural(len(out['reread']), 'version')} read again")
        filled = sum(out['links'].values())
        if filled:
            parts.append(f"{self._plural(filled, 'missing detail')} filled in")
        if out['manifests']:
            parts.append(f"{self._plural(out['manifests'], 'version')} given an info file")
        if out['not_listed']:
            # Not "matches": some of the folder could not be read.
            unread = f"{self._plural(len(out['not_listed']), 'folder')} could not be read"
            return (f"Checked the Backups folder ({self._plural(out['versions'], 'version')} "
                    f"listed), but {unread}"
                    + ('. Also: ' + ', '.join(parts) if parts else '') + '.')
        if not parts:
            return (f"The list matches the Backups folder: "
                    f"{self._plural(out['versions'], 'version')}.")
        return (f"The list now matches the Backups folder "
                f"({self._plural(out['versions'], 'version')}): " + ', '.join(parts) + '.')

    def _check_run(self, out: Dict[str, Any], actor: Optional[Actor], asked: bool) -> str:
        said = ('An admin asked to check the index against the Backups folder.' if asked
                else 'DragonCP compared the index with the Backups folder.')
        handle = self._open(S.CHECK, 'Backups index check', said,
                            actor=actor or (current_actor() if asked else AUTO_BACKUP),
                            rehearsal=False)
        if not out['ok']:
            handle.stage(S.IDENTIFY, S.REFUSED, out['why'])
            handle.record('check.folder', out['why'], records.SKIPPED, out['why'])
            self._close(handle, S.REFUSED_STATE, out['why'])
            return handle.id
        text = (f"Read {self._plural(out['versions'], 'version folder')}: "
                f"{len(out['added'])} not in the index, {len(out['dropped'])} in the index "
                f"with no folder, {len(out['reread'])} changed on disk.")
        handle.stage(S.IDENTIFY, S.PASSED, text)
        handle.record('check.folder', text,
                      records.OK if not out['not_listed'] else records.FAILED,
                      None if not out['not_listed'] else out['not_listed'][0]['why'],
                      versions=out['versions'], added=out['added'][:200],
                      dropped=out['dropped'][:200], reread=out['reread'][:200],
                      not_listed=out['not_listed'][:50] or None)
        links = out['links']
        link_text = (f"Links filled in: {links['titles']} title(s), {links['paths']} library "
                     f"path(s), {links['media_files']} media file(s), "
                     f"{links['fingerprints']} fingerprint(s)."
                     if any(links.values()) else 'Every link was already there.')
        manifest_text = ('Test mode: no manifest is written.' if out['test_mode'] else
                         f"{self._plural(out['manifests'], 'manifest')} written."
                         if out['manifests'] else 'Every version already has its manifest.')
        handle.stage(S.FILE, S.PASSED, f"{link_text} {manifest_text}")
        handle.record('check.links', f"{link_text} {manifest_text}", manifests=out['manifests'],
                      test_mode=out['test_mode'], **links)
        handle.stage(S.VERIFY, S.PASSED if not out['not_listed'] else S.FAILED, out['summary'])
        handle.stage(S.FINISH, S.PASSED, 'Done.')
        self._close(handle, S.COMPLETED if not out['not_listed'] else S.PARTIAL, out['summary'])
        return handle.id

    # ------------------------------------------------------------------ links

    def _fill_links(self, deep: bool) -> Dict[str, int]:
        """Fill in whatever each version and file does not know yet."""
        done = {'titles': 0, 'paths': 0, 'media_files': 0, 'fingerprints': 0}
        resolved: Dict[Tuple[str, str], Optional[int]] = {}
        for row in self.captures.without_title():
            key = (row['library'], row['title'])
            if key not in resolved:
                resolved[key] = self.resolve_title(*key)
            if resolved[key] is not None:
                self.captures.update(row['capture_id'], {'media_title_id': resolved[key]})
                done['titles'] += 1

        # A version from before 2.4.6 may still hold the absolute path its file
        # had. That is a recorded fact, so it is used before anything is
        # worked out.
        for row in self.captures.files_without_path():
            found = file_facts.locate(self.config, row['original_path'])
            if found is None:
                continue
            library, relative, _root = found
            identity = file_facts.describe(library, relative)
            self.captures.set_file_facts(row['capture_id'], row['relative_path'], relative,
                                         identity.role, identity.season, identity.episode,
                                         path_source='recorded')
            done['paths'] += 1
        done['paths'] += self._derive_file_paths()
        self.captures.settle_path_sources()

        links: List[Tuple[str, str, Optional[int], Optional[str]]] = []
        files = self.captures.all_files()
        slots: Dict[Tuple[Any, Any, Any], Optional[Dict[str, Any]]] = {}
        for row in self.captures.recent(limit=1_000_000):
            if row.get('kind') != 'slot':
                continue
            try:
                folder = self.layout.absolute(row['capture_path'])
            except Exception:  # noqa: BLE001 - outside the Backups folder
                continue
            for entry in files.get(row['capture_id'], []):
                if not entry.get('is_media'):
                    continue
                media_file_id = quick_hash = None
                if entry.get('media_file_id') is None and row.get('media_title_id') is not None:
                    spot = (row['media_title_id'], row.get('season_number'),
                            row.get('episode_number'))
                    if spot not in slots:
                        slots[spot] = self.captures.library_file_for(*spot)
                    if slots[spot] is not None:
                        media_file_id = slots[spot]['id']
                        done['media_files'] += 1
                if deep and not entry.get('quick_hash'):
                    read = fingerprint.read_file(os.path.join(folder, entry['relative_path']))
                    if read is not None:
                        quick_hash = read['quick_hash']
                        done['fingerprints'] += 1
                if media_file_id is not None or quick_hash is not None:
                    links.append((row['capture_id'], entry['relative_path'],
                                  media_file_id, quick_hash))
        self.captures.set_file_links(links)
        return done

    def _write_missing_manifests(self) -> int:
        """Give every version folder that has no manifest one, from the index."""
        written = 0
        for row in self.captures.recent(limit=1_000_000):
            try:
                path = self.layout.absolute(row['capture_path'])
            except Exception:  # noqa: BLE001 - outside Backups: not ours to touch
                continue
            if not os.path.isdir(path) or os.path.exists(file_facts.manifest_path(path)):
                continue
            # A manifest is written once. While the library cannot be read the
            # paths in it are not worked out yet, so it waits for a later check.
            library = row.get('library')
            if library and row.get('kind') != 'unsorted':
                root = self.library_root(library)
                if not root or not self._library_online(root):
                    continue
            try:
                file_facts.write_manifest(path, self._manifest_from_index(row))
                written += 1
            except OSError as error:
                logger.warning(f"Could not write the manifest of {row['capture_id']}: {error}")
        return written

    def link_of(self, capture: Dict[str, Any],
                files: Optional[Sequence[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """
        One version's restore link, from what the library holds right now.

        The first that fits wins: unidentified, library unreadable, title gone,
        title files, a copy made by hand of the library file, same as the
        library file, swaps with the library file, the library has no file.
        """
        if files is None:
            files = self.captures.files(capture['capture_id'])
        videos = sorted((f for f in files if f.get('is_media')),
                        key=lambda f: -(f.get('file_size') or 0))
        main = videos[0] if videos else (files[0] if files else None)
        flags = []
        if capture.get('kind') == 'slot' and not videos:
            flags.append(FLAG_NO_VIDEO)
        if any(f.get('path_source') == 'derived' for f in files):
            flags.append(FLAG_PATH_GUESSED)
        library = capture.get('library') or ''
        if library and capture.get('kind') != 'unsorted' \
                and capture.get('media_title_id') is None:
            flags.append(FLAG_NO_TITLE_LINK)

        def answer(state: str, **more) -> Dict[str, Any]:
            label, explain, group, restorable = LINKS[state]
            if state in (LINK_REPLACES, LINK_EMPTY) and FLAG_NO_VIDEO in flags:
                # Restorable, but there is nothing to play in it.
                group = GROUP_REVIEW
            return dict({
                'state': state, 'label': label, 'explain': explain, 'group': group,
                'restorable': restorable,
                'flags': [{'id': flag, 'label': FLAGS[flag]} for flag in flags],
                'title_folder': None, 'target': None, 'current': None,
            }, **more)

        if capture.get('kind') == 'unsorted' or not library:
            return answer(LINK_UNIDENTIFIED)
        root = self.library_root(library)
        if not root or not self._library_online(root):
            return answer(LINK_OFFLINE)
        folder = self.title_folder(capture)
        title_dir = os.path.join(root, folder) if folder else ''
        target = placed = None
        if main is not None:
            placed = self._target_of(capture, main, root, title_dir or None)
            if placed:
                target = os.path.relpath(placed, root).replace(os.sep, '/')
        if folder:
            # "Not there" has to be the disk's own answer. A folder that could
            # not be looked at is unknown, never gone: "gone" puts the version
            # in the review list with a delete button beside it.
            try:
                os.stat(title_dir)
            except (FileNotFoundError, NotADirectoryError):
                pass
            except OSError:
                return answer(LINK_OFFLINE, title_folder=folder, target=target)
        if not folder or not os.path.isdir(title_dir):
            return answer(LINK_TITLE_GONE, title_folder=folder or None, target=target)
        if capture.get('kind') == 'extras':
            return answer(LINK_TITLE_FILES, title_folder=folder, target=target)

        # Looked for where a restore would look: in the folder the file goes
        # back to. That follows a library that names its season folders its
        # own way, or keeps episodes in the title folder.
        current = self._current_in(capture, placed, root) \
            or self.current_file(capture, target=placed)
        if current is None:
            # "The library has no file for it" must be something that was
            # seen. A season folder that cannot be listed was not looked in.
            if placed and self._names(os.path.dirname(placed)) is None \
                    and os.path.lexists(os.path.dirname(placed)):
                return answer(LINK_OFFLINE, title_folder=folder, target=target)
            return answer(LINK_EMPTY, title_folder=folder, target=target)
        shown = {'name': current['name'], 'size': current['size'],
                 'library_path': current['library_path']}
        same = bool(videos) and self._same_file(videos[0], current, library)
        if same and self._rest_in_library(capture, files, videos[0], root, title_dir):
            # A copy made by hand is meant to be the same: it is a second copy
            # from before the library file is changed.
            return answer(LINK_HAND_COPY if capture.get('reason') == S.REASON_MANUAL
                          else LINK_SAME, title_folder=folder, target=target, current=shown)
        return answer(LINK_REPLACES, title_folder=folder, target=target, current=shown)

    def _current_in(self, capture: Dict[str, Any], placed: Optional[str],
                    root: str) -> Optional[Dict[str, Any]]:
        """The video the library holds for a version, in the folder it goes back to."""
        if not placed or capture.get('kind') != 'slot':
            return None
        folder = os.path.dirname(placed)
        videos = [found for found in self.occupants(capture, folder) if found['is_media']]
        best = self._swaps_with(capture, videos, placed)
        if best is None:
            return None
        return {'path': best['path'], 'name': best['name'], 'size': best['size'],
                'mtime': best['mtime'], 'directory': folder,
                'library_path': os.path.relpath(best['path'], root).replace(os.sep, '/')}

    def _library_online(self, root: str, fresh: bool = False) -> bool:
        """
        Whether a library folder can really be read: it is there, it lists at
        least one name, and that name can be looked at.

        An unmounted disk leaves an empty mount point behind, and a folder
        that lists but cannot be entered makes every title look missing.
        Either would call every version of the library "title gone". The
        answer is reused for a few seconds; a page asks once per version.
        `fresh` looks again now: a restore must not act on an old answer.
        """
        cache = self.__dict__.setdefault('_online_cache', {})
        cached = cache.get(root)
        if not fresh and cached and time.monotonic() - cached[0] < 5:
            return cached[1]
        try:
            with os.scandir(root) as entries:
                first = next(entries, None)
            if first is not None:
                # The name itself, not what a link points at: a dangling link
                # in the library root is not an offline library.
                os.lstat(first.path)
            online = first is not None
        except OSError:
            online = False
        cache[root] = (time.monotonic(), online)
        return online

    def _rest_in_library(self, capture: Dict[str, Any], files: Sequence[Dict[str, Any]],
                         main: Dict[str, Any], root: str, title_dir: str) -> bool:
        """
        Whether every other file of a version is in the library too.

        "Same as the library file" means deleting the version loses nothing.
        That is only true when its second video, its subtitles and its info
        files are also there: each at its own place, with the same size and
        the same time to the second.
        """
        for row in files:
            if row is main:
                continue
            placed = self._target_of(capture, row, root, title_dir or None)
            if not placed:
                return False
            try:
                there = os.stat(placed)
            except OSError:
                return False
            if there.st_size != (row.get('file_size') or 0) \
                    or int(there.st_mtime) != int(row.get('modified_time') or -1):
                return False
        return True

    def _same_file(self, kept: Dict[str, Any], current: Dict[str, Any], library: str) -> bool:
        """
        Whether a kept video is the very file the library holds.

        Same size first. Then the fingerprints, when both are known: the kept
        file's from the index, the library file's from the media file index.
        Without both, the same size and the same time to the second.
        """
        if (kept.get('file_size') or 0) != (current.get('size') or 0):
            return False
        mine = kept.get('quick_hash')
        theirs = None
        if mine and self.media_files is not None:
            try:
                row = self.media_files.get_by_path(media_type_for_library(library),
                                                   current['library_path'])
            except Exception:  # noqa: BLE001 - a link, never a reason to fail
                row = None
            if row and (row.get('size'), row.get('mtime')) == \
                    (current['size'], int(current['mtime'])):
                theirs = row.get('quick_hash')
        if mine and theirs:
            return mine == theirs
        return int(kept.get('modified_time') or 0) == int(current.get('mtime') or -1)

    # ----------------------------------------------------------- the Index tab

    def index_view(self, library: Optional[str] = None, state: Optional[str] = None,
                   group: Optional[str] = None, reason: Optional[str] = None,
                   kind: Optional[str] = None, search: Optional[str] = None,
                   media_title_id: Optional[int] = None, pinned: bool = False,
                   limit: int = 500, offset: int = 0, *, title: Optional[str] = None,
                   season: Optional[int] = None, episode: Optional[str] = None,
                   same_as: Optional[str] = None, sort: str = 'recent',
                   titles_limit: Optional[int] = None,
                   titles_offset: int = 0) -> Dict[str, Any]:
        """
        Every kept version with its files and its restore link.

        One row per version; each row holds its files, and each file says
        which library, path, season and episode it belongs to. The counts are
        over the whole index, before the filters, so the filter chips can show
        how many each one holds.

        `title` (the title's folder), `season` and `episode` (`S01E02`,
        `movie` or `extras`) narrow the list to one title, season or episode;
        a file that holds several episodes is listed under each. `same_as`
        lists the versions of the same movie or episode as one version, all
        of them, whatever `limit` says.
        `by_season` counts what the other filters leave, per season, so a
        season can be offered before it is chosen.

        With `titles_limit` the list comes a page of whole titles at a time,
        sorted over everything that matches (`sort`: `recent`, or `size` for
        the titles that take the most room first), so a title is never cut in
        two and nothing is out of reach however many versions there are.
        Without it, `limit` and `offset` count versions (2,000 at most).
        """
        needle = (search or '').strip().lower()
        wanted_title = (title or '').strip().casefold()
        wanted_episode = (episode or '').strip()
        linked = self._linked_versions()
        twin = self._twin_test(same_as, linked) if same_as else None
        by_season: Dict[str, Dict[str, int]] = {}
        counts = {'versions': 0, 'files': 0, 'size': 0, 'pinned': {'versions': 0, 'size': 0},
                  'by_state': {}, 'by_group': {}, 'by_library': {}, 'by_flag': {}}
        out: List[Dict[str, Any]] = []
        for row, mine, link in linked:
            size = row.get('total_size') or 0
            counts['versions'] += 1
            counts['files'] += len(mine)
            counts['size'] += size
            if row.get('pinned'):
                counts['pinned']['versions'] += 1
                counts['pinned']['size'] += size
            for bucket, key in (('by_state', link['state']), ('by_group', link['group']),
                                ('by_library', row.get('library') or 'none')):
                slot = counts[bucket].setdefault(key, {'versions': 0, 'size': 0})
                slot['versions'] += 1
                slot['size'] += size
            for flag in link['flags']:
                slot = counts['by_flag'].setdefault(flag['id'], {'versions': 0, 'size': 0})
                slot['versions'] += 1
                slot['size'] += size

            if library and (row.get('library') or 'none') != library:
                continue
            if state and link['state'] != state:
                continue
            if group and link['group'] != group:
                continue
            if reason and row.get('reason') != reason:
                continue
            if kind and row.get('kind') != kind:
                continue
            if pinned and not row.get('pinned'):
                continue
            if media_title_id is not None and row.get('media_title_id') != media_title_id:
                continue
            if needle and needle not in ' '.join(
                    [row.get('title') or '', row['capture_id'], row.get('capture_path') or '']
                    + [f['relative_path'] for f in mine]).lower():
                continue
            if wanted_title and wanted_title not in {
                    (link.get('title_folder') or '').casefold(),
                    (row.get('title') or '').casefold()}:
                continue
            if twin is not None and not twin(row, mine):
                continue
            if row.get('season_number') is not None:
                slot = by_season.setdefault(str(row['season_number']), {'versions': 0, 'size': 0})
                slot['versions'] += 1
                slot['size'] += size
            if season is not None and row.get('season_number') != season:
                continue
            if wanted_episode and not self._is_episode(row, mine, wanted_episode):
                continue
            out.append(self._index_row(row, mine, link))
        total = len(out)
        answer = {'counts': dict(counts, by_season=by_season), 'total': total,
                  'states': self.link_catalogue(), 'check': self._check_facts()}
        if same_as:
            # The versions of one movie or episode: all of them, never a page.
            answer['versions'] = out
            return answer
        if titles_limit is None:
            answer['versions'] = out[max(0, offset):max(0, offset) + max(1, min(limit, 2000))]
            return answer
        # Whole titles, in the order the screen shows them. `out` is newest
        # first, so a title's place is its newest version's.
        titles: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for entry in out:
            name = entry.get('title_folder') or entry.get('title') or ''
            key = (entry.get('library') or '', name) if name else ('', '')
            found = titles.setdefault(key, {'versions': [], 'size': 0})
            found['versions'].append(entry)
            found['size'] += entry.get('total_size') or 0
        order = list(titles.values())
        if sort == 'size':
            order.sort(key=lambda found: -found['size'])
            for found in order:
                found['versions'].sort(key=lambda entry: -(entry.get('total_size') or 0))
        start = max(0, titles_offset)
        page = order[start:start + max(1, min(titles_limit, TITLES_PAGE_MAX))]
        answer.update(versions=[entry for found in page for entry in found['versions']],
                      titles_total=len(order), titles_offset=start, titles_shown=len(page))
        return answer

    @staticmethod
    def _is_episode(row: Dict[str, Any], files: Sequence[Dict[str, Any]], wanted: str) -> bool:
        """Whether a version is of `wanted`: `S01E02`, `movie` or `extras`."""
        if wanted == 'extras':
            return row.get('kind') == 'extras'
        if row.get('kind') != 'slot':
            return False
        if wanted == 'movie':
            return row.get('library') == 'movies'
        return wanted.upper() in {str(key) for key in episodes_of_version(row, files)}

    @staticmethod
    def _twin_test(capture_id: str, linked):
        """
        A test for "a version of the same movie or episode as `capture_id`":
        the same title (by the title table's id when both have one, else by
        library and folder name) and, for an episode, at least one episode in
        common. None of them match when the version is not in the index.
        """
        mine = next(((row, files, link) for row, files, link in linked
                     if row['capture_id'] == capture_id), None)
        if mine is None or mine[0].get('kind') != 'slot':
            return lambda row, files: row['capture_id'] == capture_id
        row, files, _link = mine
        episodes = episodes_of_version(row, files)
        name = (row.get('title') or '').casefold()

        def twin(other: Dict[str, Any], other_files: Sequence[Dict[str, Any]]) -> bool:
            if other.get('kind') != 'slot':
                return False
            if row.get('media_title_id') is not None and other.get('media_title_id') is not None:
                if row['media_title_id'] != other['media_title_id']:
                    return False
            elif other.get('library') != row.get('library') or not name \
                    or (other.get('title') or '').casefold() != name:
                return False
            if not episodes:
                return not episodes_of_version(other, other_files)
            return bool(episodes & episodes_of_version(other, other_files))
        return twin

    def _linked_versions(self) -> List[Tuple[Dict[str, Any], List[Dict[str, Any]],
                                             Dict[str, Any]]]:
        """
        Every version with its files and its link, worked out once and kept
        for a few seconds.

        A link is read from the library's folders, so one page that asks three
        times (the summary, the Index tab, the review) would read them three
        times. Any run that ends, and any check that changed something,
        throws the answer away.
        """
        cached = self._links_cache
        if cached is not None and time.monotonic() - cached[0] < LINKS_FRESH_SECONDS:
            return cached[1]
        files = self.captures.all_files()
        linked = []
        for row in self.captures.recent(limit=1_000_000):
            mine = files.get(row['capture_id'], [])
            linked.append((row, mine, self.link_of(row, mine)))
        self._links_cache = (time.monotonic(), linked)
        return linked

    def forget_links(self) -> None:
        """Something changed: work the restore links out again next time."""
        self._links_cache = None
        self.__dict__.pop('_online_cache', None)

    def _index_row(self, row: Dict[str, Any], files: Sequence[Dict[str, Any]],
                   link: Dict[str, Any]) -> Dict[str, Any]:
        return {
            'capture_id': row['capture_id'], 'kind': row.get('kind'),
            'display': self.version_display(row),
            'library': row.get('library') or None, 'title': row.get('title') or None,
            'title_folder': link.get('title_folder') or row.get('title') or None,
            'media_title_id': row.get('media_title_id'),
            'season_number': row.get('season_number'),
            'episode_number': row.get('episode_number'),
            'release_year': row.get('release_year'),
            'captured_at': row.get('captured_at'), 'reason': row.get('reason'),
            'reason_label': S.REASON_LABELS.get(row.get('reason') or '',
                                                row.get('reason') or 'Unknown'),
            'origin': row.get('origin'), 'run_id': row.get('run_id'),
            'pinned': bool(row.get('pinned')), 'total_size': row.get('total_size') or 0,
            'file_count': row.get('file_count') or 0,
            'capture_path': row.get('capture_path'), 'checked_at': row.get('checked_at'),
            'link': link,
            'files': [{
                'name': f['relative_path'], 'size': f.get('file_size') or 0,
                'is_media': bool(f.get('is_media')),
                'role': f.get('role') or file_facts.role_of(f['relative_path']),
                'library_path': f.get('library_path'),
                'path_source': f.get('path_source'),
                'season_number': f.get('season_number'),
                'episode_number': f.get('episode_number'),
                'media_file_id': f.get('media_file_id'),
                'fingerprinted': bool(f.get('quick_hash')),
            } for f in files],
        }

    @staticmethod
    def link_catalogue() -> Dict[str, Any]:
        """The restore-link states and flags, in words, for the screen."""
        return {
            'states': [{'id': state, 'label': label, 'explain': explain, 'group': group,
                        'restorable': restorable}
                       for state, (label, explain, group, restorable) in LINKS.items()],
            'flags': [{'id': flag, 'label': label} for flag, label in FLAGS.items()],
            'leftovers': [{'id': kind, 'label': label}
                          for kind, label in LEFTOVER_LABELS.items()],
        }

    def _check_facts(self) -> Dict[str, Any]:
        last = self._last_check or {}
        return {'checked_at': last.get('checked_at'), 'ok': last.get('ok'),
                'in_step': last.get('in_step'), 'summary': last.get('summary'),
                'run_id': last.get('run_id'), 'not_listed': last.get('not_listed') or [],
                'test_mode': test_mode_enabled()}

    def link_counts(self) -> Dict[str, Any]:
        """How many versions sit in each group, for the page's summary."""
        view = self.index_view(limit=1)
        counts = view['counts']
        return {'by_group': counts['by_group'], 'by_state': counts['by_state'],
                'by_flag': counts['by_flag'], 'check': view['check']}

    # ------------------------------------------------------------- the review

    def review(self) -> Dict[str, Any]:
        """
        Everything an admin should look at, and nothing else.

        Versions with no clean restore link, versions that are the same as the
        library file, and things in the Backups folder that are no version.
        Nothing here is ever removed without an admin choosing it.
        """
        # Every version, however many there are: an old problem is still one.
        wanted = [self._index_row(row, files, link)
                  for row, files, link in self._linked_versions()
                  if link['group'] in (GROUP_REVIEW, GROUP_RECLAIM, GROUP_UNKNOWN)]
        groups: Dict[str, Dict[str, Any]] = {}
        for row in wanted:
            link = row['link']
            if link['group'] == GROUP_REVIEW and link['state'] in (LINK_REPLACES, LINK_EMPTY):
                key, label, explain = (FLAG_NO_VIDEO, 'Holds no video',
                                       FLAGS[FLAG_NO_VIDEO] + ' It can still be restored.')
            else:
                key, label, explain = link['state'], link['label'], link['explain']
            group = groups.setdefault(key, {'id': key, 'label': label, 'explain': explain,
                                            'group': link['group'], 'versions': [], 'size': 0})
            group['versions'].append(row)
            group['size'] += row['total_size']
        leftovers = self.leftovers()
        return {
            'groups': sorted(groups.values(), key=lambda g: -g['size']),
            'leftovers': leftovers,
            'totals': {
                'versions': len(wanted), 'size': sum(row['total_size'] for row in wanted),
                'leftovers': len(leftovers),
                'leftover_size': sum(item['size'] for item in leftovers),
                'removable_leftovers': sum(1 for item in leftovers if item['removable']),
            },
            'check': self._check_facts(), 'test_mode': test_mode_enabled(),
        }

    # -------------------------------------------------------------- leftovers

    def leftovers(self) -> List[Dict[str, Any]]:
        """
        Everything in the Backups folder that is not a kept version.

        Read from the disk each time. Each entry says what it is, how big,
        how old, and whether it may be removed here, with the reason when not.
        """
        base = self.layout.base_or_none()
        if not base or not os.path.isdir(base):
            return []
        listed = {row['capture_path'] for row in self.captures.recent(limit=1_000_000)}
        found: List[Dict[str, Any]] = []
        names = self._names(base)
        if names is None:
            return []
        for name in names:
            path = os.path.join(base, name)
            what = self._what(path)
            if name in (*LIBRARIES, UNSORTED_DIR, STAGING_DIR, PLANS_DIR,
                        TRACK_EDITS_DIR, MANUAL_COPIES_DIR) and what != 'folder':
                # One of the Backups folder's own names, and not a folder that
                # can be looked at. Named, never offered: behind it may be
                # every kept version of a library.
                found.append(self._leftover(
                    base, path, LEFT_LOOSE, removable=False,
                    why_not=UNREAD if what is None else
                    'It stands where one of the Backups folders should be. Look at it '
                    'by hand.'))
            elif name in LIBRARIES:
                for title in self._names(path) or []:
                    found.extend(self._loose_under(base, os.path.join(path, title), listed, 0))
            elif name == UNSORTED_DIR:
                found.extend(self._loose_under(base, path, listed, 2, is_root=True))
            elif name == STAGING_DIR:
                found.extend(self._trays(base, path))
            elif name == PLANS_DIR:
                found.extend(self._plans(base, path))
            elif name == TRACK_EDITS_DIR:
                # Either DragonCP may have an edit in it, and an edit can be quiet
                # for longer than any age test here waits. Never offered; the
                # start of the live DragonCP empties it. An empty one is kept
                # for the next edit.
                if file_facts.folder_has_files(path) is not False:
                    found.append(self._leftover(
                        base, path, LEFT_LOOSE, removable=False,
                        why_not='Edit tracks writes its new files here. What a stopped '
                                'edit left is cleared when DragonCP starts.'))
            elif name == MANUAL_COPIES_DIR:
                if file_facts.folder_has_files(path) is not False:
                    found.append(self._leftover(
                        base, path, LEFT_LOOSE, removable=False,
                        why_not='“Back up now” writes its copies here. What a stopped '
                                'copy left is cleared when DragonCP starts.'))
            elif name in OLD_PIECE_DIRS:
                found.append(self._leftover(base, path, LEFT_OLD_PIECES))
            else:
                found.append(self._leftover(base, path, LEFT_LOOSE))
        # The last word: nothing that has a listed version under it, or lies
        # inside one, is ever offered. That covers a folder that only looked
        # empty because it could not be read, and a link standing where a
        # library or a title folder should be.
        for item in found:
            if item['removable'] and self._touches_a_version(item['path'], listed):
                item['removable'] = False
                item['why_not'] = ('Kept versions are listed under it. It may only have '
                                   'looked empty because it could not be read.')
        found.sort(key=lambda item: (not item['removable'], -item['size'], item['path']))
        return found

    @staticmethod
    def _touches_a_version(path: str, listed: set) -> bool:
        path = path.strip('/')
        return any(version == path or version.startswith(path + '/')
                   or path.startswith(version + '/') for version in listed)

    @staticmethod
    def _what(path: str) -> Optional[str]:
        """'folder', 'link' or 'file'; None when it could not be looked at."""
        try:
            mode = os.lstat(path).st_mode
        except OSError:
            return None
        return 'folder' if stat.S_ISDIR(mode) else 'link' if stat.S_ISLNK(mode) else 'file'

    @staticmethod
    def _names(folder: str) -> Optional[List[str]]:
        """The names in a folder, or None when it could not be listed."""
        try:
            return sorted(os.listdir(folder))
        except OSError:
            return None

    def _loose_under(self, base: str, folder: str, listed: set, depth: int,
                     is_root: bool = False) -> Iterator[Dict[str, Any]]:
        """
        Leftovers inside one title's folder (or the Unidentified area).

        A version folder is left to the index. An empty folder is reported
        once, at its top. Anything else that is not part of the tree's shape
        is a loose file.
        """
        what = self._what(folder)
        if what is None:
            yield self._leftover(base, folder, LEFT_LOOSE, removable=False, why_not=UNREAD)
            return
        if what != 'folder':
            yield self._leftover(base, folder, LEFT_LOOSE)
            return
        name = os.path.basename(folder)
        relative = os.path.relpath(folder, base).replace(os.sep, '/')
        if not is_root and _is_version_name(name):
            if relative in listed:
                return
            files, readable = file_facts.read_version(folder)
            if files:
                # Kept files the index does not list yet. They are media, so
                # this door never offers them: a check lists them as a version.
                yield self._leftover(
                    base, folder, LEFT_UNLISTED, removable=False,
                    why_not='It holds kept files. “Check now” lists it as a version; '
                            'delete it there if it is not wanted.')
            elif not readable:
                yield self._leftover(base, folder, LEFT_UNLISTED, removable=False,
                                     why_not=UNREAD)
            elif self._holds_a_piece(folder):
                yield self._leftover(
                    base, folder, LEFT_UNLISTED, removable=False,
                    why_not='It holds a half-copied piece of a kept file. The pickup '
                            'deals with it: at startup and every six hours.')
            else:
                yield self._leftover(base, folder, LEFT_EMPTY_VERSION)
            return
        holds = None if is_root else file_facts.folder_has_files(folder)
        if not is_root and holds is False:
            yield self._leftover(base, folder, LEFT_EMPTY_FOLDER)
            return
        children = self._names(folder)
        if children is None or (not is_root and holds is None):
            # Could not look inside. It is named, and never offered.
            yield self._leftover(base, folder, LEFT_EMPTY_FOLDER, removable=False,
                                 why_not=UNREAD)
            return
        for child in children:
            path = os.path.join(folder, child)
            what = self._what(path)
            if what == 'folder' and depth < 4:
                yield from self._loose_under(base, path, listed, depth + 1)
            elif what is None:
                yield self._leftover(base, path, LEFT_LOOSE, removable=False, why_not=UNREAD)
            else:
                yield self._leftover(base, path, LEFT_LOOSE)

    @staticmethod
    def _holds_a_piece(folder: str) -> bool:
        """Whether anything but the info file lies in a version folder with no kept file."""
        for _root, _dirs, names in os.walk(folder):
            if any(not file_facts.is_manifest(name) for name in names):
                return True
        return False

    def _trays(self, base: str, staging: str) -> Iterator[Dict[str, Any]]:
        for name in self._names(staging) or []:
            path = os.path.join(staging, name)
            what = self._what(path)
            if what is None:
                # Could not be looked at. It may be a tray with replaced files.
                yield self._leftover(base, path, LEFT_TRAY, removable=False, why_not=UNREAD)
                continue
            if what != 'folder':
                yield self._leftover(base, path, LEFT_LOOSE)
                continue
            known, active = self._transfer_state(name)
            # A tray that could not be read is treated as one holding files.
            if file_facts.folder_has_files(path) is not False:
                why = ('Its copy is still waiting, running or paused.' if active else
                       'It holds replaced files that are not filed yet. The pickup files '
                       'them: at startup and every six hours.' if known else
                       'It belongs to a copy this DragonCP does not know. The other '
                       'DragonCP on this machine files it.')
                yield self._leftover(base, path, LEFT_TRAY, removable=False, why_not=why)
            else:
                # An empty tray of a copy this DragonCP does not know may be
                # one the other DragonCP made a moment ago for a copy it is
                # about to start. Only its own are offered.
                why = ('Its copy is still waiting, running or paused.' if active else
                       None if known else
                       'It belongs to a copy this DragonCP does not know. The other '
                       'DragonCP on this machine may be about to use it.')
                yield self._leftover(base, path, LEFT_EMPTY_TRAY, removable=why is None,
                                     why_not=why)

    def _plans(self, base: str, plans: str) -> Iterator[Dict[str, Any]]:
        cutoff = time.time() - PLAN_KEEP_DAYS * 86400
        for name in self._names(plans) or []:
            path = os.path.join(plans, name)
            if name == 'dryrun':
                # Explore's own working folder for previews; it reuses it.
                continue
            known, active = self._transfer_state(name)
            try:
                old = os.path.getmtime(path) < cutoff
            except OSError:
                old = False
            why = None
            if not known:
                why = ('It belongs to a download this DragonCP does not know. The other '
                       'DragonCP on this machine may still use it.')
            elif active:
                why = 'Its download is still waiting, running or paused.'
            elif not old:
                why = (f"Its download ended less than {PLAN_KEEP_DAYS} days ago and may "
                       f"be tried again.")
            yield self._leftover(base, path, LEFT_PLAN, removable=why is None, why_not=why)

    def _transfer_state(self, transfer_id: str) -> Tuple[bool, bool]:
        """(this DragonCP knows the copy, the copy is still alive)."""
        model = getattr(self.backups, 'transfer_model', None)
        if model is None:
            return False, False
        try:
            row = model.get(transfer_id)
        except Exception:  # noqa: BLE001 - unknown is the safe answer
            return False, True
        if not row:
            return False, False
        active = set(getattr(model, 'ACTIVE_STATUSES', ('running', 'pending', 'queued', 'paused')))
        return True, row.get('status') in active

    def _leftover(self, base: str, path: str, kind: str, removable: bool = True,
                  why_not: Optional[str] = None) -> Dict[str, Any]:
        size = count = 0
        newest = 0.0
        try:
            newest = os.lstat(path).st_mtime
        except OSError:
            pass
        holds_versions = False
        if os.path.isdir(path) and not os.path.islink(path):
            for root, dirs, files in os.walk(path):
                if not holds_versions and any(_is_version_name(name) for name in dirs):
                    holds_versions = any(
                        file_facts.folder_has_files(os.path.join(root, name)) is not False
                        for name in dirs if _is_version_name(name))
                for name in files:
                    try:
                        st = os.lstat(os.path.join(root, name))
                    except OSError:
                        continue
                    size += st.st_size
                    count += 1
                    newest = max(newest, st.st_mtime)
        else:
            try:
                size, count = os.lstat(path).st_size, 1
            except OSError:
                pass
        if removable and self._what(path) is None:
            removable, why_not = False, UNREAD
        if removable and kind in (LEFT_LOOSE, LEFT_OLD_PIECES) and holds_versions:
            # A folder someone moved or renamed by hand ("shows.bak"), with
            # version folders still in it. Those are kept files.
            removable, why_not = False, ('It holds version folders with kept files. Move '
                                         'them back by hand, or leave it.')
        # The same test the removal makes, folders included, so a thing is
        # never offered here and then refused there.
        fresh = newest and time.time() - newest < 15 * 60
        if removable and (fresh or (os.path.isdir(path) and not os.path.islink(path)
                                    and recently_touched(path))):
            removable, why_not = False, 'Something wrote here in the last 15 minutes.'
        return {
            'path': os.path.relpath(path, base).replace(os.sep, '/'),
            'kind': kind, 'label': LEFTOVER_LABELS[kind], 'size': size, 'files': count,
            'is_folder': os.path.isdir(path) and not os.path.islink(path),
            'modified_at': (utc_now().fromtimestamp(newest, utc_now().tzinfo).isoformat()
                            .replace('+00:00', 'Z') if newest else None),
            'removable': removable, 'why_not': why_not,
        }

    def remove_leftovers(self, paths: Sequence[str],
                         actor: Optional[Actor] = None) -> Dict[str, Any]:
        """
        Delete chosen leftovers from the Backups folder, as one run.

        Only what an admin named, and only what `leftovers()` still lists as
        removable at this moment: the list is read again here, so a path that
        is not a leftover (a version, a library file, anything outside the
        Backups folder) cannot be deleted through this door. Test mode only
        rehearses.
        """
        wanted = list(dict.fromkeys(p.strip('/') for p in paths or [] if p and p.strip('/')))
        out: Dict[str, Any] = {'removed': [], 'refused': [], 'errors': [], 'reclaimed': 0,
                               'run_id': None, 'rehearsed': False}
        if not wanted:
            return out
        base = self.layout.base_or_none()
        if not base or not os.path.isdir(base):
            out['errors'].append('The Backups folder is not set or cannot be read.')
            return out
        now = {item['path']: item for item in self.leftovers()}
        chosen = []
        for path in wanted:
            item = now.get(path)
            if item is None or not validate_relative_path(path):
                out['refused'].append({'path': path, 'why': 'It is not a leftover in the '
                                                             'Backups folder any more.'})
            elif not item['removable']:
                out['refused'].append({'path': path, 'why': item['why_not']})
            else:
                chosen.append(item)
        if not chosen:
            return out

        label = (chosen[0]['path'] if len(chosen) == 1
                 else f"{len(chosen)} leftovers")
        handle = self._open(
            S.LEFTOVERS, label,
            f"An admin asked to remove {self._plural(len(chosen), 'leftover')} from the "
            f"Backups folder.", actor=actor or current_actor(),
            options={'refused': out['refused'][:50]})
        out['run_id'] = handle.id
        items = handle.plan([{
            'action': 'remove', 'from_path': os.path.join(base, item['path']),
            'role': 'leftover', 'size': item['size'],
            'data': {'display': item['path'], 'what': item['label'], 'files': item['files'],
                     'kind': item['kind']},
        } for item in chosen])
        text = f"{self._plural(len(items), 'leftover')} chosen, none of them a kept version."
        handle.stage(S.IDENTIFY, S.PASSED, text)
        handle.record('identify.files', text, count=len(items), leftovers=[
            {'path': i['data']['display'], 'what': i['data']['what'], 'size': i['size']}
            for i in items][:200])
        if handle.rehearsal:
            for item in items:
                handle.left(item, 'test mode: rehearsed, not deleted')
            handle.record('guard.test_mode', 'Test mode: nothing is deleted.', records.SKIPPED,
                          'test mode', planned=len(items))
            self._close(handle, S.REHEARSED,
                        'Test mode: nothing was deleted. The Backups folder is shared with '
                        'the live server.')
            out['rehearsed'] = True
            return out
        handle.stage(S.GUARD, S.PASSED, 'Each one was read again just now and is still a '
                                        'leftover nothing is writing to.')
        handle.stage(S.MOVE, S.RUNNING)
        real_base = os.path.realpath(base)
        for item in items:
            path = item['from_path']
            shown = item['data']['display']
            try:
                parent = os.path.realpath(os.path.dirname(path))
                if not (parent == real_base or parent.startswith(real_base + os.sep)):
                    raise OSError('it is outside the Backups folder')
                if os.path.islink(path) or not os.path.isdir(path):
                    os.unlink(path)
                elif recently_touched(path):
                    raise OSError('something wrote to it in the last few minutes')
                elif item['data'].get('kind') in (LEFT_EMPTY_VERSION, LEFT_EMPTY_FOLDER,
                                                  LEFT_EMPTY_TRAY):
                    # Called empty, so removed as empty: folder by folder from
                    # the bottom. A file that turned up since the look, or was
                    # hidden by a folder that could not be read, stops it.
                    self._remove_empty_tree(path)
                else:
                    shutil.rmtree(path)
            except OSError as error:
                out['errors'].append(f"{shown}: {error}")
                handle.failed(item, str(error))
                handle.record('move.failed', f"Could not remove {shown}: {error}",
                              records.FAILED, str(error), path=shown)
                continue
            handle.done(item)
            out['removed'].append(shown)
            out['reclaimed'] += item['size']
            handle.record('move.leftover', f"Removed {shown} ({item['data']['what']}).",
                          path=shown, what=item['data']['what'], bytes=item['size'])
        handle.stage(S.MOVE, S.FAILED if out['errors'] and not out['removed'] else S.PASSED,
                     f"Removed {self._plural(len(out['removed']), 'leftover')}"
                     + (f", {len(out['errors'])} could not be removed" if out['errors'] else '')
                     + '.')
        self._verify(handle, ((item, not os.path.lexists(item['from_path']),
                               'it is still in the Backups folder')
                              for item in items if item['state'] == ITEM_DONE))
        handle.stage(S.FINISH, S.PASSED, 'Done.')
        state = (S.FAILED_STATE if out['errors'] and not out['removed']
                 else S.PARTIAL if out['errors'] else S.COMPLETED)
        self._close(handle, state,
                    f"Removed {self._plural(len(out['removed']), 'leftover')}, freeing "
                    f"{size_words(out['reclaimed'])}"
                    + (f"; {len(out['errors'])} could not be removed" if out['errors'] else '')
                    + '.', out['reclaimed'])
        return out
