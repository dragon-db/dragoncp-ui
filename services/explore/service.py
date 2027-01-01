#!/usr/bin/env python3
"""
ExploreService — the facade the routes talk to.

Reads are served from a cached comparison so the page is instant and can say
when it last checked. Anything that will touch the disk re-compares first: a
plan is always built against the library as it is right now, never against a
cached view that may be minutes stale.

How often the remote is read (operator, 2026-10-20). Opening the page checks
it, but one walk of a library is reused for `FRESH_FOR` seconds — unless
Sonarr or Radarr has reported an import for that library since, which is the
moment the remote changed. Re-check always reads again, except that a press
landing within `RECHECK_REUSE` seconds of a finished walk, or while one is
running, shares it. This side is re-read on every view: it is a local walk and
it is where syncs land, so a finished copy shows at once.
"""

import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from actor import current_actor
from env_flags import test_mode_enabled
from security import (
    PathTraversalError, assert_path_within_bounds, validate_path_component,
    validate_relative_path,
)

from . import compare as cmp
from . import dryrun
from . import planner
from . import repair as repair_mod
from services.backup_engine import stages as backup_stages
from services.media_files import recorder as media_files_recorder
from services.title_folders import TitleFolders
from .executor import ExploreExecutor, build_execution_spec
from .inventory import LocalInventory, RemoteInventory
from .store import ExploreStore
from telemetry import event, job_ended, job_step

log = logging.getLogger('dragoncp.explore')

MEDIA_TYPES = ('movies', 'tvshows', 'anime')

REMOTE_KEYS = {'movies': 'MOVIE_PATH', 'tvshows': 'TVSHOW_PATH', 'anime': 'ANIME_PATH'}
LOCAL_KEYS = {'movies': 'MOVIE_DEST_PATH', 'tvshows': 'TVSHOW_DEST_PATH', 'anime': 'ANIME_DEST_PATH'}

LABELS = {'movies': 'Movies', 'tvshows': 'TV Shows', 'anime': 'Anime'}

#: What a season of a saved plan must have before it is run (`ExploreExecutor`).
PLAN_UNIT_KEYS = {'folder_name', 'source_root', 'dest_root', 'mode', 'transfers'}

#: Seconds one walk of a remote library answers for, when nothing was imported
#: into it since (operator, 2026-10-20: 2 minutes).
FRESH_FOR = 120

#: Seconds a Re-check reuses a walk that has only just finished.
RECHECK_REUSE = 10

#: Seconds any walk answers for, imports or not, outside a Re-check: a burst of
#: webhooks during a season pack must not turn every click into a walk.
MIN_WALK_GAP = 15

#: Which webhook rows mean "the remote library changed", per library.
_IMPORTS = {
    'movies': ('radarr_webhook', None),
    'tvshows': ('sonarr_webhook', ('tvshows', 'series')),
    'anime': ('sonarr_webhook', ('anime',)),
}


@dataclass
class _RemoteRead:
    """One walk of a remote library, and what had been imported when it ran."""
    inventory: Any
    at: float               # monotonic, for ages
    checked_at: str         # what the page shows, in the snapshot's own format
    imports_seen: int       # the newest import webhook id at the time


class ExploreError(Exception):
    """Raised with a message meant for the operator, and an HTTP status."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


class ExploreService:
    def __init__(self, config, db_manager, coordinator, ssh_manager=None, session=None,
                 clock=time.monotonic):
        self.config = config
        self.db = db_manager
        self.coordinator = coordinator
        self.ssh_manager = ssh_manager
        #: The app's RemoteSession: opens and reopens the browse session, within
        #: the rules that keep the remote server from banning this address.
        #: Without it (tests), `ssh_manager` is used as it is.
        self.session = session
        self.clock = clock
        self.store = ExploreStore(db_manager)
        self.executor = ExploreExecutor(config, coordinator, self.store)
        self._remote: Dict[str, _RemoteRead] = {}
        self._walk_locks = {media_type: threading.Lock() for media_type in MEDIA_TYPES}
        #: Track edits made here (media tools): which local files are still
        #: exactly what an edit left, and their size before it. Unset in tests.
        self._edited_sizes = None

    def set_edit_ledger(self, edited_sizes) -> None:
        """`edited_sizes(media_type, [(path, size, mtime)]) -> {path: size before}`."""
        self._edited_sizes = edited_sizes

    def _mark_edited(self, media_type: str, local) -> None:
        """
        A file whose tracks were edited here is compared at its size before the
        edit, so a remux that removed subtitles reads In sync, not Upgrade.
        """
        if self._edited_sizes is None or not local.files:
            return
        try:
            before = self._edited_sizes(
                media_type, [(e.relative_path, e.size, e.mtime) for e in local.files if e.is_media])
        except Exception:  # noqa: BLE001 - a missing ledger must not break Explore
            log.exception('Could not read the track edit record')
            return
        for entry in local.files:
            if entry.relative_path in before:
                entry.edited_from = before[entry.relative_path]

    def set_ssh_manager(self, ssh_manager) -> None:
        """The browse session is recreated on connect; keep the pointer fresh."""
        self.ssh_manager = ssh_manager

    def set_session(self, session) -> None:
        self.session = session

    def session_status(self) -> Dict:
        if self.session is not None:
            return self.session.status()
        connected = bool(self.ssh_manager and getattr(self.ssh_manager, 'connected', False))
        return {'connected': connected, 'auto_connect': False, 'host': '', 'last_error': '',
                'last_error_kind': None, 'paused': False, 'retry_at': None}

    def connect(self) -> Dict:
        """A person pressed Connect on the Explore page."""
        if self.session is None:
            raise ExploreError('Connecting is not available here', 409)
        ok, message = self.session.connect()
        return {'ok': ok, 'message': message, 'session': self.session.status()}

    # ---- configuration ----------------------------------------------------

    def _roots(self, media_type: str) -> Tuple[str, str]:
        if media_type not in MEDIA_TYPES:
            raise ExploreError(f"Unknown library '{media_type}'", 404)
        remote = self.config.get(REMOTE_KEYS[media_type])
        local = self.config.get(LOCAL_KEYS[media_type])
        if not remote:
            raise ExploreError(f"No remote path configured for {LABELS[media_type]}", 409)
        if not local:
            raise ExploreError(f"No local path configured for {LABELS[media_type]}", 409)
        return remote, local

    def libraries(self) -> List[Dict]:
        out = []
        for media_type in MEDIA_TYPES:
            remote = self.config.get(REMOTE_KEYS[media_type])
            local = self.config.get(LOCAL_KEYS[media_type])
            snapshot = self.store.get_snapshot(media_type, 'library')
            out.append({
                'id': media_type,
                'label': LABELS[media_type],
                'remote_path': remote,
                'local_path': local,
                'configured': bool(remote and local),
                'local_exists': bool(local and os.path.isdir(local)),
                'checked_at': snapshot['checked_at'] if snapshot else None,
            })
        return out

    # ---- comparison -------------------------------------------------------

    def _manager(self):
        """A live browse session, or an ExploreError a person can act on."""
        if self.session is not None:
            from services.remote_session import SessionUnavailable
            try:
                return self.session.ensure()
            except SessionUnavailable as error:
                raise ExploreError(error.message, 409) from error
        if not self.ssh_manager or not getattr(self.ssh_manager, 'connected', False):
            raise ExploreError(
                'No remote browse session. Connect in Settings and try again.', 409)
        return self.ssh_manager

    def _imports_seen(self, media_type: str) -> int:
        """The newest import webhook for this library: it rises when the remote changes."""
        table, kinds = _IMPORTS[media_type]
        query = f"SELECT COALESCE(MAX(id), 0) AS n FROM {table}"
        params: Tuple = ()
        if kinds:
            query += f" WHERE media_type IN ({', '.join('?' for _ in kinds)})"
            params = kinds
        try:
            with self.db.get_connection() as conn:
                return int(conn.execute(query, params).fetchone()['n'])
        except Exception:  # noqa: BLE001 - unknown means "assume it changed"
            return -1

    def _usable(self, read: Optional[_RemoteRead], media_type: str, max_age: float) -> bool:
        if read is None:
            return False
        age = self.clock() - read.at
        if age >= max_age:
            return False
        if age < min(MIN_WALK_GAP, max_age):
            return True
        seen = self._imports_seen(media_type)
        return seen != -1 and seen <= read.imports_seen

    def _read_remote(self, media_type: str, remote_root: str,
                     max_age: float) -> Tuple[_RemoteRead, bool]:
        """The remote library: a recent walk if it still answers, else a new one.

        Returns the read and whether this call walked. One walk per library at
        a time: a request arriving during one waits and then shares it.
        """
        with self._walk_locks[media_type]:
            cached = self._remote.get(media_type)
            if self._usable(cached, media_type, max_age):
                return cached, False
            began = time.monotonic()
            imports = self._imports_seen(media_type)
            manager = self._manager()
            remote = RemoteInventory(manager).read(media_type, remote_root)
            if not remote.exists and self.session is not None and not self.session.alive():
                # The session died under the walk. Once more on a fresh one,
                # if the reconnect rules allow it now.
                manager = self._manager()
                remote = RemoteInventory(manager).read(media_type, remote_root)
            if not remote.exists:
                why = remote.error or 'Could not read the remote library'
                event(log, 'explore.remote_read', f'The remote {media_type} folder was not listed',
                      'failed', reason=why, level=logging.WARNING, facts={'library': media_type})
                raise ExploreError(why, 502)
            read = _RemoteRead(remote, self.clock(), datetime.now().isoformat(), imports)
            event(log, 'explore.remote_read', f'The remote {media_type} folder was listed',
                  facts={'library': media_type, 'files': len(remote.files),
                         'seconds': round(time.monotonic() - began, 1)})
            self._remote[media_type] = read
            return read, True

    def _diff(self, media_type: str, max_age: float) -> Tuple[cmp.LibraryDiff, _RemoteRead, bool]:
        remote_root, local_root = self._roots(media_type)
        read, walked = self._read_remote(media_type, remote_root, max_age)
        local = LocalInventory().read(media_type, local_root)
        self._mark_edited(media_type, local)
        diff = cmp.compare_library(media_type, read.inventory, local,
                                   self._folders_here(media_type, read.inventory, local))
        if walked:
            self.store.save_snapshot(
                media_type, 'library',
                {'series': [s.to_dict(include_seasons=True) for s in diff.series]},
                diff.remote_ok, diff.local_ok, diff.remote_error or diff.local_error,
            )
        return diff, read, walked

    def _folders_here(self, media_type: str, remote, local) -> Dict[str, str]:
        """
        The local folder of each remote title that is spelled differently here,
        found the way a webhook's sync finds it.

        A folder with the remote name is always that title's, so only titles
        without one are looked up, and a folder two titles would share is
        given to neither.
        """
        ours, theirs = set(local.series_names()), set(remote.series_names())
        if not theirs - ours:
            return {}
        found: Dict[str, str] = {}
        try:
            folders = TitleFolders(self.db, media_type, local.root)
            for name in sorted(theirs - ours):
                folder = folders.settle(name, taken=theirs).folder_name
                if folder in ours - theirs:
                    found[name] = folder
        except Exception:  # noqa: BLE001 - the page still works by exact name
            log.exception('Could not look for titles with another folder name here')
            return {}
        shared = {folder for folder in found.values()
                  if list(found.values()).count(folder) > 1}
        return {name: folder for name, folder in found.items() if folder not in shared}

    def tree(self, media_type: str, refresh: bool = False, check: Optional[str] = None) -> Dict:
        """The series list.

        `check`: None reads the saved result only (instant; checks when there
        is none); `auto` is opening the page — the remote is read unless a walk
        from the last `FRESH_FOR` seconds still answers; `refresh` is Re-check.
        When the remote cannot be read, the saved result is returned with the
        reason, so the page can show it and say how old it is.
        """
        if media_type not in MEDIA_TYPES:
            raise ExploreError(f"Unknown library '{media_type}'", 404)
        if refresh:
            check = 'refresh'
        snapshot = self.store.get_snapshot(media_type, 'library')

        if check is None and snapshot:
            return self._from_snapshot(media_type, snapshot)

        max_age = RECHECK_REUSE if check == 'refresh' else FRESH_FOR
        try:
            diff, read, walked = self._diff(media_type, max_age)
        except ExploreError as error:
            if snapshot is None or error.status not in (409, 502):
                raise
            out = self._from_snapshot(media_type, snapshot)
            out['remote_error'] = error.message
            return out
        return {
            'media_type': media_type,
            'series': [s.to_dict(include_seasons=True) for s in diff.series],
            'checked_at': read.checked_at,
            'stale': False,
            'walked': walked,
            'remote_error': None,
            'session': self.session_status(),
        }

    def _from_snapshot(self, media_type: str, snapshot: Dict) -> Dict:
        return {
            'media_type': media_type,
            'series': snapshot['payload'].get('series', []),
            'checked_at': snapshot['checked_at'],
            'stale': True,
            'walked': False,
            'remote_error': None,
            'session': self.session_status(),
        }

    def _series_diff(self, media_type: str, folder: str,
                     max_age: float = 0) -> Tuple[cmp.SeriesDiff, _RemoteRead]:
        if not validate_path_component(folder):
            raise ExploreError('Invalid folder name', 400)
        diff, read, _walked = self._diff(media_type, max_age)
        series = diff.find(folder)
        if not series:
            raise ExploreError(f"'{folder}' is not in this library", 404)
        return series, read

    def series(self, media_type: str, folder: str) -> Dict:
        series, _read = self._series_diff(media_type, folder, FRESH_FOR)
        return series.to_dict(include_seasons=True)

    def season(self, media_type: str, folder: str, season_label: str) -> Dict:
        """One season, from the library's last walk while it still answers."""
        series, read = self._series_diff(media_type, folder, FRESH_FOR)
        season = self._find_season(series, season_label)
        out = season.to_dict(include_episodes=True)
        out['checked_at'] = read.checked_at
        return out

    @staticmethod
    def _find_season(series: cmp.SeriesDiff, season_label: str) -> cmp.SeasonDiff:
        for season in series.seasons:
            if season.display_name == season_label:
                return season
        raise ExploreError(f"'{season_label}' is not in this series", 404)

    # ---- planning ---------------------------------------------------------

    def plan(self, media_type: str, operation: str, folder: str,
             season_label: Optional[str] = None,
             codes: Optional[Sequence[str]] = None,
             created_by: Optional[str] = None,
             season_labels: Optional[Sequence[str]] = None) -> Dict:
        """
        Evaluate an operation and store it for approval.

        Always built from a fresh comparison — a plan approved against a stale
        view could replace a file that has since changed.

        No operation removes a file the remote does not hold: the media server
        keeps what the remote has dropped (see `planner`).
        """
        remote_root, local_root = self._roots(media_type)
        series, _read = self._series_diff(media_type, folder)

        return self._build_plan(media_type, operation, folder, season_label, codes,
                                created_by, season_labels,
                                series, remote_root, local_root)

    def _build_plan(self, media_type, operation, folder, season_label, codes,
                    created_by, season_labels,
                    series, remote_root, local_root) -> Dict:
        if operation == planner.SYNC_SERIES:
            plan = planner.plan_series_sync(media_type, series, remote_root, local_root)
            seasons = series.seasons
        elif operation == planner.SYNC_SEASONS:
            if not season_labels:
                raise ExploreError('Pick at least one season', 400)
            seasons = [self._find_season(series, label) for label in season_labels]
            plan = planner.plan_seasons_sync(
                media_type, series, seasons, remote_root, local_root)
        elif operation in (planner.SYNC_SEASON, planner.DOWNLOAD, planner.REPLACE):
            if media_type == 'movies':
                season = series.seasons[0] if series.seasons else None
                if season is None:
                    raise ExploreError('Nothing to compare in this folder', 404)
            else:
                if not season_label:
                    raise ExploreError('A season is required for this operation', 400)
                season = self._find_season(series, season_label)

            if operation == planner.SYNC_SEASON:
                plan = (planner.plan_movie_sync(media_type, series, remote_root, local_root)
                        if media_type == 'movies'
                        else planner.plan_season_sync(media_type, series, season,
                                                      remote_root, local_root))
            elif operation == planner.DOWNLOAD:
                plan = planner.plan_download(media_type, series, season,
                                             remote_root, local_root, codes or [])
            else:
                plan = planner.plan_replace(media_type, series, season,
                                            remote_root, local_root, codes or [])
            seasons = [season]
        else:
            raise ExploreError(f"Unknown operation '{operation}'", 400)

        planner.add_warnings(
            plan, series, seasons,
            codes=codes or [] if operation in (planner.DOWNLOAD, planner.REPLACE) else None)
        planner.evaluate(plan)

        # SECURITY: the destination must resolve inside the configured local
        # library before this plan is ever offered for approval.
        try:
            assert_path_within_bounds(plan.dest_root, self.config.get_destination_paths())
        except PathTraversalError:
            raise ExploreError('Destination escapes the configured library', 400)

        payload = plan.to_dict()
        plan_id = self.store.save_plan(
            plan, build_execution_spec(plan), created_by)
        payload['plan_id'] = plan_id
        payload['requires_override'] = not plan.safe
        return payload

    def _saved_plan(self, plan_id: str) -> Dict:
        """A plan that can still be used, read without spending it."""
        record = self.store.peek_plan(plan_id)
        if not record:
            raise ExploreError(
                'That plan has expired or was already used. Re-check and try again.', 409)
        if not all(unit.keys() >= PLAN_UNIT_KEYS for unit in record['exec'].get('units') or []):
            # Saved by another version, minutes before an update. All or nothing:
            # one season of it must not start while the next one cannot.
            raise ExploreError(
                'This plan was made before DragonCP was updated, so nothing was started. '
                'Close it, make the plan again and review the new one.', 409)
        return record

    # ---- rehearsal --------------------------------------------------------

    def dry_run(self, plan_id: str) -> Dict:
        """
        Run the plan's own rsync commands with `--dry-run` and report them back.

        A plan is carried out as one transfer per season, so a series plan is
        rehearsed the same way — rsync is asked once per season, against that
        season's own pair of folders. The answers are merged into one report,
        because the plan is one review however many runs it becomes.

        The plan stays executable afterwards: rehearsing an operation must not
        be the thing that stops you performing it. rsync never sees the replaced
        files, which the Backup Engine moves after the copy, so they are folded
        in from the plan and labelled as such.
        """
        record = self._saved_plan(plan_id)
        units = record['exec'].get('units') or []
        report = dryrun.DryRunReport()
        # Several seasons can hold a file of the same name, so the season is
        # kept on each path once there is more than one of them.
        label_paths = len(units) > 1
        tails: List[str] = []
        ran_any = False

        transfer_service = getattr(self.coordinator, 'transfer_service', None)

        for index, unit in enumerate(units):
            backups = unit.get('backups', [])
            season = unit.get('season_label') or ''
            report.backups.extend(b for b in backups if b.get('action') == 'supersede')

            rels = unit.get('transfers', [])
            if not rels:
                continue

            if transfer_service is None or not hasattr(transfer_service, 'run_explore_dry_run'):
                raise ExploreError('Dry run is not available on this server', 503)

            files_from = self._files_from(plan_id, rels, index)
            ok, exit_code, output, error = transfer_service.run_explore_dry_run(
                unit['source_root'], unit['dest_root'], files_from,
                unit.get('mode', 'sync'),
            )
            ran_any = True

            # Reconcile each season against its own plan before merging: the
            # file lists are relative to that season's folder, so comparing
            # them across seasons would pair up unrelated names.
            sizes = unit.get('sizes', {})
            part = dryrun.DryRunReport(
                ok=ok, exit_code=exit_code, error=error,
                files=dryrun.parse(output),
            )
            if ok:
                superseded = {b['rel']: int(sizes.get(b['rel'], 0))
                              for b in backups
                              if b.get('action') == 'supersede' and b.get('rel')}
                dryrun.reconcile(
                    part,
                    planned={rel: int(sizes.get(rel, 0)) for rel in rels},
                    superseded=superseded,
                )
            else:
                report.ok = False
                report.exit_code = exit_code or report.exit_code
                report.error = '; '.join(x for x in (report.error, error) if x)

            for file in part.files:
                if label_paths and season:
                    file.rel = f"{season}/{file.rel}"
                report.files.append(file)
            for warning in part.warnings:
                report.warnings.append(f"{season}: {warning}" if label_paths and season else warning)

            tail = dryrun.tail(output)
            if tail:
                tails.append(f"— {season} —\n{tail}" if label_paths and season else tail)

        if not ran_any:
            # An empty plan: there is nothing for rsync to be asked about.
            report.ran = False
            report.warnings.append(
                'No files would be transferred, so rsync was not run.')

        report.raw_tail = '\n\n'.join(tails)
        job_step(log, 'explore.dry_run', f"Rehearsed a plan for {record['series']}",
                 'failed' if not report.ok else 'done' if ran_any else 'nothing to do',
                 report.error or '', job=plan_id, seasons=len(units), files=len(report.files),
                 warnings=len(report.warnings))
        return self._dry_run_payload(record, report)

    def _files_from(self, plan_id: str, rels: Sequence[str], index: int = 0) -> str:
        """
        Write one season's file list somewhere rsync can read it.

        Numbered per season, because a series plan asks rsync once for each and
        a shared name would have every run reading the last season's list.

        Separate from the executor's copy: a dry run must not leave anything
        behind that a later real run could pick up by accident.
        """
        # Under BACKUP_PATH via the layout, so it fails closed with the rest of
        # the backup area rather than falling back to a temporary directory the
        # OS may clear.
        work_dir = self.coordinator.backup_engine.plans_dir('dryrun')
        os.makedirs(work_dir, exist_ok=True)
        path = os.path.join(work_dir, f"{plan_id}-{index}.txt")
        with open(path, 'w', encoding='utf-8') as handle:
            for rel in rels:
                if not validate_relative_path(rel):
                    raise ExploreError(f"Unsafe path in plan: {rel}", 400)
                handle.write(rel + '\n')
        return path

    @staticmethod
    def _dry_run_payload(record: Dict, report: 'dryrun.DryRunReport') -> Dict:
        return {
            'plan_id': record['plan_id'],
            'operation': record['operation'],
            'series': record['series'],
            'season_label': record['season_label'],
            # The plan's own roots describe its scope. The work happens against
            # each season's pair of folders, which the units carry.
            'source_root': record['plan'].get('source_root'),
            'dest_root': record['plan'].get('dest_root'),
            'seasons': [u.get('season_label') for u in record['exec'].get('units') or []],
            'report': report.to_dict(),
        }

    # ---- execution --------------------------------------------------------

    def execute(self, plan_id: str, override: bool = False,
                confirm_text: Optional[str] = None) -> Dict:
        # Check first, claim second. Claiming up front spent the plan on every
        # rejected request, so mistyping the confirmation left nothing to
        # confirm — the retry met "expired or already used" instead.
        record = self._saved_plan(plan_id)
        if not any(unit.get('transfers') for unit in record['exec'].get('units') or []):
            # Nothing is missing and nothing changed. Files kept only here are
            # not work for a plan, so there is nothing to start.
            raise ExploreError('This plan has nothing to do.', 400)

        if not record['safe'] and not override:
            raise ExploreError(
                'This plan did not pass its safety checks. Review it and confirm explicitly.',
                422)

        if not record['safe'] and override:
            expected = record['season_label'] or record['series']
            if (confirm_text or '').strip() != expected:
                raise ExploreError(
                    f"Type '{expected}' to confirm an operation that failed its checks.", 422)

        # Now spend it. The claim is atomic, so a second caller racing this one
        # loses here rather than running the same plan twice.
        record = self.store.take_plan(plan_id)
        if not record:
            raise ExploreError(
                'That plan has expired or was already used. Re-check and try again.', 409)

        started, message, runs = self.executor.execute(record)
        planned = len(record['exec'].get('units') or [])
        job_ended(log, 'explore.plan_run', f"Explore plan: {record['series']}", done=len(runs),
                  failed=0 if started else 1, skipped=max(0, planned - len(runs)), why=message,
                  job=plan_id, operation=record['operation'], checks_passed=record['safe'],
                  copies=[run.get('transfer_id') for run in runs],
                  syncs=[run['run_id'] for run in runs if run.get('run_id')])
        if not started:
            raise ExploreError(message, 500)

        # A series plan becomes one transfer per season, so the id is plural.
        # `transfer_id` stays for the single-season case, which is most of them.
        transfer_ids = [r['transfer_id'] for r in runs if r.get('transfer_id')]
        return {
            'message': message,
            'runs': runs,
            'transfer_ids': transfer_ids,
            'transfer_id': transfer_ids[0] if len(transfer_ids) == 1 else None,
            'operation': record['operation'],
            'series': record['series'],
        }

    # ---- repair -----------------------------------------------------------

    def _repair_root(self, media_type: str, folder: str,
                     season_label: Optional[str]) -> str:
        """The library's folder here, once the names asked for are known to be valid."""
        if media_type not in MEDIA_TYPES:
            raise ExploreError(f"Unknown library '{media_type}'", 404)
        if not validate_path_component(folder):
            raise ExploreError('Invalid folder name', 400)
        if season_label and not validate_path_component(season_label):
            raise ExploreError('Invalid season name', 400)

        local_root = self.config.get(LOCAL_KEYS[media_type])
        if not local_root:
            raise ExploreError(f"No local path configured for {LABELS[media_type]}", 409)
        return local_root

    def _repair_entries(self, media_type: str, folder: str,
                        season_label: Optional[str]) -> Tuple[str, List, str]:
        """
        The local files for one series or season, and a name for that scope.

        Local only — a repair never asks the remote anything, so it works with
        the browse session down. That matters: the files it fixes are invisible
        to the media server right now, and waiting on SSH to move a file that
        never leaves the local disk would be a made-up dependency.
        """
        local_root = self._repair_root(media_type, folder, season_label)
        local = LocalInventory().read(media_type, local_root)
        if not local.exists:
            raise ExploreError(local.error or 'Could not read the local library', 502)

        entries = local.in_series(folder)
        scope = folder
        # Movies have no season layer, so a season narrows nothing there.
        if season_label and media_type != 'movies':
            entries = [e for e in entries if e.season_folder == season_label]
            scope = f"{folder} — {season_label}"

        return local_root, entries, scope

    def repair_plan(self, media_type: str, folder: str,
                    season_label: Optional[str] = None) -> Dict:
        """What repairing the stranded files here would do. Moves nothing."""
        local_root, entries, scope = self._repair_entries(media_type, folder, season_label)
        plan = repair_mod.plan_repair(media_type, local_root, entries, scope)
        payload = plan.as_dict()
        payload['blocker'] = self._repair_blocker(media_type, folder)
        return payload

    def repair_apply(self, media_type: str, folder: str,
                     season_label: Optional[str] = None,
                     decisions: Optional[Dict[str, str]] = None) -> Dict:
        """
        Carry out the repair.

        The plan is rebuilt here from the disk as it is now rather than taken
        from the caller. A repair moves files inside the media library, so the
        client does not get to name them — the same reason an Explore transfer
        re-derives its own file list server-side. `decisions` is the one thing
        the caller does supply, and it only ever selects between two copies the
        server itself found.
        """
        local_root = self._repair_root(media_type, folder, season_label)

        blocker = self._repair_blocker(media_type, folder)
        if blocker:
            raise ExploreError(blocker, 409)

        with self._folder_held(os.path.join(local_root, folder), folder):
            return self._repair_held(media_type, folder, season_label, decisions)

    @contextmanager
    def _folder_held(self, path: str, title: str):
        """
        Keep syncs out of this title while a repair moves files in it. One that
        arrives meanwhile waits in the queue and starts when the hold ends.
        """
        queue = getattr(self.coordinator, 'queue_manager', None)
        if queue is None:
            yield
            return
        hold_id = f'repair_{uuid.uuid4().hex[:12]}'
        held, _by = queue.hold_folder(hold_id, path)
        if not held:
            raise ExploreError(
                f"Something else is writing to {title} right now. Repair moves files "
                'inside that folder, so try again when it has finished.', 409)
        try:
            yield
        finally:
            try:
                queue.unregister_transfer(hold_id, path)
            except Exception:  # noqa: BLE001 - a stuck hold is cleared at the next start
                log.exception('Could not release the folder held for a repair')

    def _repair_held(self, media_type: str, folder: str, season_label: Optional[str],
                     decisions: Optional[Dict[str, str]]) -> Dict:
        """The repair itself, on the disk as it is once nothing else can write there."""
        local_root, entries, scope = self._repair_entries(media_type, folder, season_label)

        plan = repair_mod.plan_repair(media_type, local_root, entries, scope)
        if not plan.actions:
            raise ExploreError('Nothing here can be repaired automatically.', 400)

        # Keep only decisions that name a file this plan actually holds, and
        # normalise them to {'choice': ..., 'rival': ...}. The rival is what the
        # preview showed; `apply_repair` refuses if the disk no longer agrees.
        decisions = {
            path: {'choice': value.get('choice'), 'rival': value.get('rival')}
            for path, value in (decisions or {}).items()
            if isinstance(value, dict)
            and value.get('choice') in repair_mod.DECISIONS
            and plan.find(path) is not None
        }
        if not plan.clean and not decisions:
            raise ExploreError(
                'Every file here already has another copy in place. Choose which '
                'copy to keep for at least one of them.', 400)

        # Every file this repair removes goes through the Backup Engine, as
        # one run: the versions it makes are listed and restorable like the
        # ones a sync makes, and the run says which repair made them.
        kept_from: Dict[str, str] = {}
        engine = getattr(self.coordinator, 'backup_engine', None)
        session = engine.keeping(
            backup_stages.REPAIR, label=folder, source_ref=folder,
            summary=f"A repair of {folder} kept the file(s) it removed, "
                    'which are now restorable') if engine is not None else None
        try:
            # Test mode rehearses: the same checks and the same report, and no
            # file in the library is moved, kept, replaced or removed.
            result = repair_mod.apply_repair(
                local_root, plan, self.config.get_all_allowed_paths(),
                decisions=decisions,
                keep_a_copy=self._keep_a_copy(session, kept_from),
                dry_run=test_mode_enabled(),
            )
        except PathTraversalError as error:
            raise ExploreError(str(error), 400) from error
        finally:
            if session is not None:
                session.close()
        if not result.get('dry_run'):
            self._record_repair(local_root, result, kept_from)
        if session is not None and session.run_id:
            result['backup_run_id'] = session.run_id

        job_ended(log, 'explore.repaired', f'Repair: {scope}', done=len(result.get('moved', [])),
                  failed=len(result.get('failed', [])),
                  rehearsal=bool(result.get('dry_run')), replaced=len(result.get('replaced', [])),
                  removed=len(result.get('deleted', [])), could_not=len(plan.blocked),
                  backup_run=session.run_id if session is not None else None)
        result['scope'] = scope
        result['blocked'] = [b.as_dict() for b in plan.blocked]
        return result

    @staticmethod
    def _record_repair(local_root: str, result: Dict, kept_from: Dict[str, str]) -> None:
        """Tell the master media table what the repair moved and removed."""
        files = media_files_recorder()
        if files is None:
            return
        actor = current_actor()
        for entry in result.get('deleted', []) + result.get('replaced', []):
            path = os.path.join(local_root, entry['relative_path'])
            files.removed(path, actor=actor, summary='Removed by an Explore repair',
                          links={'backup_capture_id': kept_from.get(os.path.normpath(path))})
        for entry in result.get('moved', []):
            files.renamed(os.path.join(local_root, entry['relative_path']),
                          os.path.join(local_root, entry['destination']),
                          actor=actor, summary='Moved by an Explore repair')

    @staticmethod
    def _keep_a_copy(session, kept_from: Optional[Dict[str, str]] = None):
        """
        Hands the repair a way to take a file out of the library and keep it.

        The Backup Engine does the move: the file leaves the library and
        becomes a kept version in one step, so the repair removes nothing
        itself. Without the engine there is nowhere to keep it, and refusing
        is the only safe answer: a delete that cannot be undone is not one
        this offers.
        """
        def keep(relative_path: str, absolute_path: str):
            if session is None:
                return False, 'the backup area is not available'
            step = session.keep([absolute_path])
            path = os.path.normpath(absolute_path)
            version = step['kept'].get(path)
            if not version:
                return False, step['failed'].get(path) or step.get('message') or 'not kept'
            if kept_from is not None:
                kept_from[path] = version

            def undo(because: str = 'the step it made room for did not happen') -> bool:
                """Put the file back where it was. True when it is back."""
                returned = session.put_back([absolute_path], because)
                if returned and kept_from is not None:
                    kept_from.pop(path, None)
                return returned

            return True, 'kept', undo

        return keep

    def _repair_blocker(self, media_type: str, folder: str) -> Optional[str]:
        """
        Why a repair must not run right now, or None.

        Narrowed to this library and this title: a movie transfer has no bearing
        on a stranded TV episode, and blocking on it would mean the repair is
        never available on a busy instance. A transfer against the same title is
        a different matter — it is writing into the very folders this is about
        to rename inside.

        Not being able to answer blocks too. This guards a rename on the media
        library, so "the database did not respond" has to mean wait.
        """
        try:
            active = [
                transfer for transfer in self.coordinator.get_active_transfers()
                if (transfer.get('media_type') or '') == media_type
                and (transfer.get('folder_name') or '') == folder
            ]
        except Exception as error:  # noqa: BLE001 - cannot tell, so refuse
            return (
                f"Could not check whether any transfers are running ({error}). "
                'Repair renames files in your media library, so it only runs '
                'when this title is known to be idle.'
            )

        if not active:
            return None

        count = len(active)
        noun = 'transfer is' if count == 1 else 'transfers are'
        return (
            f"{count} {noun} still active for {folder}. Repair moves files inside "
            'that folder, so it waits until nothing else is writing there.'
        )

    # ---- history ----------------------------------------------------------


    def history(self, media_type: str, folder: str,
                season_name: Optional[str] = None) -> List[Dict]:
        if media_type not in MEDIA_TYPES:
            raise ExploreError(f"Unknown library '{media_type}'", 404)
        if not validate_path_component(folder):
            raise ExploreError('Invalid folder name', 400)
        if season_name and not validate_path_component(season_name):
            raise ExploreError('Invalid season name', 400)
        return self.store.history(media_type, folder, season_name)
