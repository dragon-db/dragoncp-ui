#!/usr/bin/env python3
"""
DragonCP Transfer Coordinator
Main orchestrator that coordinates transfer, backup, webhook, and notification services
"""

import os
import time
import json
import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from env_flags import test_mode_enabled

# Import services
from services.backups import BackupsService
from services.backups.layout import BackupFolderGone, BackupPathNotConfigured
from services import transfer_resume
from services.transfer_service import TransferService
from services.notification_service import NotificationService
from services.webhook_service import WebhookService
from services.auto_scanner import AutoScanner
from services.media_index import MediaIndex
from services.scheduler import SchedulerService
from services.alert_service import AlertService
from services.sync_engine.engine import SyncEngine
from services.backup_engine.engine import BackupEngine
from services.backup_engine.intake import WATCHED as LEFT_WATCHED
from models.alert import AlertStore
from models.sync_run import SyncRunStore
from models.backup_run import BackupRunStore
from services.sync_logger import log_sync
from services.queue_manager import QueueManager
from services.path_service import PathService
from services.settings_service import SettingsService
from services.remote_daemon import RemoteDaemonService
from services.media_files import recorder as media_files_recorder

from services.simulation_service import simulation_staging_dir

# How long a pause, a resume or a retry waits for the copy before it to be
# gone and tidied up after. rsync normally stops within a second, and the wait
# only bounds the request: past it, the answer says the copy is still stopping.
SETTLE_WAIT_SECONDS = 10.0

# The model owns the definition of "active"; importing it here keeps one list
# rather than two that can drift.
from models.transfer import Transfer as _Transfer


class TransferCoordinator:
    """Main coordinator that orchestrates all transfer-related operations"""
    
    def __init__(self, config, db_manager, socketio=None):
        print("🔄 Initializing TransferCoordinator")
        self.config = config
        self.db = db_manager
        self.socketio = socketio
        
        # Import models
        from models import (
            Transfer, BackupCapture, WebhookNotification,
            SeriesWebhookNotification, AppSettings,
        )

        # Initialize models
        self.transfer_model = Transfer(db_manager)
        self.capture_model = BackupCapture(db_manager)
        self.webhook_model = WebhookNotification(db_manager)
        self.series_webhook_model = SeriesWebhookNotification(db_manager)
        self.settings = AppSettings(db_manager)
        # Reads across both stores. Everything that used to reach for
        # `self.settings` with an ad-hoc env fallback goes through this, so
        # "which store does this live in" is answered in one place.
        self.settings_service = SettingsService(config, self.settings)
        
        # Initialize queue manager (must be before transfer service)
        self.queue_manager = QueueManager(self.transfer_model, socketio)
        
        # Initialize services
        self.path_service = PathService(config)
        self.backups = BackupsService(
            config, db_manager, self.capture_model, self.transfer_model,
            socketio=socketio, coordinator=self, settings=self.settings_service,
        )
        # The Backup Engine: the one door for everything that keeps a file,
        # puts one back or deletes a kept version. `self.backups` is the tree
        # and its index; only the engine changes them.
        self.backup_engine = BackupEngine(
            BackupRunStore(db_manager), self.backups, config, coordinator=self,
            settings=self.settings_service, socketio=socketio, db_manager=db_manager)
        # The transfer server on the remote host — the fast route past SSH's own
        # speed limit. Built here rather than in the application so that the
        # transfers and the Settings panel share ONE instance: it caches the
        # health answer and holds the lock that stops an idle shutdown racing a
        # starting transfer, and neither works with two copies.
        self.remote_daemon = RemoteDaemonService(config, self.settings_service)

        self.transfer_service = TransferService(config, db_manager, self.transfer_model, socketio, self.queue_manager,
                                                remote_daemon=self.remote_daemon)
        self.notification_service = NotificationService(config, self.settings_service, self.transfer_model, self.webhook_model, self.series_webhook_model)
        self.webhook_service = WebhookService(config, self.webhook_model, self.series_webhook_model, self)

        # The title index: one row per film or series, keyed by the identifier
        # the service will not change. Built here so the engine, the webhook
        # path and the auto-scanner all read and write the same instance.
        self.media_index = MediaIndex(db_manager, config=config)

        # Everything that needs a person — the Notifications tab.
        self.alerts = AlertService(AlertStore(db_manager), socketio)

        # The sync engine: the one pipeline every sync goes through. Built
        # here because it hands transfers to this coordinator's queue; started
        # by `start_background()`, once the connector layer is up, so what it
        # finds on start-up can be announced.
        self.sync_engine = SyncEngine(
            SyncRunStore(db_manager), coordinator=self, media_index=self.media_index,
            settings=self.settings_service, socketio=socketio, alerts=self.alerts,
            config=config)
        self.alerts.engine = self.sync_engine

        # The scheduled auto-scanner — what a webhook never delivered — and the
        # scheduler that runs it. One scheduler for everything DragonCP does on
        # a clock; `app.py` registers the jobs of the services it builds.
        self.auto_scanner = AutoScanner(db_manager, self.media_index, self.sync_engine,
                                        config, alerts=self.alerts)
        self.scheduler = SchedulerService(db_manager, alerts=self.alerts)
        for job in self.auto_scanner.jobs():
            self.scheduler.register(job)
        for job in self.backup_engine.scheduler_jobs():
            self.scheduler.register(job)
        self.alerts.scheduler = self.scheduler
        self.queue_manager.set_coordinator(self)
        # Two copies at once on the fast route, three over SSH.
        self.queue_manager.fast_route_on = self.remote_daemon.switched_on
        self.transfer_service.on_route_fallback = self._on_route_fallback
        self.transfer_service.staging_dir_of = self._staging_dir

        # One pause, resume, cancel or retry of a transfer at a time. Two of
        # them interleaved is how a slot was released for a copy that had just
        # been given it.
        self._op_locks: Dict[str, threading.Lock] = {}
        self._op_guard = threading.Lock()

        print("✅ TransferCoordinator initialized")

        # Clean up stale transfer tracking before resuming. Nothing is started
        # here: the sync engine first looks at what the restart interrupted
        # (`start_background`), then the queue moves on.
        self.queue_manager.force_unregister_stale_transfers(promote=False)

        # Resume any transfers that were running when the app was stopped. Their
        # completion watchers start in `start_background()`: a watcher that
        # finds its transfer already ended announces the result, and before the
        # connector layer exists that announcement goes nowhere.
        self._resumed_transfer_ids = self.transfer_service.resume_active_transfers()
        self._background_started = False

    def start_background(self) -> None:
        """Start the work that runs on its own: watchers and the sync engine.

        Called once, after the connector layer is configured, so that what a
        restart finds — a transfer that failed while DragonCP was down, a batch
        that was waiting — is announced rather than dropped.
        """
        if self._background_started:
            return
        self._background_started = True
        # Recovery first. A completion watcher that finds its transfer already
        # ended releases its queue slot, and releasing a slot starts the next
        # queued transfer — which recovery would then take for one a restart
        # cut off. So the engine looks before anything is allowed to move.
        self.sync_engine.start()
        # Then the Backup Engine closes what the restart cut short and picks
        # up what an ended copy left in its tray.
        try:
            self.backup_engine.start()
        except Exception as error:  # noqa: BLE001 - start-up must survive this
            print(f"⚠️  The Backup Engine could not start its housekeeping: {error}")
        for transfer_id in self._resumed_transfer_ids or []:
            self._watch(transfer_id)
        # Half-copied pieces of old failed copies that nobody retried.
        self._sweep_stale_fragments()
        # If the last run of DragonCP left the transfer server up, waiting to
        # stop it, that stop is still owed.
        try:
            self.remote_daemon.resume_idle_stop(self._transfers_still_active)
        except Exception as error:  # noqa: BLE001 - housekeeping only
            print(f"⚠️  Could not pick up the pending transfer server stop: {error}")
        # After recovery: a transfer started now goes through the engine's
        # hooks like any other, instead of being mistaken for an interrupted one.
        self.queue_manager.promote_waiting()
        self.scheduler.start()

    def _hook(self, name: str, *args) -> None:
        """Tell the sync engine about a transfer's lifecycle. Never raises."""
        engine = getattr(self, 'sync_engine', None)
        if engine is None:
            return
        try:
            getattr(engine, name)(*args)
        except Exception as error:  # noqa: BLE001 - bookkeeping must not break a transfer
            print(f"⚠️  Sync engine hook {name} failed: {error}")
            import traceback
            traceback.print_exc()
    
    # Transfer Operations
    def start_transfer(self, transfer_id: str, source_path: str, dest_path: str,
                      operation_type: str = "folder", media_type: str = "",
                      folder_name: str = "", season_name: str = None,
                      is_simulation: bool = False,
                      simulation_bwlimit: int = None,
                      extra_fields: Dict = None) -> Tuple[bool, str]:
        """
        Start a new transfer with database persistence and queue management

        extra_fields is merged into the transfer row on whichever path it takes
        (running, path-queued or slot-queued). Explore uses it to attach the
        approved file list, so a promoted or restarted run rebuilds the same
        command instead of falling back to a copy of the whole folder.

        Returns tuple of (success, status_code)
        """
        extra_fields = extra_fields or {}
        
        log_sync("TransferCoordinator", "start_transfer() called", 
                icon="🎯", transfer_id=transfer_id)
        log_sync("TransferCoordinator", f"dest_path: {dest_path}", 
                icon="📁", transfer_id=transfer_id, indent=1)
        
        # STRICT VALIDATION: Check for duplicate destination BEFORE creating transfer
        log_sync("TransferCoordinator", "Checking for duplicate destination...", 
                icon="🔍", transfer_id=transfer_id)
        is_duplicate, existing_transfer_id = self.queue_manager.check_duplicate_destination(dest_path, transfer_id)
        log_sync("TransferCoordinator", f"is_duplicate={is_duplicate}, existing={existing_transfer_id}", 
                icon="📋", transfer_id=transfer_id, indent=1)
        
        if is_duplicate:
            print("🚫 PATH CONFLICT DETECTED - QUEUING!")
            print(f"   Transfer {transfer_id} -> {dest_path}")
            print(f"   Existing transfer {existing_transfer_id} already syncing to this path")
            
            # Get the existing transfer details for a better message
            existing_transfer = self.transfer_model.get(existing_transfer_id)
            if existing_transfer:
                existing_title = existing_transfer.get('parsed_title') or existing_transfer.get('folder_name') or 'Unknown'
                if existing_transfer.get('season_name'):
                    existing_info = f"{existing_title} - {existing_transfer['season_name']}"
                else:
                    existing_info = existing_title
                queue_message = f'Queued: Waiting for "{existing_info}" to complete (same destination path)'
            else:
                queue_message = f'Queued: Waiting for path to be available: {dest_path}'
            
            # Create transfer record with 'queued' status (will be promoted when path is free)
            transfer_data = {
                'transfer_id': transfer_id,
                'media_type': media_type,
                'folder_name': folder_name,
                'season_name': season_name,
                'source_path': source_path,
                'dest_path': dest_path,
                'operation_type': operation_type,
                'status': 'queued',  # Changed from 'duplicate' to 'queued'
                'progress': queue_message,
                'queue_reason': 'path',  # Explicit tracking: 'path' or 'slot'
                'start_time': datetime.now().isoformat(),  # Track when queued
                'is_simulation': is_simulation,
                'simulation_bwlimit': simulation_bwlimit
            }
            
            transfer_data.update(extra_fields)
            self.transfer_model.create(transfer_data)
            
            # Update webhook notification status to QUEUED_PATH if this is from a webhook
            # This will be handled by the calling service (the sync engine)
            
            print(f"✅ Transfer {transfer_id} queued (QUEUED_PATH) - will start when path is free")
            
            # Emit WebSocket notification
            if self.socketio:
                self.socketio.emit('transfer_queued', {
                    'transfer_id': transfer_id,
                    'status': 'queued',
                    'queue_type': 'path',
                    'existing_transfer_id': existing_transfer_id,
                    'dest_path': dest_path,
                    'message': queue_message
                })
            
            return (True, 'QUEUED_PATH')  # Transfer queued due to path conflict
        
        # Register transfer with queue manager
        print("📝 Registering transfer with queue manager...")
        can_start, queue_status = self.queue_manager.register_transfer(transfer_id, dest_path)
        print(f"   can_start: {can_start}, queue_status: {queue_status}")
        
        # If queued, create record with 'queued' status and return
        if queue_status == 'queued':
            transfer_data = {
                'transfer_id': transfer_id,
                'media_type': media_type,
                'folder_name': folder_name,
                'season_name': season_name,
                'source_path': source_path,
                'dest_path': dest_path,
                'operation_type': operation_type,
                'status': 'queued',
                'progress': 'Waiting in queue...',
                'queue_reason': 'slot',  # Explicit tracking: 'path' or 'slot'
                'is_simulation': is_simulation,
                'simulation_bwlimit': simulation_bwlimit
            }
            
            transfer_data.update(extra_fields)
            self.transfer_model.create(transfer_data)
            print(f"⏳ Transfer {transfer_id} added to queue")
            
            # Emit WebSocket notification
            if self.socketio:
                self.socketio.emit('transfer_queued', {
                    'transfer_id': transfer_id,
                    'message': 'Transfer added to queue'
                })
            
            return (True, 'QUEUED_SLOT')  # Transfer queued due to slot limit
        
        # If can start immediately, create with 'pending' status and start transfer
        if can_start:
            print("✅ Can start immediately, creating transfer record...")
            # Create transfer record with 'pending' status (will be updated to 'running' by start_rsync_process)
            transfer_data = {
                'transfer_id': transfer_id,
                'media_type': media_type,
                'folder_name': folder_name,
                'season_name': season_name,
                'source_path': source_path,
                'dest_path': dest_path,
                'operation_type': operation_type,
                'status': 'pending',
                'is_simulation': is_simulation,
                'simulation_bwlimit': simulation_bwlimit
            }
            
            transfer_data.update(extra_fields)
            self.transfer_model.create(transfer_data)
            print("✅ Transfer record created with status 'pending'")
            
            # Where rsync sends anything this transfer displaces.
            backup_dir = self._staging_dir(transfer_id)
            if backup_dir is None:
                self.transfer_model.update(transfer_id, {
                    'status': 'failed',
                    'progress': self._why_no_staging(
                        'BACKUP_PATH is not configured. Set it before syncing — a '
                        'sync can replace or delete files, and without a backup '
                        'location those copies cannot be recovered.'
                    ),
                })
                self.queue_manager.unregister_transfer(transfer_id, dest_path)
                return (False, 'failed')
            print(f"📁 Backup staging dir: {backup_dir}")

            # Start the actual transfer process. The engine flips its run to
            # "copying" first, so a webhook arriving from here on goes to the
            # follow-up batch rather than into a copy that may have started.
            print("🚀 Calling start_rsync_process...")
            self._hook('before_transfer_start', transfer_id)
            success = self.transfer_service.start_rsync_process(transfer_id, source_path, dest_path, operation_type, backup_dir)
            print(f"   start_rsync_process returned: {success}")

            if success:
                self._hook('on_transfer_started', transfer_id)
                # Finalize backup and send notifications once this run ends
                self._watch(transfer_id)
                self._after_started(transfer_id)
                return (True, 'running')  # Transfer started successfully
            else:
                # If failed to start, unregister from queue manager
                self.queue_manager.unregister_transfer(transfer_id)
                # No rsync means no completion watcher, so nothing else would
                # ever let the transfer server go.
                self._release_fast_route()
                self._after_failed_start(transfer_id)
                return (False, 'failed')  # Failed to start
        
        return (False, 'failed')  # Shouldn't reach here, but return failure
    
    def transfers_copying(self) -> bool:
        """Whether a real transfer is copying right now (background disk work waits)."""
        try:
            running = self.transfer_model.get_all(statuses=['running'], include_logs=False)
            return any(not t.get('is_simulation') for t in running or [])
        except Exception:  # noqa: BLE001 - unknown reads as "not copying"
            return False

    def _transfers_still_active(self) -> bool:
        """
        Whether any transfer still needs the remote host.

        Counts pending and queued as well as running: a queued transfer is one
        that will want the transfer server within seconds, and stopping it in
        between only to start it again is churn for nothing.
        """
        try:
            # An rsync that has not exited yet still needs the server, whatever
            # its row says: a paused or cancelled copy is "paused" the moment
            # it is asked to stop, and can go on reading for a while after.
            if self.transfer_service.live_copies():
                return True
            active = self.transfer_model.get_all(
                statuses=['running', 'queued', 'pending'], include_logs=False)
            # Simulations copy fixture files on this machine and never touch the
            # remote host, so counting one as demand held the transfer server
            # open for work that could not possibly use it.
            return any(not row.get('is_simulation') for row in active)
        except Exception as error:  # noqa: BLE001
            # Unsure means leave it running. A transfer server left up costs a
            # listening port; one stopped underneath a running transfer costs
            # the transfer.
            print(f"⚠️  Could not check for active transfers: {error}")
            return True

    def _on_route_fallback(self, transfer_id: str, return_code: int, reason: str) -> None:
        """A copy failed on the fast route and is running again over SSH."""
        transfer = self.transfer_model.get(transfer_id) or {}
        self.alerts.fast_route_failed(transfer, return_code, reason)
        # The Transfer stage still says "over the fast transfer server".
        self._hook('on_transfer_started', transfer_id)
        # With every running copy now on SSH a third may start.
        self.queue_manager.promote_waiting()

    def _release_fast_route(self) -> None:
        """Let the transfer server stop if it is meant to run only on demand."""
        try:
            self.remote_daemon.release(self._transfers_still_active)
        except Exception as error:  # noqa: BLE001 - housekeeping only
            print(f"⚠️  Could not release the transfer server: {error}")

    def _record_what_changed(self, transfer_id: str, status: str) -> None:
        """
        Hand what a finished transfer replaced to the Backup Engine, then write
        its files into the master media table. Both read the destination
        folder, so this runs before the folder is given to the next transfer.
        Neither step can fail the transfer.
        """
        try:
            self._settle_backups(transfer_id, status)
        except Exception as be:  # noqa: BLE001 - the copy already ended
            print(f"⚠️  Backup Engine error for {transfer_id}: {be}")
            import traceback
            traceback.print_exc()

        # The master media table: what this transfer put here, replaced or
        # removed. After the Backup Engine, so each line can point at the
        # copy Backups kept. Reads only the local folder.
        if status == 'completed':
            try:
                files = media_files_recorder()
                if files is not None:
                    files.transfer_finished(self.transfer_model.get(transfer_id))
            except Exception as fe:
                print(f"⚠️  File history error for {transfer_id}: {fe}")

    def _settle_backups(self, transfer_id: str, status: str) -> Dict:
        """
        The handshake between the two engines, once per ended copy.

        The Sync Engine says WHICH old file each new file replaces: that is its
        safety check (`services/sync_engine/replacements.py`), made before the
        copy. The Backup Engine does everything else: it proves each new file
        arrived, asks who is watching, moves the old files out of the library,
        files them as versions and applies the auto-delete rule
        (`BackupEngine.settle_transfer`). What it answers goes back onto the
        sync, so the sync's own record says what moved and what stayed.

        A folder sync copies without --delete, so nothing leaves the library
        during the copy. A copy of named files, a simulation, or one that did
        not complete has no plan: only what rsync itself displaced is filed.
        """
        transfer = self.transfer_model.get(transfer_id) or {}
        engine = getattr(self, 'sync_engine', None)
        plan = None
        if (engine is not None and status == 'completed'
                and not transfer.get('is_simulation')
                and not transfer.get('explore_files_from')
                and transfer.get('operation_type') == 'folder'):
            plan = engine.replace_plan_for(transfer)

        def say(line: str) -> None:
            self.transfer_model.add_log(transfer_id, line)

        result = self.backup_engine.settle_transfer(transfer_id, status, plan, say)
        if result.get('versions'):
            print(f"💾 Backed up {result['files']} file(s) into "
                  f"{result['versions']} version(s)")
        for error in result.get('errors', []):
            print(f"⚠️  Backup Engine: {error}")
        if not plan or not plan.get('replaced') or engine is None:
            return result

        # A file being watched stays; the next sync of the folder moves it
        # (`SyncEngine.left_while_watched`).
        waiting = [entry['item'] for entry in result.get('left') or []
                   if entry.get('why') == LEFT_WATCHED and entry.get('item')]
        if waiting:
            engine.left_while_watched(transfer, waiting, plan.get('planned_at'))
        if result.get('moved'):
            print(f"♻️  {transfer_id}: moved {len(result['moved'])} old version(s) to Backups")
        # Each line above went through the log, which also makes it the
        # transfer's last message. The last message of a finished copy is its
        # result, not the last step.
        finished = transfer.get('progress') or ''
        self.transfer_model.update(transfer_id, {
            'progress': finished if test_mode_enabled() and finished
            else self._result_line(finished, result)})
        engine.note_replacements(transfer, result)
        return result

    def settle_backups_again(self, transfer_id: str, status: str) -> None:
        """
        The end of a copy that a crash cut off before its old files were kept.
        Asked for by the Backup Engine, with the plan its sync saved.
        """
        self._record_what_changed(transfer_id, status)

    @staticmethod
    def _result_line(finished: str, result: Dict) -> str:
        """What a completed copy says last, once its old versions are dealt with.

        `finished` is what the copy said when rsync ended. It stands when
        nothing was moved or left.
        """
        def versions(count: int) -> str:
            return f"{count} old version{'' if count == 1 else 's'}"

        moved = len(result.get('moved') or [])
        left = len(result.get('left') or [])
        failed = len(result.get('errors') or [])
        parts = []
        if moved:
            parts.append(f"{versions(moved)} moved to Backups")
        if left:
            parts.append(f"{versions(left)} left in place")
        if failed:
            parts.append(f"{failed} could not be moved")
        if not parts:
            return finished or 'Transfer completed successfully!'
        return 'Transfer completed. ' + ', '.join(parts) + '.'

    @contextmanager
    def _operating_on(self, transfer_id: str):
        """Hold a transfer for one pause, resume, cancel or retry."""
        with self._op_guard:
            lock = self._op_locks.setdefault(transfer_id, threading.Lock())
        with lock:
            yield

    def _watch(self, transfer_id: str) -> None:
        """
        Start the completion watcher for the run of rsync that just started.

        The run is read here, on the caller's thread, so the watcher is tied to
        this run and no other: a later run of the same transfer gets its own.
        """
        attempt = self.transfer_service.current_attempt(transfer_id)
        # And the sync it belongs to. A Retry gives the same transfer a new
        # sync; when this run ends, the sync it closes is the one it ran for.
        sync_run_id = (self.transfer_model.get(transfer_id) or {}).get('sync_run_id')
        threading.Thread(
            target=self._post_transfer_completion,
            args=(transfer_id, attempt, sync_run_id),
            daemon=True
        ).start()

    def _after_started(self, transfer_id: str) -> None:
        """
        A copy has just started. If it went over SSH with the fast route
        switched on, look at the queue again.

        The queue allows two copies while the fast route is in use and three
        when every running copy is on SSH, and it only learns a copy's route
        once rsync starts. Three syncs arriving together while the transfer
        server is down: the first two take the two slots before either route
        is written, the third queues, and both then start over SSH. Nothing
        asked again, so the third waited for one of them to finish with a slot
        free. A fallback in the middle of a copy already asks
        (`_on_route_fallback`); this is the same for a copy that started on SSH.

        Only then. On the fast route, or with it switched off, a start changes
        nothing the queue has not counted already.
        """
        try:
            if not self.remote_daemon.switched_on():
                return
            row = self.transfer_model.get(transfer_id) or {}
            if row.get('transport') in self.queue_manager.SSH_TRANSPORTS:
                self.queue_manager.promote_waiting()
        except Exception as error:  # noqa: BLE001 - the copy is running either way
            print(f"⚠️  Could not look at the queue after {transfer_id} started: {error}")

    def _after_failed_start(self, transfer_id: str) -> None:
        """
        The last step after a start that failed, once the slot and the folder
        are free again.

        A start can fail with rsync already running (its row could not be
        written). That rsync has been stopped by then, but it left a run
        behind, and only a completion watcher marks a run tidied up after:
        there is none for a run that never started. Without this every later
        Retry or Resume of the transfer waited on it and gave up. A start that
        failed before rsync ran leaves nothing to settle, and a run that did
        start is never settled here.
        """
        try:
            self.transfer_service.settle_failed_start(transfer_id)
        except Exception as error:  # noqa: BLE001 - never the reason a start report fails
            print(f"⚠️  Could not settle the failed start of {transfer_id}: {error}")

    def _previous_copy_gone(self, transfer_id: str,
                            wait: float = SETTLE_WAIT_SECONDS) -> bool:
        """
        Whether the last rsync of this transfer has exited and been tidied up
        after, waiting a bounded time for it.

        A new copy starts only when this is true. Otherwise two rsyncs write
        one folder and one half-copied file, and the old one's watcher releases
        the slot and the transfer server the new one is using.
        """
        attempt = self.transfer_service.current_attempt(transfer_id)
        if attempt is None:
            return True
        return attempt.settled.wait(wait)

    def _sweep_stale_fragments(self) -> None:
        try:
            self.backups.sweep_stale_fragments()
        except Exception as error:  # noqa: BLE001 - housekeeping only
            print(f"⚠️  Could not sweep old half-copied files: {error}")

    def _post_transfer_completion(self, transfer_id: str, attempt=None,
                                  sync_run_id: Optional[str] = None):
        """
        Wait for one run of rsync to end, then finalize backup and send
        notifications.

        Bound to `attempt`, the run it was started for, and woken by that run
        ending (`attempt.done`), not by reading a status off the transfer every
        few seconds. That status is shared by every run of the transfer, and a
        pause or cancel writes it the moment rsync is asked to stop, which can
        be well before it has: acting on it freed the folder and the slot under
        a copy that was still writing. It also made every sync wait up to five
        seconds for the next look.

        Without a run to wait for (a transfer from before a restart whose rsync
        is gone, or one started by something that keeps no run) it falls back
        to reading the status.
        """
        if attempt is None:
            attempt = self.transfer_service.current_attempt(transfer_id)
        announce = None
        try:
            announce = self._finalize_when_ended(transfer_id, attempt, sync_run_id)
        finally:
            # The slot and the folder are free: the next run may start. Said
            # before the sync is told, because a Retry waits for this while it
            # holds the sync engine's lock on the folder, which telling the
            # engine needs too. Told first, the two waited on each other until
            # the Retry gave up.
            self.transfer_service.settle(attempt)
        if announce is not None:
            announce()

    def _finalize_when_ended(self, transfer_id: str, attempt,
                             sync_run_id: Optional[str] = None):
        """
        Free what the run held. Returns what is left to do once the next run
        is allowed to start (tell the sync engine, announce, let the transfer
        server go), or None when there is nothing.
        """
        check_interval = 5  # How often a wait with no run to watch looks again

        # For as long as it takes. Giving up on a copy that is still running
        # would leave its slot and its folder taken until a restart.
        while True:
            if attempt is not None:
                if not attempt.done.wait(check_interval):
                    continue
                transfer = self.transfer_model.get(transfer_id)
                status = attempt.outcome or (transfer['status'] if transfer else 'unknown')
                current = self.transfer_service.current_attempt(transfer_id)
                if current is not None and current is not attempt:
                    # Cannot happen while a resume waits for `settled`; if it
                    # ever does, the newer run owns the slot and the folder.
                    print(f"↩️  {transfer_id}: a newer copy is running; nothing to "
                          f"tidy up for the one that ended ({status})")
                    return None
            else:
                transfer = self.transfer_model.get(transfer_id)
                if transfer and transfer['status'] in ['running', 'pending']:
                    time.sleep(check_interval)
                    continue
                status = transfer['status'] if transfer else 'unknown'

            dest_path = transfer.get('dest_path') if transfer else None

            if status == 'paused':
                # A pause is not an outcome. Release the slot and the
                # destination so queued work can proceed, but leave webhook
                # state and backup records alone - resume_transfer() starts
                # a fresh watcher that finalizes them when it really ends.
                # The half-copied file stays where rsync left it.
                print(f"⏸️  Transfer {transfer_id} paused, releasing queue slot")
                self.queue_manager.unregister_transfer(transfer_id, dest_path)
                # A pause can last hours. Leaving the transfer server up for
                # all of it is exactly what "only while transfers run" is
                # supposed to prevent, and resuming starts it again anyway.
                return self._release_fast_route

            print(f"🏁 Transfer {transfer_id} finished with status: {status}")
            try:
                # While the folder is still this transfer's: freeing it
                # starts the next transfer waiting for the same folder,
                # whose files would be read as this one's.
                self._record_what_changed(transfer_id, status)
            finally:
                # Unregister from queue manager (will promote next queued transfer)
                # Pass dest_path for path-specific queue promotion
                self.queue_manager.unregister_transfer(transfer_id, dest_path)

            run_id = sync_run_id or (transfer.get('sync_run_id') if transfer else None)

            def announce() -> None:
                if run_id and getattr(self, 'sync_engine', None):
                    # The pipeline's Finish and Tell stages: webhooks marked,
                    # the outcome announced, alerts opened, follow-ups told.
                    # For the sync this run was started for, by name: a Retry
                    # pressed meanwhile has given the transfer a new one, and
                    # this outcome is not that one's.
                    self._hook('on_transfer_finished', transfer_id, status, run_id)
                else:
                    # A transfer from before the engine existed — finished the
                    # way it would have been then.
                    self.webhook_service.update_webhook_transfer_status(transfer_id, status, self.transfer_model)
                    if status in ['completed', 'failed']:
                        try:
                            self.notification_service.send_discord_notification(transfer_id, status)
                        except Exception as de:
                            print(f"⚠️  Discord notification error for {transfer_id}: {de}")

                # Switch the transfer server off if nothing else needs it. Done
                # last, and after the queue has had its chance to promote the
                # next transfer, so a queue that is still working keeps it.
                self._release_fast_route()
                self._sweep_stale_fragments()

            return announce
        return None

    @contextmanager
    def pieces_go_with_their_rows(self):
        """
        Around the deletion of transfer rows: the half-copied pieces of each row
        that is gone afterwards go too.

        Without its row nobody can resume the copy, and the daily sweep leaves a
        tray it does not know alone, because it may be the other instance's. So
        what is ours is written down while the rows are still there. Only pieces:
        a library file rsync put in the tray stays for the Backup Engine.
        """
        ours = {}
        try:
            if not test_mode_enabled():
                root = self.backups.layout.staging_root()
                for name in os.listdir(root) if os.path.isdir(root) else []:
                    if transfer_resume.has_fragments(os.path.join(root, name)) \
                            and self.transfer_model.get(name):
                        ours[name] = os.path.join(root, name)
        except Exception as error:  # noqa: BLE001 - the rows may still go
            print(f"⚠️  Could not look for half-copied files: {error}")
        yield
        for transfer_id, staging in ours.items():
            if self.transfer_model.get(transfer_id) is None \
                    and not self.transfer_service.copy_alive(transfer_id):
                transfer_resume.discard_fragments(staging)
                try:
                    os.rmdir(staging)        # only when nothing else is in it
                except OSError:
                    pass

    def cancel_transfer(self, transfer_id: str) -> bool:
        """Cancel a running or queued transfer"""
        with self._operating_on(transfer_id):
            before = self.transfer_model.get(transfer_id) or {}
            # Asked before the cancel: once rsync is told to stop, its watcher
            # frees the slot and the folder when it has really gone.
            copy_alive = self.transfer_service.copy_alive(transfer_id)
            result = self.transfer_service.cancel_transfer(transfer_id)

            if result:
                # A queued or paused transfer has no completion watcher, so nothing
                # else would settle what it had already set aside or displaced (a
                # paused copy has a tray, and an Explore download waits with a list
                # of files to keep) or close its run.
                unwatched = before.get('status') in ('queued', 'paused', 'pending')
                if unwatched:
                    # Before the folder is given on: the next copy would find
                    # files being put back under it.
                    try:
                        self._settle_backups(transfer_id, 'cancelled')
                    except Exception as error:  # noqa: BLE001 - the cancel stands
                        print(f"⚠️  Backup Engine error for {transfer_id}: {error}")
                if not copy_alive:
                    # Nothing is copying, so there is no watcher to wait for.
                    self.queue_manager.unregister_transfer(transfer_id)
                if unwatched:
                    self._hook('on_transfer_finished', transfer_id, 'cancelled')

            return result

    def pause_transfer(self, transfer_id: str) -> Tuple[bool, str]:
        """
        Pause a running transfer.

        The queue slot and the folder stay with the copy until rsync has really
        stopped; its completion watcher releases them then. Until 2.4.5 they
        were released here, the moment rsync was asked to stop, so another
        transfer could be let into a folder the old rsync was still writing.

        rsync normally stops within a second, and this waits for that, so the
        answer comes back with the slot already free and a resume can follow
        straight away.
        """
        with self._operating_on(transfer_id):
            transfer = self.transfer_model.get(transfer_id)
            dest_path = transfer.get('dest_path') if transfer else None
            attempt = self.transfer_service.current_attempt(transfer_id)

            success, message = self.transfer_service.pause_transfer(transfer_id)

            if success:
                if attempt is None:
                    # No rsync of ours behind this row, so no watcher either.
                    self.queue_manager.unregister_transfer(transfer_id, dest_path)
                else:
                    attempt.settled.wait(SETTLE_WAIT_SECONDS)
                self._hook('on_transfer_paused', transfer_id)

            return success, message

    def resume_transfer(self, transfer_id: str) -> Tuple[bool, str]:
        """
        Resume a paused transfer.

        Goes back through the queue manager rather than starting rsync directly,
        so a resume respects the concurrency limit and cannot collide with a
        transfer that claimed the same destination while this one was paused.

        Refused while the copy that was paused is still stopping: its rsync
        would be writing the same folder, and the same half-copied file, as the
        one this starts.
        """
        with self._operating_on(transfer_id):
            return self._resume_transfer(transfer_id)

    def _resume_transfer(self, transfer_id: str) -> Tuple[bool, str]:
        transfer = self.transfer_model.get(transfer_id)
        if not transfer:
            return False, 'Transfer not found'

        if transfer['status'] != 'paused':
            return False, f"Only paused transfers can be resumed (currently {transfer['status']})"

        if not self._previous_copy_gone(transfer_id):
            return False, ('The copy is still stopping. Resume again in a moment; '
                           'nothing is lost.')

        # It was let through before it was paused; someone may have started
        # one of its files since. Asked before a slot or the folder is taken.
        watching = self._hold_for_playback(transfer_id, transfer, registered=False)
        if watching:
            return True, f"Resumed. {watching}"

        can_start, queue_status = self.queue_manager.register_transfer(
            transfer_id, transfer['dest_path']
        )

        if queue_status == 'duplicate':
            return False, 'Another transfer is already syncing to this destination'

        if queue_status == 'queued':
            self.transfer_model.update(transfer_id, {
                'status': 'queued',
                'progress': 'Resumed - waiting in queue...',
                'queue_reason': 'slot',
                'paused_at': None,
                # Not the route of the run before the pause (see `_requeue_transfer`).
                'transport': None,
            })
            print(f"⏳ Resumed transfer {transfer_id} added to queue")

            if self.socketio:
                self.socketio.emit('transfer_queued', {
                    'transfer_id': transfer_id,
                    'message': 'Resumed transfer added to queue'
                })

            self._hook('on_transfer_resumed', transfer_id, 'queued')
            return True, 'Transfer resumed and queued'

        if not can_start:
            return False, f'Could not resume transfer ({queue_status})'

        self.transfer_model.update(transfer_id, {
            'status': 'pending',
            'progress': 'Resuming transfer...',
            'paused_at': None,
            'end_time': None,
            'transport': None,
        })

        backup_dir = self._staging_dir(transfer_id)
        if backup_dir is None:
            why = self._why_no_staging('BACKUP_PATH is not configured; refusing to resume')
            self.transfer_model.update(transfer_id, {
                'status': 'paused',
                'progress': why,
                'paused_at': datetime.now().isoformat(),
            })
            self.queue_manager.unregister_transfer(transfer_id, transfer['dest_path'])
            return False, why

        transfer = self.transfer_model.get(transfer_id)
        self._hook('on_transfer_resumed', transfer_id, 'running')
        self._hook('before_transfer_start', transfer_id)
        success = self.transfer_service.start_rsync_process(
            transfer_id,
            transfer['source_path'],
            transfer['dest_path'],
            transfer['operation_type'],
            backup_dir
        )
        if success:
            self._hook('on_transfer_started', transfer_id)

        if not success:
            # The row was set to 'pending' above. Leaving it there strands the
            # transfer: no monitor was started, the queue slot is about to be
            # released, and 'pending' counts as active - so it sits in Activity
            # forever, and cancel_transfer has no branch for it. Put it back to
            # paused, which is both true and retryable: the partial files are
            # still on disk and resume can be tried again.
            self.transfer_model.update(transfer_id, {
                'status': 'paused',
                'progress': 'Resume failed - partial files kept, try again',
                'paused_at': datetime.now().isoformat()
            })
            self.queue_manager.unregister_transfer(transfer_id, transfer['dest_path'])
            self._after_failed_start(transfer_id)
            # Its sync was told the copy was starting; it is paused again.
            self._hook('on_transfer_paused', transfer_id,
                       'Resuming could not start rsync. The partial files are kept; '
                       'resume again to continue.')
            return False, 'Failed to resume transfer'

        self._watch(transfer_id)
        self._after_started(transfer_id)

        return True, 'Transfer resumed'

    def restart_transfer(self, transfer_id: str) -> bool:
        """Restart a failed or cancelled transfer — through the pipeline.

        A restart used to start rsync directly, skipping the queue: no folder
        check, no slot limit, and no watcher, so nothing announced the result.
        It is a run of its own now (safety check, then the queue), see
        `SyncEngine.restart_transfer`.
        """
        return self.sync_engine.restart_transfer(transfer_id).ok

    def _path_queue_message(self, existing_transfer_id: Optional[str], dest_path: str) -> str:
        existing_transfer = self.transfer_model.get(existing_transfer_id) if existing_transfer_id else None
        if existing_transfer:
            existing_title = existing_transfer.get('parsed_title') or existing_transfer.get('folder_name') or 'Unknown'
            if existing_transfer.get('season_name'):
                existing_info = f"{existing_title} - {existing_transfer['season_name']}"
            else:
                existing_info = existing_title
            return f'Queued: Waiting for "{existing_info}" to complete (same destination path)'
        return f'Queued: Waiting for path to be available: {dest_path}'

    def requeue_transfer(self, transfer_id: str, sync_run_id: Optional[str] = None) -> Tuple[bool, str]:
        """Run an existing transfer row again, through the queue.

        The same folder check and slot limit a new transfer gets, and the same
        completion watcher afterwards. The half-copied file of the attempt
        before is kept, so a retry continues rather than starts over.
        """
        with self._operating_on(transfer_id):
            return self._requeue_transfer(transfer_id, sync_run_id)

    def _requeue_transfer(self, transfer_id: str, sync_run_id: Optional[str] = None) -> Tuple[bool, str]:
        transfer = self.transfer_model.get(transfer_id)
        if not transfer:
            return False, 'missing'
        if transfer.get('status') in ('queued', 'pending', 'running', 'paused'):
            # Already on its way: a second request must not start a second rsync.
            return False, 'already_active'
        if not self._previous_copy_gone(transfer_id):
            # Cancelled or failed a moment ago and its rsync has not gone yet.
            self.transfer_model.update(transfer_id, {
                'progress': 'The earlier copy has not stopped yet. Retry in a moment.'})
            return False, 'still_stopping'
        dest_path = transfer['dest_path']
        reset = {
            'rsync_process_id': None, 'end_time': None, 'paused_at': None,
            'start_time': datetime.now().isoformat(), 'progress_percent': 0,
            'bytes_transferred': 0, 'speed_bps': 0, 'eta_seconds': None,
            # The route of the try before is not this one's. Left in place, the
            # queue counted a retry by it until rsync started (`slot_limit`).
            'transport': None,
        }
        if sync_run_id:
            reset['sync_run_id'] = sync_run_id

        is_duplicate, existing_transfer_id = self.queue_manager.check_duplicate_destination(
            dest_path, transfer_id)
        if is_duplicate:
            self.transfer_model.update(transfer_id, {
                **reset, 'status': 'queued', 'queue_reason': 'path',
                'progress': self._path_queue_message(existing_transfer_id, dest_path)})
            return True, 'QUEUED_PATH'

        can_start, queue_status = self.queue_manager.register_transfer(transfer_id, dest_path)
        if queue_status == 'queued':
            self.transfer_model.update(transfer_id, {
                **reset, 'status': 'queued', 'queue_reason': 'slot',
                'progress': 'Waiting in queue...'})
            return True, 'QUEUED_SLOT'
        if not can_start:
            return False, queue_status

        self.transfer_model.update(transfer_id, {**reset, 'status': 'pending',
                                                 'progress': 'Restarting transfer...'})
        backup_dir = self._staging_dir(transfer_id)
        if backup_dir is None:
            self.transfer_model.update(transfer_id, {
                'status': 'failed',
                'progress': self._why_no_staging(
                    'BACKUP_PATH is not configured; refusing to restart'),
                'end_time': datetime.now().isoformat()})
            self.queue_manager.unregister_transfer(transfer_id, dest_path)
            return False, 'failed'

        self._hook('before_transfer_start', transfer_id)
        success = self.transfer_service.start_rsync_process(
            transfer_id, transfer['source_path'], dest_path,
            transfer['operation_type'], backup_dir)
        if not success:
            self.queue_manager.unregister_transfer(transfer_id, dest_path)
            self._release_fast_route()
            self._after_failed_start(transfer_id)
            return False, 'failed'
        self._hook('on_transfer_started', transfer_id)
        self._watch(transfer_id)
        self._after_started(transfer_id)
        return True, 'running'

    def _staging_dir(self, transfer_id: str) -> Optional[str]:
        """
        Where rsync sends what a transfer displaces, or None when there is
        nowhere safe to send it.

        Returning None rather than falling back is the point. Writing displaced
        media to a temporary directory the OS may clear, while restore refuses
        to read from anywhere but a configured BACKUP_PATH, is what made
        backups look like they worked and be unrecoverable.
        """
        try:
            row = self.transfer_model.get(transfer_id) or {}
            if row.get('is_simulation'):
                # A rehearsal keeps everything inside its sandbox, including
                # the half-copied file a pause leaves behind.
                return simulation_staging_dir(transfer_id)
            return self.backup_engine.tray(transfer_id)
        except BackupPathNotConfigured as error:
            print(f"🛑 {error}")
            return None
        except Exception as error:  # noqa: BLE001
            print(f"🛑 Could not prepare the backup staging directory: {error}")
            return None

    def _why_no_staging(self, otherwise: str) -> str:
        """Why there is no tray: Backups looks offline, or `otherwise` (not set)."""
        try:
            self.backup_engine.tray('any')
        except BackupFolderGone as error:
            return str(error)
        except Exception:  # noqa: BLE001 - only the wording of a refusal
            pass
        return otherwise
    
    def get_transfer_status(self, transfer_id: str) -> Optional[Dict]:
        """Get transfer status from database"""
        return self.transfer_model.get(transfer_id)
    
    def get_all_transfers(self, limit: int = 50, status_filter: str = None,
                          search: str = None, offset: int = 0,
                          statuses: List[str] = None) -> List[Dict]:
        """Get all transfers from database (listing only - no log bodies)"""
        return self.transfer_model.get_all(
            limit=limit, status_filter=status_filter, include_logs=False,
            search=search, offset=offset, statuses=statuses
        )

    def count_transfers(self, status_filter: str = None, search: str = None,
                        statuses: List[str] = None) -> int:
        """How many transfers match a filter, ignoring the page window."""
        return self.transfer_model.count(
            status_filter=status_filter, search=search, statuses=statuses
        )
    
    #: Kept as an attribute because callers reference it; the definition lives
    #: on the model so there is one list, not two that can drift apart.
    ACTIVE_STATUSES = list(_Transfer.ACTIVE_STATUSES)

    def get_active_transfers(self) -> List[Dict]:
        """Get active transfers (running/pending/queued/paused)"""
        return self.transfer_model.get_active()
    
    def start_queued_transfer(self, transfer_id: str) -> bool:
        """
        Start a queued transfer (called by queue manager when promoting)
        """
        transfer = self.transfer_model.get(transfer_id)
        if not transfer:
            return False

        registered, register_status = self.queue_manager.ensure_running_transfer_registered(
            transfer_id,
            transfer['dest_path']
        )
        if not registered:
            print(f"⚠️  Cannot start queued transfer {transfer_id}: queue state not ready ({register_status})")
            return False

        # It was let through when it was queued, and may have waited a long
        # time since: someone may be watching one of its files now.
        if self._hold_for_playback(transfer_id, transfer, registered=True):
            return False

        # Update status from 'queued' to 'pending' before starting
        # (start_rsync_process will update it to 'running')
        self.transfer_model.update(transfer_id, {
            'status': 'pending',
            'progress': 'Starting transfer...'
        })
        
        # Update ALL webhook notifications linked to this transfer from QUEUED_* to 'syncing'
        # This ensures all batched episodes transition together
        if transfer.get('media_type') in ['anime', 'tvshows', 'series']:
            # Use transfer_id to update all linked notifications at once
            updated_count = self.series_webhook_model.update_notifications_by_transfer_id(
                transfer_id,
                {
                    'status': 'syncing',
                    'completed_at': datetime.now().isoformat()
                }
            )
            if updated_count > 0:
                print(f"📋 Updated {updated_count} notification(s) linked to transfer {transfer_id} to SYNCING (transfer starting)")
        
        # Refresh transfer data after update
        transfer = self.transfer_model.get(transfer_id)

        # Where rsync sends anything this transfer displaces.
        backup_dir = self._staging_dir(transfer_id)
        if backup_dir is None:
            self.transfer_model.update(transfer_id, {
                'status': 'failed',
                'progress': self._why_no_staging(
                    'BACKUP_PATH is not configured; refusing to start'),
                'end_time': datetime.now().isoformat(),
            })
            # The sync is told before the folder is handed to the next transfer.
            self._start_failed(transfer_id)
            self.queue_manager.unregister_transfer(transfer_id, transfer.get('dest_path'))
            return False

        # Start the transfer
        self._hook('before_transfer_start', transfer_id)
        success = self.transfer_service.start_rsync_process(
            transfer_id,
            transfer['source_path'],
            transfer['dest_path'],
            transfer['operation_type'],
            backup_dir
        )

        if success:
            self._hook('on_transfer_started', transfer_id)
            # Finalize once this run ends
            self._watch(transfer_id)
            self._after_started(transfer_id)
        else:
            # The sync is told before the folder is handed to the next transfer.
            self._start_failed(transfer_id)
            # If failed to start, unregister from queue manager
            self.queue_manager.unregister_transfer(transfer_id)
            # Same as the first start path: no rsync, no watcher, so release here.
            self._release_fast_route()
            self._after_failed_start(transfer_id)

        return success

    def _hold_for_playback(self, transfer_id: str, transfer: Dict,
                           registered: bool) -> Optional[str]:
        """
        Ask, just before a copy that has waited starts, whether anyone is
        watching a file it replaces. Returns what to say when it now waits.

        The sync engine asks Jellyfin and keeps the wait (`hold_at_launch`):
        it asks again every minute and hands the transfer back to the queue
        when playback has ended or Go now is pressed. Here the transfer goes
        back to queued, marked as waiting for playback, and gives up the slot
        and the folder it was handed, so other transfers carry on.

        Any failure to ask lets the copy start: this never stops a transfer.
        """
        engine = getattr(self, 'sync_engine', None)
        if engine is None:
            return None
        try:
            waiting = engine.hold_at_launch(transfer_id)
        except Exception as error:  # noqa: BLE001
            print(f"⚠️  Could not ask who is watching before starting {transfer_id}: {error}")
            return None
        if not waiting:
            return None
        self.transfer_model.update(transfer_id, {
            'status': 'queued',
            'queue_reason': QueueManager.PLAYBACK,
            'progress': waiting,
            'paused_at': None,
            # A resume or a retry parked here has not started, and the route
            # on its row is the one of the run before. Let go later, it would
            # be counted by it (see `_requeue_transfer`).
            'transport': None,
        })
        print(f"⏳ Transfer {transfer_id} waits for playback to end before starting")
        if self.socketio:
            self.socketio.emit('transfer_queued', {
                'transfer_id': transfer_id, 'message': waiting})
        if registered:
            # After the row says why: the queue passes over it from here on.
            self.queue_manager.unregister_transfer(transfer_id, transfer.get('dest_path'))
        return waiting

    def release_playback_hold(self, transfer_id: str) -> None:
        """Nobody is watching any more, or Go now was pressed: back in line.

        The queue decides when it starts, as for any queued transfer: oldest
        first, when a slot and the folder are free.
        """
        row = self.transfer_model.get(transfer_id) or {}
        if row.get('status') == 'queued' and QueueManager.waits_for_playback(row):
            self.transfer_model.update(transfer_id, {
                'queue_reason': 'slot', 'progress': 'Waiting in queue...'})
        self.queue_manager.promote_waiting()

    def _start_failed(self, transfer_id: str) -> None:
        """A transfer the queue let through could not start: tell its sync.

        Started from the queue, nobody is waiting on the answer, and with no
        rsync there is no completion watcher either. Without this the sync sat
        at Queued or Copying for good, with no alert and a Retry that could
        not get past it.
        """
        row = self.transfer_model.get(transfer_id) or {}
        if row.get('status') != 'failed':
            self.transfer_model.update(transfer_id, {
                'status': 'failed',
                'progress': row.get('progress') or 'The transfer could not start',
                'end_time': datetime.now().isoformat(),
            })
        # No rsync ran, so nothing was replaced. But an Explore download waits
        # with files it set aside, and they go back now.
        try:
            self._settle_backups(transfer_id, 'failed')
        except Exception as error:  # noqa: BLE001 - the queue must move on
            print(f"⚠️  Backup Engine error for {transfer_id}: {error}")
        if row.get('sync_run_id') and getattr(self, 'sync_engine', None):
            self._hook('on_transfer_finished', transfer_id, 'failed')
            return
        # Queued before the sync engine existed: closed the way the completion
        # watcher closes such a transfer, so its episodes stop reading syncing.
        try:
            self.webhook_service.update_webhook_transfer_status(
                transfer_id, 'failed', self.transfer_model)
            self.notification_service.send_discord_notification(transfer_id, 'failed')
        except Exception as error:  # noqa: BLE001 - bookkeeping must not break the queue
            print(f"⚠️  Could not close {transfer_id} after it failed to start: {error}")
    
    def get_queue_status(self) -> Dict:
        """Get current queue status"""
        return self.queue_manager.get_queue_status()
    
    # Backup Operations — see services/backups/. The coordinator holds the
    # service so routes and Explore can reach it; it delegates nothing itself.

    # Webhook Operations
    def parse_webhook_data(self, webhook_json: Dict) -> Dict:
        """Parse webhook JSON data for movies"""
        return self.webhook_service.parse_webhook_data(webhook_json)
    
    def parse_series_webhook_data(self, webhook_json: Dict, media_type: str) -> Dict:
        """Parse series/anime webhook JSON data"""
        return self.webhook_service.parse_series_webhook_data(webhook_json, media_type)
    
    def trigger_webhook_sync(self, notification_id: str) -> Tuple[bool, str]:
        """Trigger sync for a webhook notification (movies)"""
        return self.webhook_service.trigger_webhook_sync(notification_id)
    
    def sync_notification_group(self, notification_ids: List[str]) -> Tuple[bool, str, List[str]]:
        """Sync a group of episode notifications as one transfer per season."""
        return self.webhook_service.sync_notification_group(notification_ids)

    def trigger_series_webhook_sync(self, notification_id: str, batched_notification_ids: List[str] = None) -> Tuple[bool, str]:
        """Trigger sync for a series/anime webhook notification"""
        return self.webhook_service.trigger_series_webhook_sync(notification_id, batched_notification_ids)
    
    def update_webhook_transfer_status(self, transfer_id: str, status: str):
        """Update webhook notification status based on transfer completion"""
        self.webhook_service.update_webhook_transfer_status(transfer_id, status, self.transfer_model)
    
    # Notification Operations
    def parse_transfer_logs(self, logs: List[str]) -> Dict:
        """Parse rsync transfer logs to extract transfer statistics"""
        return self.notification_service.parse_transfer_logs(logs)
    
    def send_discord_notification(self, transfer_id: str, transfer_status: str):
        """Send Discord webhook notification for completed transfer"""
        self.notification_service.send_discord_notification(transfer_id, transfer_status)
    
    # Auto-Sync Operations
    def index_notification(self, table: str, notification_id: str, media_type: str = '') -> None:
        """Fold a webhook's title into the index so the engine can ask about it.

        Nothing here reaches the network and nothing here can stop a sync: a
        failure leaves the index unchanged and the engine falls back to the
        fixed timer.
        """
        try:
            if table == 'sonarr_webhook':
                notification = self.series_webhook_model.get(notification_id)
                if notification:
                    self.media_index.record_series_notification(notification, media_type)
            else:
                notification = self.webhook_model.get(notification_id)
                if notification:
                    self.media_index.record_movie_notification(notification)
        except Exception as exc:  # noqa: BLE001 - indexing must never block a sync
            print(f"⚠️  Could not index {notification_id}: {exc}")

    def destination_for_webhook(self, table: str, notification: Dict, source_path: str,
                                media_type: str) -> str:
        """
        The folder a stored webhook syncs into: the one the sync engine uses,
        so a dry-run preview names the folder the sync will really write.
        Raises ValueError when the webhook names nothing syncable.
        """
        engine = getattr(self, 'sync_engine', None)
        if engine is not None:
            # IdentifyError is a ValueError: the callers answer it as one.
            return engine.unit_for_webhook(table, notification).dest_path
        return self.path_service.get_destination_path(source_path, media_type)

    def perform_dry_run_validation(self, notification: Dict) -> Dict:
        """
        Perform dry-run validation for series/anime sync
        Returns validation results with safety status
        """
        try:
            # Extract media type and paths
            media_type = notification['media_type']
            series_path = notification.get('series_path')
            season_path = notification.get('season_path')
            season_number = notification.get('season_number')
            
            # Determine source path - prefer the actual season_path from webhook
            # (extracted from real episode file path on remote server)
            if season_path:
                # PRIMARY: Use the actual season path from webhook notification
                # This is extracted from the episode file path and represents the real folder on disk
                source_path = season_path
                print(f"📁 Using actual season_path from webhook: {source_path}")
            elif series_path and season_number is not None:
                # FALLBACK: Reconstruct season path if season_path is not available
                # This is a fallback only, assumes Sonarr's standard "Season XX" format
                source_path = f"{series_path.rstrip('/')}/Season {season_number:02d}"
                print(f"⚠️  season_path not in notification, reconstructed: {source_path}")
            elif series_path:
                # Whole series sync (rare case, no season specified)
                source_path = series_path
                print(f"📁 Using series_path for whole series sync: {source_path}")
            else:
                return {
                    'safe_to_sync': False,
                    'reason': 'Missing series_path and season_path in notification',
                    'deleted_count': 0,
                    'incoming_count': 0,
                    'server_file_count': 0,
                    'local_file_count': 0,
                    'deleted_files': [],
                    'incoming_files': []
                }
            
            # Use PathService to construct destination path consistently
            # This ensures dry-run uses the same path as actual sync
            try:
                dest_path = self.destination_for_webhook(
                    'sonarr_webhook', notification, source_path, media_type)
            except ValueError as e:
                return {
                    'safe_to_sync': False,
                    'reason': str(e),
                    'deleted_count': 0,
                    'incoming_count': 0,
                    'server_file_count': 0,
                    'local_file_count': 0,
                    'deleted_files': [],
                    'incoming_files': []
                }
            
            print("🔍 Dry-run validation:")
            print(f"   Source (server): {source_path}")
            print(f"   Destination (local): {dest_path}")
            
            # Perform dry-run using transfer service
            validation_result = self.transfer_service.perform_dry_run_rsync(
                source_path=source_path,
                dest_path=dest_path,
                media_type=media_type
            )
            
            # Store dry-run result in notification
            self.series_webhook_model.update(notification['notification_id'], {
                'dry_run_result': json.dumps(validation_result),
                'dry_run_performed_at': datetime.now().isoformat()
            })
            
            return validation_result
            
        except Exception as e:
            print(f"❌ Error performing dry-run validation: {e}")
            import traceback
            traceback.print_exc()
            return {
                'safe_to_sync': False,
                'reason': f'Validation error: {str(e)}',
                'deleted_count': 0,
                'incoming_count': 0,
                'server_file_count': 0,
                'local_file_count': 0,
                'deleted_files': [],
                'incoming_files': []
            }
    
    def mark_for_manual_sync(self, notification_id: str, reason: str, validation_result: Dict = None):
        """Mark a notification as requiring manual sync"""
        updates = {
            'status': 'pending',  # Keep as pending but flag for manual sync
            'requires_manual_sync': 1,
            'manual_sync_reason': reason
        }
        
        # Store validation result if provided
        if validation_result:
            updates['dry_run_result'] = json.dumps(validation_result)
            updates['dry_run_performed_at'] = datetime.now().isoformat()
        
        self.series_webhook_model.update(notification_id, updates)
        print(f"⚠️  Marked {notification_id} for manual sync: {reason}")
