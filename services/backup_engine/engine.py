#!/usr/bin/env python3
"""
The Backup Engine.

One service for everything that keeps a file, puts one back, or deletes a kept
version. Whatever part of DragonCP asks (a sync that just ended, Explore, a
repair, Edit tracks, the file manager, an admin pressing Restore), the work
goes through the same seven stages and leaves the same records:

    receive -> identify -> guard -> move -> file -> verify -> finish

What each caller uses:

    tray(), expect(), settle_transfer()   around a sync or an Explore download
    displace(), replace_file()            a repair, Edit tracks, a delete
    note_in_place_edit()                  a track rename (no copy, by decision)
    restore(), undo()                     putting a version back, and back again
    delete(), auto_delete()               removing kept versions
    pickup(), rebuild_index()             housekeeping
    check(), index_view(), review()       the index, its links, what to look at

Nothing else in DragonCP moves a file into or out of the Backups folder. The
tree and its index live in `services/backups/` and are changed only from here.

The flows themselves are in five mixins, one file each: `intake.py` (keeping),
`manual.py` (a copy an admin asks for), `swap.py` (restore and undo), `housekeeping.py` (deleting and pickup) and
`index.py` (the index check, the restore links and the review list). This
file is what they share: opening and closing a run, writing its records, the
folder lock and the question to Jellyfin.
"""

import logging
import os
import threading
import time
from contextlib import contextmanager
from functools import partial
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from actor import Actor, current_actor
from env_flags import test_mode_enabled
import telemetry
import timeutil
from telemetry import context
from models.backup_run import (
    ITEM_DONE, ITEM_FAILED, ITEM_PLANNED, ITEM_SKIPPED, BackupRunStore, utc_now_iso,
)
from models.media_file import MediaFileStore
from models.media_title import MediaTitleStore
from services import records
from services.backups import files as file_facts
from services.backups.identity import (
    SlotIdentity, episodes_in_slots, episodes_of_version, media_type_for_library,
)

from . import stages as S
from .housekeeping import HousekeepingMixin
from .index import IndexMixin
from .intake import IntakeMixin
from .manual import ManualMixin
from .swap import ALL_MOVED, SwapMixin

log = logging.getLogger('dragoncp.backup_engine')

RUN_PREFIX = 'bkr'

#: How long to wait before each try at closing a run whose files have moved.
CLOSE_WAITS = (0, 0.5, 2, 5)


def new_run_id() -> str:
    return f"{RUN_PREFIX}_{int(time.time())}_{os.urandom(3).hex()}"


def version_wheres(row: Dict[str, Any], files: Sequence[Dict[str, Any]] = ()) -> List[str]:
    """
    Where a version belongs inside its title, as Explore keys it: `movie`,
    `extras`, or `S01E02`. A double episode belongs to both of its episodes,
    the one it is filed under first.
    """
    if (row.get('kind') or 'slot') != 'slot':
        return ['extras']
    if row.get('library') == 'movies' or row.get('episode_number') is None:
        return ['movie']
    first = f"S{int(row.get('season_number') or 0):02d}E{int(row['episode_number']):02d}"
    others = [str(key) for key in sorted(episodes_of_version(row, files))]
    return list(dict.fromkeys([first, *others]))


def _seconds_since(moment: Optional[str]) -> Optional[int]:
    since = timeutil.epoch(moment)
    return None if since is None else round(max(0.0, time.time() - since))


class Handle:
    """One run in progress: short ways to write its stages, records and files."""

    def __init__(self, engine: 'BackupEngine', row: Dict[str, Any]):
        self.engine = engine
        self.id: str = row['run_id']
        self.kind: str = row['kind']
        self.rehearsal: bool = bool(row.get('rehearsal'))
        self.policy = S.policy(self.kind)
        self.opened: Optional[str] = row.get('created_at')
        #: The sync this run works for. One search on its id then finds both.
        self.trace: str = row.get('sync_run_id') or context.current().trace or self.id
        #: Folders held against syncs for this run: (hold id, path).
        self.holds: List[Tuple[str, str]] = []
        #: Another run's handle that takes these holds over when this run
        #: lets go, so the folder is never free in between (`_release`).
        self.heir: Optional['Handle'] = None
        #: Set right before files start to move. From then on a database that
        #: cannot be written is no reason to stop half-way: what could not be
        #: written is kept and tried again when the run closes.
        self.moving = False
        self._unwritten: Dict[Tuple[str, Any], Tuple[Any, Dict[str, Any]]] = {}

    def _write(self, key: Tuple[str, Any], write, fields: Dict[str, Any]) -> None:
        """Write to the store; while files move, keep what it would not take."""
        if key in self._unwritten:
            fields = {**self._unwritten.pop(key)[1], **fields}
        try:
            write(**fields)
        except Exception as problem:  # noqa: BLE001 - raised again unless files are moving
            if not self.moving:
                raise
            self._unwritten[key] = (write, fields)
            log.error('Backup run %s could not be written down: %s', self.id, problem)

    def finish_writing(self) -> None:
        """Write what could not be written earlier. Raises when it still cannot."""
        for key in list(self._unwritten):
            write, fields = self._unwritten[key]
            write(**fields)
            del self._unwritten[key]

    # -- stages ---------------------------------------------------------------

    def stage(self, stage: str, status: str, summary: Optional[str] = None,
              detail: Optional[Dict[str, Any]] = None) -> None:
        store = self.engine.store
        fields = {'status': status, 'summary': summary, 'detail': detail}
        self._write(('stage', stage), partial(store.set_stage, self.id, stage),
                    {key: value for key, value in fields.items() if value is not None})
        self._write(('run', self.id), partial(store.update, self.id), {'current_stage': stage})
        self.engine._emit(self.id)

    def skip(self, stage: str, why: Optional[str] = None) -> None:
        self.stage(stage, S.SKIPPED, why or self.policy.note(stage) or 'Nothing to do here.')

    # -- records --------------------------------------------------------------

    def record(self, event: str, message: str, outcome: str = records.OK,
               reason: Optional[str] = None, **facts) -> None:
        """Write one record: a fixed event name, how it ended, and the facts."""
        try:
            stage = S.EVENTS.get(event).stage
            records.check_outcome(outcome, reason)
        except ValueError as problem:
            # A wrong name is a bug, and it must not cost the run its record.
            log.error('Backup record refused (%s); written as given', problem)
            stage, reason = S.FINISH, reason or 'no reason given'
        clean = records.readable({key: value for key, value in facts.items()
                                  if value is not None})
        message, reason = records.readable(message), records.readable(reason)
        try:
            row = self.engine.store.add_event(
                self.id, stage, event, outcome, message, reason=reason,
                level=records.level_for(outcome), data=clean or None)
        except Exception as problem:  # noqa: BLE001 - a record never breaks the work
            log.error('Could not write backup record %s for %s: %s', event, self.id, problem)
            row = None
        records.write_log(log, self.id, event, outcome, message, reason, clean,
                          trace=self.trace)
        # Its end can be written twice, when the database is busy at the wrong moment.
        telemetry.tally(event, 'backup', outcome, rehearsal=self.rehearsal, reason=reason,
                        facts={'kind': self.kind, **clean},
                        once=self.id if event == 'run.closed' else None)
        if row is not None:
            self.engine._emit_event(self.id, row)

    def told(self, saved: Optional[bool], **facts) -> None:
        """Whether the Activity page has it. `saved` is the answer of `activity_log.record`."""
        if saved:
            self.record('finish.told', 'Written to Activity.', **facts)
        elif saved is None:
            self.record('finish.told', 'Not written to Activity.', records.SKIPPED,
                        'there is no Activity list here', **facts)
        else:
            self.record('finish.told', 'Could not write to Activity.', records.FAILED,
                        'the database did not take it', **facts)

    # -- files ----------------------------------------------------------------

    def plan(self, items: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Write the files this run means to touch, before it touches any."""
        return self.engine.store.add_items(self.id, items)

    def item(self, item: Dict[str, Any], **fields) -> None:
        item.update(fields)
        self._write(('item', item['id']), partial(self.engine.store.update_item, item['id']),
                    fields)

    def done(self, item: Dict[str, Any], **fields) -> None:
        self.item(item, state=ITEM_DONE, **fields)

    def failed(self, item: Dict[str, Any], reason: str, **fields) -> None:
        self.item(item, state=ITEM_FAILED, reason=reason, **fields)

    def left(self, item: Dict[str, Any], reason: str, **fields) -> None:
        self.item(item, state=ITEM_SKIPPED, reason=reason, **fields)


class BackupEngine(IntakeMixin, ManualMixin, SwapMixin, HousekeepingMixin, IndexMixin):
    """The one door to Backups."""

    #: Run options too large for a list of runs.
    HEAVY_OPTIONS = frozenset({'consumed', 'moves', 'plan'})

    def __init__(self, store: BackupRunStore, backups, config, *, coordinator=None,
                 settings=None, socketio=None, db_manager=None):
        self.store = store
        #: The tree and its index (`services/backups/service.py`).
        self.backups = backups
        self.layout = backups.layout
        self.captures = backups.captures
        self.indexer = backups.indexer
        self.sorter = backups.sorter
        self.retention = backups.retention
        self.config = config
        self.coordinator = coordinator
        self.settings = settings
        self.socketio = socketio
        self.titles = MediaTitleStore(db_manager) if db_manager is not None else None
        #: The media file index: what the library holds, file by file.
        self.media_files = MediaFileStore(db_manager) if db_manager is not None else None

        #: Set by the application once Jellyfin is wired (`app.py`).
        self.playback_guard = None
        self.jellyfin_refresh = None
        #: The file readers (mkvmerge, ffprobe), for comparing a kept file.
        self.media_tools = None

        self._swap_lock = threading.Lock()
        self._swapping: Dict[str, str] = {}
        #: Copies being settled right now; pickup leaves their trays alone.
        self._settling: set = set()
        self._filing_lock = threading.Lock()
        #: One settle made up for at a time.
        self._resettle_lock = threading.Lock()
        #: Runs whose end the database would not take: closed when it does.
        self._unclosed: List[Tuple[Handle, str, str, int]] = []
        self._closing_late = threading.Lock()
        #: Restores and undos a restart cut short that cannot be finished yet,
        #: with the reason. The pickup tries them again.
        self._put_off: Dict[str, str] = {}
        self._put_off_lock = threading.Lock()
        #: Unfinished copies in trays the records already name.
        self._told_unfinished: set = set()
        self._started = False
        #: The "Back up now" that is copying: (run id, its stop signal).
        self._copying: Optional[Tuple[str, threading.Event]] = None
        self._copy_lock = threading.Lock()
        self._copy_thread: Optional[threading.Thread] = None
        #: One index check at a time; what the last one found; when it ran.
        self._check_lock = threading.Lock()
        self._last_check: Optional[Dict[str, Any]] = None
        self._checked_monotonic = 0.0
        self._links_cache = None

        self.indexer.title_resolver = self.resolve_title
        backups.engine = self

    # ------------------------------------------------------------------ wiring

    def is_configured(self) -> bool:
        return self.layout.is_configured()

    @property
    def queue(self):
        return getattr(self.coordinator, 'queue_manager', None)

    def setting(self, key: str, default: Any = None) -> Any:
        if self.settings is not None:
            try:
                value = self.settings.get(key)
                if value not in (None, ''):
                    return value
            except Exception:  # noqa: BLE001 - fall through to the config
                pass
        value = self.config.get(key) if self.config is not None else None
        return default if value in (None, '') else value

    # ------------------------------------------------------------------ titles

    def resolve_title(self, library: str, title_folder: str,
                      title_ref: Optional[Dict[str, Any]] = None) -> Optional[int]:
        """The title table's id for a version, by its stable reference or its folder."""
        if self.titles is None:
            return None
        title_folder = records.readable(title_folder)
        if isinstance(title_ref, dict) and title_ref.get('source'):
            row = self.titles.get(title_ref['source'], title_ref.get('external_id'))
            if row:
                return row['id']
        # A title Sonarr and Radarr do not manage has no id of theirs, but it
        # has a TMDB match, and that is the same on both DragonCPs.
        tmdb = title_ref.get('tmdb') if isinstance(title_ref, dict) else None
        if isinstance(tmdb, dict) and tmdb.get('kind') and tmdb.get('id') is not None:
            row = self.titles.get_by_tmdb(tmdb['kind'], tmdb['id'])
            if row:
                return row['id']
        row = self.titles.get_by_folder(title_folder, media_type_for_library(library))
        return row['id'] if row else None

    def title_ref(self, media_title_id: Optional[int]) -> Optional[Dict[str, Any]]:
        """
        A title's stable reference, for a manifest.

        The table's own id differs between this DragonCP and the other one
        that shares the Backups folder, so the manifest holds the identifier
        the service gave the title instead, and its TMDB match. A title only
        this machine knows has no service id; the TMDB match still names it.
        """
        if self.titles is None or media_title_id is None:
            return None
        row = self.titles.get_by_id(media_title_id)
        if not row:
            return None
        ref: Dict[str, Any] = {}
        if row.get('source') and row.get('external_id') not in (None, ''):
            ref.update(source=row['source'], external_id=str(row['external_id']))
        if row.get('tmdb_kind') and row.get('tmdb_id') is not None:
            ref['tmdb'] = {'kind': row['tmdb_kind'], 'id': row['tmdb_id']}
        return ref or None

    def title_folder(self, capture: Dict[str, Any]) -> str:
        """
        The folder a version's title lives in today.

        The title table follows a renamed folder; a version only remembers the
        name it was kept under. So the table is asked first.
        """
        if self.titles is not None and capture.get('media_title_id') is not None:
            row = self.titles.get_by_id(capture['media_title_id'])
            if row and row.get('local_folder'):
                return row['local_folder']
        return capture.get('title') or ''

    # ------------------------------------------------------------ run lifecycle

    def _open(self, kind: str, label: str, said: str, *, actor: Optional[Actor] = None,
              library: Optional[str] = None, title: Optional[str] = None,
              season: Optional[int] = None, media_title_id: Optional[int] = None,
              source_ref: Optional[str] = None, transfer_id: Optional[str] = None,
              sync_run_id: Optional[str] = None, parent_run_id: Optional[str] = None,
              options: Optional[Dict[str, Any]] = None, waiting: bool = False,
              rehearsal: Optional[bool] = None) -> Handle:
        """Open a run and write who asked. Nothing has been touched yet."""
        self._close_late()
        actor = actor or current_actor()
        if media_title_id is None and library and title:
            media_title_id = self.resolve_title(library, title)
        row = self.store.create({
            'run_id': new_run_id(),
            'kind': kind,
            'state': S.WAITING_STATE if waiting else S.RUNNING_STATE,
            'current_stage': S.RECEIVE,
            'label': label,
            'library': library,
            'title': title,
            'season_number': season,
            'media_title_id': media_title_id,
            'source_ref': source_ref,
            'transfer_id': transfer_id,
            'sync_run_id': sync_run_id,
            'parent_run_id': parent_run_id,
            'requested_by_kind': actor.kind,
            'requested_by_name': actor.name,
            'requested_by_account_id': actor.account_id,
            'rehearsal': 1 if (test_mode_enabled() if rehearsal is None else rehearsal) else 0,
            'options': options or {},
        })
        handle = Handle(self, row)
        handle.stage(S.RECEIVE, S.WAITING if waiting else S.PASSED, said)
        handle.record('request.waiting' if waiting else 'request.received', said,
                      kind=kind, label=label, asked_by=actor.label, source=source_ref,
                      transfer=transfer_id)
        return handle

    def _resume(self, row: Dict[str, Any]) -> Handle:
        """Pick a waiting run up again when its copy has ended."""
        self.store.update(row['run_id'], state=S.RUNNING_STATE,
                          rehearsal=1 if test_mode_enabled() else 0)
        handle = Handle(self, dict(row, rehearsal=test_mode_enabled()))
        handle.stage(S.RECEIVE, S.PASSED)
        return handle

    def _close(self, handle: Handle, state: str, message: str,
               bytes_moved: int = 0) -> Dict[str, Any]:
        """
        End a run: release what it held, finish its stages, and write the
        closing record that compares what was planned with what happened.
        """
        self._release(handle)
        handle.finish_writing()
        stages = self.store.stages(handle.id)
        current = (self.store.get(handle.id) or {}).get('current_stage') or S.RECEIVE
        for stage in S.STAGE_IDS:
            status = (stages.get(stage) or {}).get('status')
            if status in S.STAGE_DONE:
                continue
            if handle.policy.mode(stage) == S.SKIP:
                self.store.set_stage(handle.id, stage, S.SKIPPED, handle.policy.note(stage))
            elif status in (S.RUNNING, S.WAITING):
                ended = S.PASSED if state in (S.COMPLETED, S.REHEARSED) else (
                    S.REFUSED if state == S.REFUSED_STATE else S.FAILED)
                self.store.set_stage(handle.id, stage, ended)
            else:
                self.store.set_stage(
                    handle.id, stage, S.SKIPPED,
                    f"Not reached: the run ended at “{S.BY_ID[current].label}”.")

        counts = self.store.item_counts(handle.id)
        total = sum(counts.values())
        summed = records.expected_vs_actual(
            total, counts.get(ITEM_DONE, 0), counts.get(ITEM_FAILED, 0),
            counts.get(ITEM_SKIPPED, 0) + counts.get(ITEM_PLANNED, 0))
        if state in (S.COMPLETED, S.REHEARSED):
            outcome, reason = records.OK, None
        elif state == S.REFUSED_STATE:
            outcome, reason = records.SKIPPED, message
        else:
            outcome, reason = records.FAILED, message
        handle.record('run.closed', message, outcome, reason, state=state, **summed,
                      bytes=int(bytes_moved or 0), seconds=_seconds_since(handle.opened))
        self.store.update(
            handle.id, state=state, outcome=outcome, outcome_message=message,
            expected_files=summed['expected'], actual_files=summed['actual'],
            failed_files=summed['failed'], skipped_files=summed['skipped'],
            bytes_moved=int(bytes_moved or 0), finished_at=utc_now_iso())
        # Whatever this run did may have changed what can be restored where.
        self.forget_links()
        self._emit(handle.id)
        return self.store.get(handle.id) or {}

    def _close_surely(self, handle: Handle, state: str, message: str,
                      bytes_moved: int = 0) -> Dict[str, Any]:
        """
        `_close`, for a run whose files have moved: a busy database is asked
        again, and one that stays busy is asked when the next run opens. No
        run is left "working" because of it.
        """
        for wait in CLOSE_WAITS:
            if wait:
                time.sleep(wait)
            try:
                return self._close(handle, state, message, bytes_moved)
            except Exception as problem:  # noqa: BLE001 - tried again
                log.error('Could not close backup run %s: %s', handle.id, problem)
        self._unclosed.append((handle, state, message, bytes_moved))
        return {}

    def _close_late(self) -> None:
        """
        Close the runs whose end could not be written when they ended.

        A restore or an undo whose files had all moved is written down in full
        here, so it ends the way it would have with a working database.
        """
        if not self._closing_late.acquire(blocking=False):
            return                             # another request is at it
        try:
            while self._unclosed:
                handle, state, message, bytes_moved = self._unclosed[0]
                try:
                    run = self.store.get(handle.id) or {}
                    if (run.get('options') or {}).get(ALL_MOVED):
                        self.finish_interrupted(handle, run)
                    else:
                        self._close(handle, state, message, bytes_moved)
                except Exception as problem:  # noqa: BLE001 - tried again next time
                    log.error('Backup run %s still cannot be closed: %s', handle.id, problem)
                    return
                self._unclosed.pop(0)
        finally:
            self._closing_late.release()

    def _verify(self, handle: Handle, checks: Iterable[Tuple[Dict[str, Any], bool, str]]) -> bool:
        """
        The Verify stage: look at the disk again.

        `checks` are (item, holds, what is wrong). An item whose check fails is
        marked failed with the reason, so the closing sum cannot say "done" for
        a file that is not where the plan put it.
        """
        wrong = []
        seen = 0
        for item, holds, problem in checks:
            seen += 1
            if holds:
                continue
            wrong.append({'file': item.get('library_path') or item.get('from_path'),
                          'problem': problem})
            handle.failed(item, problem)
        counts = self.store.item_counts(handle.id)
        done = counts.get(ITEM_DONE, 0)
        if wrong:
            text = (f"{len(wrong)} of {seen} file(s) are not where the plan put them: "
                    f"{wrong[0]['problem']}")
            handle.stage(S.VERIFY, S.FAILED, text, {'wrong': wrong[:50]})
            handle.record('verify.result', text, records.FAILED, wrong[0]['problem'],
                          checked=seen, wrong=len(wrong), files=wrong[:50])
            return False
        text = (f"Checked the disk: all {done} file(s) are where the plan put them."
                if done else 'Checked the disk: nothing moved, as planned.')
        handle.stage(S.VERIFY, S.PASSED, text)
        handle.record('verify.result', text, checked=seen, done=done,
                      left=counts.get(ITEM_SKIPPED, 0), failed=counts.get(ITEM_FAILED, 0))
        return True

    # ------------------------------------------------------------------ guards

    def _hold(self, handle: Handle, folders: Sequence[str],
              before_queued: bool = False) -> Optional[str]:
        """
        Keep syncs out of these folders for the length of the run.

        Returns None when every folder is held, or the sentence saying which
        one is busy; then nothing is held. `before_queued` goes ahead of
        transfers that only wait in the queue.
        """
        queue = self.queue
        wanted = self._topmost(folders)
        if queue is None or not wanted:
            handle.record('guard.folder', 'No transfer queue here, so no folder was locked.',
                          records.SKIPPED, 'no transfer queue', folders=len(wanted))
            return None
        for index, folder in enumerate(wanted):
            hold_id = f"{handle.id}:{index}"
            held, existing = queue.hold_folder(
                hold_id, folder, **({'before_queued': True} if before_queued else {}))
            if not held:
                self._release(handle)
                busy = (f"A transfer is writing to {os.path.basename(folder)} right now "
                        f"({existing}). Wait for it to finish and try again.")
                handle.record('guard.folder', busy, records.FAILED, 'folder busy',
                              folder=folder, held_by=existing)
                return busy
            handle.holds.append((hold_id, folder))
        handle.record('guard.folder',
                      f"Locked {len(wanted)} folder(s): no sync can write there until this ends.",
                      folders=wanted)
        return None

    @staticmethod
    def _topmost(folders: Sequence[str]) -> List[str]:
        """
        These folders without the ones inside another of them.

        Holding a folder keeps syncs out of everything under it, so a season
        inside a show that is held needs no hold of its own. Asking for one
        would find the show's hold in the way: the run would block itself.
        """
        wanted = list(dict.fromkeys(os.path.normpath(f) for f in folders if f))
        return [folder for folder in wanted
                if not any(folder != other and folder.startswith(other.rstrip(os.sep) + os.sep)
                           for other in wanted)]

    def _release(self, handle: Handle) -> None:
        heir, handle.heir = handle.heir, None
        if heir is not None and handle.holds:
            # Handed on, not let go: the queue starts a waiting sync the
            # moment a folder is free, and the next run still has files to
            # put back in it.
            heir.holds.extend(handle.holds)
            del handle.holds[:]
            return
        queue = self.queue
        while handle.holds:
            hold_id, folder = handle.holds.pop()
            if queue is None:
                continue
            try:
                queue.unregister_transfer(hold_id, folder)
            except Exception as problem:  # noqa: BLE001 - the work is already done
                log.error('Could not release the hold on %s: %s', folder, problem)

    def _watching(self, files: Sequence[str]) -> Tuple[str, str, List[Dict[str, Any]]]:
        """
        Ask Jellyfin whether one of these files is being watched.

        Returns (state, sentence, streams): `watched`, `clear`, `off` (not
        asked, by setting) or `unknown` (Jellyfin could not say).
        """
        files = [path for path in files if path and os.path.isfile(path)]
        guard = self.playback_guard
        if guard is None or not files:
            return 'off', 'Not asked who is watching: there is nothing to ask about.', []
        try:
            verdict = guard.watching(files=files)
        except Exception as problem:  # noqa: BLE001 - never the reason a run stops
            return 'unknown', f"Could not ask Jellyfin who is watching ({problem}).", []
        if verdict.state == 'watched':
            return 'watched', f"{verdict.who()} is being watched.", list(verdict.streams)
        if verdict.state == 'unknown':
            return 'unknown', f"Could not ask Jellyfin who is watching ({verdict.reason}).", []
        if verdict.state == 'off':
            return 'off', f"Not asked who is watching: {verdict.reason}.", []
        return 'clear', f"Jellyfin: nobody is watching the {len(files)} file(s).", []

    def _scan_jellyfin(self, handle: Handle, folders: Sequence[str]) -> None:
        """Ask Jellyfin to look at the folders a swap changed."""
        refresher = self.jellyfin_refresh
        folders = list(dict.fromkeys(f for f in folders if f))
        if refresher is None or not folders:
            handle.record('finish.jellyfin_scan', 'Jellyfin was not asked to scan.',
                          records.SKIPPED, 'Jellyfin is not set up here')
            return
        for folder in folders:
            try:
                answer = refresher.request(folder)
                said = getattr(answer, 'message', '') or 'Asked.'
                asked = bool(getattr(answer, 'asked', getattr(answer, 'ok', False)))
            except Exception as problem:  # noqa: BLE001 - a scan is a courtesy
                said, asked = f"Jellyfin could not be asked to scan: {problem}", False
            if asked:
                handle.record('finish.jellyfin_scan', said, folder=folder)
            else:
                handle.record('finish.jellyfin_scan', said, records.SKIPPED, said, folder=folder)

    # ------------------------------------------------------------------ socket

    def _emit(self, run_id: str) -> None:
        if self.socketio is None:
            return
        try:
            run = self.store.get(run_id)
            if run:
                self.socketio.emit('backup_run', {'run': self.public_run(run)})
        except Exception:  # noqa: BLE001 - a missed socket event is not a failure
            pass

    def _emit_event(self, run_id: str, event: Dict[str, Any]) -> None:
        if self.socketio is None:
            return
        try:
            self.socketio.emit('backup_run_event', {'run_id': run_id, 'event': event})
        except Exception:  # noqa: BLE001 - a missed live update; the poll catches up
            pass

    # ----------------------------------------------------------------- reading

    def catalogue(self) -> Dict[str, Any]:
        return S.catalogue()

    def public_run(self, run: Dict[str, Any]) -> Dict[str, Any]:
        """A run as the screen lists it."""
        out = dict(run)
        out['kind_label'] = S.kind_label(run.get('kind') or '')
        out['state_label'] = S.STATE_LABELS.get(run.get('state') or '', run.get('state'))
        out['live'] = run.get('state') in S.LIVE_STATES
        return out

    def runs(self, limit: int = 50, offset: int = 0, **filters) -> Dict[str, Any]:
        # A title is matched through the title table when it is known there,
        # so a title whose folder was renamed still finds its runs.
        if filters.get('library') and filters.get('title') \
                and filters.get('media_title_id') is None:
            title_id = self.resolve_title(filters['library'], filters['title'])
            if title_id is not None:
                filters['media_title_id'] = title_id
        rows = self.store.list(limit=limit, offset=offset, **filters)
        strips = self.store.stage_strips(r['run_id'] for r in rows)
        out = []
        for row in rows:
            entry = self.public_run(row)
            entry['stages'] = strips.get(row['run_id'], {})
            if row['kind'] == S.RESTORE:
                entry['undo'] = self.undo_state(row)
            # The list is a summary. What a restore remembers for its Undo
            # (every swapped version in full) is in the run's own detail.
            entry['options'] = {key: value for key, value in (row.get('options') or {}).items()
                                if key not in self.HEAVY_OPTIONS}
            if row['kind'] == S.RESTORE:
                entry['restored'] = self._restored_slots(row)
            out.append(entry)
        return {'runs': out, 'total': self.store.count(**filters),
                'limit': limit, 'offset': offset}

    @staticmethod
    def _restored_slots(run: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        What a restore put back, small enough for a list row: each version and
        the episodes it covers, keyed the way `versions_for` keys them. Explore
        finds "the last restore of this episode" with it.
        """
        out = []
        for capture_id, kept in ((run.get('options') or {}).get('consumed') or {}).items():
            row = kept.get('row') or {}
            out.append({'capture_id': capture_id,
                        'slot_keys': list(kept.get('slot_keys') or ([row['slot_key']]
                                          if row.get('slot_key') else [])),
                        'wheres': version_wheres(row, kept.get('files') or ())})
        return out

    def run(self, run_id: str) -> Optional[Dict[str, Any]]:
        """One run in full: its stages, its records and every file it touched."""
        row = self.store.get(run_id)
        if not row:
            return None
        out = self.public_run(row)
        stages = self.store.stages(run_id)
        out['stages'] = [dict(stage.as_dict(), **{
            'status': (stages.get(stage.id) or {}).get('status', S.PENDING),
            'summary': (stages.get(stage.id) or {}).get('summary'),
            'detail': (stages.get(stage.id) or {}).get('detail'),
            'started_at': (stages.get(stage.id) or {}).get('started_at'),
            'finished_at': (stages.get(stage.id) or {}).get('finished_at'),
            'mode': S.policy(row['kind']).mode(stage.id),
            'note': S.policy(row['kind']).note(stage.id),
        }) for stage in S.STAGES]
        out['events'] = self.store.events(run_id)
        out['items'] = records.readable(self.store.items(run_id))
        if row['kind'] == S.RESTORE:
            out['undo'] = self.undo_state(row)
        return out

    def runs_for_version(self, capture_id: str) -> List[Dict[str, Any]]:
        """Every run that touched one version, newest first: its life story."""
        seen: Dict[str, Dict[str, Any]] = {}
        for item in self.store.items_for_capture(capture_id):
            entry = seen.setdefault(item['run_id'], {'run_id': item['run_id'], 'files': 0,
                                                     'actions': []})
            entry['files'] += 1
            if item['action'] not in entry['actions']:
                entry['actions'].append(item['action'])
        out = []
        for run_id, entry in seen.items():
            row = self.store.get(run_id)
            if not row:
                continue
            out.append({**entry, 'kind': row['kind'], 'kind_label': S.kind_label(row['kind']),
                        'state': row['state'],
                        'state_label': S.STATE_LABELS.get(row['state'], row['state']),
                        'label': row.get('label'), 'message': row.get('outcome_message'),
                        'created_at': row.get('created_at'),
                        'finished_at': row.get('finished_at')})
        return out

    def versions_for(self, library: str, folder: str,
                     season: Optional[int] = None) -> Dict[str, Any]:
        """
        Every kept version of one title, grouped the way Explore lists it.

        `episodes` is keyed `S01E02` (or `movie`), each with how many versions
        it has and the newest one's date, so a list of episodes can show a
        badge without loading every version. `versions` carries the full list,
        newest first, with each one's files, where they go back to and its
        restore link. A
        version of a double episode is counted under both of its episodes and
        listed once; its `wheres` names them.
        """
        title_id = self.resolve_title(library, folder)
        rows = self.captures.for_title(library, folder, title_id, season)
        files = self.captures.files_for([r['capture_id'] for r in rows])
        keys = self.captures.all_slot_keys() if rows else {}
        episodes: Dict[str, Dict[str, Any]] = {}
        versions = []
        for row in rows:
            slot_keys = keys.get(row['capture_id'], [])
            wheres = version_wheres(row, files.get(row['capture_id'], []))
            for where in wheres:
                here = next(iter(episodes_in_slots([f"|{where}"])), None)
                slot = episodes.setdefault(where, {
                    'key': where, 'versions': 0, 'size': 0,
                    'newest': row.get('captured_at'),
                    'season': here.season if here else row.get('season_number'),
                    'episode': here.episode if here else row.get('episode_number'),
                    'slot_key': None})
                slot['versions'] += 1
                slot['size'] += int(row.get('total_size') or 0)
                if slot['slot_key'] is None and slot_keys:
                    slot['slot_key'] = next(
                        (key for key in slot_keys if key.endswith(f"|{where}")),
                        slot_keys[0] if len(wheres) == 1 else None)
            versions.append({
                **row,
                'where': wheres[0],
                'wheres': wheres,
                'display': self.version_display(row),
                'reason_label': S.REASON_LABELS.get(row.get('reason') or '',
                                                    'Kept by DragonCP'),
                'slot_keys': slot_keys,
                'files': files.get(row['capture_id'], []),
                'link': self.link_of(row, files.get(row['capture_id'], [])),
            })
        return {
            'library': library, 'folder': folder, 'season': season,
            'media_title_id': title_id,
            'versions': versions,
            'episodes': episodes,
            'total': len(versions),
            'total_size': sum(int(v.get('total_size') or 0) for v in versions),
        }

    def compare(self, capture_id: str, relative_path: Optional[str] = None) -> Dict[str, Any]:
        """
        A kept file and the file the library holds now, read side by side:
        container, length and every video, audio and subtitle track.

        Reads only. The kept file is looked up in the index, so no path from a
        request reaches the disk. `relative_path` picks one file of the
        version; without it the version's video is read.
        """
        capture = self.captures.get(capture_id)
        if not capture:
            raise LookupError('This version is no longer in Backups.')
        if self.media_tools is None:
            raise RuntimeError('The media tools are not available.')
        files = self.captures.files(capture_id)
        chosen = next((f for f in files if f['relative_path'] == relative_path), None) \
            if relative_path else next((f for f in files if f.get('is_media')), None)
        if chosen is None:
            raise LookupError('This version has no such file.')
        full = os.path.join(self.layout.absolute(capture['capture_path']),
                            chosen['relative_path'])
        out: Dict[str, Any] = {'capture_id': capture_id, 'file': chosen['relative_path'],
                               'kept': self.media_tools.probe_kept(full),
                               'current': None, 'current_file': None, 'note': None}
        # The file a restore of this one would swap with, found the way the
        # restore finds it. Another video that happens to sort first in the
        # folder (a trailer beside a movie) is not it.
        root = self.library_root(capture.get('library') or '')
        folder = self.title_folder(capture)
        title_dir = os.path.join(root, folder) if root and folder else None
        target = self._target_of(capture, chosen, root, title_dir) \
            if root and chosen.get('is_media') else None
        current = (self._current_in(capture, target, root) if target else None) \
            or self.current_file(capture, target=target)
        media_type = media_type_for_library(capture.get('library'))
        if current and media_type:
            out['current_file'] = current['name']
            out['current'] = self.media_tools.probe('local', media_type,
                                                    current['library_path'])
            if capture.get('library') != 'movies' and capture.get('kind') == 'slot':
                # One file is read against one file. A kept double episode may
                # stand for two in the library, and a restore swaps both.
                others = [o['name'] for o in self.occupants(
                              capture, os.path.dirname(current['path']))
                          if o['is_media'] and o['name'] != current['name']]
                if others:
                    out['note'] = (f"The library has {len(others) + 1} videos for what this "
                                   f"backup holds. It is compared with only one of them, "
                                   f"{current['name']}. A restore would also replace "
                                   f"{', '.join(others)}.")
        elif target and capture.get('kind') == 'slot':
            beside = [o['name'] for o in self.occupants(capture, os.path.dirname(target))
                      if o['is_media']]
            if len(beside) > 1:
                out['note'] = (f"The folder holds {len(beside)} videos and none has this "
                               f"file's name, so there is no single file to compare with. "
                               f"A restore would place it beside them.")
        return out

    def coverage(self) -> Dict[str, Any]:
        """
        What has really run on this machine, from the records alone.

        Per event name: how often, and how each time ended. Events that have
        never been written are listed too, so "never run here" is visible.
        """
        return {
            'events': records.coverage(S.EVENTS, self.store.event_tallies()),
            'runs': self.store.kind_counts(),
            'kinds': [{'id': kind.id, 'label': kind.label} for kind in S.KINDS.values()],
        }

    # ------------------------------------------------------------ small helpers

    @contextmanager
    def _filing(self):
        """
        One filing at a time, and never two in the same millisecond.

        A version's id is the clock to the millisecond plus a short tag, and
        it is the key of the index. Two filings in one millisecond with one
        tag would be given the same id in two different folders.
        """
        with self._filing_lock:
            try:
                yield
            finally:
                time.sleep(0.002)


    @staticmethod
    def slot_identity(capture: Dict[str, Any]) -> SlotIdentity:
        return SlotIdentity(
            library=capture.get('library') or '',
            title=capture.get('title') or '',
            season=capture.get('season_number'),
            episode=capture.get('episode_number'),
            year=capture.get('release_year'),
        )

    def library_root(self, library: str) -> Optional[str]:
        return file_facts.library_root(self.config, library)

    @staticmethod
    def _plural(count: int, word: str) -> str:
        return f"{count} {word}{'' if count == 1 else 's'}"
