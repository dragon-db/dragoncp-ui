#!/usr/bin/env python3
"""
Keeping: every way a library file ends up in Backups.

One rule for all of them: **the new file first, the old file after.** Nothing
leaves a library until whatever replaces it is proven on disk, so a copy that
fails, is cancelled or is only rehearsed never leaves an episode without a
file.

    around a copy     tray()             the folder rsync puts same-name files in
                      expect()           Explore says which old files a download replaces
                      settle_transfer()  the copy ended: move, file, record

    on its own        displace()         a repair or a delete takes files out
                      replace_file()     Edit tracks swaps a rewritten file in
                      put_back()         a caller's next step failed: return them
                      note_in_place_edit()  a track rename, which keeps no copy

Every one of them opens a run and goes through the seven stages. The Sync
Engine only decides WHICH old file a new one replaces (its safety check); the
moving, filing and recording are all here.
"""

import logging
import os
import re
import shutil
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from activity_log import record as activity
from actor import AUTO_BACKUP, Actor, acting_as, current_actor
from env_flags import test_mode_enabled
from models.backup_run import ITEM_DONE, ITEM_FAILED, ITEM_PLANNED, ITEM_SKIPPED
from security import PathTraversalError, assert_path_within_bounds, validate_relative_path
from services import records, transfer_resume
from services.backups import files as file_facts
from services.backups.indexer import GONE, UNKNOWN
from services.backups.layout import BackupFolderGone, BackupPathNotConfigured
from services.backups.reporting import summarise_created
from services.explore.identity import season_number_from_folder

from . import stages as S

logger = logging.getLogger(__name__)

#: How much earlier than the plan a replacement's arrival may read. The disk
#: and the clock are the same machine's, so this only covers rounding.
_CLOCK_SLACK_SECONDS = 2.0

#: The transfer-log line for each old file moved. The Discord message and the
#: file history read it back, so the words are theirs to define.
try:
    from services.notification_service import REPLACED_PREFIX
except Exception:  # noqa: BLE001 - only the wording of one log line
    REPLACED_PREFIX = 'Old version moved to Backups: '

KEEP = 'keep'
ASIDE = 'aside'

WATCHED = 'it is being watched'
NOT_ARRIVED = 'its replacement did not arrive'
A_LINK = 'it is a link, not a file'

#: How many times the keeping of one copy's old files is picked up again after
#: it stopped part-way, and for how long. After that it is left to a person.
RESETTLE_TRIES = 3
RESETTLE_DAYS = 7

#: Videos that sit beside a movie and are not the movie.
_MOVIE_EXTRA = re.compile(
    r'(trailer|sample|teaser|featurette|behindthescenes|deleted|interview|scene|short|other)'
    r'[\s\d]*$', re.I)


def arrived(path: str, since: float) -> bool:
    """
    A whole file is at `path` and it got there after the plan was made.

    rsync writes into its partial folder and renames the finished file into
    place, so a file at its final name is complete, and the rename is what
    sets the change time.
    """
    try:
        stat = os.stat(path)
    except OSError:
        return False
    if not os.path.isfile(path):
        return False
    return stat.st_ctime >= since - _CLOCK_SLACK_SECONDS


def _moment(text: Any) -> Optional[float]:
    """A stored time as seconds. A time without a zone is this machine's own."""
    try:
        return datetime.fromisoformat(str(text or '').replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def _move_name(source: str, target: str) -> str:
    """
    `move_file`, for a file or a link.

    A link is made again at the other end: moved as a file, a link would be
    followed, and what it points to would be copied in its place.
    """
    if not os.path.islink(source):
        return file_facts.move_file(source, target)
    if os.path.lexists(target):
        raise FileExistsError(f"Something is already there: {target}")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    os.symlink(os.readlink(source), target)
    os.remove(source)
    return file_facts.RENAMED


def _finish_move(source: str, target: str) -> str:
    """
    `move_file`, and the end of one a crash cut off.

    Between disks the copy is whole and has its name before the source is
    removed. A crash between those two leaves both, and only the last step
    is still to do.
    """
    try:
        return file_facts.move_file(source, target)
    except FileExistsError:
        same = (os.path.isfile(target) and not os.path.islink(target)
                and not os.path.samefile(source, target)
                and file_facts.stat_facts(source) == file_facts.stat_facts(target))
        if not same:
            raise
        os.remove(source)
        return file_facts.COPIED


@dataclass
class Expectation:
    """What `expect()` did, for the Sync Engine to keep or take back."""
    ok: bool
    message: str = ''
    run_id: Optional[str] = None
    _undo: Optional[Callable[[], None]] = field(default=None, repr=False)

    def commit(self) -> None:
        """The queue took the download. Nothing more to do: the run waits."""

    def undo(self) -> None:
        """The queue refused it: anything set aside goes back, and the run closes."""
        if self._undo:
            self._undo()


class KeepSession:
    """
    One keep run, fed in steps. See `BackupEngine.keeping`.

    The run is opened by the first step, so a caller that ends up keeping
    nothing leaves no run behind.
    """

    def __init__(self, engine, kind: str, label: str, source_ref: Optional[str],
                 actor: Actor, summary: Optional[str]):
        self.engine = engine
        self.kind = kind
        self.label = label
        self.source_ref = source_ref
        self.actor = actor
        self.summary = summary
        self.handle = None
        self.guard_said = False
        self.bytes = 0
        self.closed = False
        self.result: Dict[str, Any] = {
            'ok': True, 'run_id': None, 'kept': {}, 'failed': {}, 'versions': [],
            'kinds': {'slot': 0, 'extras': 0, 'unsorted': 0}, 'message': '',
            'rehearsed': False}

    @property
    def run_id(self) -> Optional[str]:
        return self.handle.id if self.handle is not None else None

    def keep(self, paths: Sequence[str],
             should_stop: Optional[Callable[[], bool]] = None) -> Dict[str, Any]:
        """Keep these files now. Returns this step's result (see `displace`)."""
        paths = [p for p in paths or [] if p]
        if self.closed or not paths:
            return {'ok': not paths, 'kept': {}, 'failed': {p: 'the run is closed' for p in paths},
                    'versions': [], 'kinds': {}, 'rehearsed': False, 'message': '',
                    'run_id': self.run_id}
        if self.handle is None:
            self.handle = self.engine._open(
                self.kind, self.label,
                f"{S.kind_label(self.kind)}: files to take out of the library and keep.",
                actor=self.actor, source_ref=self.source_ref)
            self.result['run_id'] = self.handle.id
        step = self.engine._keep_step(self, paths, should_stop)
        self.result['kept'].update(step['kept'])
        self.result['failed'].update(step['failed'])
        self.result['versions'].extend(step['versions'])
        for kind, count in step['kinds'].items():
            self.result['kinds'][kind] = self.result['kinds'].get(kind, 0) + count
        self.result['rehearsed'] = self.result['rehearsed'] or step['rehearsed']
        return step

    def put_back(self, paths: Optional[Sequence[str]] = None, because: str = '') -> bool:
        """Return files this run kept. True when every one asked for went back."""
        if self.handle is None:
            return False
        out = self.engine.put_back(self.handle.id, paths, because)
        for path in out['returned']:
            self.result['kept'].pop(os.path.normpath(path), None)
        return bool(out['returned']) and not out['stuck']

    def close(self, summary: Optional[str] = None) -> Dict[str, Any]:
        """Verify, tell and close the run. Safe to call twice."""
        result = self.result
        if self.closed or self.handle is None:
            self.closed = True
            return result
        self.closed = True
        try:
            return self._finish(summary)
        except Exception as error:  # noqa: BLE001 - the files are where the result says
            result['ok'] = not result['failed']
            result['message'] = (f"Kept {len(result['kept'])} file(s) in Backups, but not all of "
                                 f"it could be written down: {error}")
            self.engine._close_surely(
                self.handle, S.PARTIAL if result['kept'] else S.FAILED_STATE,
                result['message'], self.bytes)
            return result

    def _finish(self, summary: Optional[str]) -> Dict[str, Any]:
        result = self.result
        engine, handle = self.engine, self.handle
        items = engine.store.items(handle.id)
        counts = engine.store.item_counts(handle.id)
        result['ok'] = not result['failed']
        kept = len(result['kept'])
        result['versions'] = [v for v in dict.fromkeys(result['versions'])
                              if engine.captures.get(v)]
        result['message'] = (f"Kept {kept} file(s) in Backups"
                             + (f"; {len(result['failed'])} could not be kept"
                                if result['failed'] else '') + '.')
        if handle.rehearsal:
            engine._close(handle, S.REHEARSED, 'Test mode: nothing was moved.')
            result['message'] = 'Test mode: nothing was moved.'
            return result
        if not counts.get(ITEM_DONE) and not counts.get(ITEM_FAILED):
            why = next(iter(result['failed'].values()), 'nothing needed keeping')
            engine._close(handle, S.REFUSED_STATE if result['failed'] else S.COMPLETED,
                          f"Nothing was kept: {why}.")
            return result
        engine._verify(handle, engine._kept_checks(items))
        engine._tell_kept_ids(handle, result['versions'],
                              summary or self.summary or
                              f"{S.kind_label(self.kind)}: {engine._plural(kept, 'file')} "
                              f"kept and restorable", self.source_ref or self.label)
        handle.stage(S.FINISH, S.PASSED, handle.policy.note(S.FINISH) or 'Done.')
        handle.record('finish.auto_delete', 'Auto-delete is not run for this kind of keep.',
                      records.SKIPPED, 'never after a delete, a repair or an edit')
        counts = engine.store.item_counts(handle.id)
        if not counts.get(ITEM_FAILED):
            state = S.COMPLETED
        elif counts.get(ITEM_DONE):
            state = S.PARTIAL
        else:
            state = S.FAILED_STATE
        engine._close_surely(handle, state, result['message'], self.bytes)
        return result

    def __enter__(self) -> 'KeepSession':
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


class IntakeMixin:
    """The keep flows of the Backup Engine."""

    # ------------------------------------------------------------------ the tray

    def tray(self, transfer_id: str) -> str:
        """
        The folder one copy's displaced files are collected in.

        rsync replaces a same-name file by moving the old one here as the new
        one lands (`--backup-dir`), and the engine moves planned replacements
        here too, so one copy's old files are filed together.

        Raises `BackupPathNotConfigured` when Backups has no folder: a copy
        that could replace a file must not start without somewhere to keep it.
        """
        return self.layout.staging_dir(transfer_id)

    def plans_dir(self, *segments: str) -> str:
        """Where Explore writes the file lists it hands to rsync."""
        return self.layout.plans_dir(*segments)

    def _tray_files(self, transfer_id: str) -> List[str]:
        """Displaced files waiting in a tray, as paths inside it. Not half-copied pieces."""
        try:
            tray = self.tray(transfer_id)
        except (BackupPathNotConfigured, PathTraversalError):
            return []
        found: List[str] = []
        if not os.path.isdir(tray):
            return found
        for root, dirs, names in os.walk(tray):
            dirs[:] = [d for d in dirs if d not in transfer_resume.FRAGMENT_DIRS]
            for name in names:
                full = os.path.join(root, name)
                if not os.path.islink(full) and not file_facts.is_unfinished(name):
                    found.append(os.path.relpath(full, tray).replace(os.sep, '/'))
        return sorted(found)

    def _tray_oddments(self, transfer_id: str) -> Tuple[List[str], List[str]]:
        """What else a tray holds: (links, files that were still being written)."""
        links: List[str] = []
        halves: List[str] = []
        try:
            tray = self.tray(transfer_id)
        except (BackupPathNotConfigured, PathTraversalError):
            return links, halves
        for root, dirs, names in os.walk(tray):
            dirs[:] = [d for d in dirs if d not in transfer_resume.FRAGMENT_DIRS]
            for name in dirs + names:
                full = os.path.join(root, name)
                rel = os.path.relpath(full, tray).replace(os.sep, '/')
                if os.path.islink(full):
                    links.append(rel)
                elif name in names and file_facts.is_unfinished(name):
                    halves.append(rel)
        return sorted(links), sorted(halves)

    def _another_copy(self, home: str, ignore: Iterable[str] = ()) -> Optional[str]:
        """
        The file the library already has for the episode or movie of `home`.

        Asked before an old file goes back to its empty place: with a new
        version of the same episode there under another name, putting the old
        one back would leave two. A subtitle goes back beside its own video.

        `ignore` names library paths that do not count: the other files the
        same run is putting back, which belong beside this one.
        """
        ignore = {os.path.normpath(path) for path in ignore}
        identity = file_facts.describe_path(self.config, home)
        found = file_facts.locate(self.config, home)
        if identity is None or identity.slot is None or found is None or '/' not in found[1]:
            return None
        movie = identity.slot.is_movie
        stem = os.path.splitext(os.path.basename(home))[0]
        is_video = identity.role == file_facts.ROLE_VIDEO
        if movie and (not is_video or _MOVIE_EXTRA.search(stem)):
            return None
        keys = set(identity.slot.all_slot_keys)
        others: List[str] = []
        title_folder = os.path.join(found[2], found[1].split('/')[0])
        for root, dirs, names in os.walk(title_folder):
            if movie:
                dirs[:] = []
            for name in sorted(names):
                full = os.path.join(root, name)
                if file_facts.role_of(name) != file_facts.ROLE_VIDEO or \
                        os.path.normpath(full) == os.path.normpath(home) or \
                        os.path.normpath(full) in ignore:
                    continue
                other_stem = os.path.splitext(name)[0]
                if movie and _MOVIE_EXTRA.search(other_stem):
                    continue
                other = file_facts.describe_path(self.config, full)
                if other is None or other.slot is None or \
                        not keys & set(other.slot.all_slot_keys):
                    continue
                if not is_video and stem.startswith(other_stem):
                    return None
                others.append(full)
        return others[0] if others else None

    def _drop_link(self, handle, tray: str, rel: str) -> bool:
        """Remove an old link from a tray: it holds no data, and the record says where it led."""
        full = os.path.join(tray, rel)
        try:
            pointed_to = os.readlink(full)
            os.unlink(full)
        except OSError as error:
            handle.record('move.failed', f"Could not remove the old link "
                                         f"{os.path.basename(rel)}: {error}",
                          records.FAILED, str(error), file=rel)
            return False
        handle.record('move.leftover',
                      f"The replaced {os.path.basename(rel)} was a link, not a file. The link "
                      f"was removed; what it points to was not touched.",
                      file=rel, pointed_to=pointed_to)
        return True

    # ---------------------------------------------------------- Explore: expect

    def expect(self, transfer_id: str, dest_root: str, media_type: str,
               moves: Sequence[Dict[str, Any]], *, label: str,
               sync_run_id: Optional[str] = None,
               actor: Optional[Actor] = None) -> Expectation:
        """
        An Explore download is about to start. Write down which local files its
        arrivals replace. They move when the copy has ended and the new file is
        proven on disk, not now.

        `moves` are {'rel_path': the local file, 'by': the file or files
        arriving in its place}, all inside `dest_root`. Lines naming the same
        local file are one move: it leaves once, and only when every file
        that replaces it has arrived.

        One kind of file cannot wait: a file sitting in a folder that has the
        very name of the file arriving (`Season 01/ep.mkv/ep.mkv`). The new
        file cannot land while that folder exists, so the old file is set
        aside into the tray now, and put back if the copy does not bring its
        replacement.
        """
        moves = _one_move_per_file(moves)
        if not moves:
            return Expectation(True, 'nothing to keep')
        try:
            allowed = self.config.get_destination_paths()
            assert_path_within_bounds(dest_root, allowed)
            tray = self.tray(transfer_id)
        except (PathTraversalError, BackupPathNotConfigured, OSError) as error:
            return Expectation(False, f"Could not prepare Backups: {error}")

        library = file_facts.library_for(media_type) or ''
        handle = self._open(
            S.EXPLORE, label,
            f"Explore approved a download that replaces {self._plural(len(moves), 'file')}. "
            f"Waiting for the copy to end before anything moves.",
            actor=actor, library=library, title=self._title_of(dest_root, library),
            season=self._season_of(dest_root), source_ref=transfer_id,
            transfer_id=transfer_id, sync_run_id=sync_run_id, waiting=True,
            options={'dest_root': dest_root, 'media_type': media_type,
                     'expected_at': time.time()})

        aside: List[Dict[str, Any]] = []

        def undo() -> None:
            handle.moving = True
            self._return_aside(handle, aside, dest_root)
            self._close_surely(handle, S.REFUSED_STATE,
                               'The queue did not take the download, so nothing was kept.')

        try:
            problem = self._expect(handle, dest_root, tray, moves, aside)
        except Exception as error:  # noqa: BLE001 - nothing starts half set aside
            handle.moving = True
            self._return_aside(handle, aside, dest_root)
            self._close_surely(handle, S.FAILED_STATE,
                               f"Stopped by an error, and nothing was kept: {error}")
            return Expectation(False, f"Could not prepare Backups: {error}")
        if problem:
            return Expectation(False, problem)
        return Expectation(True, 'expected', handle.id, undo)

    def _expect(self, handle, dest_root: str, tray: str, moves: Sequence[Dict[str, Any]],
                aside: List[Dict[str, Any]]) -> str:
        """Write the plan down and set aside what is in the way. Returns the problem, or ''."""
        planned = []
        for move in moves:
            rel, by = move['rel_path'], move['by']
            if not all(validate_relative_path(name) for name in [rel] + by):
                self._close(handle, S.REFUSED_STATE, f"Unsafe path in the plan: {rel!r}")
                return f"Unsafe local path in plan: {rel!r}"
            data = {'rel': rel, 'by': by, 'code': move.get('code'),
                    'blocks': any(_blocks(rel, name) for name in by), 'same_name': rel in by}
            if move.get('since'):
                data['since'] = move['since']
            planned.append(self._keep_item(os.path.join(dest_root, rel), KEEP, data=data))
        items = handle.plan(planned)
        self._say_identified(handle, items)
        if handle.rehearsal:
            return ''

        blocking = [item for item in items if item['data'].get('blocks')
                    and os.path.lexists(item['from_path'])
                    and (os.path.islink(item['from_path']) or os.path.isfile(item['from_path']))]
        state, sentence, _streams = self._watching([i['from_path'] for i in blocking])
        if state == 'watched':
            why = (f"{sentence} It sits where the new file has to land. Try again once "
                   f"nobody is watching it.")
            handle.record('guard.playback', why, records.SKIPPED, 'being watched')
            self._close(handle, S.REFUSED_STATE, why)
            return why
        for item in blocking:
            target = os.path.join(tray, item['data']['rel'])
            # Written down before it moves. A crash right after the move finds
            # no transfer yet, and this line is then the only thing that says
            # whose file is in the tray and where it belongs.
            handle.item(item, action=ASIDE, to_path=target)
            try:
                method = _move_name(item['from_path'], target)
            except OSError as error:
                handle.moving = True
                handle.item(item, action=KEEP, to_path=None)
                self._return_aside(handle, aside, dest_root)
                self._close_surely(handle, S.FAILED_STATE,
                                   f"Could not set a blocking file aside: {error}")
                return f"Could not move files to backup: {error}"
            aside.append(item)
            handle.item(item, method=method)
            file_facts.prune_empty_folders(os.path.dirname(item['from_path']), dest_root)
            handle.record(
                'move.set_aside',
                f"Set aside until the copy ends, it sits where the new file lands: "
                f"{os.path.basename(item['from_path'])}",
                file=item.get('library_path'), by=item['data']['by'])
        return ''

    def expect_again(self, transfer_id: str, *, sync_run_id: Optional[str] = None,
                     actor: Optional[Actor] = None) -> Expectation:
        """
        An Explore download is about to be tried again.

        When the try before it had to set a file aside, that file was put back
        when the copy failed, so it is in the way again. It is set aside once
        more, with everything else that try was to replace. Without one in the
        way nothing is needed here: the settle reads the earlier plan itself.
        """
        earlier = self.store.latest_for_transfer(transfer_id, [S.EXPLORE])
        if not earlier or earlier['state'] in S.LIVE_STATES:
            return Expectation(True, 'nothing to set aside')
        options = earlier.get('options') or {}
        since = options.get('expected_at')
        moves = []
        for item in self.store.items(earlier['run_id']):
            data = item['data']
            if item['action'] in (KEEP, ASIDE) and data.get('rel') \
                    and item['state'] in (ITEM_SKIPPED, ITEM_PLANNED) \
                    and os.path.lexists(item['from_path']):
                # Every file that replaces it, not only the first: a retry
                # that kept one of three would let the old file go too early.
                moves.append({'rel_path': data['rel'], 'by': list(data.get('by') or []),
                              'code': data.get('code'), 'blocks': data.get('blocks'),
                              'since': data.get('since') or since})
        if not any(move['blocks'] for move in moves):
            return Expectation(True, 'nothing to set aside')
        return self.expect(
            transfer_id, options.get('dest_root') or '',
            options.get('media_type') or file_facts.media_type_for_library(
                earlier.get('library')) or '',
            moves, label=earlier.get('label') or transfer_id, sync_run_id=sync_run_id,
            actor=actor)

    def _return_aside(self, handle, aside: List[Dict[str, Any]], dest_root: str) -> List[str]:
        """Put set-aside files back where they were. Returns what could not go back."""
        stuck: List[str] = []
        for item in reversed(aside):
            if not item.get('to_path') or not os.path.lexists(item['to_path']):
                continue
            try:
                _move_name(item['to_path'], item['from_path'])
            except OSError as error:
                stuck.append(item['from_path'])
                handle.record('move.put_back',
                              f"Could not put {os.path.basename(item['from_path'])} back: {error}",
                              records.FAILED, str(error), file=item.get('library_path'),
                              still_at=item['to_path'])
                continue
            handle.left(item, 'put back: its replacement did not arrive', to_path=None)
            handle.record('move.put_back',
                          f"Put back where it was: {os.path.basename(item['from_path'])}",
                          file=item.get('library_path'))
        return stuck

    # -------------------------------------------------- after a copy: the settle

    def settle_transfer(self, transfer_id: str, status: str,
                        replace_plan: Optional[Dict[str, Any]] = None,
                        say: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
        """
        A copy has ended, however it ended. Keep what it replaced.

        Called once per ended copy by the transfer coordinator. `replace_plan`
        is the Sync Engine's list of old files the arrivals replace (from its
        safety check); `say` writes a line to the transfer's own log.

        Returns what moved and what did not, for the sync's record:
        `moved` (old videos now in Backups), `sidecars`, `left` (each with
        `why` and the plan `item`), `errors`, and the count of `versions`.
        """
        out = self._settle_once(transfer_id, status, replace_plan, say)
        if status == 'completed':
            # This folder was just written to by its own copy, which still
            # holds it: the moment to finish what an earlier Explore download
            # of it had to leave for a viewer.
            dest = ((self.backups.transfer_model.get(transfer_id) or {}).get('dest_path')
                    if self.backups.transfer_model else None)
            if dest:
                self.finish_left_watched(folder=dest, asked_by=transfer_id)
        return out

    def _settle_once(self, transfer_id: str, status: str,
                     replace_plan: Optional[Dict[str, Any]] = None,
                     say: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
        """One settle, which ends in a closed run whatever happens in it."""
        out: Dict[str, Any] = {'run_id': None, 'moved': [], 'sidecars': [], 'left': [],
                               'errors': [], 'put_back': [], 'versions': 0, 'files': 0,
                               'bytes': 0, 'unsorted': 0, 'links': 0}
        running: List[Any] = []

        def tell(line: str) -> None:
            try:
                (say or (lambda _line: None))(records.readable(line))
            except Exception as error:  # noqa: BLE001 - a log line never stops the keep
                logger.warning(f"Could not write to the log of {transfer_id}: {error}")

        self._settling.add(transfer_id)
        try:
            self._settle(transfer_id, status, replace_plan, tell, out, running)
        except Exception as error:  # noqa: BLE001 - recorded, closed, and tried again later
            logger.warning(records.readable(f"Keeping what {transfer_id} replaced stopped: {error}"))
            gone = len(out['moved']) + len(out['sidecars'])
            out['errors'].append(f"stopped by an error: {error}")
            for handle in running:
                handle.moving = True
                handle.record('move.failed', f"Stopped by an error: {error}", records.FAILED,
                              str(error))
                self._close_surely(
                    handle, S.FAILED_STATE,
                    f"Stopped by an error: {error}. "
                    + (f"{self._plural(gone, 'old file')} had left the library and "
                       f"{'is' if gone == 1 else 'are'} in the Backups folder; "
                       f"every other file is where it was." if gone else
                       'No old file had left the library.')
                    + ' The next pickup finishes this.', out['bytes'])
                try:
                    self.store.merge_options(handle.id, stopped_by_error=True)
                except Exception as second:  # noqa: BLE001 - only means nobody retries it
                    logger.warning(f"Could not mark {handle.id} for another try: {second}")
        finally:
            self._settling.discard(transfer_id)
        # The plan entry goes back exactly as it came: its names are paths.
        out['left'] = [dict(records.readable({k: v for k, v in entry.items() if k != 'item'}),
                            item=entry.get('item')) for entry in out['left']]
        for key in ('moved', 'sidecars', 'errors', 'put_back'):
            out[key] = records.readable(out[key])
        return out

    # ---------------------------------------------- a settle that did not finish

    @contextmanager
    def _folder_kept_free(self, hold_id: str, folder: str):
        """Hold a folder against syncs while a settle is made up for. Yields whether it is."""
        queue = self.queue
        if queue is None or not hasattr(queue, 'hold_folder'):
            yield True
            return
        held, _by = queue.hold_folder(hold_id, folder)
        try:
            yield held
        finally:
            if held:
                queue.unregister_transfer(hold_id, folder)

    def settle_unfinished(self, transfer_id: str, hold: bool = False) -> bool:
        """
        Do the settle of an ended copy that a crash or an error cut short.

        Safe to ask about any copy: one that was settled after it ended is left
        alone. The plan is the one saved with the sync, and each new file has
        to be proven on disk again. Files the first try already moved are found
        in the tray and filed from there. Returns whether a settle was done.
        """
        transfers = self.backups.transfer_model
        if test_mode_enabled() or not self.is_configured() or transfers is None:
            return False
        transfer = transfers.get(transfer_id)
        active = set(getattr(transfers, 'ACTIVE_STATUSES',
                             ('running', 'pending', 'queued', 'paused')))
        if not transfer or transfer.get('is_simulation') or transfer.get('status') in active:
            return False
        with self._resettle_lock:
            if transfer_id in self._settling:
                return False
            last = self.store.latest_for_transfer(transfer_id, [S.SYNC, S.EXPLORE])
            if last and last['state'] == S.RUNNING_STATE:
                handle = self._handle_of(last)
                handle.record('pickup.interrupted',
                              'Keeping the old files of this copy was cut short by a restart. '
                              'It is done again now.', records.FAILED, 'restart',
                              stage=last.get('current_stage'))
                self._close(handle, S.INTERRUPTED,
                            'Interrupted by a restart. The run after this one finishes it.')
            elif last and last['state'] != S.WAITING_STATE and not self._was_cut_short(last):
                ended, settled = _moment(transfer.get('end_time')), _moment(last['finished_at'])
                if ended is None or settled is None or settled >= ended - _CLOCK_SLACK_SECONDS:
                    return False
            if not hold:
                self._settle_as_the_copy_did(transfer_id, transfer['status'])
                return True
            with self._folder_kept_free(f"settle:{transfer_id}",
                                        transfer.get('dest_path') or '') as free:
                if free:
                    self._settle_as_the_copy_did(transfer_id, transfer['status'])
                return free

    def _settle_as_the_copy_did(self, transfer_id: str, status: str) -> None:
        """Through the coordinator when there is one: it holds the sync's plan."""
        settle = getattr(self.coordinator, 'settle_backups_again', None)
        if callable(settle):
            settle(transfer_id, status)
        else:
            self.settle_transfer(transfer_id, status)

    def _was_cut_short(self, run: Dict[str, Any]) -> bool:
        """Whether a closed run stopped before it had done its work."""
        return run['state'] == S.INTERRUPTED or bool(
            (run.get('options') or {}).get('stopped_by_error'))

    def finish_cut_short(self) -> int:
        """
        Settle again every copy whose settle a restart or an error stopped.

        Looks at the runs themselves, not at what was live when DragonCP
        started, so a second crash in the middle of this is made up for too.
        """
        if test_mode_enabled() or not self.is_configured():
            return 0
        done = 0
        since = time.time() - RESETTLE_DAYS * 86400
        seen: Dict[str, int] = {}
        newest: Dict[str, Dict[str, Any]] = {}
        for run in self.store.list(limit=500, kinds=[S.SYNC, S.EXPLORE],
                                   states=[S.INTERRUPTED, S.FAILED_STATE]):
            transfer_id = run.get('transfer_id')
            if not transfer_id or run.get('rehearsal') or not self._was_cut_short(run) \
                    or (_moment(run.get('created_at')) or 0) < since:
                continue
            seen[transfer_id] = seen.get(transfer_id, 0) + 1
            newest.setdefault(transfer_id, run)
        for transfer_id, run in newest.items():
            last = self.store.latest_for_transfer(transfer_id, [S.SYNC, S.EXPLORE])
            if seen[transfer_id] > RESETTLE_TRIES or not last or last['run_id'] != run['run_id']:
                continue
            try:
                done += 1 if self.settle_unfinished(transfer_id, hold=True) else 0
            except Exception as error:  # noqa: BLE001 - one copy never stops the others
                logger.warning(f"Could not finish keeping what {transfer_id} replaced: {error}")
        return done

    def finish_left_watched(self, folder: Optional[str] = None,
                            asked_by: Optional[str] = None) -> int:
        """
        Move the old files Explore downloads left because someone was watching.

        A sync carries such a file over to the next sync of its folder. An
        Explore download has no next one, so the engine finishes it: on the
        next pickup, or as soon as another copy into `folder` has ended. Each
        one is asked about again, and only a file nobody touched since moves.
        """
        transfers = self.backups.transfer_model
        if test_mode_enabled() or not self.is_configured() or transfers is None:
            return 0
        done = 0
        try:
            for run in self.store.runs_with_files_left(S.EXPLORE, WATCHED):
                transfer_id = run['transfer_id']
                dest = (run.get('options') or {}).get('dest_root') or ''
                if transfer_id == asked_by or transfer_id in self._settling or not dest:
                    continue
                if folder and not (os.path.normpath(dest) + os.sep).startswith(
                        os.path.normpath(folder) + os.sep):
                    continue
                last = self.store.latest_for_transfer(transfer_id, [S.EXPLORE])
                if not last or last['run_id'] != run['run_id'] or \
                        (transfers.get(transfer_id) or {}).get('status') != 'completed':
                    continue
                files = [item['from_path'] for item, _since in
                         self._left_by_earlier_try(transfer_id, True)
                         if item.get('reason') == WATCHED]
                if not files or self._watching(files)[0] == 'watched':
                    continue
                if folder:
                    self._settle_once(transfer_id, 'completed')
                    done += 1
                    continue
                with self._folder_kept_free(f"settle:{transfer_id}", dest) as free:
                    if free:
                        self._settle_once(transfer_id, 'completed')
                        done += 1
        except Exception as error:  # noqa: BLE001 - asked again at the next pickup
            logger.warning(f"Could not finish what was left for a viewer: {error}")
        return done

    def _settle(self, transfer_id: str, status: str, replace_plan: Optional[Dict[str, Any]],
                say: Callable[[str], None], out: Dict[str, Any],
                running: List[Any]) -> Dict[str, Any]:
        transfer = self.backups.transfer_model.get(transfer_id) if self.backups.transfer_model \
            else None
        if not transfer:
            return out
        if transfer.get('is_simulation'):
            self._settle_simulation(transfer)
            return out

        dest = transfer.get('dest_path') or ''
        explore = bool(transfer.get('explore_files_from'))
        waiting = self.store.waiting_for_transfer(transfer_id)
        if not waiting and not (replace_plan or {}).get('replaced') \
                and not self._tray_files(transfer_id) \
                and not self._tray_oddments(transfer_id)[0] \
                and not self._left_by_earlier_try(transfer_id, explore):
            # The usual case: the copy replaced nothing. No run is opened for
            # it, so the list of runs holds only copies that had something to keep.
            self._tidy_tray(transfer, status)
            return out
        label = ' '.join(x for x in (transfer.get('folder_name'),
                                     transfer.get('season_name')) if x) or transfer_id
        library = file_facts.library_for(transfer.get('media_type')) or ''

        if waiting:
            # Named before it is picked up, so an error in between still ends it.
            running.append(self._handle_of(waiting))
            handle = self._resume(waiting)
            running[:] = [handle]
            handle.record('request.received',
                          f"The copy ended ({status}). Now keeping what it replaced.",
                          status=status, transfer=transfer_id)
        else:
            handle = self._open(
                S.EXPLORE if explore else S.SYNC, label,
                f"The copy of {label} ended ({status}). "
                + ('The Sync Engine named the old files its arrivals replace.'
                   if replace_plan and replace_plan.get('replaced')
                   else 'Checking whether it replaced anything.'),
                actor=AUTO_BACKUP, library=library,
                title=self._title_of(dest, library, transfer.get('folder_name')),
                season=self._season_of(dest), source_ref=transfer_id,
                transfer_id=transfer_id, sync_run_id=transfer.get('sync_run_id'),
                options={'dest_root': dest, 'media_type': transfer.get('media_type'),
                         'status': status})
            running.append(handle)
        out['run_id'] = handle.id
        since = float((replace_plan or {}).get('planned_at') or 0)
        self.store.merge_options(handle.id, status=status,
                                 **({'planned_at': since} if since else {}))

        try:
            tray = self.tray(transfer_id)
        except BackupFolderGone:
            raise                       # its disk is offline: tried again when it is back
        except (BackupPathNotConfigured, PathTraversalError) as error:
            out['errors'].append(str(error))
            handle.stage(S.IDENTIFY, S.REFUSED, str(error))
            self._close(handle, S.REFUSED_STATE,
                        f"Backups has no folder set, so nothing was moved: {error}")
            return out

        # ---- identify -------------------------------------------------------
        handle.stage(S.IDENTIFY, S.RUNNING)
        items = [item for item in self.store.items(handle.id)]
        items += handle.plan(self._plan_items(handle, transfer, replace_plan, waiting, explore))
        for item in items:
            # A file rsync itself replaces under the same name. Said by the
            # plan, and worked out again: taking the file in the library for
            # the old one would move the new file to Backups.
            data = item['data']
            same = bool(data.get('by')) and data.get('rel') in data['by']
            if bool(data.get('same_name')) != same:
                handle.item(item, data=dict(data, same_name=same))
        already = self._tray_files(transfer_id)
        links = self._tray_oddments(transfer_id)[0]
        if not items and not already and not links:
            text = ('Nothing to keep: this copy replaced no file.' if status == 'completed'
                    else f"Nothing to keep: the copy ended ({status}) and had replaced no file.")
            handle.stage(S.IDENTIFY, S.PASSED, text)
            handle.record('identify.nothing', text, records.SKIPPED,
                          'the copy replaced no file', status=status)
            self._tidy_tray(transfer, status)
            self._close(handle, S.COMPLETED, text)
            return out
        self._say_identified(handle, items, extra=len(already))

        # ---- guard ----------------------------------------------------------
        handle.stage(S.GUARD, S.RUNNING)
        handle.moving = True
        expected_at = float(((waiting or {}).get('options') or {}).get('expected_at') or 0)
        cleared: List[Dict[str, Any]] = []
        proven = unproven = 0
        kept_before = self._kept_before(transfer_id, handle.id)
        for item in items:
            data = item['data']
            if item['state'] != ITEM_PLANNED and item['action'] != ASIDE:
                continue
            by = [os.path.join(dest, name) for name in data.get('by') or []]
            item_since = float(data.get('since') or since or expected_at or 0)
            came = bool(by) and all(arrived(path, item_since) for path in by)

            if item['action'] == ASIDE:
                if came:
                    cleared.append(item)        # already in the tray; file it
                    proven += 1
                else:
                    unproven += 1
                    stuck = self._return_aside(handle, [item], dest)
                    if stuck:
                        out['errors'].append(f"{data.get('rel')}: could not be put back")
                    else:
                        out['put_back'].append(data.get('rel'))
                continue

            old = data.get('rel') or ''
            if os.path.islink(item['from_path']):
                # Moved, it would keep nothing: the data is where it points.
                self._leave(handle, item, out, A_LINK, say)
                continue
            if not os.path.isfile(item['from_path']):
                in_tray = os.path.join(tray, old)
                if status == 'completed' and not handle.rehearsal \
                        and not data.get('same_name') and os.path.isfile(in_tray):
                    # A try that was cut short proved its replacement and moved
                    # it. It is filed from where it is, not moved again.
                    handle.item(item, to_path=in_tray, method=file_facts.RENAMED)
                    out['sidecars' if data.get('sidecar_of') else 'moved'].append(old)
                    if not data.get('sidecar_of'):
                        say(f"{REPLACED_PREFIX}{old}")
                elif not data.get('same_name'):
                    handle.left(item, 'already kept, before the restart'
                                if os.path.normpath(item['from_path']) in kept_before
                                else 'already gone')
                continue
            if handle.rehearsal:
                handle.left(item, 'test mode: rehearsed, not moved')
                say(f"🧪 Would move the old version to Backups: {old}")
                continue
            if status != 'completed':
                if data.get('same_name') and old in already:
                    continue            # its new file did land: the original is in the tray
                self._leave(handle, item, out, f"the copy did not finish ({status})", say)
                continue
            if data.get('same_name'):
                # rsync moves a same-name file into the tray itself, as the new
                # one lands. The file in the library now IS the new one.
                continue
            if not came:
                unproven += 1
                self._leave(handle, item, out, NOT_ARRIVED, say)
                continue
            proven += 1
            cleared.append(item)

        if handle.rehearsal:
            handle.record('guard.test_mode', 'Test mode: nothing is moved.', records.SKIPPED,
                          'test mode', planned=len(items))
        if status == 'completed' and (proven or unproven):
            handle.record(
                'guard.arrival',
                f"{proven} new file(s) proven on disk"
                + (f", {unproven} did not arrive: their old files stay." if unproven else '.'),
                records.OK if proven else records.SKIPPED,
                None if proven else NOT_ARRIVED, proven=proven, not_arrived=unproven)
        elif status != 'completed':
            handle.record('guard.arrival',
                          f"The copy did not finish ({status}), so planned files stay.",
                          records.SKIPPED, f"copy {status}")

        to_move = [item for item in cleared if item['action'] == KEEP]
        if to_move:
            state, sentence, streams = self._watching([i['from_path'] for i in to_move])
            if state == 'watched':
                watched = {os.path.normpath(s.get('path') or '') for s in streams}
                # A sidecar goes or stays with its video.
                held = {i['data'].get('rel') for i in to_move
                        if os.path.normpath(i['from_path']) in watched}
                for item in list(to_move):
                    if (item['data'].get('rel') in held
                            or item['data'].get('sidecar_of') in held):
                        to_move.remove(item)
                        cleared.remove(item)
                        self._leave(handle, item, out, WATCHED, say)
                handle.record('guard.playback', sentence + ' Those files stay for now.',
                              records.SKIPPED, 'being watched', left=len(held))
            elif state == 'clear':
                handle.record('guard.playback', sentence, files=len(to_move))
            else:
                handle.record('guard.playback', sentence, records.SKIPPED, sentence)
        handle.stage(S.GUARD, S.PASSED,
                     f"{len(cleared)} file(s) may move"
                     + (f", {len(out['left'])} stay" if out['left'] else '') + '.')

        # ---- move -----------------------------------------------------------
        handle.stage(S.MOVE, S.RUNNING)
        for item in to_move:
            old = item['data'].get('rel') or ''
            target = os.path.join(tray, old)
            try:
                method = _finish_move(item['from_path'], target)
            except OSError as error:
                out['errors'].append(f"{old}: {error}")
                handle.failed(item, str(error))
                handle.record('move.failed', f"Could not move {os.path.basename(old)}: {error}",
                              records.FAILED, str(error), file=item.get('library_path'))
                say(f"⚠️  Could not move the old version to Backups: {old} ({error})")
                continue
            handle.item(item, to_path=target, method=method)
            # A folder the old file was alone in is not left behind empty.
            file_facts.prune_empty_folders(os.path.dirname(item['from_path']), dest)
            if item['data'].get('sidecar_of'):
                out['sidecars'].append(old)
            else:
                out['moved'].append(old)
                say(f"{REPLACED_PREFIX}{old}")

        if status != 'completed':
            self._return_unreplaced(handle, dest, tray, already, out)
        versions, bytes_moved = self._file_tray(handle, transfer, status, tray, items, out)
        handle.stage(S.MOVE, S.PASSED if not out['errors'] else S.FAILED,
                     self._moved_sentence(out, versions))

        # ---- file, verify, finish ------------------------------------------
        self._index_versions(handle, versions, out)
        self._verify(handle, self._kept_checks(self.store.items(handle.id)))
        self._tell_kept(handle, versions,
                        f"A sync of {label} replaced {self._plural(out['files'], 'file')}, "
                        f"which {'is' if out['files'] == 1 else 'are'} now restorable",
                        transfer_id)
        handle.stage(S.FINISH, S.RUNNING)
        if versions and not handle.rehearsal:
            swept = self.auto_delete(trigger='after a sync', parent_run_id=handle.id)
            if swept.get('ran'):
                handle.record('finish.auto_delete',
                              f"Auto-delete ran: {swept.get('deleted_count', 0)} old version(s) "
                              f"removed.", run=swept.get('run_id'),
                              deleted=swept.get('deleted_count', 0),
                              freed=swept.get('reclaimed', 0))
            else:
                handle.record('finish.auto_delete', 'Auto-delete did not run.',
                              records.SKIPPED, swept.get('why') or 'not due')
        else:
            handle.record('finish.auto_delete', 'Auto-delete did not run.', records.SKIPPED,
                          'test mode' if handle.rehearsal else 'nothing new was kept')
        handle.stage(S.FINISH, S.PASSED, 'Done.')

        handle.finish_writing()
        counts = self.store.item_counts(handle.id)
        if handle.rehearsal:
            state, message = S.REHEARSED, 'Test mode: checked, nothing moved.'
        elif counts.get(ITEM_FAILED) and not counts.get(ITEM_DONE):
            state, message = S.FAILED_STATE, self._moved_sentence(out, versions)
        elif counts.get(ITEM_FAILED) or out['errors']:
            state, message = S.PARTIAL, self._moved_sentence(out, versions)
        else:
            state, message = S.COMPLETED, self._moved_sentence(out, versions)
        self._close_surely(handle, state, message, bytes_moved)
        return out

    def _kept_before(self, transfer_id: str, not_run: str) -> set:
        """The old files an earlier, cut-short try of this copy already filed."""
        earlier = self.store.latest_for_transfer(transfer_id, [S.SYNC, S.EXPLORE],
                                                 not_run=not_run)
        if not earlier or not self._was_cut_short(earlier):
            return set()
        return {os.path.normpath(item['from_path'])
                for item in self.store.items(earlier['run_id'])
                if item['state'] == ITEM_DONE and item.get('from_path')}

    def _return_unreplaced(self, handle, dest: str, tray: str, already: Sequence[str],
                           out: Dict[str, Any]) -> None:
        """
        Put back what rsync had moved aside for a file that never landed.

        rsync moves the old file away and the new one in as two steps. A copy
        that stopped between them left the library with neither.
        """
        for rel in already:
            home, full = os.path.join(dest, rel), os.path.join(tray, rel)
            if not dest or handle.rehearsal or os.path.lexists(home) \
                    or not os.path.isfile(full) or self._another_copy(home):
                continue
            try:
                file_facts.move_file(full, home)
            except OSError:
                continue                # filed as a version instead
            out['put_back'].append(rel)
            handle.record('move.put_back',
                          f"Put back where it was, its replacement never came: "
                          f"{os.path.basename(rel)}", file=rel)

    def _plan_items(self, handle, transfer: Dict[str, Any],
                    replace_plan: Optional[Dict[str, Any]],
                    waiting: Optional[Dict[str, Any]], explore: bool) -> List[Dict[str, Any]]:
        """The planned keeps of this copy that are not written down yet."""
        dest = transfer.get('dest_path') or ''
        planned: List[Dict[str, Any]] = []
        if replace_plan and replace_plan.get('replaced') and \
                os.path.normpath(replace_plan.get('dest_path') or '') == os.path.normpath(dest):
            for entry in replace_plan['replaced']:
                old = entry.get('old') or ''
                names = [old] + list(entry.get('by') or []) + list(entry.get('sidecars') or [])
                if not old or not all(validate_relative_path(n) for n in names):
                    handle.record('identify.refused', f"Unsafe path in the plan: {old!r}",
                                  records.FAILED, 'unsafe path', file=old)
                    continue
                shared = {'by': list(entry.get('by') or []), 'since': entry.get('since')}
                planned.append(self._keep_item(
                    os.path.join(dest, old), KEEP, data=dict(shared, rel=old, plan=entry)))
                for sidecar in entry.get('sidecars') or []:
                    if os.path.isfile(os.path.join(dest, sidecar)):
                        planned.append(self._keep_item(
                            os.path.join(dest, sidecar), KEEP,
                            data=dict(shared, rel=sidecar, sidecar_of=old)))
        elif replace_plan and replace_plan.get('replaced'):
            handle.record('identify.refused',
                          'The plan was made for another folder, so nothing was moved.',
                          records.FAILED, 'plan is for another folder')

        if not waiting:
            # The try before this one wrote down what the arrivals replace, and
            # left those files where they were: a retry of an Explore download,
            # or a settle that was cut short.
            named = {os.path.normpath(line['from_path']) for line in planned}
            for item, since in self._left_by_earlier_try(transfer['transfer_id'], explore,
                                                         handle.id):
                if os.path.normpath(item['from_path']) in named:
                    continue
                line = self._keep_item(
                    item['from_path'], item['action'],
                    data=dict(item['data'], since=item['data'].get('since') or since))
                line.update(size=item.get('size'))
                if item['action'] == ASIDE:
                    line.update(to_path=item.get('to_path'))
                planned.append(line)
        return planned

    def _left_by_earlier_try(self, transfer_id: str, explore: bool,
                             not_run: Optional[str] = None) -> List[Tuple[Dict[str, Any], Any]]:
        """
        Old files an earlier try of this copy planned to keep and did not.

        For an Explore download: every one it left in place. For any copy whose
        settle was cut short: also the ones it had not come to, and the ones
        it had moved as far as the tray.
        """
        # The run asking is itself the newest for this copy: look past it.
        earlier = self.store.latest_for_transfer(
            transfer_id, [S.EXPLORE if explore else S.SYNC], not_run=not_run)
        if not earlier or earlier['state'] in S.LIVE_STATES:
            return []
        cut_short = self._was_cut_short(earlier)
        if not explore and not cut_short:
            return []
        options = earlier.get('options') or {}
        since = options.get('expected_at') or options.get('planned_at')
        closed = _moment(earlier.get('finished_at'))
        left: List[Tuple[Dict[str, Any], Any]] = []
        for item in self.store.items(earlier['run_id']):
            path, rel = item.get('from_path'), item['data'].get('rel')
            if not path or not rel:
                continue
            here = os.path.isfile(path)
            if item['action'] == KEEP and item['state'] == ITEM_SKIPPED:
                if here and explore and not (item.get('reason') == WATCHED
                                             and self._touched_since(path, item, closed)):
                    left.append((item, since))
            elif cut_short and item['state'] == ITEM_PLANNED and item['action'] in (KEEP, ASIDE):
                if here or os.path.lexists(item.get('to_path') or os.path.join(
                        self.tray(transfer_id), rel)):
                    left.append((item, since))
        return left

    @staticmethod
    def _touched_since(path: str, item: Dict[str, Any], closed: Optional[float]) -> bool:
        """Whether a file left for a viewer is no longer that same file."""
        try:
            stat = os.stat(path)
        except OSError:
            return True
        return stat.st_size != (item.get('size') or stat.st_size) or (
            closed is not None and stat.st_ctime > closed + _CLOCK_SLACK_SECONDS)

    def _leave(self, handle, item: Dict[str, Any], out: Dict[str, Any], why: str,
               say: Callable[[str], None]) -> None:
        handle.left(item, why)
        old = item['data'].get('rel') or ''
        if item['data'].get('sidecar_of'):
            return
        out['left'].append({'old': old, 'why': why, 'item': item['data'].get('plan')})
        handle.record('move.left', f"Left in the library, {why}: {os.path.basename(old)}",
                      records.SKIPPED, why, file=item.get('library_path'))
        if why == WATCHED:
            say(f"Left in place, it is being watched: {old}")
        elif why == NOT_ARRIVED:
            say(f"Left in place, its replacement did not arrive: {old}")

    def _file_tray(self, handle, transfer: Dict[str, Any], status: str, tray: str,
                   items: List[Dict[str, Any]], out: Dict[str, Any]) -> Tuple[List[Any], int]:
        """File everything in the tray as versions and tie each file to its line."""
        if handle.rehearsal:
            return [], 0
        for rel in self._tray_oddments(transfer['transfer_id'])[0]:
            spot = os.path.normpath(os.path.join(tray, rel))
            if self._drop_link(handle, tray, rel):
                out['links'] += 1
                for item in items:
                    if spot == os.path.normpath(item.get('to_path') or os.path.join(
                            tray, item['data'].get('rel') or '')):
                        handle.left(item, 'it was a link, not a file: removed, nothing to keep',
                                    to_path=None)
        explore = handle.kind == S.EXPLORE
        with self._filing():
            result = self.sorter.sort_transfer(
                transfer, reason=S.REASON_EXPLORE if explore else S.REASON_SYNC,
                keep_fragments=status in ('failed', 'cancelled'),
                context=self._context(handle))
        out['errors'].extend(result.errors)
        for problem in result.unmoved:
            out['errors'].append(f"{os.path.basename(problem['source'])}: {problem['error']}")
            handle.record('move.failed',
                          f"Could not file {os.path.basename(problem['source'])}: "
                          f"{problem['error']}", records.FAILED, problem['error'])
        by_tray = {os.path.normpath(i['to_path']): i for i in items if i.get('to_path')}
        same_name = {os.path.normpath(os.path.join(tray, i['data'].get('rel') or '')): i
                     for i in items if i['data'].get('same_name')}
        dest = transfer.get('dest_path') or ''
        extra: List[Dict[str, Any]] = []
        total = 0
        for version in result.captures:
            for kept in version.files:
                total += kept.get('file_size') or 0
                source = os.path.normpath(kept['source'])
                item = by_tray.get(source) or same_name.get(source)
                if item is not None:
                    handle.done(item, to_path=kept['kept_at'], capture_id=version.capture_id,
                                method=item.get('method') or kept.get('method'),
                                size=kept.get('file_size'))
                    continue
                # rsync put this one in the tray itself: a same-name file the
                # new copy took the place of.
                rel = os.path.relpath(source, tray).replace(os.sep, '/')
                line = self._keep_item(os.path.join(dest, rel), KEEP,
                                       data={'rel': rel, 'by_rsync': True})
                line.update(state=ITEM_DONE, to_path=kept['kept_at'],
                            capture_id=version.capture_id, method=file_facts.RENAMED,
                            size=kept.get('file_size'))
                extra.append(line)
            where = version.identity.display if version.identity else (
                version.title or 'Unidentified')
            handle.record('move.kept',
                          f"Kept {self._plural(len(version.files), 'file')} of {where}.",
                          version=version.capture_id, where=where, kind=version.kind,
                          files=len(version.files), bytes=version.total_size)
        if extra:
            handle.plan(extra)
        # A same-name file rsync decided not to replace leaves nothing in the tray.
        for item in items:
            if item['data'].get('same_name') and item['state'] == ITEM_PLANNED:
                handle.left(item, 'rsync did not replace it: the two files are the same')
        if result.skipped:
            handle.record('move.failed',
                          f"{len(result.skipped)} file(s) stayed in the tray; the next "
                          f"pickup files them.", records.FAILED, 'not filed',
                          files=list(result.skipped)[:20])
        return list(result.captures), total

    def _tidy_tray(self, transfer: Dict[str, Any], status: str) -> None:
        """
        An empty tray goes; half-copied pieces of an unfinished copy stay for its retry.
        Never in test mode: the tray is in the shared Backups folder, and may
        hold the pieces a copy of the other DragonCP carries on from.
        """
        if test_mode_enabled():
            return
        try:
            self.sorter.sort_transfer(transfer, keep_fragments=status in ('failed', 'cancelled'))
        except Exception as error:  # noqa: BLE001 - housekeeping only
            logger.warning(f"Could not tidy the tray of {transfer.get('transfer_id')}: {error}")

    def _settle_simulation(self, transfer: Dict[str, Any]) -> None:
        """
        A simulation writes into its own sandbox, not the library, so anything
        it displaces is generated filler with no identity. Nothing is filed and
        no run is opened. Its tray is inside the sandbox too: removed when the
        copy finished, kept after a failure or a cancel so a retry can continue
        the half-copied file, as a real transfer's is.
        """
        if transfer.get('status') != 'completed':
            return
        from services.simulation_service import simulation_staging_dir
        try:
            shutil.rmtree(simulation_staging_dir(transfer['transfer_id']), ignore_errors=True)
        except Exception as error:  # noqa: BLE001 - housekeeping only
            logger.warning(f"Could not clear the simulation's staging folder: {error}")

    @staticmethod
    def _moved_sentence(out: Dict[str, Any], versions: Sequence[Any]) -> str:
        parts = []
        if out['files']:
            parts.append(f"kept {out['files']} old file(s) as {len(versions)} version(s)")
        if out['left']:
            parts.append(f"{len(out['left'])} left in the library")
        if out['put_back']:
            parts.append(f"{len(out['put_back'])} put back")
        if out.get('links'):
            parts.append(f"{out['links']} old link(s) removed")
        if out['errors']:
            parts.append(f"{len(out['errors'])} problem(s)")
        if not parts:
            return 'Nothing was moved.'
        text = ', '.join(parts) + '.'
        return text[0].upper() + text[1:]

    # ------------------------------------------------ on its own: displace

    def keeping(self, kind: str, *, label: str, source_ref: Optional[str] = None,
                actor: Optional[Actor] = None, summary: Optional[str] = None) -> 'KeepSession':
        """
        Start taking files out of a library, in one or more steps.

        For a caller whose work is several steps with something of its own in
        between (a repair keeps the copy in the way, moves the right one into
        place, keeps the next). All the steps are one run. Nothing is opened
        until the first file is kept, and the caller closes it:

            with engine.keeping(S.REPAIR, label='Example Show') as keep:
                result = keep.keep([path])
                ...
                keep.put_back([path], 'the move it made room for failed')
        """
        return KeepSession(self, kind, label, source_ref, actor or current_actor(), summary)

    def displace(self, paths: Sequence[str], kind: str, *, label: str,
                 source_ref: Optional[str] = None, actor: Optional[Actor] = None,
                 summary: Optional[str] = None,
                 should_stop: Optional[Callable[[], bool]] = None) -> Dict[str, Any]:
        """
        Take files out of a library and keep them, in one step.

        Each file moves straight into the version folder it belongs to. The
        caller already holds the folder (Explore refuses a repair while a sync
        writes there; the file manager and Edit tracks lock it themselves).

        Returns `ok` (every file was kept), `kept` (path -> version id),
        `failed` (path -> why), `kinds` (how many files went where), `versions`
        and `run_id`. A file that could not be kept is still where it was, and
        the caller must not remove it.
        """
        session = self.keeping(kind, label=label, source_ref=source_ref, actor=actor,
                               summary=summary)
        try:
            session.keep(paths, should_stop)
        except Exception:
            session.close()
            raise
        return session.close()

    def _keep_step(self, session: 'KeepSession', paths: Sequence[str],
                   should_stop: Optional[Callable[[], bool]] = None) -> Dict[str, Any]:
        """One step of a keep: identify, guard, move and write down these files."""
        handle, kind = session.handle, session.kind
        step: Dict[str, Any] = {'ok': False, 'kept': {}, 'failed': {}, 'versions': [],
                                'kinds': {'slot': 0, 'extras': 0, 'unsorted': 0},
                                'rehearsed': False, 'message': '', 'run_id': handle.id}
        paths = [os.path.normpath(p) for p in dict.fromkeys(paths or []) if p]

        def refuse(why: str) -> Dict[str, Any]:
            for path in paths:
                step['failed'].setdefault(path, why)
            step['message'] = why
            return step

        if not self.is_configured():
            handle.record('identify.refused', 'Backups has no folder set.', records.FAILED,
                          'Backups has no folder set')
            return refuse('Backups has no folder set.')

        # ---- identify -------------------------------------------------------
        handle.stage(S.IDENTIFY, S.RUNNING)
        items = handle.plan([self._keep_item(path, KEEP) for path in paths])
        for item in [i for i in items if not i.get('library')]:
            handle.failed(item, 'outside the library folders')
            step['failed'][item['from_path']] = 'outside the library folders'
            handle.record('identify.refused',
                          f"Refused, not inside a library: {os.path.basename(item['from_path'])}",
                          records.FAILED, 'outside the library folders')
        items = [item for item in items if item.get('library')]
        if not items:
            handle.stage(S.IDENTIFY, S.REFUSED, 'No file here is inside a library folder.')
            step['message'] = 'No file here is inside a library folder.'
            return step
        self._fill_run_identity(handle, [i for i in self.store.items(handle.id)
                                         if i.get('library')])
        self._say_identified(handle, items)

        # ---- guard ----------------------------------------------------------
        handle.stage(S.GUARD, S.RUNNING)
        if not session.guard_said:
            session.guard_said = True
            handle.record('guard.folder', 'The folder is held by whoever asked for this.',
                          records.SKIPPED, 'held by the caller')
        if handle.rehearsal:
            for item in items:
                handle.left(item, 'test mode: rehearsed, not moved')
            handle.record('guard.test_mode', 'Test mode: nothing is moved.', records.SKIPPED,
                          'test mode', planned=len(items))
            handle.stage(S.GUARD, S.PASSED, 'Test mode: every check ran, nothing moves.')
            step.update(ok=True, rehearsed=True, message='Test mode: nothing was moved.')
            return step
        # All of them or none: half a delete or half a repair because one of
        # the files is on somebody's screen helps nobody.
        why = self._watched_by(handle, [item['from_path'] for item in items])
        if why:
            for item in items:
                handle.left(item, WATCHED)
            handle.stage(S.GUARD, S.REFUSED, why)
            return refuse(why)
        entries = []
        for item in items:
            gone = ('it is a link, not a file' if os.path.islink(item['from_path']) else
                    '' if os.path.isfile(item['from_path']) else 'no longer there')
            if gone:
                handle.left(item, gone)
                step['failed'][item['from_path']] = gone
                continue
            entries.append(self._entry_for(item))
        handle.stage(S.GUARD, S.PASSED, f"{len(entries)} file(s) may move.")

        # ---- move -----------------------------------------------------------
        handle.stage(S.MOVE, S.RUNNING)
        if should_stop is not None and should_stop():
            for item in items:
                if item['state'] == ITEM_PLANNED:
                    handle.left(item, 'stopped before it moved')
            handle.stage(S.MOVE, S.PASSED, 'Stopped before anything moved.')
            return refuse('Stopped before anything moved.')
        ref = S.REF_FOR_KIND.get(kind) or session.source_ref or handle.id
        context = self._context(handle)
        handle.moving = True
        with self._filing():
            filed = self.sorter.file_entries(
                entries, ref, S.REASON_FOR_KIND.get(kind, S.REASON_SYNC), context=context)
        by_source = {os.path.normpath(i['from_path']): i for i in items}
        for version in filed.captures:
            step['kinds'][version.kind] = step['kinds'].get(version.kind, 0) + len(version.files)
            for kept in version.files:
                session.bytes += kept.get('file_size') or 0
                item = by_source.get(os.path.normpath(kept['source']))
                if item is not None:
                    handle.done(item, to_path=kept['kept_at'], capture_id=version.capture_id,
                                method=kept.get('method'), size=kept.get('file_size'))
                step['kept'][os.path.normpath(kept['source'])] = version.capture_id
            where = version.identity.display if version.identity else (
                version.title or 'Unidentified')
            handle.record('move.kept',
                          f"Kept {self._plural(len(version.files), 'file')} of {where}.",
                          version=version.capture_id, where=where, kind=version.kind,
                          files=len(version.files), bytes=version.total_size)
        for problem in filed.unmoved:
            item = by_source.get(os.path.normpath(problem['source']))
            if item is not None:
                handle.failed(item, problem['error'])
            step['failed'][os.path.normpath(problem['source'])] = problem['error']
            handle.record('move.failed',
                          f"Could not keep {os.path.basename(problem['source'])}: "
                          f"{problem['error']}", records.FAILED, problem['error'])
        handle.stage(S.MOVE, S.PASSED if not filed.unmoved else S.FAILED,
                     f"Kept {len(step['kept'])} file(s)"
                     + (f", {len(filed.unmoved)} could not be kept" if filed.unmoved else '') + '.')

        # ---- file -----------------------------------------------------------
        out = {'errors': [], 'files': 0, 'versions': 0, 'bytes': 0, 'unsorted': 0}
        self._index_versions(handle, filed.captures, out)
        step['versions'] = [v.capture_id for v in filed.captures]
        if out['errors']:
            # Kept, but not listed: the caller is told, and a rebuild finds it.
            step['index_errors'] = out['errors']
        step['ok'] = not step['failed']
        step['message'] = (f"Kept {len(step['kept'])} file(s) in Backups"
                           + (f"; {len(step['failed'])} could not be kept"
                              if step['failed'] else '') + '.')
        return step

    def put_back(self, run_id: str, paths: Optional[Sequence[str]] = None,
                 because: str = '') -> Dict[str, Any]:
        """
        Return what a keep run took, because the caller's next step failed.

        A repair keeps the copy that is in the way and then moves the right one
        into place. If that move fails, the copy it removed has to come back,
        or the episode is in the library under neither name.

        Returns `returned` and `stuck` (paths). A file that cannot go back is
        still a kept version, listed and restorable.
        """
        out: Dict[str, Any] = {'returned': [], 'stuck': []}
        run = self.store.get(run_id)
        if not run:
            return out
        wanted = {os.path.normpath(p) for p in paths} if paths else None
        handle = self._handle_of(run)
        touched = set()
        for item in self.store.items(run_id):
            if item['action'] != KEEP or item['state'] != ITEM_DONE or not item.get('to_path'):
                continue
            if wanted is not None and os.path.normpath(item['from_path']) not in wanted:
                continue
            try:
                file_facts.move_file(item['to_path'], item['from_path'])
            except OSError as error:
                out['stuck'].append(item['from_path'])
                handle.record('move.put_back',
                              f"Could not put {os.path.basename(item['from_path'])} back: "
                              f"{error}. It is still a kept version.", records.FAILED,
                              str(error), file=item.get('library_path'))
                continue
            out['returned'].append(item['from_path'])
            touched.add(item.get('capture_id'))
            handle.left(item, f"put back: {because or 'the next step failed'}",
                        to_path=None, capture_id=None)
            handle.record('move.put_back',
                          f"Put back where it was: {os.path.basename(item['from_path'])}"
                          + (f" ({because})" if because else ''),
                          file=item.get('library_path'))
        for capture_id in touched:
            if capture_id:
                self._refresh_version(capture_id)
        if out['returned']:
            self.store.update(run_id, outcome_message=(
                f"{len(out['returned'])} file(s) were put back: "
                f"{because or 'the next step failed'}."))
        return out

    # ------------------------------------------------ on its own: replace_file

    def replace_file(self, path: str, incoming: str, kind: str = S.TRACK_EDIT, *,
                     label: Optional[str] = None, source_ref: Optional[str] = None,
                     actor: Optional[Actor] = None) -> Tuple[bool, str, Optional[str]]:
        """
        Put `incoming` at `path` and keep the file that was there.

        For Edit tracks: the rewritten file takes the original's name and the
        original becomes a kept version, as one step. If the new file cannot
        be placed, the original goes straight back.

        Returns (ok, message, version id). When it is not ok nothing changed:
        the original is at `path` and `incoming` is where the caller left it.
        """
        path = os.path.normpath(path)
        name = os.path.basename(path)
        try:
            handle = self._open(
                kind, label or name,
                f"{S.kind_label(kind)}: a new file takes the place of {name}; the original "
                f"is kept.", actor=actor, source_ref=source_ref)
        except Exception as error:  # noqa: BLE001 - nothing has been touched
            return False, f"Nothing was changed, the run could not be opened: {error}", None
        #: What the disk looks like so far. Filled in by the steps, read here.
        done: Dict[str, Any] = {}
        try:
            return self._replace_file(handle, path, incoming, kind, source_ref, done)
        except Exception as error:  # noqa: BLE001 - the run ends saying what is where
            handle.moving = True
            handle.record('move.failed', f"Stopped by an error: {error}", records.FAILED,
                          str(error))
            if done.get('placed'):
                said = (f"The new file is in place and the original is kept in Backups, but "
                        f"writing that down stopped: {error}")
                self._close_surely(handle, S.PARTIAL, said)
                return True, said, done['version_id']
            said = f"Nothing was changed: {error}"
            if not os.path.lexists(path) and done.get('kept_at'):
                said = (f"Stopped by an error: {error}. The original is not in the library; it "
                        f"is kept at {done['kept_at']}.")
            self._close_surely(handle, S.FAILED_STATE, said)
            return False, said, None

    def _replace_file(self, handle, path: str, incoming: str, kind: str,
                      source_ref: Optional[str],
                      done: Dict[str, Any]) -> Tuple[bool, str, Optional[str]]:
        name = os.path.basename(path)

        def refuse(why: str, state: str = S.REFUSED_STATE):
            self._close(handle, state, why)
            return False, why, None

        if not self.is_configured():
            return refuse('Backups has no folder set, so the original cannot be kept.')
        handle.stage(S.IDENTIFY, S.RUNNING)
        items = handle.plan([self._keep_item(path, KEEP)])
        item = items[0]
        if not item.get('library'):
            handle.failed(item, 'outside the library folders')
            handle.record('identify.refused', f"Refused, not inside a library: {name}",
                          records.FAILED, 'outside the library folders')
            return refuse(f"{name} is not inside a library folder.")
        if os.path.islink(path):
            handle.failed(item, A_LINK)
            return refuse(f"{name} is a link, not a file, so there is no original to keep.")
        if not os.path.isfile(path) or not os.path.isfile(incoming):
            handle.failed(item, 'a file is missing')
            return refuse('The original or the new file is no longer there.')
        self._fill_run_identity(handle, items)
        self._say_identified(handle, items)

        handle.stage(S.GUARD, S.RUNNING)
        handle.record('guard.folder', 'The folder is held by whoever asked for this.',
                      records.SKIPPED, 'held by the caller')
        if handle.rehearsal:
            handle.left(item, 'test mode: rehearsed, not moved')
            handle.record('guard.test_mode', 'Test mode: nothing is moved.', records.SKIPPED,
                          'test mode')
            self._close(handle, S.REHEARSED, 'Test mode: nothing was changed.')
            return True, 'Test mode: nothing was changed.', None
        why = self._watched_by(handle, [path])
        if why:
            handle.left(item, WATCHED)
            handle.stage(S.GUARD, S.REFUSED, why)
            return refuse(f"{why} Nothing was changed; try again once nobody is watching.")
        incoming_size = os.path.getsize(incoming)
        handle.stage(S.GUARD, S.PASSED, 'The original may move.')

        handle.stage(S.MOVE, S.RUNNING)
        ref = S.REF_FOR_KIND.get(kind) or source_ref or handle.id
        context, entry = self._context(handle), self._entry_for(item)
        # The two disk steps come first and touch no database in between. The
        # original is kept through a second name of its own, so its place in
        # the library is never empty: the new file takes it in one step.
        spare = f"{path}.{handle.id}{file_facts.PART_SUFFIX}"
        try:
            os.link(path, spare)
            entry['source'] = spare
        except OSError:
            spare = ''                  # a disk without hard links: moved out, then in
        handle.moving = True
        try:
            with self._filing():
                filed = self.sorter.file_entries(
                    [entry], ref, S.REASON_FOR_KIND.get(kind, S.REASON_TRACK_EDIT),
                    context=context)
            placed: Optional[OSError] = None
            if filed.captures and not filed.unmoved:
                done['kept_at'] = filed.captures[0].files[0]['kept_at']
                done['version_id'] = filed.captures[0].capture_id
                try:
                    os.replace(incoming, path)
                    done['placed'] = True
                except OSError as error:
                    placed = error
        finally:
            if spare and os.path.lexists(spare):
                os.unlink(spare)        # it was not kept; the original has its own name
        if not filed.captures or filed.unmoved:
            why = filed.unmoved[0]['error'] if filed.unmoved else 'nowhere to keep it'
            handle.failed(item, why)
            handle.record('move.failed', f"Could not keep the original of {name}: {why}",
                          records.FAILED, why)
            handle.stage(S.MOVE, S.FAILED, f"The original could not be kept: {why}")
            return refuse(f"The original could not be kept in Backups, so nothing was "
                          f"changed: {why}", S.FAILED_STATE)
        version = filed.captures[0]
        kept = version.files[0]
        handle.done(item, to_path=kept['kept_at'], capture_id=version.capture_id,
                    method=kept.get('method'), size=kept.get('file_size'))
        handle.record('move.kept', f"Kept the original of {name}.",
                      version=version.capture_id, files=1, bytes=kept.get('file_size'))
        if placed is not None:
            error = placed
            try:
                if not os.path.lexists(path):
                    file_facts.move_file(kept['kept_at'], path)
                shutil.rmtree(version.path, ignore_errors=True)
                self.layout.prune_empty_dirs(version.path)
                handle.left(item, 'put back: the new file could not be placed',
                            to_path=None, capture_id=None)
                handle.record('move.put_back', f"Put the original back: {name}", file=name)
            except OSError as second:
                handle.record('move.put_back',
                              f"Could not put the original back ({second}). It is kept as "
                              f"version {version.capture_id}.", records.FAILED, str(second))
                self._index_versions(handle, [version], {'errors': [], 'files': 0,
                                                         'versions': 0, 'bytes': 0,
                                                         'unsorted': 0})
            handle.record('move.failed', f"The new file could not take its place: {error}",
                          records.FAILED, str(error))
            handle.stage(S.MOVE, S.FAILED, f"The new file could not be placed: {error}")
            return refuse(f"The new file could not take the original's place: {error}",
                          S.FAILED_STATE)
        handle.record('move.placed', f"The new file is in place: {name}.", file=name,
                      bytes=incoming_size)
        handle.stage(S.MOVE, S.PASSED, 'The original is kept and the new file is in its place.')

        out = {'errors': [], 'files': 0, 'versions': 0, 'bytes': 0, 'unsorted': 0}
        self._index_versions(handle, [version], out)
        placed_ok = os.path.isfile(path) and os.path.getsize(path) == incoming_size
        self._verify(handle, [
            (item, os.path.isfile(kept['kept_at']), 'the kept original is missing'),
            (item, placed_ok, 'the new file is not at the original name'),
        ])
        handle.stage(S.FINISH, S.PASSED, handle.policy.note(S.FINISH) or 'Done.')
        handle.record('finish.auto_delete', 'Auto-delete is not run for an edit.',
                      records.SKIPPED, 'never after a delete, a repair or an edit')
        if out['errors']:
            self._close_surely(
                handle, S.PARTIAL,
                f"The new file is in place and the original is kept in Backups, but the "
                f"index could not be written: {out['errors'][0]}", kept.get('file_size') or 0)
        else:
            self._close_surely(handle, S.COMPLETED, f"Kept the original of {name}.",
                               kept.get('file_size') or 0)
        return True, 'kept', version.capture_id

    def _watched_by(self, handle, paths: Sequence[str]) -> str:
        """Ask who is watching these files. The sentence naming them, or ''."""
        state, sentence, _streams = self._watching(paths)
        if state == 'watched':
            handle.record('guard.playback', sentence + ' Nothing was moved.', records.SKIPPED,
                          'being watched', files=len(paths))
            return sentence
        handle.record('guard.playback', sentence,
                      records.OK if state == 'clear' else records.SKIPPED,
                      None if state == 'clear' else sentence)
        return ''

    # --------------------------------------------- a track rename: no copy kept

    def note_in_place_edit(self, path: str, ok: bool, what: str, *,
                           source_ref: Optional[str] = None,
                           actor: Optional[Actor] = None) -> Optional[str]:
        """
        Write down that a file was edited where it is, with no copy kept.

        Renaming a track rewrites a few words inside the file. The old and new
        names are stored with the edit and in the file history, which is where
        Undo reads them, so no version is made here: only the record that it
        happened and how it ended. Returns the run id.
        """
        name = os.path.basename(path)
        handle = None
        try:
            handle = self._open(S.TRACK_RENAME, name,
                                f"Edit tracks renamed inside {name}; no copy is kept.",
                                actor=actor, source_ref=source_ref)
            items = handle.plan([self._keep_item(path, 'note')])
            self._fill_run_identity(handle, items)
            self._say_identified(handle, items)
            shared = False
            try:
                shared = os.stat(path).st_nlink > 1
            except OSError:
                pass
            handle.stage(S.GUARD, S.PASSED if not shared else S.FAILED,
                         'The file shares its data with nothing else.' if not shared
                         else 'The file shares its data with another name.')
            if ok:
                handle.done(items[0])
                self._close(handle, S.COMPLETED, what or 'Renamed in place.')
            else:
                handle.failed(items[0], what or 'the edit failed')
                self._close(handle, S.FAILED_STATE, what or 'The edit failed.')
            return handle.id
        except Exception as error:  # noqa: BLE001 - a note never fails the edit
            logger.warning(records.readable(f"Could not record the in-place edit of {name}: {error}"))
            if handle is not None:
                self._close_surely(
                    handle, S.PARTIAL if ok else S.FAILED_STATE,
                    f"The edit {'was made' if ok else 'failed'}, but not all of it could be "
                    f"written down: {error}")
            return None

    # ------------------------------------------------------------ shared pieces

    def _keep_item(self, path: str, action: str,
                   data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """One file's line: where it is and what it is."""
        identity = file_facts.describe_path(self.config, path)
        size, _mtime = file_facts.stat_facts(path)
        line: Dict[str, Any] = {'action': action, 'from_path': path, 'size': size,
                                'role': file_facts.role_of(os.path.basename(path)),
                                'data': dict(data or {})}
        if identity is not None:
            line.update(library=identity.library, library_path=identity.library_path,
                        title=identity.title, season_number=identity.season,
                        episode_number=identity.episode, role=identity.role)
            line['data']['where'] = identity.where
            line['data']['level'] = identity.level
        return line

    def _entry_for(self, item: Dict[str, Any]) -> Dict[str, Any]:
        """A file line as the filing step takes it."""
        library_path = item.get('library_path') or ''
        identity = file_facts.describe(item['library'], library_path)
        keep_as = library_path
        if identity.level in (file_facts.LEVEL_SEASON, file_facts.LEVEL_TITLE) and \
                library_path.startswith(identity.title + '/'):
            # Inside a title's extras, the path below the title folder is kept.
            keep_as = library_path[len(identity.title) + 1:]
        return {'source': item['from_path'], 'library': item['library'],
                'library_path': library_path, 'identity': identity, 'keep_as': keep_as,
                'original_path': item['from_path'].replace(os.sep, '/')}

    def _context(self, handle) -> Dict[str, Any]:
        run = self.store.get(handle.id) or {}
        return {'run_id': handle.id, 'origin': handle.kind,
                'title_ref': self.title_ref(run.get('media_title_id')),
                'actor': run.get('requested_by_name')}

    def _handle_of(self, run: Dict[str, Any]):
        from .engine import Handle
        return Handle(self, run)

    def _title_of(self, folder: str, library: str, fallback: Optional[str] = None) -> Optional[str]:
        """The title folder a path sits in, read from the path."""
        found = file_facts.locate(self.config, os.path.join(folder, '_'))
        if found is not None:
            return found[1].split('/')[0]
        return fallback

    @staticmethod
    def _season_of(folder: str) -> Optional[int]:
        return season_number_from_folder(os.path.basename((folder or '').rstrip('/')))

    def _fill_run_identity(self, handle, items: Sequence[Dict[str, Any]]) -> None:
        """Name the run after the media its files belong to, when they agree."""
        libraries = {i.get('library') for i in items if i.get('library')}
        titles = {i.get('title') for i in items if i.get('title')}
        seasons = {i.get('season_number') for i in items}
        if len(libraries) != 1:
            return
        fields: Dict[str, Any] = {'library': next(iter(libraries))}
        if len(titles) == 1:
            fields['title'] = next(iter(titles))
            fields['media_title_id'] = self.resolve_title(fields['library'], fields['title'])
            if len(seasons) == 1 and next(iter(seasons)) is not None:
                fields['season_number'] = next(iter(seasons))
        self.store.update(handle.id, **fields)

    def _say_identified(self, handle, items: Sequence[Dict[str, Any]], extra: int = 0) -> None:
        """The Identify stage's record: each file, its path and its media."""
        listed = [{'file': item.get('library_path') or item.get('from_path'),
                   'library': item.get('library'),
                   'belongs_to': (item.get('data') or {}).get('where'),
                   'role': item.get('role')} for item in items]
        unplaced = [entry for entry, item in zip(listed, items)
                    if (item.get('data') or {}).get('level') == file_facts.LEVEL_UNKNOWN]
        text = f"Identified {self._plural(len(items), 'file')}"
        if extra:
            text += f", plus {extra} the copy already moved aside"
        handle.stage(S.IDENTIFY, S.PASSED, text + '.', {'files': listed[:200]})
        handle.record('identify.files', text + '.', files=listed[:100], count=len(items),
                      already_aside=extra or None)
        if unplaced:
            handle.record('identify.unidentified',
                          f"{len(unplaced)} file(s) match no movie or episode; they are kept "
                          f"in Unidentified.", records.SKIPPED, 'no media identity',
                          files=unplaced[:50])

    def _index_versions(self, handle, versions: Sequence[Any], out: Dict[str, Any],
                        own_stage: bool = True) -> None:
        """
        The File stage: index each version made and write its record.

        `own_stage` False is for a swap, whose File stage also writes down the
        version that left; it sets the stage itself.
        """
        if not versions:
            if own_stage:
                handle.skip(S.FILE, 'Nothing was kept, so there is nothing to write down.')
            return
        if own_stage:
            handle.stage(S.FILE, S.RUNNING)
        try:
            run = self.store.get(handle.id) or {}
        except Exception:  # noqa: BLE001 - only the title's id is read from it
            run = {}
        failed = 0
        for version in versions:
            where = version.identity.display if version.identity else (
                version.title or 'Unidentified')
            try:
                self.backups.index_sorted(version, media_title_id=self._title_id_of(version, run))
            except Exception as error:  # noqa: BLE001 - files are placed; the index is rebuildable
                failed += 1
                out['errors'].append(f"{version.capture_id}: {error}")
                handle.record('file.version',
                              f"Kept {where}, but could not index it: {error}",
                              records.FAILED, str(error), version=version.capture_id)
                continue
            out['versions'] += 1
            out['files'] += len(version.files)
            out['bytes'] += version.total_size
            if version.kind == 'unsorted':
                out['unsorted'] += len(version.files)
                handle.record('file.unidentified',
                              f"{self._plural(len(version.files), 'file')} kept in Unidentified.",
                              version=version.capture_id, files=len(version.files))
            handle.record('file.version',
                          f"Written down: {where}, {self._plural(len(version.files), 'file')}.",
                          version=version.capture_id, where=where, kind=version.kind,
                          reason=version.reason, files=len(version.files),
                          paths=[f.get('library_path') for f in version.files][:20])
        if own_stage:
            handle.stage(S.FILE, S.FAILED if failed else S.PASSED,
                         f"{len(versions) - failed} version(s) written down"
                         + (f", {failed} could not be indexed" if failed else '') + '.')

    def _title_id_of(self, version, run: Dict[str, Any]) -> Optional[int]:
        if not version.library or not version.title:
            return None
        if run.get('media_title_id') is not None and run.get('title') == version.title:
            return run['media_title_id']
        return self.resolve_title(version.library, version.title)

    def _refresh_version(self, capture_id: str) -> None:
        """Re-read a version after files left it; an emptied one is removed."""
        row = self.captures.get(capture_id)
        if not row:
            return
        try:
            path = self.layout.absolute(row['capture_path'])
        except Exception:  # noqa: BLE001 - outside Backups: not ours to touch
            return
        state = self._folder_state_of(path)
        if state == UNKNOWN:
            return                 # could not look: the row stays, a check reads it later
        if state == GONE:
            shutil.rmtree(path, ignore_errors=True)
            self.layout.prune_empty_dirs(path)
            self.captures.delete(capture_id)
            return
        try:
            self.indexer.reindex_capture(capture_id)
        except Exception as error:  # noqa: BLE001
            logger.warning(f"Could not re-read version {capture_id}: {error}")

    def _folder_state_of(self, folder: str) -> str:
        """
        What the disk says about a version folder: it holds files, it is gone
        (absent, or read in full and empty), or it cannot be told.

        Everything that removes a version folder or its index row because
        "nothing is left in it" asks here. A folder that could not be read is
        never empty: a listing that failed for a moment would otherwise delete
        the files that stayed in it.
        """
        try:
            return self.indexer.folder_state(self.layout.relative(folder))
        except Exception:  # noqa: BLE001 - outside the Backups folder, or no folder set
            return UNKNOWN

    @staticmethod
    def _kept_checks(items: Iterable[Dict[str, Any]]):
        """Verify: each kept file is in Backups, and no longer where it was."""
        for item in items:
            if item['action'] not in (KEEP, ASIDE) or item['state'] != ITEM_DONE:
                continue
            data = item.get('data') or {}
            kept = bool(item.get('to_path')) and os.path.isfile(item['to_path'])
            yield item, kept, 'the kept file is not in Backups'
            if kept and not (data.get('by_rsync') or data.get('same_name')):
                yield (item, not os.path.lexists(item['from_path']),
                       'the old file is still in the library')

    def _tell_kept(self, handle, versions: Sequence[Any], summary: str,
                   source: Optional[str]) -> None:
        """Activity: versions came into existence, and where from."""
        self._tell_kept_ids(handle, [v.capture_id for v in versions], summary, source)

    def _tell_kept_ids(self, handle, ids: Sequence[str], summary: str,
                       source: Optional[str]) -> None:
        if not ids:
            return
        try:
            items = []
            for capture_id in ids:
                row = self.captures.get(capture_id)
                if row:
                    items.append(self.backups.describe_capture_for_removal(row))
            if not items:
                return
            with acting_as(AUTO_BACKUP):
                activity('backup.capture', summary, target_type='backup_capture',
                         target_id=source, detail=dict(summarise_created(items),
                                                       backup_run=handle.id))
            handle.record('finish.told', 'Written to Activity.', versions=len(ids))
        except Exception as error:  # noqa: BLE001 - a note, never the keep
            handle.record('finish.told', f"Could not write to Activity: {error}",
                          records.FAILED, str(error))


def _one_move_per_file(moves: Optional[Sequence[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """
    The planned moves with one line per local file.

    A file that holds several episodes is replaced by several arrivals. As
    separate lines each arrival would be proven alone, and the file would
    leave when the first one landed (and be "moved" again for the others).
    `by` may be one name or a list; it comes back as a list without repeats.
    """
    merged: Dict[str, Dict[str, Any]] = {}
    for move in moves or []:
        rel = move.get('rel_path')
        if not rel:
            continue
        by = move.get('by') or []
        names = [by] if isinstance(by, str) else list(by)
        line = merged.get(rel)
        if line is None:
            line = merged[rel] = dict(move, by=[])
        elif move.get('since') and not line.get('since'):
            line['since'] = move['since']
        line['by'].extend(name for name in names if name and name not in line['by'])
    return list(merged.values())


def _blocks(old_rel: str, new_rel: str) -> bool:
    """
    Whether the old file stands where the new file has to land.

    True when one path runs through the other: the old file sits in a folder
    with the new file's name, or the old file has the name of a folder the new
    one needs. The same name is not a block: rsync swaps that itself.
    """
    old_rel, new_rel = old_rel.strip('/'), new_rel.strip('/')
    return old_rel.startswith(new_rel + '/') or new_rel.startswith(old_rel + '/')
