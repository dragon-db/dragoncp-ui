#!/usr/bin/env python3
"""
Execution — carry out an approved plan.

Order matters and is deliberate:

  1. work out, and check, which local files the arriving files replace. They
     will go into this transfer's backup directory (so an upgrade whose
     filename changed cannot leave two copies). Nothing else is moved: a file
     the remote does not hold stays,
  2. write the file list rsync will be held to,
  3. hand the run to the sync engine, with that list of moves. The engine asks
     Jellyfin whether any of those files, or any file an arrival writes over,
     is being watched, and waits if one is. Only when the queue takes the sync
     does it call back here (`carry_out_moves`) and the files move.

Until 2.4.5 the files were moved first, in step 1. A file someone was watching
was then already in Backups when Jellyfin was asked; and the sync that waited
for them was reported as "could not start" and its moves put back, while the
engine still ran it later, without them.

If the queue refuses the transfer, the moves are rolled back: the library is
left exactly as it was found. A sync cancelled while it waits has moved nothing.

The backup directory is the same one the existing backup finaliser scans after
a transfer completes, so everything moved here is registered and restorable
from the Backups page without any new machinery.

SECURITY: every path is re-derived from the stored plan and re-checked against
the configured local base before anything is moved. The client supplies a plan
id and nothing else.
"""

import os
import shutil
import uuid
from typing import Dict, List, Optional, Tuple

from env_flags import test_mode_enabled
from security import PathTraversalError, assert_path_within_bounds, validate_relative_path
from services.backups.layout import BackupPathNotConfigured

#: The state of a run the engine accepted and is holding before the queue.
WAITING = 'waiting'


class Moves:
    """What `carry_out_moves` did, for the engine to keep or put back."""

    def __init__(self, ok: bool, message: str = '', commit=None, undo=None):
        self.ok = ok
        self.message = message
        self._commit = commit
        self._undo = undo

    def commit(self) -> None:
        if self._commit:
            self._commit()

    def undo(self) -> None:
        if self._undo:
            self._undo()


class ExploreExecutor:
    def __init__(self, config, coordinator, store):
        self.config = config
        self.coordinator = coordinator
        self.store = store
        engine = getattr(coordinator, 'sync_engine', None)
        if engine is not None:
            # The engine moves a plan's old files when the queue takes it.
            engine.explore_moves = self.carry_out_moves

    # ---- helpers ----------------------------------------------------------

    def _backup_dir(self, transfer_id: str) -> str:
        """
        Staging for this run — the same folder rsync's --backup-dir uses, so
        files moved aside here and files rsync displaces later are sorted into
        the backup tree together, as one version of each slot.
        """
        return self.coordinator.backups.staging_dir(transfer_id)

    def _work_dir(self, transfer_id: str) -> str:
        """
        Where this run's file list lives — under BACKUP_PATH, via the layout.

        Built through the layout rather than by joining strings, so it fails
        closed with the rest of the backup area. The old `BACKUP_PATH or '/tmp'`
        meant an unconfigured install wrote the approved file list somewhere the
        OS may clear, and rsync reading a missing --files-from is what turns a
        reviewed transfer into a whole-directory mirror.
        """
        path = self.coordinator.backups.layout.plans_dir(transfer_id)
        os.makedirs(path, exist_ok=True)
        return path

    # ---- the run ----------------------------------------------------------

    def execute(self, record: Dict) -> Tuple[bool, str, List[Dict]]:
        """
        Run one approved plan as one transfer PER SEASON.

        A transfer is scoped to a season folder everywhere else in this
        application — it is what the queue locks on, what a webhook produces,
        and what history and backups are keyed by. So a series plan is not one
        large transfer; it is several ordinary ones that land on distinct
        destinations and run in parallel up to the queue's slot cap.

        Returns (started_any, message, runs), where each run is
        {season_label, transfer_id, state}.
        """
        units = record['exec'].get('units') or []
        if not units:
            return False, 'This plan has nothing to do', []

        allowed_local = self.config.get_destination_paths()
        runs: List[Dict] = []
        problems: List[str] = []

        for unit in units:
            ok, message, run = self._execute_unit(record, unit, allowed_local)
            if ok:
                runs.append(run)
            else:
                problems.append(f"{unit.get('season_label') or 'this folder'}: {message}")

        if not runs:
            return False, '; '.join(problems) or 'Nothing was started', []

        waiting = [r for r in runs if r['state'] == WAITING]
        queued = [r for r in runs if r['state'] not in ('running', 'done', WAITING)]
        started = len(runs)
        noun = 'transfer' if started == 1 else 'transfers'
        message = f"Started {started} {noun}"
        if len(runs) > 1:
            message += f" — one per season ({', '.join(r['season_label'] for r in runs)})"
        if queued:
            message += f"; {len(queued)} queued behind the running ones"
        if waiting:
            message += (f"; {len(waiting)} waiting for playback to end: someone is "
                        f"watching a file it replaces. Nothing has moved yet. Go now on "
                        f"the Transfers page skips the wait")
        if problems:
            message += ' — ' + '; '.join(problems)
        return True, message, runs

    def _execute_unit(self, record: Dict, unit: Dict,
                      allowed_local) -> Tuple[bool, str, Optional[Dict]]:
        """One season: back up what it displaces, then hand it to the queue."""
        source_root = unit['source_root']
        dest_root = unit['dest_root']
        mode = unit['mode']
        media_type = record['media_type']
        series = record['series']
        season_name = unit.get('season_name')
        season_label = unit.get('season_label') or ''

        # A unit with nothing to fetch does nothing at all. The only local
        # file a plan may move is one an arriving file replaces, so without an
        # arrival there is nothing to move either.
        rels = unit.get('transfers', [])
        if not rels:
            return False, 'nothing to download', None

        try:
            assert_path_within_bounds(dest_root, allowed_local)
        except PathTraversalError:
            return False, 'Destination is outside the configured local library', None

        transfer_id = f"explore_{uuid.uuid4().hex[:12]}"
        try:
            # Asked now only so a library with no backup area is refused here.
            self._backup_dir(transfer_id)
        except BackupPathNotConfigured as error:
            return False, str(error), None

        # --- 1. what this season's arrivals replace --------------------------
        # Checked now, moved later: see `carry_out_moves`.
        try:
            moves = self._planned_moves(unit, rels, dest_root, allowed_local)
        except PathTraversalError as error:
            return False, f"Could not move files to backup: {error}", None

        # --- 2. the list rsync is held to -----------------------------------
        work_dir = self._work_dir(transfer_id)
        files_from = os.path.join(work_dir, 'files.txt')
        try:
            with open(files_from, 'w', encoding='utf-8') as handle:
                for rel in rels:
                    # validate_relative_path rejects newlines, which is what
                    # stops a crafted filename injecting an extra entry here.
                    if not validate_relative_path(rel):
                        raise PathTraversalError(f"Unsafe remote path in plan: {rel!r}")
                    handle.write(rel + '\n')
        except (OSError, PathTraversalError) as error:
            return False, f"Could not prepare the file list: {error}", None

        fetch = [{
            'action': 'fetch',
            'rel_path': rel,
            'size': unit.get('sizes', {}).get(rel, 0),
            'code': unit.get('codes', {}).get(rel),
            'season_label': unit.get('season_labels', {}).get(rel),
        } for rel in rels]

        # --- 3. hand it to the normal pipeline ------------------------------
        # Through the sync engine when there is one, so an approved plan shows
        # up in the pipeline with every other sync. Synchronous: this caller
        # has to say at once whether it was taken.
        engine = getattr(self.coordinator, 'sync_engine', None)
        if engine is not None:
            from services.sync_engine import stages as S
            result = engine.submit(
                self._sync_request(record, unit, transfer_id, mode, files_from,
                                   moves, fetch),
                wait=True)
            # Taken by the queue, or accepted and waiting before it (someone
            # is watching one of its files). Both are a sync that will run,
            # and its files move when it does.
            waiting = (result.ok and not result.queue_state
                       and result.state in (S.WAITING_STATE, S.HELD, S.CHECKING))
            started = result.ok and (bool(result.queue_state) or waiting)
            state = result.queue_state or (WAITING if waiting else result.message)
            if not started:
                return False, f"could not start ({state})", None
            return True, state, {
                'season_label': season_label, 'transfer_id': transfer_id, 'state': state,
            }

        # No engine: the moves are made here, around the start.
        done = self._move(dest_root, transfer_id, moves, fetch)
        if not done.ok:
            return False, done.message, None
        started, state = self.coordinator.start_transfer(
            transfer_id,
            source_root,
            dest_root,
            operation_type=f"explore_{mode}",
            media_type=media_type,
            folder_name=series,
            season_name=season_name,
            extra_fields={
                'explore_files_from': files_from,
                'explore_mode': mode,
                'explore_plan_id': record['plan_id'],
            },
        )
        if not started:
            done.undo()
            return False, f"could not start ({state})", None
        done.commit()
        return True, state, {
            'season_label': season_label, 'transfer_id': transfer_id, 'state': state,
        }

    @staticmethod
    def _planned_moves(unit: Dict, rels: List[str], dest_root: str,
                       allowed_local) -> List[Dict]:
        """
        The local files this season's arrivals replace, checked and not moved.

        Only the copy of something arriving: anything else stays where it is.
        Raises PathTraversalError for a path that is not safely inside the
        library.
        """
        moves: List[Dict] = []
        for item in unit.get('backups', []):
            if item.get('action') != 'supersede' or item.get('rel') not in rels:
                continue
            rel = item['local_rel']
            if not validate_relative_path(rel):
                raise PathTraversalError(f"Unsafe local path in plan: {rel!r}")
            assert_path_within_bounds(os.path.join(dest_root, rel), allowed_local)
            moves.append({
                'action': item['action'],
                'rel_path': rel,
                'size': item.get('local_size', 0),
                'code': item.get('code'),
                'season_label': item.get('season_label'),
            })
        return moves

    @staticmethod
    def _files_touched(dest_root: str, mode: str, rels: List[str],
                       moves: List[Dict]) -> List[str]:
        """
        Every file already in the library that this season's run takes away
        or writes over: what nobody may be watching when it starts.

        The files it moves to Backups, and each arriving file whose name is
        already here. A download never writes over a file (`--ignore-existing`),
        so there only the moves count.
        """
        touched = [os.path.join(dest_root, move['rel_path']) for move in moves]
        if mode != 'download':
            for rel in rels:
                path = os.path.join(dest_root, rel)
                if path not in touched and os.path.isfile(path):
                    touched.append(path)
        return touched

    def carry_out_moves(self, run: Dict, transfer_id: str) -> Moves:
        """
        Move an Explore sync's old files to Backups. Called by the sync engine
        as the queue takes the sync, with the list the plan was approved with.
        """
        options = run.get('options') or {}
        return self._move(run.get('dest_path') or '', transfer_id,
                          options.get('explore_moves') or [],
                          options.get('explore_fetch') or [])

    def _move(self, dest_root: str, transfer_id: str, moves: List[Dict],
              fetch: List[Dict]) -> Moves:
        """
        Make the moves. Every path is checked again, against the library as
        it is configured now: the list may have waited a while.
        """
        allowed_local = self.config.get_destination_paths()
        # TEST_MODE puts rsync into --dry-run, so nothing arrives. Moving the
        # local files anyway would strand them: the old copy gone, the new one
        # never fetched. Test mode has to skip the moves as well, or it is not
        # a rehearsal — it is a deletion with no download.
        dry_run = test_mode_enabled()
        moved: List[Tuple[str, str]] = []
        records: List[Dict] = []
        try:
            assert_path_within_bounds(dest_root, allowed_local)
            backup_dir = self._backup_dir(transfer_id)
            for move in moves:
                rel = move.get('rel_path') or ''
                if not validate_relative_path(rel):
                    raise PathTraversalError(f"Unsafe local path in plan: {rel!r}")
                source = os.path.join(dest_root, rel)
                assert_path_within_bounds(source, allowed_local)
                if not os.path.isfile(source):
                    # Already gone; nothing to preserve, and not a failure.
                    continue
                target = os.path.join(backup_dir, rel)
                if dry_run:
                    print(f"🧪 TEST_MODE: would move to backup: {source}")
                else:
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    shutil.move(source, target)
                    moved.append((source, target))
                records.append(dict(move, backup_path=target))
        except (OSError, PathTraversalError, BackupPathNotConfigured) as error:
            self._rollback(moved)
            return Moves(False, f"Could not move files to backup: {error}")

        # Before anything is copied: the file arriving usually has the very
        # name of the wrapper folder it is replacing.
        self._clear_emptied_folders(moved, dest_root)
        records.extend(dict(item) for item in fetch)
        return Moves(True,
                     commit=lambda: self.store.record_files(transfer_id, records),
                     undo=lambda: self._rollback(moved))

    def _sync_request(self, record: Dict, unit: Dict, transfer_id: str, mode: str,
                      files_from: str, moves: List[Dict], fetch_records: List[Dict]):
        """This season of the plan, as a request to the sync engine."""
        from services.sync_engine.engine import SyncRequest
        fetch_count, moved_count = len(fetch_records), len(moves)
        # Read on the sync's page, by someone who pressed a button in Explore
        # and never saw the word "plan": say what was checked, and what moves.
        checked = ("Explore’s review checked this before it started"
                   if record.get('safe', True) else
                   "Explore’s review flagged a problem, and an admin went ahead by "
                   "typing its name")
        fetch = f"{fetch_count} file{'' if fetch_count == 1 else 's'} to download"
        moved = (f"{moved_count} local file{'' if moved_count == 1 else 's'} moved to "
                 f"backups as it starts" if moved_count else 'nothing moved to backups')
        return SyncRequest(
            kind='explore',
            media_type=record['media_type'],
            source_path=unit['source_root'],
            dest_path=unit['dest_root'],
            folder_name=record['series'],
            season_name=unit.get('season_name'),
            title=record['series'],
            operation_type=f"explore_{mode}",
            transfer_id=transfer_id,
            extra_fields={
                'explore_files_from': files_from,
                'explore_mode': mode,
                'explore_plan_id': record['plan_id'],
            },
            options={'plan_id': record['plan_id'], 'mode': mode,
                     'files_to_fetch': fetch_count, 'moved_to_backup': moved_count,
                     # The approved plan, kept on the sync: it may wait for a
                     # viewer, and DragonCP may restart, before it is used.
                     'explore_moves': moves, 'explore_fetch': fetch_records,
                     'playback_files': self._files_touched(
                         unit['dest_root'], mode, unit.get('transfers', []), moves)},
            safety_summary=f"{checked}: {fetch}, {moved}.",
        )

    @staticmethod
    def _clear_emptied_folders(moved: List[Tuple[str, str]], dest_root: str) -> None:
        """
        Remove folders a move to backup left empty, below the season folder.

        A file stranded in a nested folder (`Season 01/ep.mkv/ep.mkv`) that a
        sync supersedes leaves its wrapper behind, and an empty
        folder named like an episode is not a clean library. Only empty
        folders go (`rmdir` refuses anything else), and never the season
        folder itself or anything above it. A rollback recreates them: it
        makes each file's folder again before moving the file back.
        """
        root = os.path.realpath(dest_root)
        for source, _target in moved:
            folder = os.path.realpath(os.path.dirname(source))
            while folder != root and folder.startswith(root + os.sep):
                try:
                    os.rmdir(folder)
                except OSError:
                    break
                folder = os.path.dirname(folder)

    def _rollback(self, moved: List[Tuple[str, str]]) -> None:
        """Put back anything we moved, so a failed start changes nothing."""
        for source, target in reversed(moved):
            try:
                os.makedirs(os.path.dirname(source), exist_ok=True)
                shutil.move(target, source)
            except OSError as error:
                print(f"⚠️  Explore rollback failed for {target}: {error}")


MODES = {
    'sync_series': 'sync', 'sync_seasons': 'sync', 'sync_season': 'sync',
    'download': 'download', 'replace': 'replace',
}


def build_execution_spec(plan, season_name: Optional[str] = None) -> Dict:
    """
    Freeze a plan into the literal instructions the executor will follow.

    Everything the executor needs is captured here at approval time, so the run
    cannot drift from the report that was approved.

    One entry per season, because one transfer is one season folder. A season
    plan therefore has a single unit and a series plan has several — the shape
    is the same either way, so the executor has one path to follow.
    """
    mode = MODES.get(plan.operation, 'sync')
    units = []

    for unit in plan.units:
        sizes: Dict[str, int] = {}
        codes: Dict[str, str] = {}
        season_labels: Dict[str, str] = {}
        backups: List[Dict] = []

        for action in unit.actions:
            if action.rel:
                sizes[action.rel] = action.size
                if action.code:
                    codes[action.rel] = action.code
                if action.season_label:
                    season_labels[action.rel] = action.season_label
            if action.local_rel:
                backups.append({
                    'action': action.action,
                    # The remote file that takes its place, so a dry run can
                    # tell "rsync skipped this" from "it has not moved yet".
                    'rel': action.rel,
                    'local_rel': action.local_rel,
                    'local_size': action.local_size,
                    'code': action.code,
                    'season_label': action.season_label,
                })

        units.append({
            'season_label': unit.season_label,
            'season_name': season_name if season_name is not None else unit.season_name,
            'source_root': unit.source_root,
            'dest_root': unit.dest_root,
            'mode': mode,
            'transfers': unit.transfer_rels,
            'backups': backups,
            'sizes': sizes,
            'codes': codes,
            'season_labels': season_labels,
        })

    return {'mode': mode, 'units': units}
