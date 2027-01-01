#!/usr/bin/env python3
"""
Back up now: a copy of a library file, because an admin asked for one.

Every other way into Backups moves a file that is leaving the library anyway.
This one copies, and that is the rule the whole file follows: the file in the
library is only ever read. It is not moved, not renamed, not linked to. A link
would look like a second copy and change together with the first.

A copy is written to its own folder inside Backups (`.manual-copies/<run>`),
read back and compared, and only then filed as a kept version. A run that is
stopped or cut short by a restart leaves at most that folder behind, and the
next start of the live DragonCP empties it.

What was made by hand is told apart by its reason, which is in the manifest,
in the name of the version's folder and in the index.
"""

import errno
import hashlib
import logging
import os
import shutil
import sqlite3
import stat
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from activity_log import OUTCOME_FAILED, OUTCOME_OK, OUTCOME_REFUSED, record as activity
from actor import Actor, acting_as, current_actor
from env_flags import test_mode_enabled
from models.backup_run import ITEM_DONE, ITEM_FAILED, ITEM_PLANNED
from services import records
from services.backups import files as file_facts
from services.backups.identity import is_media
from services.backups.layout import (
    MANUAL_COPIES_DIR, BackupPathNotConfigured, utc_now,
)
from services.local_files import disk
from services.local_files.paths import BadPath, split
from services.sizes import size_words
from telemetry import carry

from . import stages as S

logger = logging.getLogger(__name__)

COPY = 'copy'

#: The most videos one press copies: a long season is about 100 episodes.
MAX_VIDEOS = 300
#: Free space that stays on the Backups disk after the copies.
SPACE_MARGIN = 1 << 30
#: How often a running copy writes down how far it is.
PROGRESS_SECONDS = 2.0

READY = 'ready'
KEPT = 'kept'
BLOCKED = 'blocked'

ALREADY = 'already backed up by hand'
STOPPED = 'stopped before it was copied'

#: What a kept copy must hold to stand for the file. Info files and artwork
#: are left out: Sonarr and Radarr write those again whenever they like.
_COUNTS = (file_facts.ROLE_VIDEO, file_facts.ROLE_SUBTITLE)


class CannotCopy(ValueError):
    """What was asked for cannot be read as files of a library."""


class Changed(OSError):
    """The library file is not the one it was when the copy began."""

    def __init__(self, path: str):
        super().__init__(errno.EAGAIN, 'the file changed while it was being copied', path)


def told_as(state: str) -> str:
    """How the Activity page shows a run that ended like this. Partly done is not done."""
    if state in (S.COMPLETED, S.REHEARSED):
        return OUTCOME_OK
    return OUTCOME_REFUSED if state == S.REFUSED_STATE else OUTCOME_FAILED


@dataclass
class _Video:
    """One chosen video, with the subtitles and info files named after it."""
    path: str                                  # as asked for, inside the library
    full: str
    state: str = READY
    why: str = ''
    size: int = 0
    others: List[str] = field(default_factory=list)
    identity: Any = None
    facts: List[Tuple[str, int, int]] = field(default_factory=list)
    kept: Optional[Dict[str, Any]] = None

    @property
    def total(self) -> int:
        return sum(size for _path, size, _mtime in self.facts)


@dataclass
class _CopyPlan:
    library: str
    videos: List[_Video]
    blocked: str = ''
    free: Optional[int] = None

    def having(self, state: str) -> List[_Video]:
        return [video for video in self.videos if video.state == state]

    @property
    def bytes(self) -> int:
        return sum(video.total for video in self.having(READY))

    @property
    def room(self) -> bool:
        return self.free is None or self.free - self.bytes >= SPACE_MARGIN

    @property
    def seen(self) -> str:
        """Which files, in which state: the run refuses anything else than this."""
        told = hashlib.sha1()
        for video in self.videos:
            told.update(repr((video.path, video.state, sorted(video.facts))).encode(
                'utf-8', 'surrogatepass'))
        return told.hexdigest()

    @property
    def label(self) -> str:
        wheres = list(dict.fromkeys(video.identity.where for video in self.videos
                                    if video.identity is not None))
        if len(wheres) == 1:
            return wheres[0]
        titles = {video.identity.title for video in self.videos if video.identity is not None}
        count = f"{len(self.videos)} files"
        return f"{next(iter(titles))}: {count}" if len(titles) == 1 else count


def _facts(path: str) -> Tuple[int, int, int]:
    """What says that a file is still the same one: size, time, and which file."""
    seen = os.lstat(path)
    if not stat.S_ISREG(seen.st_mode):
        raise Changed(path)
    return seen.st_size, seen.st_mtime_ns, seen.st_ino


def _is_there(path: Optional[str], size: Optional[int]) -> bool:
    """Whether a kept file is on disk with its size. An empty one counts too."""
    try:
        seen = os.stat(path or '')
    except OSError:
        return False
    return stat.S_ISREG(seen.st_mode) and seen.st_size == (size or 0)


class ManualMixin:
    """The engine's "Back up now"."""

    # --------------------------------------------------------------- the plan

    def plan_backup(self, library: str, paths: Sequence[str]) -> Dict[str, Any]:
        """
        What "Back up now" would copy, how much room that takes, and which
        older version it pushes out of the ones auto-delete keeps. Reads only.
        """
        plan = self._copy_plan(library, paths)
        running = self._copying
        return {
            'library': plan.library, 'label': plan.label, 'seen': plan.seen,
            'files': [self._public_video(video) for video in plan.videos],
            'copy_bytes': plan.bytes, 'free_bytes': plan.free, 'spare_bytes': SPACE_MARGIN,
            'room': plan.room, 'blocked': plan.blocked or None,
            'pushes_out': self._pushed_out(plan), 'test_mode': test_mode_enabled(),
            'running': running[0] if running else None,
        }

    @staticmethod
    def _public_video(video: _Video) -> Dict[str, Any]:
        return records.readable({
            'path': video.path, 'name': os.path.basename(video.path),
            'where': video.identity.where if video.identity is not None else None,
            'size': video.size, 'others': len(video.others), 'total': video.total,
            'state': video.state, 'why': video.why, 'kept': video.kept})

    def _copy_plan(self, library: str, paths: Sequence[str]) -> _CopyPlan:
        root = self.library_root(library)
        if not root:
            raise CannotCopy('No folder is set for that library.')
        paths = list(dict.fromkeys(self._clean(path) for path in paths or []
                                   if isinstance(path, str)))
        if not paths:
            raise CannotCopy('Pick at least one video.')
        if len(paths) > MAX_VIDEOS:
            raise CannotCopy(f"That is more than {MAX_VIDEOS} videos at once. Pick fewer.")
        root = os.path.normpath(os.path.abspath(root))
        plan = _CopyPlan(library, [self._video(library, root, path) for path in paths])
        # Two videos that differ only in their extension share their subtitles.
        # Kept twice in one version, those could not both be put back.
        taken: set = set()
        for video in plan.having(READY):
            video.others = [other for other in video.others if other not in taken]
            video.facts = [fact for fact in video.facts if fact[0] not in taken]
            taken.update(video.others)
        try:
            base = self.layout.base(create=False)
        except (BackupPathNotConfigured, OSError) as error:
            plan.blocked = ('Backups has no folder set.' if not self.is_configured()
                            else f"Backups cannot be used right now. {error}")
            return plan
        try:
            # The very first copy makes the folder; until then its parent answers.
            base = os.path.abspath(base)
            while not os.path.lexists(base) and os.path.dirname(base) != base:
                base = os.path.dirname(base)
            if not os.path.isdir(base):
                plan.blocked = 'The place set for Backups is not a folder.'
                return plan
            plan.free = shutil.disk_usage(base).free
        except OSError as error:
            plan.blocked = f"The Backups folder cannot be read right now ({error.strerror})."
        return plan

    @staticmethod
    def _clean(path: str) -> str:
        """A path from the browser, spelled one way. Raises CannotCopy when it is none."""
        try:
            parts = split(path)
        except BadPath as bad:
            raise CannotCopy(str(bad)) from bad
        if not parts:
            raise CannotCopy('Pick a video, not the whole library.')
        return '/'.join(parts)

    def _video(self, library: str, root: str, path: str) -> _Video:
        """One clean path, looked at on disk."""
        parts = path.split('/')
        full = os.path.join(root, *parts)
        video = _Video(path, full)

        def blocked(why: str) -> _Video:
            video.state, video.why = BLOCKED, why
            return video

        # No folder on the way may be a link: it could lead out of the library.
        if os.path.realpath(os.path.dirname(full)) != os.path.normpath(
                os.path.join(os.path.realpath(root), *parts[:-1])):
            return blocked('It is reached through a link. DragonCP leaves links alone.')
        if os.path.islink(full):
            return blocked('This is a link. DragonCP leaves links alone.')
        if not os.path.isfile(full):
            return blocked('It is not there any more.')
        if not is_media(parts[-1]):
            return blocked('This is not a video. Its subtitles and info files go along '
                           'with a video.')
        video.identity = file_facts.describe(library, video.path)
        if video.identity.slot is None:
            return blocked('DragonCP cannot tell which movie or episode this is, so a '
                           'restore would not know where it belongs.')
        video.others = [other for other in self._sidecars_of(full)
                        if not os.path.islink(other)]
        try:
            for one in (full, *video.others):
                size, mtime, _inode = _facts(one)
                video.facts.append((one, size, mtime))
        except OSError as error:
            return blocked(f"It cannot be read right now ({error.strerror}).")
        video.size = video.facts[0][1]
        if not video.size:
            return blocked('The file is empty.')
        video.kept = self._hand_copy_of(library, video)
        if video.kept:
            video.state = KEPT
        return video

    def _hand_copy_of(self, library: str, video: _Video) -> Optional[Dict[str, Any]]:
        """
        The version made by hand that holds this very file, if there is one.
        Its files are looked at on disk: "already backed up" has to be true.
        """
        title = video.identity.title
        rows = [row for row in self.captures.for_title(
                    library, title, self.resolve_title(library, title), video.identity.season)
                if row.get('reason') == S.REASON_MANUAL
                and row.get('episode_number') == video.identity.episode
                and (row.get('status') or 'present') == 'present']
        files = self.captures.files_for([row['capture_id'] for row in rows]) if rows else {}
        current = {'size': video.size, 'mtime': video.facts[0][2] // 10 ** 9,
                   'library_path': video.path}
        subtitles = {(size, mtime // 10 ** 9) for path, size, mtime in video.facts[1:]
                     if file_facts.role_of(os.path.basename(path)) in _COUNTS}
        for row in rows:
            folder = self._folder_of(row)
            there = [kept for kept in files.get(row['capture_id'], []) if folder and _is_there(
                         os.path.join(folder, kept['relative_path']), kept.get('file_size'))]
            if any(kept.get('is_media') and self._same_file(kept, current, library)
                   for kept in there) and subtitles <= {
                       (kept.get('file_size'), int(kept.get('modified_time') or 0))
                       for kept in there}:
                return {'capture_id': row['capture_id'], 'captured_at': row.get('captured_at'),
                        'pinned': bool(row.get('pinned'))}
        return None

    def _pushed_out(self, plan: _CopyPlan) -> List[Dict[str, Any]]:
        """
        The versions the saved rule keeps now and would not keep beside these
        copies. A pinned copy still takes one of the "N newest" places, and
        its size counts for the size limit.

        Asked for the moment the grace period of everything here is over, so
        the answer does not depend on when the button is pressed.
        """
        rule = self.auto_delete_rule()
        ready = plan.having(READY)
        if not rule['enabled'] or not ready or plan.blocked:
            return []
        from .housekeeping import RULE_CAP, RULE_KEEP, _counts_as
        coming: Dict[Tuple[str, str], int] = {}
        for slot, videos in self._by_slot(ready):
            title_id = self.resolve_title(plan.library, videos[0].identity.title)
            holds = _counts_as([os.path.basename(video.path) for video in videos],
                               movie=slot.is_movie)
            for key in self._count_keys({'media_title_id': title_id}, slot.all_slot_keys):
                coming[(key, holds)] = coming.get((key, holds), 0) + 1
        at = utc_now() + timedelta(hours=rule['grace_hours'], minutes=1)
        held: Dict[str, Any] = {}
        going = {entry['capture']['capture_id']
                 for entry in self._select_by_rule(rule, at=at, held=held)}
        return [dict(self._describe_choice(entry), reason_label=S.REASON_LABELS.get(
                    entry['capture'].get('reason') or '', 'Kept by DragonCP'))
                for entry in self._select_by_rule(rule, at=at, held=held, coming=coming,
                                                  coming_bytes=plan.bytes)
                if entry['rule'] in (RULE_KEEP, RULE_CAP)
                and entry['capture']['capture_id'] not in going]

    @staticmethod
    def _by_slot(videos: Sequence[_Video]) -> List[Tuple[Any, List[_Video]]]:
        """Videos of one movie or one episode together: they become one version."""
        groups: Dict[Any, List[_Video]] = {}
        for video in videos:
            groups.setdefault(video.identity.slot, []).append(video)
        return list(groups.items())

    # ---------------------------------------------------------------- the run

    def back_up(self, library: str, paths: Sequence[str], *, pin: bool = True,
                seen: Optional[str] = None, pin_also: Sequence[str] = (),
                actor: Optional[Actor] = None) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Copy library videos into Backups, each with its subtitles and info files.

        `seen` is what `plan_backup` answered: files that changed since are not
        copied on the strength of an old picture. `pin_also` are versions out
        of that plan's `pushes_out` that stay as well.

        The checks run now, the copying on its own thread. Returns (ok,
        message, details with the `run_id`). Raises CannotCopy, before
        anything is written down, for a request that names no library file.
        """
        actor = actor or current_actor()
        plan = self._copy_plan(library, paths)
        ready, kept = plan.having(READY), plan.having(KEPT)
        handle = self._open(
            S.MANUAL_BACKUP, plan.label,
            f"Back up now asked for {plan.label}: {self._plural(len(plan.videos), 'video')}.",
            actor=actor, options={'pin': bool(pin), 'paths': [v.path for v in plan.videos]})
        detail: Dict[str, Any] = {'run_id': handle.id}

        # ---- identify -------------------------------------------------------
        handle.stage(S.IDENTIFY, S.RUNNING)
        lines, waiting = self._copy_lines(handle, plan)
        self._fill_run_identity(handle, lines)
        self._say_identified(handle, lines)

        def refuse(stage_id: str, why: str, code: str = 'refused'):
            for item in waiting:
                if item['state'] == ITEM_PLANNED:
                    handle.left(item, why)
            handle.stage(stage_id, S.REFUSED, why)
            self._close(handle, S.REFUSED_STATE, why)
            return False, why, dict(detail, state=S.REFUSED_STATE, code=code)

        # ---- guard ----------------------------------------------------------
        handle.stage(S.GUARD, S.RUNNING)
        if plan.blocked:
            handle.record('guard.space', plan.blocked, records.FAILED, plan.blocked)
            return refuse(S.GUARD, plan.blocked)
        if seen is not None and seen != plan.seen:
            why = 'The files changed since you opened this. Look again, then back up.'
            handle.record('guard.unchanged', why, records.FAILED, 'not as shown')
            return refuse(S.GUARD, why, 'changed')
        if kept:
            handle.record('guard.already_kept',
                          f"{self._plural(len(kept), 'video')} already backed up by hand and "
                          f"unchanged since. Not copied again.", records.SKIPPED, ALREADY,
                          versions=[video.kept['capture_id'] for video in kept][:50])
        unpinned = list(dict.fromkeys(video.kept['capture_id'] for video in kept
                                      if pin and not video.kept['pinned']))
        if not ready and not unpinned:
            why = plan.videos[0].why if not kept else \
                f"Already backed up, and unchanged since.{self._left_out(plan)}"
            return refuse(S.GUARD, why, 'nothing')
        if ready and not self._room_for(handle, plan):
            return refuse(S.GUARD, f"Not enough free space: the copy needs "
                                   f"{size_words(plan.bytes)} and {size_words(SPACE_MARGIN)} to "
                                   f"spare, and {size_words(plan.free)} is free.", 'space')
        if handle.rehearsal:
            for item in waiting:
                handle.left(item, 'test mode: rehearsed, not copied')
            handle.record('guard.test_mode', 'Test mode: nothing is copied.', records.SKIPPED,
                          'test mode', planned=len(waiting))
            message = f"Test mode: rehearsed a backup of {plan.label}; nothing was copied."
            self._close(handle, S.REHEARSED, message)
            self._tell_swap('backup.manual', f"Rehearsed a backup of {plan.label} (test mode, "
                            f"nothing written)", handle, plan.label, actor, True, dry_run=True)
            return True, message, dict(detail, state=S.REHEARSED, rehearsed=True)
        stop = threading.Event()
        with self._copy_lock:
            other = self._copying
            if other is None:
                self._copying = (handle.id, stop)
        if other is not None:
            why = 'Another backup is being copied right now. Wait for it to finish, or stop it.'
            handle.record('guard.one_at_a_time', why, records.SKIPPED, 'another one is copying',
                          running=other[0])
            return refuse(S.GUARD, why, 'busy')

        def not_started(error: Exception):
            self._copy_over(handle.id)
            why = f"The backup could not start: {error}"
            self._close(handle, S.FAILED_STATE, why)
            return False, why, dict(detail, state=S.FAILED_STATE, code='refused')

        try:
            offered = {row['capture_id'] for row in self._pushed_out(plan)} if pin_also else ()
            pinned = self._pin_these([*unpinned, *(i for i in pin_also if i in offered)], actor)
            gone = [capture_id for capture_id in unpinned if capture_id not in pinned]
            if gone:
                handle.record('guard.already_kept', f"Could not pin {self._plural(len(gone), 'copy')}"
                              f" made earlier: not in Backups any more.", records.FAILED,
                              'not in Backups any more', versions=gone[:50])
                for video in kept:
                    if video.kept['capture_id'] in gone:
                        video.state = BLOCKED
                        video.why = 'Its earlier copy is not in Backups any more.'
            if not ready:
                answer = self._only_pinned(handle, plan, detail)
                self._copy_over(handle.id)
                return answer
            handle.stage(S.GUARD, S.PASSED, f"{self._plural(len(waiting), 'file')} may be copied.")
        except Exception as error:  # noqa: BLE001 - nothing was copied, and the run must close
            return not_started(error)

        def work():
            try:
                with acting_as(actor):
                    self._copy_in(handle, plan, waiting, bool(pin), actor, stop.is_set)
            except Exception as error:  # noqa: BLE001 - the run must still close
                logger.exception('A backup made by hand stopped on an error')
                self._close_surely(handle, S.FAILED_STATE,
                                   f"Stopped by an error: {error}. The library was not "
                                   f"touched; what is listed as copied is in Backups.")
            finally:
                try:
                    self._drop_copy_work(handle.id)
                finally:
                    self._copy_over(handle.id)

        self._copy_thread = threading.Thread(target=carry(work, job=handle.id), daemon=True,
                                             name=f"backup-{handle.id}")
        try:
            self._copy_thread.start()
        except RuntimeError as error:            # the machine has no thread left
            return not_started(error)
        return True, f"Backing up {plan.label}.", dict(detail, state=S.RUNNING_STATE,
                                                       running=True)

    def _copy_over(self, run_id: str) -> None:
        """Let the next backup start, unless another one already has."""
        with self._copy_lock:
            if self._copying is not None and self._copying[0] == run_id:
                self._copying = None

    def _left_out(self, plan: _CopyPlan) -> str:
        """The sentence about chosen files that no copy stands for, or nothing."""
        blocked = plan.having(BLOCKED)
        return (f" Not backed up: {self._plural(len(blocked), 'video')}. {blocked[0].why}"
                if blocked else '')

    def _only_pinned(self, handle, plan: _CopyPlan, detail: Dict[str, Any]):
        """Close a run that had nothing to copy, only earlier copies to pin."""
        kept, left_out = plan.having(KEPT), self._left_out(plan)
        if not kept:
            why = 'The earlier copy is not in Backups any more. Look again, then back up.'
            handle.stage(S.GUARD, S.REFUSED, why)
            self._close(handle, S.REFUSED_STATE, why)
            return False, why, dict(detail, state=S.REFUSED_STATE, code='changed')
        message = (f"Already backed up: {self._plural(len(kept), 'video')}. "
                   f"{'That copy is' if len(kept) == 1 else 'Those copies are'} pinned now."
                   f"{left_out}")
        state = S.PARTIAL if left_out else S.COMPLETED
        handle.stage(S.GUARD, S.PASSED, 'Nothing to copy, only to pin.')
        self._close(handle, state, message)
        return True, message, dict(detail, state=state)

    def _copy_lines(self, handle, plan: _CopyPlan) -> Tuple[List[Dict[str, Any]],
                                                            List[Dict[str, Any]]]:
        """Write every file down. Returns all lines, and the ones still to copy."""
        lines, states = [], []
        for number, video in enumerate(plan.videos):
            for path in (video.full, *(video.others if video.state == READY else ())):
                lines.append(self._keep_item(path, COPY, data={'video': number}))
                states.append(video)
        lines = handle.plan(lines)
        for item, video in zip(lines, states):
            if video.state == KEPT:
                handle.left(item, ALREADY)
            elif video.state == BLOCKED:
                handle.left(item, video.why)
                handle.record('identify.refused',
                              f"Not copied: {os.path.basename(video.path)}. {video.why}",
                              records.SKIPPED, video.why)
        return lines, [item for item in lines if item['state'] == ITEM_PLANNED]

    def _room_for(self, handle, plan: _CopyPlan) -> bool:
        facts = {'needs': plan.bytes, 'free': plan.free, 'spare': SPACE_MARGIN}
        if plan.room:
            handle.record('guard.space', f"The copy takes {size_words(plan.bytes)} and "
                          f"{size_words(plan.free or 0)} is free.", **facts)
        else:
            handle.record('guard.space', 'Not enough free space in Backups.', records.FAILED,
                          'too little free space', **facts)
        return plan.room

    def _pin_these(self, capture_ids: Sequence[str], actor: Actor) -> List[str]:
        """Pin versions. Returns the ones that are pinned now."""
        pinned = []
        for capture_id in dict.fromkeys(capture_ids):
            row = self.captures.get(capture_id)
            if row and self.set_pinned(capture_id, True)[0]:
                pinned.append(capture_id)
                name = self.version_display(row)
                activity('backup.pin', f"Pinned the backup of {name}", actor=actor,
                         target_type='backup_capture', target_id=capture_id, target_label=name)
        return pinned

    def stop_backup(self, run_id: str) -> bool:
        """Ask the running copy to stop. What it already filed stays. False: not running."""
        running = self._copying
        if running is None or running[0] != run_id:
            return False
        running[1].set()
        return True

    # ------------------------------------------------------------ the copying

    def _copy_in(self, handle, plan: _CopyPlan, items: List[Dict[str, Any]], pin: bool,
                 actor: Actor, stopped) -> None:
        """Copy, file and write down one movie or episode after the other."""
        told = _Progress(self, handle, plan.bytes)
        handle.stage(S.MOVE, S.RUNNING, f"Copying {size_words(plan.bytes)}.")
        handle.moving = True
        versions: List[Any] = []
        out = {'errors': [], 'files': 0, 'versions': 0, 'bytes': 0, 'unsorted': 0}
        by_video: Dict[int, List[Dict[str, Any]]] = {}
        for item in items:
            by_video.setdefault(item['data']['video'], []).append(item)
        numbers = {id(video): number for number, video in enumerate(plan.videos)}
        full = False
        for slot, videos in self._by_slot(plan.having(READY)):
            group = [item for video in videos for item in by_video[numbers[id(video)]]]
            if stopped() or full:
                for item in group:
                    handle.left(item, STOPPED if not full else 'the Backups disk is full')
                continue
            busy = self._hold(handle, [os.path.dirname(video.full) for video in videos])
            if busy:
                for item in group:
                    handle.left(item, busy)
                continue
            try:
                made = self._copy_group(handle, videos, group, pin, told, stopped)
            except disk.Stopped:
                for item in group:
                    handle.left(item, STOPPED)
                continue
            except OSError as error:
                full = error.errno == errno.ENOSPC
                self._copy_failed(handle, slot.display, group, error)
                continue
            finally:
                self._release(handle)
                self._drop_copy_work(handle.id)
            versions.extend(made)
            self._index_versions(handle, made, out, own_stage=False)
        self._finish_copy(handle, plan, items, versions, out, pin, stopped(), actor)

    def _copy_failed(self, handle, display: str, group: Sequence[Dict[str, Any]],
                     error: OSError) -> None:
        why = 'the Backups disk is full' if error.errno == errno.ENOSPC else \
            error.strerror or str(error)
        for item in group:
            handle.failed(item, why)
        if isinstance(error, Changed):
            handle.record('guard.unchanged', f"{display} changed while it was being copied. The "
                          f"copy was thrown away.", records.FAILED, why)
        handle.record('move.failed', f"Could not back up {display}: {why}. The library file is "
                      f"as it was.", records.FAILED, why)

    def _copy_group(self, handle, videos: Sequence[_Video], group: Sequence[Dict[str, Any]],
                    pin: bool, told: '_Progress', stopped) -> List[Any]:
        """
        Copy the files of one movie or episode and file them as one version.
        Raises when a video cannot be copied whole; then nothing is filed.
        """
        shown = {path: (size, mtime) for video in videos for path, size, mtime in video.facts}
        work = os.path.join(self.layout.base(), MANUAL_COPIES_DIR, handle.id)
        entries, copied = [], {}
        for item in group:
            source = item['from_path']
            # A number, not its name: a long name has no room for a suffix.
            target = os.path.join(work, str(item['id']))
            try:
                before = _facts(source)
                if before[:2] != shown[source]:
                    raise Changed(source)
                os.makedirs(work, exist_ok=True)
                told.begin(before[0])
                disk.copy_to(source, target, told.add, stopped)
                if _facts(source) != before:
                    raise Changed(source)
            except OSError as error:
                if item.get('role') == file_facts.ROLE_VIDEO or error.errno == errno.ENOSPC:
                    raise
                # An info file somebody rewrote is no reason to lose the video.
                handle.left(item, error.strerror or str(error))
                handle.record('move.left', f"Left out: {os.path.basename(source)}. "
                              f"{error.strerror or error}", records.SKIPPED,
                              error.strerror or str(error))
                continue
            entries.append(dict(self._entry_for(item), source=target))
            copied[os.path.normpath(target)] = item
        with self._filing():
            filed = self.sorter.file_entries(
                entries, S.REF_FOR_KIND[S.MANUAL_BACKUP], S.REASON_MANUAL,
                context=dict(self._context(handle), pinned=1 if pin else 0))
        for version in filed.captures:
            for kept in version.files:
                handle.done(copied[os.path.normpath(kept['source'])], to_path=kept['kept_at'],
                            capture_id=version.capture_id, method=COPY,
                            size=kept.get('file_size'))
            where = version.identity.display if version.identity else version.title
            handle.record('move.copied', f"Copied {self._plural(len(version.files), 'file')} of "
                          f"{where} and read the copy back.", version=version.capture_id,
                          where=where, files=len(version.files), bytes=version.total_size,
                          pinned=pin)
        for problem in filed.unmoved:
            item = copied[os.path.normpath(problem['source'])]
            handle.failed(item, problem['error'])
            handle.record('move.failed', f"Could not file {os.path.basename(item['from_path'])}: "
                          f"{problem['error']}", records.FAILED, problem['error'])
        return filed.captures

    def _finish_copy(self, handle, plan: _CopyPlan, items: List[Dict[str, Any]],
                     versions: Sequence[Any], out: Dict[str, Any], pin: bool, stopped: bool,
                     actor: Actor) -> None:
        """Verify, tell, and close: the library was not changed, so no scan and no delete."""
        done = [item for item in items if item['state'] == ITEM_DONE]
        if stopped:
            handle.record('move.stopped', f"Stopped by an admin after "
                          f"{self._plural(len(done), 'file')}.", records.SKIPPED, 'stopped')
        handle.stage(S.MOVE, S.PASSED if done else S.FAILED if not stopped else S.SKIPPED,
                     f"Copied {len(done)} of {self._plural(len(items), 'file')}.")
        if versions:
            handle.stage(S.FILE, S.FAILED if out['errors'] else S.PASSED,
                         f"{self._plural(out['versions'], 'version')} written down.")
        else:
            handle.skip(S.FILE, 'Nothing was copied, so there is nothing to write down.')
        self._verify(handle, [
            (item, _is_there(item.get('to_path'), item.get('size')), 'the copy is not in Backups') for item in done])
        handle.stage(S.FINISH, S.PASSED, handle.policy.note(S.FINISH))
        handle.record('finish.auto_delete', 'Auto-delete is not run for a copy made by hand.',
                      records.SKIPPED, 'never after a copy made by hand')

        videos = [item for item in items if item.get('role') == file_facts.ROLE_VIDEO]
        good = [item for item in videos if item['state'] == ITEM_DONE]
        bad = [item for item in items if item['state'] == ITEM_FAILED]
        blocked, kept = plan.having(BLOCKED), plan.having(KEPT)
        pinned = ' Pinned.' if pin else ''
        if kept:
            pinned += f" Already backed up before: {self._plural(len(kept), 'video')}."
        if videos and len(good) == len(videos) and not (bad or blocked or out['errors']):
            what = self._plural(len(good), 'video') if kept else plan.label
            state, message = S.COMPLETED, f"Backed up {what}.{pinned}"
        elif good:
            why = next((item['reason'] for item in videos if item['state'] != ITEM_DONE),
                       bad[0]['reason'] if bad else blocked[0].why if blocked
                       else 'the index could not be written')
            state = S.PARTIAL
            message = (f"Backed up {len(good)} of "
                       f"{self._plural(len(videos) + len(blocked), 'video')}.{pinned} "
                       f"The rest: {why.rstrip('.')}.")
        elif bad:
            state, message = S.FAILED_STATE, (f"Could not back up {plan.label}: "
                                              f"{bad[0]['reason']}. The library is as it was.")
        else:
            why = 'Stopped' if stopped else str(videos[0].get('reason') or 'nothing to copy')
            state, message = S.REFUSED_STATE, f"{why.rstrip('.')}. Nothing was backed up."
        try:
            saved = activity('backup.manual', message, target_type='backup_run', target_id=handle.id,
                     target_label=plan.label, actor=actor,
                     detail={'backup_run': handle.id, 'pinned': pin, 'bytes': out['bytes'],
                             'state': state, 'files_done': len(done), 'files_failed': len(bad),
                             'files_left': len(items) - len(done) - len(bad),
                             'versions': [version.capture_id for version in versions][:50]},
                     outcome=told_as(state))
            handle.told(saved)
        except Exception as error:  # noqa: BLE001 - a note, never the copy
            handle.record('finish.told', f"Could not write to Activity: {error}",
                          records.FAILED, str(error))
        self._close_surely(handle, state, message, out['bytes'])

    # -------------------------------------------------------- the work folder

    def _drop_copy_work(self, run_id: str) -> None:
        """Remove what one run was writing. Filed copies are not in there any more."""
        base = self.layout.base_or_none()
        if base:
            work = os.path.join(base, MANUAL_COPIES_DIR)
            shutil.rmtree(os.path.join(work, run_id), ignore_errors=True)
            try:
                os.rmdir(work)
            except OSError:
                pass

    def clear_copy_work(self) -> None:
        """
        Remove the half copies a restart left. Never in test mode: the folder
        is shared, and the live DragonCP may be writing there.
        """
        base = self.layout.base_or_none()
        if not base or test_mode_enabled():
            return
        work = os.path.join(base, MANUAL_COPIES_DIR)
        if os.path.isdir(work) and not os.path.islink(work):
            shutil.rmtree(work, ignore_errors=True)
            logger.info('Cleared the half copies a stopped "Back up now" left')


class _Progress:
    """How far a run is, written down now and then for whoever looks."""

    def __init__(self, engine, handle, total: int):
        self.engine, self.handle, self.total = engine, handle, total
        self.copied = 0
        self.left = 0
        self.said = 0.0

    def begin(self, size: int) -> None:
        self.left = size

    def add(self, count: int) -> None:
        self.copied += count
        self.left -= count
        # Every byte is written; what follows is reading the copy back.
        checking = self.left <= 0
        if checking or time.monotonic() - self.said >= PROGRESS_SECONDS:
            self.said = time.monotonic()
            try:
                self.engine.store.merge_options(self.handle.id, progress={
                    'copied': self.copied, 'total': self.total, 'checking': checking})
            except sqlite3.Error as error:
                logger.warning(f"Could not write down how far a backup is: {error}")
                return
            self.engine._emit(self.handle.id)
