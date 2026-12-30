#!/usr/bin/env python3
"""
DragonCP Queue Manager
Decides when a copy may start: one writer per folder, a few copies at once.

Rules, reasons and where to start: `docs/areas/queue.md`.
"""

import threading
import os
from typing import Dict, List, Optional, Tuple


class QueueManager:
    """Manages transfer queue with destination tracking and concurrency limits"""
    
    # Copies at once over SSH. One SSH stream is far slower than the link, so
    # three of them really do bring three times as much.
    MAX_CONCURRENT_TRANSFERS = 3
    # Copies at once on the fast transfer server. One of those already fills
    # the link, so a third only slows the other two down and makes the disk
    # write three files in turns (decided 2026-12-22).
    FAST_ROUTE_CONCURRENT_TRANSFERS = 2
    # What `transfers.transport` says for a copy that is going over SSH.
    SSH_TRANSPORTS = ('ssh', 'ssh_fallback')

    def __init__(self, transfer_model, socketio=None):
        self.transfer_model = transfer_model
        self.socketio = socketio
        self.coordinator = None  # Will be set by coordinator after initialization
        # "Is the fast route switched on and set up?" Asked without touching
        # the network. Set by the coordinator; None means SSH only.
        self.fast_route_on = None
        # "Why may nothing log in to the remote server now?", or ''. Set by the
        # coordinator; None in tests.
        self.logins_on_hold = None
        
        # Track active destinations to prevent duplicates
        # Format: {normalized_dest_path: transfer_id}
        self.active_destinations = {}
        
        # Track running transfers
        # Format: {transfer_id: dest_path}
        self.running_transfers = {}
        
        # Thread lock for thread-safe operations
        self.lock = threading.Lock()
        
        print(f"✅ QueueManager initialized (max concurrent: {self.MAX_CONCURRENT_TRANSFERS})")
    
    def set_coordinator(self, coordinator):
        """Set coordinator reference for starting queued transfers"""
        self.coordinator = coordinator
    
    def _normalize_path(self, path: str) -> str:
        """
        Normalize path for consistent comparison
        - Resolves to absolute path
        - Removes trailing slashes
        - Handles case sensitivity based on OS
        """
        # Remove trailing slashes
        path = path.rstrip('/\\')
        
        # Convert to absolute path if not already
        if not os.path.isabs(path):
            path = os.path.abspath(path)
        
        # Normalize path separators
        path = os.path.normpath(path)
        
        # On Windows, make case-insensitive by converting to lowercase
        if os.name == 'nt':
            path = path.lower()
        
        return path
    
    @staticmethod
    def _overlaps(path_a: str, path_b: str) -> bool:
        """Two normalised destinations collide: the same folder, or one inside the other.

        A whole-series copy writes every season folder, so it collides with a
        copy of any one of them. Two different seasons of one show do not, and
        may copy side by side (decided 2026-10-02).
        """
        if path_a == path_b:
            return True
        return path_a.startswith(path_b + os.sep) or path_b.startswith(path_a + os.sep)

    def _check_duplicate_destination_internal(self, dest_path: str, proposed_transfer_id: str = None) -> Tuple[bool, Optional[str]]:
        """
        Internal method: Check for a colliding destination (lock must be held by caller)

        Collides means the same folder, or one folder inside the other — see
        `_overlaps`. The exact match is checked first so the common case keeps
        naming the transfer it always named.

        Args:
            dest_path: Destination path to check
            proposed_transfer_id: Transfer ID being checked (to exclude self)

        Returns:
            (True, transfer_id) if a collision was found
            (False, None) if the destination is free
        """
        normalized_dest = self._normalize_path(dest_path)

        # Check if this destination is already being synced
        if normalized_dest in self.active_destinations:
            existing_transfer_id = self.active_destinations[normalized_dest]

            # Don't mark as duplicate if it's the same transfer (e.g., restart)
            if existing_transfer_id != proposed_transfer_id:
                return (True, existing_transfer_id)

        for existing_dest, existing_transfer_id in self.active_destinations.items():
            if existing_transfer_id == proposed_transfer_id:
                continue
            if self._overlaps(normalized_dest, existing_dest):
                return (True, existing_transfer_id)

        return (False, None)
    
    def check_duplicate_destination(self, dest_path: str, proposed_transfer_id: str = None) -> Tuple[bool, Optional[str]]:
        """
        STRICT check: Returns (is_duplicate, existing_transfer_id)
        
        Args:
            dest_path: Destination path to check
            proposed_transfer_id: Transfer ID being checked (to exclude self)
        
        Returns:
            (True, transfer_id) if duplicate found
            (False, None) if no duplicate
        """
        with self.lock:
            return self._check_duplicate_destination_internal(dest_path, proposed_transfer_id)
    
    def slot_limit(self) -> int:
        """How many copies may run at once right now (lock held by the caller).

        Three over SSH, two while the fast route is carrying copies. The route
        of a copy is only known once it starts, so the count goes by what is
        running: with the fast route switched on the limit is two, unless two
        copies are running and every one of them is on SSH: then the fast
        route is plainly not being used, and a third may start. A copy whose
        route is not written down yet counts as a fast one.

        None at all while the remote server refuses our login: each start would
        be one more refused login. What waits starts when a person has pressed
        Connect (`TransferCoordinator.logins_changed`).
        """
        if self.logins_on_hold and self.logins_on_hold():
            return 0
        limit = self.MAX_CONCURRENT_TRANSFERS
        try:
            fast = bool(self.fast_route_on and self.fast_route_on())
        except Exception as error:  # noqa: BLE001 - never stall the queue over this
            print(f"⚠️  Could not tell whether the fast route is on: {error}")
            fast = False
        if not fast:
            return limit
        fast_limit = min(limit, self.FAST_ROUTE_CONCURRENT_TRANSFERS)
        running = list(self.running_transfers)
        if len(running) < fast_limit:
            return fast_limit
        try:
            transports = self.transfer_model.transports(running)
        except Exception as error:  # noqa: BLE001
            print(f"⚠️  Could not read the routes of the running copies: {error}")
            return fast_limit
        if all(transports.get(tid) in self.SSH_TRANSPORTS for tid in running):
            return limit
        return fast_limit

    def can_start_transfer(self) -> bool:
        """Check if a new transfer can start (fewer running than `slot_limit()`)"""
        # Note: This method should ONLY be called when lock is already held by caller
        running_count = len(self.running_transfers)
        limit = self.slot_limit()
        can_start = running_count < limit

        print(f"📊 Queue status: {running_count}/{limit} running, can_start={can_start}")

        return can_start

    #: `queue_reason` of a transfer that was about to start when someone was
    #: found watching a file it replaces. It holds no slot and no folder, and
    #: the queue passes over it until the sync engine releases it
    #: (`TransferCoordinator.release_playback_hold`).
    PLAYBACK = 'playback'

    @classmethod
    def waits_for_playback(cls, transfer: Dict) -> bool:
        return (transfer.get('queue_reason') or '').lower() == cls.PLAYBACK

    def _is_path_queue_transfer(self, transfer: Dict) -> bool:
        """Determine whether a queued transfer is waiting on a destination-path conflict."""
        queue_reason = (transfer.get('queue_reason') or '').lower()
        if queue_reason:
            return queue_reason == 'path'

        progress_msg = (transfer.get('progress') or '').lower()
        return (
            'same destination' in progress_msg or
            'same path' in progress_msg or
            ('waiting for' in progress_msg and 'complete' in progress_msg)
        )

    def _register_running_transfer_internal(self, transfer_id: str, dest_path: str,
                                            enforce_capacity: bool = True,
                                            check_overlap: bool = True) -> Tuple[bool, str]:
        """Reserve a destination and register a transfer as running (lock must be held).

        `check_overlap=False` is for rebuilding state at start-up: transfers that
        are already running are re-registered as they are, collision or not —
        they are writing either way, and refusing the reservation would only
        hide one of them from the queue.
        """
        normalized_dest = self._normalize_path(dest_path)
        existing_transfer_id = self.active_destinations.get(normalized_dest)

        if existing_transfer_id and existing_transfer_id != transfer_id:
            return (False, 'duplicate')

        if check_overlap:
            for other_dest, other_id in self.active_destinations.items():
                if other_id != transfer_id and self._overlaps(normalized_dest, other_dest):
                    return (False, 'duplicate')

        existing_dest = self.running_transfers.get(transfer_id)
        if existing_dest == normalized_dest:
            self.active_destinations[normalized_dest] = transfer_id
            return (True, 'running')

        if enforce_capacity and transfer_id not in self.running_transfers and not self.can_start_transfer():
            return (False, 'capacity')

        if existing_dest and existing_dest in self.active_destinations:
            if self.active_destinations[existing_dest] == transfer_id:
                del self.active_destinations[existing_dest]

        self.active_destinations[normalized_dest] = transfer_id
        self.running_transfers[transfer_id] = normalized_dest
        return (True, 'running')

    def ensure_running_transfer_registered(self, transfer_id: str, dest_path: str,
                                           enforce_capacity: bool = True) -> Tuple[bool, str]:
        """Ensure a transfer is represented in in-memory running state before rsync starts."""
        with self.lock:
            return self._register_running_transfer_internal(
                transfer_id,
                dest_path,
                enforce_capacity=enforce_capacity
            )

    def _restore_queued_reservations_internal(self, queued_records: List[Dict]) -> int:
        """Restore queued reservations at start-up (lock must be held).

        One owner per set of overlapping folders, oldest first — what the queue
        holds while running, where only a transfer that was free to start
        reserves its folder. Reserving a season and the whole series it belongs
        to would leave each waiting on the other for ever.
        """
        restored_count = 0

        queued_records.sort(key=lambda t: t.get('created_at', t.get('start_time', '')))

        for transfer in queued_records:
            transfer_id = transfer['transfer_id']
            dest_path = transfer.get('dest_path')
            if not dest_path or self.waits_for_playback(transfer):
                # Waiting for a viewer: it holds no folder until it is released.
                continue

            normalized_dest = self._normalize_path(dest_path)
            if any(self._overlaps(normalized_dest, other) for other in self.active_destinations):
                continue

            self.active_destinations[normalized_dest] = transfer_id
            restored_count += 1

        return restored_count
    
    def register_transfer(self, transfer_id: str, dest_path: str) -> Tuple[bool, str]:
        """
        Register a transfer for tracking
        
        Returns:
            (success, status) where status is 'running', 'queued', or 'duplicate'
        """
        with self.lock:
            normalized_dest = self._normalize_path(dest_path)
            
            # STRICT CHECK: Check for duplicate destination first (using internal method since we hold the lock)
            is_duplicate, existing_transfer = self._check_duplicate_destination_internal(dest_path, transfer_id)
            if is_duplicate:
                print(f"🚫 DUPLICATE DETECTED: Transfer {transfer_id} -> {dest_path}")
                print(f"   Existing transfer {existing_transfer} already syncing to this destination")
                return (False, 'duplicate')
            
            # Check if we can start immediately or need to queue
            if self.can_start_transfer():
                registered, status = self._register_running_transfer_internal(
                    transfer_id,
                    dest_path,
                    enforce_capacity=False
                )
                if registered:
                    print(f"✅ Transfer {transfer_id} registered as RUNNING -> {dest_path}")
                    return (True, status)

                print(f"⚠️  Failed to register transfer {transfer_id} as running: {status}")
                return (False, status)
            else:
                # Transfer should be queued
                # IMPORTANT: Still reserve the destination to prevent duplicate queued transfers
                self.active_destinations[normalized_dest] = transfer_id
                print(f"⏳ Transfer {transfer_id} should be QUEUED -> {dest_path}")
                print(f"   (Currently {len(self.running_transfers)}/{self.slot_limit()} transfers running)")
                print("   Destination reserved to prevent duplicates")
                return (False, 'queued')
    
    def hold_folder(self, hold_id: str, dest_path: str,
                    before_queued: bool = False) -> Tuple[bool, Optional[str]]:
        """
        Keep syncs out of a folder while something other than a transfer writes
        in it (a track edit rewriting files), without taking a transfer slot.

        A sync for the same folder, a season inside it or the series around it
        is queued behind the hold like behind any transfer, and starts by itself
        when `unregister_transfer(hold_id, dest_path)` releases it. Returns
        (held, the id already writing there). Held in memory only: a restart
        ends the edit too, and the rebuild at start-up drops the hold with it.

        `before_queued` goes ahead of transfers that only wait in the queue:
        they have reserved the folder and written nothing. Their reservation
        goes, and they start behind the hold like any other. A copy that has a
        slot, or another hold, is still in the way.
        """
        with self.lock:
            if before_queued:
                self._drop_waiting_reservations(dest_path)
            is_duplicate, existing = self._check_duplicate_destination_internal(dest_path, hold_id)
            if is_duplicate:
                return False, existing
            self.active_destinations[self._normalize_path(dest_path)] = hold_id
            return True, None

    def _drop_waiting_reservations(self, dest_path: str) -> None:
        """
        Free this folder when nothing but queued transfers has reserved it
        (lock must be held). One that is copying keeps every reservation.
        """
        wanted = self._normalize_path(dest_path)
        waiting = []
        for folder, owner in self.active_destinations.items():
            if not self._overlaps(wanted, folder):
                continue
            row = self.transfer_model.get(owner) if self.transfer_model else None
            if owner in self.running_transfers or (row or {}).get('status') != 'queued':
                return
            waiting.append(folder)
        for folder in waiting:
            del self.active_destinations[folder]

    def unregister_transfer(self, transfer_id: str, dest_path: str = None):
        """
        Unregister a completed/failed/cancelled transfer and promote next queued transfer
        
        Args:
            transfer_id: The transfer ID to unregister
            dest_path: The destination path (used for path-specific queue promotion)
        """
        completed_dest_path = dest_path  # Track for path-specific promotion
        
        with self.lock:
            # Remove from running transfers
            if transfer_id in self.running_transfers:
                stored_dest_path = self.running_transfers[transfer_id]
                if not completed_dest_path:
                    completed_dest_path = stored_dest_path
                del self.running_transfers[transfer_id]
                
                # Remove from active destinations
                if stored_dest_path in self.active_destinations:
                    if self.active_destinations[stored_dest_path] == transfer_id:
                        del self.active_destinations[stored_dest_path]
                
                print(f"✅ Transfer {transfer_id} unregistered")
                print(f"📊 Queue status: {len(self.running_transfers)}/{self.slot_limit()} running")
            else:
                # Handle queued/cancelled transfers that never ran
                # Still need to remove from active_destinations
                for stored_dest_path, tid in list(self.active_destinations.items()):
                    if tid == transfer_id:
                        if not completed_dest_path:
                            completed_dest_path = stored_dest_path
                        del self.active_destinations[stored_dest_path]
                        print(f"✅ Queued transfer {transfer_id} unregistered (freed destination)")
                        break
            
            # After unregistering, promote queued transfers
            # Priority: Path-specific queue first, then general slot queue
            if completed_dest_path:
                self._promote_same_path_queued(completed_dest_path)
            
            # Then check for general slot-based queue promotion
            self._promote_next_queued_transfer()
    
    def _promote_same_path_queued(self, dest_path: str):
        """
        Internal method to promote QUEUED_PATH transfers for a specific destination path
        
        This is called when a transfer for a specific path completes. It looks for
        queued transfers waiting for this exact path, and promotes ONE of them
        (oldest first) directly into the normal queued-transfer start flow.
        
        Args:
            dest_path: The destination path that just became available
        """
        if not self.coordinator:
            print(f"⏸️  Cannot promote same-path queued transfers for {dest_path} without coordinator")
            return
        
        # Check if we have capacity for another transfer
        limit = self.slot_limit()
        if len(self.running_transfers) >= limit:
            print(f"⏸️  Path {dest_path} freed, but max transfers ({limit}) reached")
            return
        
        # Get all queued transfers from database (both transfer records and webhook notifications)
        all_transfers = self.transfer_model.get_all(statuses=['queued'], include_logs=False)

        # Queued transfers this folder was blocking: the same folder, a season
        # inside it, or the whole series it belongs to.
        freed = self._normalize_path(dest_path)
        queued_path_transfers = [
            t for t in all_transfers
            if t['status'] == 'queued' and t.get('transfer_id') not in self.running_transfers
            and not self.waits_for_playback(t)
            and self._overlaps(self._normalize_path(t.get('dest_path', '')), freed)
        ]

        # Prefer explicit/fallback path-queue entries first, then oldest first.
        queued_path_transfers.sort(
            key=lambda t: (
                0 if self._is_path_queue_transfer(t) else 1,
                t.get('created_at', t.get('start_time', ''))
            )
        )

        if not queued_path_transfers:
            print(f"✅ No QUEUED_PATH transfers found for {dest_path}")
            return

        # Promote the oldest one that is now free. A whole-series copy may still
        # be blocked by another season; one later in the list may not be.
        queued_transfer = None
        for candidate in queued_path_transfers:
            is_duplicate, existing_transfer_id = self._check_duplicate_destination_internal(
                candidate['dest_path'], candidate['transfer_id'])
            if is_duplicate:
                print(f"⚠️  {candidate['transfer_id']} still blocked by {existing_transfer_id}")
                continue
            queued_transfer = candidate
            break
        if queued_transfer is None:
            return
        transfer_id = queued_transfer['transfer_id']
        dest_path = queued_transfer['dest_path']

        registered, register_status = self._register_running_transfer_internal(
            transfer_id,
            dest_path,
            enforce_capacity=True
        )
        if not registered:
            print(f"⚠️  Could not reserve queue state for promoted path transfer {transfer_id}: {register_status}")
            return

        print(f"🎉 PROMOTING QUEUED_PATH: Transfer {transfer_id} for path {dest_path}")
        
        # Emit WebSocket event if available
        if self.socketio:
            self.socketio.emit('transfer_promoted', {
                'transfer_id': transfer_id,
                'message': f'Transfer promoted from path queue for {dest_path}',
                'queue_type': 'path'
            })
        
        # Start the transfer by calling the coordinator
        if self.coordinator:
            import threading
            threading.Thread(
                target=self.coordinator.start_queued_transfer,
                args=(transfer_id,),
                daemon=True
            ).start()
    
    def _promote_next_queued_transfer(self):
        """
        Internal method to promote next general queued transfer (should be called with lock held)
        
        This promotes transfers in QUEUED_SLOT state (waiting for any slot to free up).
        It's called after path-specific promotion to fill remaining capacity.
        """
        if not self.coordinator:
            print("⏸️  Cannot promote queued transfers without coordinator")
            return

        # Check if we have capacity
        if len(self.running_transfers) >= self.slot_limit():
            return
        
        # Get all queued transfers from database
        all_transfers = self.transfer_model.get_all(statuses=['queued'], include_logs=False)
        queued_transfers = [
            t for t in all_transfers
            if t['status'] == 'queued' and not self.waits_for_playback(t)
        ]
        
        # Sort by creation time (oldest first)
        queued_transfers.sort(key=lambda t: t.get('created_at', t.get('start_time', '')))
        
        if not queued_transfers:
            return
        
        # Try to promote the next queued transfer
        for queued_transfer in queued_transfers:
            transfer_id = queued_transfer['transfer_id']
            dest_path = queued_transfer['dest_path']
            is_path_queue = self._is_path_queue_transfer(queued_transfer)

            # A transfer may still be DB-queued for a brief window after a prior
            # promotion already reserved it in memory and handed it off.
            # Skip it here so we do not start the same queued transfer twice.
            if transfer_id in self.running_transfers:
                print(f"⏭️  Skipping already-promoted transfer {transfer_id} during queue scan")
                continue
            
            # Re-check for duplicate destination (using internal method since we hold the lock)
            is_duplicate, existing_transfer_id = self._check_duplicate_destination_internal(dest_path, transfer_id)
            if is_duplicate:
                if is_path_queue:
                    # This is a QUEUED_PATH transfer waiting for this specific path to complete
                    # Don't mark as duplicate - just skip it and keep it in queue
                    # It will be promoted by _promote_same_path_queued() when the path completes
                    print(f"⏭️  Skipping QUEUED_PATH transfer {transfer_id} (path {dest_path} still occupied by {existing_transfer_id})")
                    continue
                else:
                    # This is a QUEUED_SLOT transfer that now encounters a path conflict
                    # Convert it to QUEUED_PATH instead of marking as duplicate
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
                    
                    print(f"🔄 Converting QUEUED_SLOT → QUEUED_PATH for {transfer_id} (destination taken by {existing_transfer_id})")
                    self.transfer_model.update(transfer_id, {
                        'queue_reason': 'path',  # Convert from 'slot' to 'path'
                        'progress': queue_message
                    })
                    
                    # Update webhook notification status from QUEUED_SLOT to QUEUED_PATH
                    # Get the transfer record to find the notification(s)
                    transfer = self.transfer_model.get(transfer_id)
                    if transfer and transfer.get('media_type') in ['tvshows', 'anime', 'series']:
                        # Use the already-initialized series_webhook_model from coordinator
                        if self.coordinator and self.coordinator.series_webhook_model:
                            updated = self.coordinator.series_webhook_model.update_notifications_by_transfer_id(
                                transfer_id,
                                {'status': 'QUEUED_PATH'}
                            )
                            if updated:
                                print(f"   ✅ Updated {updated} webhook notification(s) to QUEUED_PATH")
                    # The pipeline view says why it waits; keep that sentence true.
                    if self.coordinator is not None:
                        self.coordinator._hook('on_transfer_waiting', transfer_id, 'path',
                                               queue_message)
                    
                    # Skip promotion for now - will be picked up by _promote_same_path_queued()
                    continue
            
            # Promote this transfer
            registered, register_status = self._register_running_transfer_internal(
                transfer_id,
                dest_path,
                enforce_capacity=True
            )
            if not registered:
                print(f"⚠️  Could not reserve queue state for promoted transfer {transfer_id}: {register_status}")
                continue

            print(f"🎉 PROMOTED: Transfer {transfer_id} from queue")
            print(f"📊 Queue status: {len(self.running_transfers)}/{self.slot_limit()} running")
            
            # Emit WebSocket event if available
            if self.socketio:
                self.socketio.emit('transfer_promoted', {
                    'transfer_id': transfer_id,
                    'message': 'Transfer promoted from queue'
                })
            
            # Start the actual transfer by calling the coordinator
            # The coordinator will update status from 'queued' to 'pending' then to 'running'
            if self.coordinator:
                import threading
                # Start in a separate thread to avoid blocking
                threading.Thread(
                    target=self.coordinator.start_queued_transfer,
                    args=(transfer_id,),
                    daemon=True
                ).start()
            
            # Only promote one transfer at a time
            break
    
    def get_queue_status(self) -> Dict:
        """Get current queue status"""
        with self.lock:
            # Get all transfers from database
            all_transfers = self.transfer_model.get_all(
                statuses=['running', 'queued'], include_logs=False
            )
            
            running_transfers = [
                t for t in all_transfers 
                if t['status'] == 'running'
            ]
            
            queued_transfers = [
                t for t in all_transfers 
                if t['status'] == 'queued'
            ]
            
            limit = self.slot_limit()
            return {
                'max_concurrent': limit,
                'running_count': len(running_transfers),
                'queued_count': len(queued_transfers),
                'available_slots': max(0, limit - len(running_transfers)),
                'running_transfer_ids': [t['transfer_id'] for t in running_transfers],
                'queued_transfer_ids': [t['transfer_id'] for t in queued_transfers],
                'active_destinations': list(self.active_destinations.values())
            }
    
    def force_unregister_stale_transfers(self, promote: bool = True):
        """
        Cleanup method to remove stale entries from tracking and rebuild queue state.
        For the start only. On a running app it would drop the folders kept by
        `hold_folder` (a restore, an edit at work), which are in memory only.

        `promote=False` rebuilds without starting anything. Start-up uses it so
        the sync engine can look at what a restart interrupted before the queue
        starts moving again — otherwise a copy started here reads as one the
        restart cut off. `promote_waiting()` then starts what is free to start.
        """
        with self.lock:
            all_transfers = self.transfer_model.get_all(
                statuses=['running', 'queued'], include_logs=False
            )
            running_records = [
                t for t in all_transfers
                if t['status'] == 'running'
            ]
            queued_records = [
                t for t in all_transfers
                if t['status'] == 'queued'
            ]

            # Build set of actually running transfer IDs
            actually_running = {
                t['transfer_id'] for t in running_records
            }
            
            # Remove any tracked transfers that are not actually running
            stale_transfers = []
            for transfer_id in list(self.running_transfers.keys()):
                if transfer_id not in actually_running:
                    stale_transfers.append(transfer_id)
            
            for transfer_id in stale_transfers:
                dest_path = self.running_transfers[transfer_id]
                print(f"🧹 Cleaned up stale transfer tracking: {transfer_id}")

            # Rebuild queue state from database so restart recovery preserves
            # running reservations and queued destination ownership.
            self.running_transfers = {}
            self.active_destinations = {}

            restored_count = 0
            for transfer in running_records:
                transfer_id = transfer['transfer_id']
                dest_path = transfer.get('dest_path')
                if not dest_path:
                    continue

                registered, status = self._register_running_transfer_internal(
                    transfer_id,
                    dest_path,
                    enforce_capacity=False,
                    check_overlap=False,
                )
                if registered:
                    restored_count += 1
                else:
                    print(f"⚠️  Could not restore running transfer {transfer_id}: {status}")

            restored_queued_count = self._restore_queued_reservations_internal(queued_records)

            if stale_transfers:
                print(f"✅ Removed {len(stale_transfers)} stale transfer entries")

            if restored_count:
                print(f"🔄 Restored {restored_count} running transfer reservation(s) from database")

            if restored_queued_count:
                print(f"🧾 Restored {restored_queued_count} queued destination reservation(s) from database")

            if promote:
                self._promote_while_room()

    def promote_waiting(self) -> None:
        """Start every queued transfer that has a free slot and a free folder."""
        with self.lock:
            self._promote_while_room()

    def _promote_while_room(self) -> None:
        """Promote until the slots are full or nothing more can start (lock held)."""
        while self.coordinator and len(self.running_transfers) < self.slot_limit():
            running_before = len(self.running_transfers)
            self._promote_next_queued_transfer()
            if len(self.running_transfers) == running_before:
                break
