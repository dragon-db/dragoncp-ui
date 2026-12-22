#!/usr/bin/env python3
"""
The facade routes and the coordinator talk to.

Holds the wiring — layout, index, sorter, planner, retention — and
the two operations that need more than one of them: sorting a finished
transfer, and running a restore.

A restore goes through the queue like any other transfer. That is not
decoration: the previous implementation ran rsync inside the web request and
never reserved its destination, so a restore could pre-delete and write into a
library folder while a sync was writing the same one.
"""

import os
import time
import shutil
import threading
from datetime import datetime
from typing import Callable, Dict, List, Optional, Tuple

from env_flags import test_mode_enabled

from services import transfer_resume
from .identity import (
    SlotIdentity, identify, media_type_for_library, new_capture_id, parse_capture_id,
)
from . import preserve
from .indexer import BackupIndexer, FILE_MANAGER_REASON, FILE_MANAGER_SOURCE_REF
from .layout import BackupLayout, BackupPathNotConfigured, utc_now
from .reporting import (
    describe_capture, describe_files, summarise, summarise_created, summary_line,
)
from .restore import RestorePlanner, RestoreRunner
from .retention import RetentionPolicy
from .sorter import BackupSorter, SortedCapture, SortResult
from activity_log import OUTCOME_FAILED, OUTCOME_OK, record
from security import PathTraversalError
from actor import AUTO_BACKUP, AUTO_RETENTION, acting_as, current_actor
from services.media_files import recorder as media_files_recorder

#: Versions a delete preview spells out file by file. The dialog lists the first
#: hundred and summarises the rest, so reading file rows past that is work
#: nobody sees — and a sweep can select thousands.
PREVIEW_FILE_DETAIL = 100


class BackupsService:
    """Everything the Backups feature does, in one place."""

    def __init__(self, config, db_manager, capture_model, transfer_model,
                 socketio=None, coordinator=None, settings=None):
        self.config = config
        self.db = db_manager
        self.captures = capture_model
        self.transfer_model = transfer_model
        self.socketio = socketio
        self.coordinator = coordinator
        self.settings = settings

        self.layout = BackupLayout(config)
        self.indexer = BackupIndexer(self.layout, capture_model)
        self.sorter = BackupSorter(config, self.layout)
        self.planner = RestorePlanner(config, self.layout, capture_model)
        self.retention = RetentionPolicy(config, self.layout, capture_model, settings)

        self._restores_running: Dict[str, str] = {}
        self._lock = threading.Lock()

        # Said once, loudly, at startup rather than discovered later as odd
        # Explore results. A warning rather than a refusal: the application is
        # otherwise fine, transfers and restores work, and taking the whole
        # installation down over a misconfigured directory would be worse than
        # the problem. See BackupLayout.misplaced_inside_library.
        try:
            inside = self.layout.misplaced_inside_library()
        except Exception:  # noqa: BLE001 - startup must survive this
            inside = None
        if inside:
            print(
                '⚠️  BACKUP_PATH is inside a media library directory '
                f'({inside}). Stored versions will be read as library files by '
                'Explore. Move it beside the media directories, not inside one.'
            )

    def set_coordinator(self, coordinator) -> None:
        self.coordinator = coordinator

    # ---- configuration ----------------------------------------------------

    def is_configured(self) -> bool:
        return self.layout.is_configured()

    def require_backup_path(self) -> str:
        """
        The base, or an exception naming the setting.

        Callers that write MUST go through this. Falling back to a temporary
        directory is what made backups look like they worked and be
        unrecoverable.
        """
        return self.layout.base()

    # ---- after a transfer -------------------------------------------------

    def sort_after_transfer(self, transfer_id: str, reason: str = 'sync_replace') -> Dict:
        """
        File everything a transfer displaced, then index it and apply retention.

        Called once a transfer has settled. Safe to call for a transfer that
        displaced nothing — it finds an empty or absent staging folder and
        returns without creating anything, which is what stops clean syncs
        leaving empty containers behind.
        """
        summary = {'captures': 0, 'files': 0, 'bytes': 0, 'unsorted': 0, 'errors': []}

        transfer = self.transfer_model.get(transfer_id)
        if not transfer:
            return summary

        # A simulation writes into its own confined root, not the library, so
        # anything it displaces is generated filler with no identity. Sorting it
        # would fill the unsorted bucket with `simulation_1.bin` and leave rows
        # the simulation cleanup — which deletes by `is_simulation` — cannot
        # reach. Its staging folder is inside the sandbox too
        # (`simulation_service.simulation_staging_dir`): removed when the copy
        # finishes, kept after a failure or a cancel so a retry can continue
        # the half-copied file, as a real transfer's is.
        if transfer.get('is_simulation'):
            if transfer.get('status') == 'completed':
                from services.simulation_service import simulation_staging_dir
                try:
                    shutil.rmtree(simulation_staging_dir(transfer_id), ignore_errors=True)
                except Exception as error:  # noqa: BLE001 - housekeeping only
                    print(f"⚠️  Could not clear the simulation's staging folder: {error}")
            return summary

        # A copy that failed or was cancelled can be retried, and the retry
        # continues from the half-copied pieces, so they stay.
        keep_fragments = transfer.get('status') in ('failed', 'cancelled')

        try:
            result: SortResult = self.sorter.sort_transfer(
                transfer, reason=reason, keep_fragments=keep_fragments)
        except BackupPathNotConfigured as error:
            summary['errors'].append(str(error))
            return summary

        indexed: List[str] = []
        for capture in result.captures:
            try:
                self.index_sorted(capture)
                indexed.append(capture.capture_id)
            except Exception as error:  # noqa: BLE001 - files are placed; index is rebuildable
                summary['errors'].append(f"{capture.capture_id}: {error}")

        summary['captures'] = len(result.captures)
        summary['files'] = result.file_count
        summary['bytes'] = result.total_size
        summary['unsorted'] = result.unsorted_count
        summary['errors'].extend(result.errors)

        self.record_captures_created(
            indexed,
            f"A sync of {transfer.get('folder_name') or transfer_id} replaced "
            f"{len(indexed)} file(s), which are now restorable",
            source=transfer_id,
        )

        if result.captures:
            self._apply_retention_quietly()

        return summary

    # ---- kept when an admin deletes from a library --------------------------

    @staticmethod
    def removal_ref(job_id: str) -> str:
        """The staging name for one file manager run. Its ending is what marks
        the captures as an admin's delete, in the folder name itself."""
        return f"{job_id}-{FILE_MANAGER_SOURCE_REF}"

    def keep_removed(self, ref: str, media_type: str, library_root: str,
                     summary: str, reason: str = FILE_MANAGER_REASON) -> Dict:
        """
        File what was moved out of a library into `staging_dir(ref)`.

        For a delete an admin made in Explore's Local view. The caller has
        already moved each file into the staging folder, under the path it had
        inside the library; this sorts them into captures the same way a
        sync's displaced files are sorted, and indexes them.

        Two differences from `sort_after_transfer`: there is no transfer row
        behind it, and retention is NOT applied. Deleting one thing must never
        remove an older version of something else as a side effect.

        Returns `kept` (the path each file had in the library -> its capture
        id), `kinds` (how many files went to each kind of capture), `skipped`
        (staging-relative paths the sorter could not place; they are still in
        the staging folder and the caller puts them back) and `errors`.
        """
        out: Dict = {'kept': {}, 'kinds': {'slot': 0, 'extras': 0, 'unsorted': 0},
                     'skipped': [], 'errors': [], 'captures': []}
        # A capture id is the clock to the millisecond plus the ref, and the
        # ref is the same for every step of one run. Two steps must not land
        # in the same millisecond, or the second would take the first's row.
        time.sleep(0.002)
        result: SortResult = self.sorter.sort_transfer(
            {'transfer_id': ref, 'media_type': media_type, 'dest_path': library_root},
            reason=reason)
        for capture in result.captures:
            try:
                self.index_sorted(capture)
                out['captures'].append(capture.capture_id)
            except Exception as error:  # noqa: BLE001 - files are placed; index is rebuildable
                out['errors'].append(f"{capture.capture_id}: {error}")
            out['kinds'][capture.kind] = out['kinds'].get(capture.kind, 0) + len(capture.files)
            for kept in capture.files:
                if kept.get('original_path'):
                    out['kept'][os.path.normpath(kept['original_path'])] = capture.capture_id
        out['skipped'] = list(result.skipped)
        out['errors'].extend(result.errors)
        self.record_captures_created(out['captures'], summary, source=ref)
        return out

    def record_captures_created(self, capture_ids: List[str], summary: str,
                                source: Optional[str] = None) -> None:
        """
        Note that versions came into existence, and where from.

        The trail already answers "where did my backup go". Without this it
        cannot answer "where did this one come from", which is the question
        asked by anyone looking at a version they do not remember creating.

        Recorded once per batch rather than once per file: a season sync
        displaces dozens of episodes, and a trail with one entry each buries
        everything else on the page.
        """
        if not capture_ids:
            return
        items = []
        for capture_id in capture_ids:
            record_row = self.captures.get(capture_id)
            if record_row:
                items.append(self.describe_capture_for_removal(record_row))
        if not items:
            return
        with acting_as(AUTO_BACKUP):
            record(
                'backup.capture',
                summary,
                target_type='backup_capture',
                target_id=source,
                detail=summarise_created(items),
            )

    def discard_capture(self, capture_id: str, because: str = '') -> bool:
        """
        Undo a keep whose caller could not go through with the removal.

        `capture_library_file` keeps a file by giving it a SECOND NAME, which is
        only safe because the caller destroys the first one straight after. When
        that destruction fails, the caller must call this: otherwise the library
        file and the stored copy stay one file under two names, indexed as a
        backup, and anything that later edits the live file in place rewrites
        the "backup" with it.

        Nothing is lost. The original is still in the library — that is exactly
        why its removal failed.
        """
        record = self.captures.get(capture_id)
        try:
            if record:
                removed, error, _ = self._remove_capture_files(record)
                if not removed:
                    # The files are still there, so the index row STAYS. Deleting
                    # it would turn a visible problem into an invisible one: a
                    # second name for a live library file, sitting in the backup
                    # tree, listed nowhere and reachable by nothing. At least
                    # while it is indexed it can be seen and deleted.
                    print(f"⚠️  Could not remove the kept copy {capture_id}: {error}. "
                          'Its index entry has been left in place so it stays visible.')
                    return False
                self.captures.delete(capture_id)
            print(f"🔗 Discarded the kept copy {capture_id}"
                  + (f" — {because}" if because else ''))
            return True
        except Exception as error:  # noqa: BLE001 - the library file is intact either way
            print(f"⚠️  Could not discard the kept copy {capture_id}: {error}")
            return False

    def capture_library_file(self, library: str, library_relative_path: str,
                             absolute_path: str, reason: str) -> Tuple[bool, str, Optional[str]]:
        """
        Keep a copy of a library file before something removes it.

        The rule this whole feature is built on is that nothing is destroyed,
        only displaced — so any caller about to delete or overwrite a file in
        the library puts it here first, and it becomes the newest version of
        its slot. Undoing that is an ordinary restore; there is no reverse code
        path to get wrong.

        Returns (ok, message, capture_id). A failure means nothing was copied
        and the caller must not proceed with its removal.
        """
        identity = identify(library, library_relative_path)
        if identity is None:
            return False, (
                f"Cannot work out which episode or film {os.path.basename(absolute_path)} "
                'is, so there is nowhere to keep it.'
            ), None

        if not os.path.isfile(absolute_path):
            return False, f"{os.path.basename(absolute_path)} is no longer there.", None

        capture_id = str(new_capture_id(reason, utc_now()))
        try:
            slot_dir = self.layout.slot_dir(identity)
            os.makedirs(slot_dir, exist_ok=True)
            capture_path, actual_id = self._reserve_capture_dir(slot_dir, capture_id)
        except (ValueError, OSError, BackupPathNotConfigured, PathTraversalError) as error:
            return False, f"Could not make room to keep the file: {error}", None

        target = os.path.join(capture_path, os.path.basename(absolute_path))
        try:
            # The caller destroys the original straight after this, so the two
            # names share bytes for seconds. A hardlink is therefore safe here
            # and costs neither time nor space, whatever the file's size. Falls
            # back to copying when the backup area is not on the media disk.
            # Verified either way before the caller destroys anything.
            how, _ = preserve.keep_before_destroying(absolute_path, target)
            if how == preserve.LINKED:
                print(f"🔗 Kept {os.path.basename(absolute_path)} without copying it")
        except OSError as error:
            shutil.rmtree(capture_path, ignore_errors=True)
            self.layout.prune_empty_dirs(os.path.dirname(capture_path))
            return False, f"Could not keep a copy of the file: {error}", None

        try:
            self.indexer.reindex_capture(actual_id)
        except Exception as error:  # noqa: BLE001 - see below; must not propagate
            # A copy nothing has indexed is a copy nobody can find: it does not
            # appear on the Backups page and no restore can reach it. Reporting
            # success here would let the caller delete the library file and
            # leave the only remaining copy invisible. So the copy is undone and
            # this fails, which costs nothing — the original is still in place.
            shutil.rmtree(capture_path, ignore_errors=True)
            self.layout.prune_empty_dirs(os.path.dirname(capture_path))
            return False, f"Kept a copy but could not index it: {error}", None

        return True, 'kept', actual_id

    def _reserve_capture_dir(self, slot_dir: str, capture_id: str) -> Tuple[str, str]:
        """
        A capture folder under an id nothing else already holds.

        Checked against the index as well as the folder: the id is minted from
        the clock, so two callers in the same millisecond with the same reason
        land on the same id in different slots, where looking only at the target
        folder would not see the clash. Same loop the restore runner uses, for
        the same reason.
        """
        taken = set()
        while True:
            path, actual = self.layout.unique_capture_dir(slot_dir, capture_id, taken)
            if not self.captures.get(actual):
                os.makedirs(path, exist_ok=True)
                return path, actual
            taken.add(actual)

    def index_sorted(self, capture: SortedCapture) -> None:
        """Write the index row for a capture the sorter just created."""
        identity = capture.identity
        # Read the provenance back out of the id rather than splitting on the
        # separator: a disambiguated id ends in "__2", and taking the last
        # segment recorded the disambiguator as the source instead of the
        # transfer it came from.
        parsed = parse_capture_id(capture.capture_id)
        record = {
            'capture_id': capture.capture_id,
            'library': capture.library or None,
            'title': capture.title or None,
            'season_number': identity.season if identity else None,
            'episode_number': identity.episode if identity else None,
            'release_year': identity.year if identity else None,
            'slot_key': identity.slot_key if identity else None,
            'capture_path': self.layout.relative(capture.path),
            'captured_at': capture.captured_at.isoformat().replace('+00:00', 'Z'),
            'source_transfer_id': capture.source_transfer_id,
            'source_ref': parsed[1] if parsed else '',
            'reason': capture.reason,
            'kind': capture.kind,
            'file_count': len(capture.files),
            'total_size': capture.total_size,
            'pinned': 0,
            'status': 'present',
        }
        slot_keys = list(identity.all_slot_keys) if identity else []
        self.captures.upsert(record, capture.files, slot_keys)

    def staging_dir(self, transfer_id: str) -> str:
        """Where rsync should send displaced files for this transfer."""
        return self.layout.staging_dir(transfer_id)

    def sweep_stale_fragments(self) -> Dict:
        """
        Remove half-copied pieces of copies that failed or were cancelled and
        were never retried, once they are older than
        `transfer_resume.KEEP_DAYS`.

        Never in test mode: this instance and production can share one Backups
        folder, and the staging folders of the other are not this one's to
        judge. A transfer that is waiting, copying or paused keeps its pieces
        however old they are.
        """
        if test_mode_enabled():
            return {'folders': 0, 'bytes': 0}
        try:
            root = self.layout.staging_root()
        except Exception:  # noqa: BLE001 - nothing configured, nothing to sweep
            return {'folders': 0, 'bytes': 0}

        active = set(getattr(self.transfer_model, 'ACTIVE_STATUSES',
                             ('running', 'pending', 'queued', 'paused')))

        def is_active(transfer_id: str) -> bool:
            row = self.transfer_model.get(transfer_id)
            return bool(row) and row.get('status') in active

        removed = transfer_resume.sweep_stale(root, is_active)
        if removed['folders']:
            print(f"🧹 Removed the half-copied pieces of {removed['folders']} old "
                  f"transfer(s) ({removed['bytes']} bytes)")
        return removed

    def discard_staging(self, transfer_id: str) -> None:
        """Throw a transfer's staging folder away without indexing anything."""
        try:
            staging = self.layout.staging_dir(transfer_id)
        except Exception:  # noqa: BLE001 - nothing configured, nothing to discard
            return
        shutil.rmtree(staging, ignore_errors=True)

    # ---- browsing ---------------------------------------------------------

    def overview(self) -> Dict:
        totals = self.captures.totals()
        return {
            'configured': self.is_configured(),
            'backup_path_set': self.is_configured(),
            'totals': totals,
            'disk': self.retention.disk_usage(),
            'retention': self.retention.describe(),
            'libraries': self._library_summary(),
        }

    def _library_summary(self) -> List[Dict]:
        rows = self.captures.titles()
        summary: Dict[str, Dict] = {}
        for row in rows:
            library = row['library'] or 'unknown'
            entry = summary.setdefault(library, {
                'library': library, 'title_count': 0,
                'capture_count': 0, 'total_size': 0,
            })
            entry['title_count'] += 1
            entry['capture_count'] += row['capture_count'] or 0
            entry['total_size'] += row['total_size'] or 0
        return sorted(summary.values(), key=lambda e: e['library'])

    def titles(self, library: Optional[str] = None) -> List[Dict]:
        return self.captures.titles(library)

    def seasons(self, library: str, title: str) -> List[Dict]:
        return self.captures.seasons(library, title)

    def slots(self, library: Optional[str] = None, title: Optional[str] = None,
              season: Optional[int] = None, search: Optional[str] = None,
              limit: int = 200, offset: int = 0, sort: str = 'recent') -> Dict:
        rows = self.captures.slots(
            library=library, title=title, season=season,
            search=search, limit=limit, offset=offset, sort=sort,
        )
        for row in rows:
            row['display'] = SlotIdentity(
                library=row.get('library') or '',
                title=row.get('title') or '',
                season=row.get('season_number'),
                episode=row.get('episode_number'),
                year=row.get('release_year'),
            ).display
        return {
            'slots': rows,
            'total': self.captures.count_slots(
                library=library, title=title, season=season, search=search,
            ),
            'limit': limit,
            'offset': offset,
            'sort': sort,
        }

    def slot(self, slot_key: str) -> Dict:
        """One slot's whole version history, newest first."""
        captures = self.captures.captures_for_slot(slot_key)
        for capture in captures:
            capture['files'] = self.captures.files(capture['capture_id'])
            capture['display'] = SlotIdentity(
                library=capture.get('library') or '',
                title=capture.get('title') or '',
                season=capture.get('season_number'),
                episode=capture.get('episode_number'),
                year=capture.get('release_year'),
            ).display
            capture['slot_keys'] = self.captures.slot_keys_for(capture['capture_id'])

        current = self._current_occupant(captures[0]) if captures else None
        return {
            'slot_key': slot_key,
            'captures': captures,
            'current': current,
            'display': captures[0]['display'] if captures else '',
        }

    def _current_occupant(self, capture: Dict) -> Optional[Dict]:
        """What the library holds for this slot right now."""
        target_dir = self.planner.target_directory(capture)
        if not target_dir or not os.path.isdir(target_dir):
            return None
        occupants = self.planner._locate_in_library(capture, target_dir)
        media = [o for o in occupants if o['is_media']]
        if not media:
            return None
        best = media[0]
        return {
            'path': best['path'],
            'name': os.path.basename(best['path']),
            'size': best['size'],
            'directory': target_dir,
        }

    def capture(self, capture_id: str) -> Optional[Dict]:
        record = self.captures.get(capture_id)
        if not record:
            return None
        record['files'] = self.captures.files(capture_id)
        record['slot_keys'] = self.captures.slot_keys_for(capture_id)
        record['display'] = SlotIdentity(
            library=record.get('library') or '',
            title=record.get('title') or '',
            season=record.get('season_number'),
            episode=record.get('episode_number'),
            year=record.get('release_year'),
        ).display
        return record

    def unsorted(self, limit: int = 500) -> List[Dict]:
        rows = self.captures.by_kind('unsorted', limit=limit)
        for row in rows:
            row['files'] = self.captures.files(row['capture_id'])
        return rows

    # ---- restore ----------------------------------------------------------

    def plan_restore(self, capture_id: str, files: Optional[List[str]] = None) -> Dict:
        return self.planner.plan(capture_id, files).as_dict()

    def restore(self, capture_id: str, files: Optional[List[str]] = None,
                ignore_playback: bool = False) -> Tuple[bool, str, Dict]:
        """
        Start a restore.

        Returns as soon as the run is accepted; progress arrives over the
        socket and the run appears in Transfers like anything else. Refuses
        rather than queueing when the destination is busy — a restore is
        watched, and silently parking it behind a sync is worse than saying so.

        For the same reason it refuses, and does not wait, when a file it
        would replace is being watched in Jellyfin (`_who_is_watching`). The
        answer names the file and the viewer; `ignore_playback` is the person
        saying "restore anyway".
        """
        capture = self.captures.get(capture_id)
        if not capture:
            return False, 'This backup is no longer in the index', {}

        plan = self.planner.plan(capture_id, files)
        if plan.blocked:
            return False, plan.blocked, plan.as_dict()
        if not plan.operations:
            return False, 'Nothing to restore for the selected files', plan.as_dict()

        # Before the folder is reserved and before anything is written or
        # kept: a refused restore holds no slot and has touched nothing.
        watched, playback_note = self._who_is_watching(plan, ignore_playback)
        if watched is not None:
            return False, playback_note, {
                **plan.as_dict(), 'playback': 'watched', 'watching': watched}

        with self._lock:
            if capture_id in self._restores_running:
                return False, 'This backup is already being restored', plan.as_dict()

            ok, message, transfer_id = self._reserve(plan)
            if not ok:
                return False, message, plan.as_dict()
            self._restores_running[capture_id] = transfer_id

        # Read here, not in the worker. `restore()` runs inside the request
        # that asked for it, and the thread below has neither that request nor
        # a declaration — so resolving the actor there would attribute every
        # restore to `system` and lose the person who actually did it.
        initiator = current_actor()

        # The restore's run in the sync pipeline, so it is listed and inspectable
        # with every other sync. Recorded, never required: a restore must not
        # fail because its bookkeeping did.
        engine = getattr(self.coordinator, 'sync_engine', None)
        if engine is not None:
            try:
                preview = (f"The restore preview named what this does: "
                           f"{len(plan.operations)} file(s) put back, "
                           f"{plan.replaces_count} replacing a file in the library."
                           f"{' ' + playback_note if playback_note else ''}")
                engine.begin_restore(
                    transfer_id, plan.slot_display, plan.target_dir,
                    plan.operations[0].source if plan.operations else '',
                    media_type_for_library(plan.library) or 'backup', preview,
                    capture_id, actor=initiator)
            except Exception as error:  # noqa: BLE001
                print(f"⚠️  Could not record the restore in the sync pipeline: {error}")

        if playback_note:
            try:
                self.transfer_model.add_log(transfer_id, playback_note)
            except Exception:  # noqa: BLE001 - a note, not the restore
                pass

        threading.Thread(
            target=self._run_restore,
            args=(transfer_id, capture_id, capture, plan, initiator, ignore_playback),
            daemon=True,
        ).start()

        # Answered here, not by the worker. A restore is accepted and then runs
        # on its own thread, so this response is sent long before the worker
        # decides anything — the interface was reading a `dry_run` that could
        # never have arrived in time, and dressed a rehearsal up as a success
        # every time. Test mode is a property of the server, known now.
        rehearsing = test_mode_enabled()
        opening = (
            f"Test mode: rehearsing a restore of {plan.slot_display}, nothing will be written"
            if rehearsing else f"Restoring {plan.slot_display}"
        )
        return True, opening, {
            **plan.as_dict(), 'transfer_id': transfer_id, 'dry_run': rehearsing,
        }

    @staticmethod
    def files_replaced(plan) -> List[str]:
        """
        The library files a restore takes away or writes over.

        The current occupant of each slot, which the restore removes once the
        old version is back, and a file already at the name it writes.
        """
        files: List[str] = []
        for operation in plan.operations:
            for path in (operation.replaces, operation.target):
                if path and path not in files and os.path.isfile(path):
                    files.append(path)
        return files

    def _who_is_watching(self, plan, ignore: bool) -> Tuple[Optional[List[Dict]], str]:
        """
        Ask Jellyfin whether a file this restore replaces is being watched.

        Returns (streams, message). `streams` is None when the restore may go
        ahead, and `message` is then the line it carries about the answer.
        Otherwise it is who is watching what, and `message` is the refusal.

        The same guard a sync asks (`services/jellyfin/playback.py`), about
        exactly these files. Jellyfin off, the switch off, or no answer does
        not stop a restore; it says so. A sync in that spot asks three times
        before it goes ahead, but a restore has a person in front of it.
        """
        engine = getattr(self.coordinator, 'sync_engine', None)
        guard = getattr(engine, 'playback_guard', None)
        files = self.files_replaced(plan)
        if guard is None or not files:
            return None, ''
        try:
            verdict = guard.watching(files=files)
        except Exception as error:  # noqa: BLE001 - never the reason a restore stops
            return None, (f"Could not ask Jellyfin who is watching ({error}); "
                          f"restored without that check.")
        if verdict.state == 'watched':
            if ignore:
                return None, (f"Restored anyway, by choice, while this was being watched: "
                              f"{verdict.who()}.")
            return list(verdict.streams), (
                f"Not restored: {verdict.who()} is being watched. A file is not replaced "
                f"while someone is watching it, paused included. Restore it when playback "
                f"has ended, or choose Restore anyway.")
        if verdict.state == 'unknown':
            return None, (f"Could not ask Jellyfin who is watching ({verdict.reason}); "
                          f"restored without that check.")
        if verdict.state == 'off':
            return None, f"Not asked who is watching: {verdict.reason}."
        return None, (f"Jellyfin: nobody is watching the {len(files)} file(s) "
                      f"this restore replaces.")

    def _reserve(self, plan) -> Tuple[bool, str, str]:
        """Take the destination from the queue, or explain why we cannot."""
        transfer_id = f"restore_{int(utc_now().timestamp())}_{os.urandom(3).hex()}"
        queue = getattr(self.coordinator, 'queue_manager', None)

        if queue is not None:
            is_duplicate, existing = queue.check_duplicate_destination(plan.target_dir, transfer_id)
            if is_duplicate:
                return False, (
                    'A transfer is currently writing to this folder. '
                    'Wait for it to finish and try again.'
                ), ''

            registered, status = queue.register_transfer(transfer_id, plan.target_dir)
            if not registered:
                # 'queued' still reserves the destination, and nothing would
                # ever come along to run it — release it before refusing.
                queue.unregister_transfer(transfer_id, plan.target_dir)
                if status == 'queued':
                    return False, (
                        'All transfer slots are busy. Wait for one to finish and try again.'
                    ), ''
                return False, f"Could not reserve the destination ({status})", ''

        self.transfer_model.create({
            'transfer_id': transfer_id,
            'media_type': media_type_for_library(plan.library) or 'backup',
            'folder_name': plan.slot_display,
            'season_name': None,
            'source_path': plan.operations[0].source if plan.operations else '',
            'dest_path': plan.target_dir,
            'operation_type': 'restore',
            'status': 'running',
            'rsync_process_id': None,
        })
        return True, 'reserved', transfer_id

    def _watched_now(self, files: List[str]) -> Optional[str]:
        """
        Who is watching one of these files right now, or None.

        The restore runner asks this for each file, after the old version is
        written beside it and before the library file is replaced. Only a
        clear "being watched" stops that file; any other answer lets it go,
        as it did when the restore was started.
        """
        engine = getattr(self.coordinator, 'sync_engine', None)
        guard = getattr(engine, 'playback_guard', None)
        if guard is None:
            return None
        verdict = guard.watching(files=files)
        return verdict.who() if verdict.state == 'watched' else None

    def _run_restore(self, transfer_id: str, capture_id: str,
                     capture: Dict, plan, initiator=None,
                     ignore_playback: bool = False) -> None:
        def log(message: str) -> None:
            try:
                self.transfer_model.add_log(transfer_id, message)
            except Exception:  # noqa: BLE001
                pass

        def progress(index: int, total: int, name: str) -> None:
            text = f"Restoring {index}/{total}: {name}"
            try:
                self.transfer_model.update(transfer_id, {'progress': text})
            except Exception:  # noqa: BLE001
                pass
            self._emit('transfer_progress', {
                'transfer_id': transfer_id,
                'status': 'running',
                'progress': text,
                'folder_name': plan.slot_display,
            })

        runner = RestoreRunner(self.config, self.layout, self.captures, self.indexer, log,
                               watched=None if ignore_playback else self._watched_now)
        log(f"Restore plan: {len(plan.operations)} file(s), "
            f"{plan.replaces_count} replacing a file already in the library")

        ok = False
        message = 'Restore failed'
        summary: Dict = {}
        try:
            ok, message, summary = runner.run(plan, capture, progress)
        except Exception as error:  # noqa: BLE001 - must always release the queue
            message = f"Restore failed: {error}"
            log(message)
        finally:
            self._finish_restore(
                transfer_id, capture_id, capture, plan, ok, message, summary,
                initiator,
            )

    def _finish_restore(self, transfer_id: str, capture_id: str, capture: Dict,
                        plan, ok: bool, message: str, summary: Dict,
                        initiator=None) -> None:
        now = datetime.now().isoformat()

        # A rehearsal is not a restore, and everything below has to agree on
        # that. It used to be judged on `ok` alone, so a test-mode run — which
        # writes nothing — stamped the capture as restored, recorded a real
        # "Restored ..." entry against the person who asked, and handed
        # retention a capture id for a folder that was never created. Retention
        # could then prune a genuine version to make room for a phantom one.
        rehearsed = bool(summary.get('dry_run'))
        completion_succeeded = ok and not summary.get('failed') and not rehearsed

        completion_status = 'completed' if (completion_succeeded or rehearsed) else 'failed'
        completion_message = message
        if ok and not completion_succeeded and not rehearsed:
            completion_message = f"Restore incomplete: {message}"

        try:
            self.transfer_model.update(transfer_id, {
                'status': completion_status,
                'progress': completion_message,
                'end_time': now,
            })
        except Exception as error:  # noqa: BLE001 - the queue must still be released
            # Swallowed but never silent: the files are already where they
            # belong, and what is lost is the record saying so. A transfer stuck
            # showing 'running' with no explanation is what this used to leave.
            print(f"⚠️  Restore {transfer_id} finished but its status could not be "
                  f"recorded: {error}")

        # Record WHEN it was restored, and leave `status` alone: the files are
        # still in the backup tree, so the capture stays restorable and stays
        # subject to retention. Marking it 'restored' made a successful restore
        # its own last — the planner then refused to read files that were still
        # there, and retention skipped it forever.
        #
        # A partial restore is not recorded as one. Some files went back and
        # some did not, and the honest thing is to leave it looking un-restored
        # so it is obvious the run has to be repeated.
        if completion_succeeded:
            try:
                # Stamped alongside the timestamp: "who put this back" is
                # asked while looking at the version history, and restore is
                # the one action here that overwrites the live library.
                restorer = initiator or current_actor()
                self.captures.update(capture_id, {
                    'restored_at': now,
                    'restored_by_kind': restorer.kind,
                    'restored_by_name': restorer.name,
                    'restored_by_account_id': restorer.account_id,
                })
            except Exception as error:  # noqa: BLE001 - the restore itself succeeded
                print(f"⚠️  Restore of {capture_id} succeeded but the restore time "
                      f"could not be recorded: {error}")

        # The master media table: every video file that went back, as the
        # same row as the file it replaced, linked to the version it came from.
        # A partial restore records the files that did go back.
        if ok and not rehearsed:
            self._record_restored_files(plan, summary, capture_id, initiator)

        # Recorded here rather than when the request was accepted: a restore is
        # asynchronous, so at acceptance nothing has been restored yet and the
        # run may still fail. The entry names the person who asked for it and
        # the outcome they actually got.
        if rehearsed:
            summary_text = f"Rehearsed a restore of {plan.slot_display} (test mode, nothing written)"
        elif completion_succeeded:
            summary_text = f"Restored {plan.slot_display} from a backup"
        else:
            summary_text = f"Failed to restore {plan.slot_display} from a backup"

        record(
            'backup.restore',
            summary_text,
            target_type='backup_capture', target_id=capture_id,
            target_label=plan.slot_display,
            detail={'files': summary.get('restored'), 'failed': summary.get('failed'),
                    'dry_run': rehearsed},
            outcome=OUTCOME_OK if (completion_succeeded or rehearsed) else OUTCOME_FAILED,
            actor=initiator,
        )

        self._emit('transfer_complete', {
            'transfer_id': transfer_id,
            'status': completion_status,
            'message': completion_message,
            'folder_name': plan.slot_display,
        })

        engine = getattr(self.coordinator, 'sync_engine', None)
        if engine is not None:
            try:
                engine.on_transfer_finished(transfer_id, completion_status)
            except Exception as error:  # noqa: BLE001 - the restore itself is done
                print(f"⚠️  Could not close the restore's pipeline run: {error}")

        queue = getattr(self.coordinator, 'queue_manager', None)
        if queue is not None:
            try:
                queue.unregister_transfer(transfer_id, plan.target_dir)
            except Exception:  # noqa: BLE001
                pass

        with self._lock:
            self._restores_running.pop(capture_id, None)

        if completion_succeeded and summary.get('captured'):
            self._apply_retention_quietly()

    @staticmethod
    def _record_restored_files(plan, summary: Dict, capture_id: str, initiator) -> None:
        files = media_files_recorder()
        if files is None:
            return
        failed = {f.get('file') for f in summary.get('failures') or []}
        actor = initiator or current_actor()
        for operation in plan.operations:
            if not operation.is_media or operation.relative_path in failed:
                continue
            files.restored(operation.target, actor=actor, backup_capture_id=capture_id,
                           replaced=operation.replaces,
                           displaced_to=summary.get('captured'))

    def _emit(self, event: str, payload: Dict) -> None:
        if not self.socketio:
            return
        try:
            self.socketio.emit(event, payload)
        except Exception:  # noqa: BLE001
            pass

    # ---- captures ---------------------------------------------------------

    def set_pinned(self, capture_id: str, pinned: bool) -> Tuple[bool, str]:
        if not self.captures.get(capture_id):
            return False, 'Backup not found'
        self.captures.update(capture_id, {'pinned': 1 if pinned else 0})
        return True, 'Pinned' if pinned else 'Unpinned'

    def delete_capture(self, capture_id: str) -> Tuple[bool, str, Optional[Dict]]:
        """
        Remove one version, files and index entry together.

        There is deliberately no way to drop the index entry alone. The tree is
        the source of truth and the index is derived from it, so a row removed
        without its files frees no space and comes straight back on the next
        rebuild — the entry looks deleted until it silently is not.

        Returns (ok, message, removed) where `removed` describes what went, for
        the caller to record. It is None on every failure path, so a caller
        cannot report a deletion that did not happen.
        """
        capture_record = self.captures.get(capture_id)
        if not capture_record:
            return False, 'Backup not found', None

        described = self.describe_capture_for_removal(capture_record)

        ok, error, _freed_disk = self._remove_capture_files(capture_record)
        if not ok:
            return False, error, None

        self.captures.delete(capture_id)
        return True, 'Backup deleted', described

    def _remove_capture_files(self, capture_record: Dict) -> Tuple[bool, str, bool]:
        """
        Remove one capture's folder and tidy the directories it emptied.

        Returns (ok, error, freed_disk). `freed_disk` is False when the files
        were already gone: the index row still has to go, so the deletion
        succeeds, but nothing was reclaimed and callers must not count its
        recorded size as space they got back.
        """
        try:
            path = self.layout.absolute(capture_record['capture_path'])
        except Exception as error:  # noqa: BLE001
            return False, f"Refusing to delete: {error}", False
        try:
            shutil.rmtree(path)
        except FileNotFoundError:
            # Already gone from disk; the index row still has to go, but this
            # freed nothing and saying otherwise inflates every total above it.
            return True, '', False
        except OSError as error:
            return False, f"Could not remove the files: {error}", False
        self.layout.prune_empty_dirs(path)
        return True, '', True

    # ---- reclaiming space -------------------------------------------------

    def preview_delete(self, capture_ids: Optional[List[str]] = None,
                       slot_keys: Optional[List[str]] = None,
                       keep_newest: int = 0,
                       include_pinned: bool = False) -> Dict:
        """
        What a deletion would remove, and how much space it would free.

        Reads only. Deleting backups is the one action here with no undo — the
        files are the last copy of that version — so the count and the size go
        in front of the operator before anything happens.
        """
        selected, skipped_pinned = self._select_for_delete(
            capture_ids, slot_keys, keep_newest, include_pinned,
        )

        captures = []
        # Named to avoid shadowing the imported activity recorder.
        for index, capture_record in enumerate(selected):
            entry = {
                'capture_id': capture_record['capture_id'],
                'display': self._display(capture_record),
                'captured_at': capture_record.get('captured_at'),
                'total_size': capture_record.get('total_size') or 0,
                'file_count': capture_record.get('file_count') or 0,
                'pinned': bool(capture_record.get('pinned')),
                'capture_path': capture_record.get('capture_path') or '',
                'capture_dir': None,
                'files': [],
            }
            try:
                entry['capture_dir'] = self.layout.absolute(capture_record.get('capture_path') or '')
            except Exception:  # noqa: BLE001 - a preview without it still previews
                pass

            # Which files, and where they live, for the ones the dialog will
            # actually list. Confirming a permanent deletion against a friendly
            # label alone means never being shown what leaves the disk — but
            # reading every file row for a thousand-version sweep would make the
            # preview slower than the deletion it describes.
            if index < PREVIEW_FILE_DETAIL:
                try:
                    entry['files'] = describe_files(
                        self.captures.files(capture_record['capture_id']), entry['capture_dir'],
                    )
                except Exception:  # noqa: BLE001
                    pass
            captures.append(entry)

        return {
            'captures': captures,
            'count': len(selected),
            'total_size': sum(c.get('total_size') or 0 for c in selected),
            'skipped_pinned': skipped_pinned,
            # So the dialog can say "paths shown for the first N" rather than
            # letting the rest look like versions with no files in them.
            'detailed': min(len(selected), PREVIEW_FILE_DETAIL),
        }

    def delete_many(self, capture_ids: Optional[List[str]] = None,
                    slot_keys: Optional[List[str]] = None,
                    keep_newest: int = 0,
                    include_pinned: bool = False) -> Dict:
        """
        Remove several versions at once, reporting exactly what went.

        `keep_newest` lets a whole slot be cleared down to its most recent N
        versions in one action, which is the shape of "free some space but do
        not leave me with nothing".
        """
        selected, skipped_pinned = self._select_for_delete(
            capture_ids, slot_keys, keep_newest, include_pinned,
        )

        deleted, deleted_items, freed, errors = [], [], 0, []
        # `capture_record`, not `record` — that name belongs to the activity
        # recorder imported at the top of this module, and shadowing it inside a
        # loop is a trap for whoever adds a record() call here later.
        for capture_record in selected:
            # Described first: after the files and the row are gone there is
            # nothing left to read, and "deleted 12 versions" is not an answer
            # to "which episode did I lose".
            described = self.describe_capture_for_removal(capture_record)
            ok, error, freed_disk = self._remove_capture_files(capture_record)
            if not ok:
                errors.append(f"{self._display(capture_record)}: {error}")
                continue
            self.captures.delete(capture_record['capture_id'])
            deleted.append(capture_record['capture_id'])
            deleted_items.append(described)
            # Only what actually left the disk. A capture whose files were
            # already missing is still deleted from the index, but counting its
            # recorded size would report space nobody got back.
            if freed_disk:
                freed += capture_record.get('total_size') or 0

        return {
            'deleted': deleted,
            'deleted_items': deleted_items,
            'deleted_count': len(deleted),
            'reclaimed': freed,
            'skipped_pinned': skipped_pinned,
            'errors': errors,
        }

    def describe_capture_for_removal(self, capture_record: Dict) -> Dict:
        """
        One version, described well enough to be identified once it is gone.

        Neither the file list nor the absolute path is allowed to fail the
        deletion it is describing — the operator asked for space back, and a
        record that is thinner than intended is better than a refusal.
        """
        try:
            files = self.captures.files(capture_record['capture_id'])
        except Exception:  # noqa: BLE001
            files = []
        try:
            capture_dir = self.layout.absolute(capture_record.get('capture_path') or '')
        except Exception:  # noqa: BLE001
            capture_dir = None
        return describe_capture(
            capture_record, files=files, display=self._display(capture_record), capture_dir=capture_dir,
        )

    def _select_for_delete(self, capture_ids: Optional[List[str]],
                           slot_keys: Optional[List[str]],
                           keep_newest: int,
                           include_pinned: bool) -> Tuple[List[Dict], int]:
        """
        Resolve a selection to the captures it names.

        Pinned versions are held back unless explicitly included — the whole
        point of a pin is that a sweep does not take it. How many were held back
        is reported rather than silently absorbed.
        """
        records: Dict[str, Dict] = {}

        if capture_ids:
            for capture_record in self.captures.get_many(list(dict.fromkeys(capture_ids))):
                records[capture_record['capture_id']] = capture_record

        if slot_keys:
            for slot_key in dict.fromkeys(slot_keys):
                versions = self.captures.captures_for_slot(slot_key)
                # `captures_for_slot` is already newest first.
                for capture_record in versions[max(0, keep_newest):]:
                    records[capture_record['capture_id']] = capture_record

        selected = list(records.values())
        if include_pinned:
            return selected, 0

        kept = [r for r in selected if not r.get('pinned')]
        return kept, len(selected) - len(kept)

    def clear_unsorted(self, include_pinned: bool = False) -> Dict:
        """
        Throw away everything that could not be identified.

        Offered as one action because the bucket is, by definition, files
        nothing can tell you anything about — and on a full disk that is the
        least painful thing to lose.

        Pinned captures are held back like everywhere else, and the count is
        reported. This used to force `include_pinned`, so the one sweep an
        operator could not narrow was also the only one that ignored a pin —
        and a pin on an unidentified file is the clearest possible statement
        that it is worth keeping until someone works out what it is.
        """
        return self.delete_many(
            capture_ids=[c['capture_id'] for c in self.captures.by_kind('unsorted', limit=100000)],
            include_pinned=include_pinned,
        )

    @staticmethod
    def _display(capture_record: Dict) -> str:
        if capture_record.get('kind') != 'slot':
            return capture_record.get('capture_path') or capture_record.get('capture_id', '')
        return SlotIdentity(
            library=capture_record.get('library') or '',
            title=capture_record.get('title') or '',
            season=capture_record.get('season_number'),
            episode=capture_record.get('episode_number'),
            year=capture_record.get('release_year'),
        ).display

    # ---- index and housekeeping ------------------------------------------

    def rebuild_index(self) -> Dict:
        return self.indexer.rebuild().as_dict()

    def retention_preview(self, keep: Optional[int] = None,
                          grace_hours: Optional[int] = None) -> Dict:
        return self.retention.candidates(keep=keep, grace_hours=grace_hours).as_dict()

    def retention_apply(self, keep: Optional[int] = None,
                        grace_hours: Optional[int] = None) -> Dict:
        return self.retention.apply(keep=keep, grace_hours=grace_hours).as_dict()

    def save_retention(self, keep: Optional[int] = None,
                       grace_hours: Optional[int] = None,
                       enabled: Optional[bool] = None) -> Dict:
        """
        Persist the retention rule so it survives a restart.

        Written to `app_settings`, not to the env file — that is the only store
        that both survives a restart AND is visible to the background threads
        that actually apply the rule. A value in the Flask session would be
        invisible to them, and a value in the env file would need a redeploy.
        """
        return self.retention.save(keep=keep, grace_hours=grace_hours, enabled=enabled)

    def _apply_retention_quietly(self) -> None:
        """
        Run retention after a capture is added, reporting to the log only.

        This deletes backups without anyone asking it to, which is exactly
        the kind of thing that later reads as "who deleted my backup?".
        It runs on the transfer pipeline's thread, so it names itself
        rather than inheriting whoever happened to start the sync.
        """
        if not self.retention.enabled():
            return
        try:
            result = self.retention.apply()
        except Exception as error:  # noqa: BLE001
            print(f"⚠️  Backup retention failed: {error}")
            return
        if result.deleted:
            reclaimed_gb = result.reclaimed / 1e9
            named = summary_line(result.deleted_items)
            with acting_as(AUTO_RETENTION):
                record(
                    'backup.retention_apply',
                    f"Retention removed {len(result.deleted)} old backup version(s) "
                    f"({named}), reclaiming {reclaimed_gb:.2f} GB",
                    target_type='backup_capture',
                    detail=summarise(
                        result.deleted_items,
                        automatic=True,
                        reclaimed=result.reclaimed,
                        extra={'keep': result.keep, 'grace_hours': result.grace_hours},
                    ),
                )
            print(
                f"🧹 Backup retention removed {len(result.deleted)} old version(s) "
                f"({named}), reclaiming {reclaimed_gb:.2f} GB"
            )
            self._emit('backup_retention', {
                'deleted': len(result.deleted),
                'reclaimed': result.reclaimed,
                'items': result.deleted_items[:10],
                'summary': named,
            })
            self._notify_deleted(result.deleted_items, result.reclaimed)

    def _notify_deleted(self, items: List[Dict], reclaimed: int) -> None:
        """
        Tell the operator that something deleted their backups while they were
        not looking.

        This is the one deletion nobody asked for, on the one page whose whole
        promise is that nothing is destroyed. Finding out days later by noticing
        an absence is the failure this exists to prevent.

        Never allowed to raise: the versions are already gone, and a webhook
        that is down must not turn a completed sync into a failed one.
        """
        if not items:
            return
        notifier = getattr(self.coordinator, 'notification_service', None)
        if notifier is None or not hasattr(notifier, 'send_backup_retention_notification'):
            return
        try:
            notifier.send_backup_retention_notification({
                'deleted_count': len(items),
                'reclaimed_bytes': reclaimed,
                'items': items,
                'keep': self.retention.keep(),
                'grace_hours': self.retention.grace_hours(),
            })
        except Exception as error:  # noqa: BLE001 - see docstring
            print(f"⚠️  Could not send the backup retention notification: {error}")
