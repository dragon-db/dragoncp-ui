#!/usr/bin/env python3
"""
DragonCP Rename Service
Handles file rename operations from Sonarr webhook notifications.

This service is isolated from the sync/transfer logic because:
- Rename operations are local filesystem operations only (no rsync/SSH)
- Immediate execution, no queue management needed
- Simple os.rename() vs complex transfer coordination

SECURITY: This service performs direct filesystem operations (os.rename,
os.makedirs) using paths derived from webhook payloads. All constructed
paths are validated through security.assert_path_within_bounds() before
any filesystem operation to prevent directory traversal attacks.
See security.py for the validation implementation.
"""

import logging
import os
import json
from datetime import datetime
from typing import Dict, List, Tuple, Optional

from actor import current_actor
from env_flags import test_mode_enabled
from services.media_files import recorder as media_files_recorder
from services.path_service import PathService
from services.title_folders import TitleFolders
from security import assert_path_within_bounds, validate_relative_path, PathTraversalError
from services.explore.identity import is_media_file, parse_episode_keys
from services.renames.naming import sidecars as sidecar_names
from telemetry import job_ended

logger = logging.getLogger(__name__)


class RenameService:
    """
    Service for processing file rename webhooks from Sonarr.
    
    Handles the 'Rename' eventType webhook which contains information about
    files that were renamed on the server side and need to be reflected locally.
    """
    
    def __init__(self, config, rename_model, socketio=None, notification_service=None):
        """
        Initialize the rename service.
        
        Args:
            config: Application configuration (for path mappings)
            rename_model: RenameNotification database model
            socketio: Optional SocketIO instance for real-time updates
            notification_service: Optional NotificationService for Discord notifications
        """
        self.config = config
        self.rename_model = rename_model
        self.socketio = socketio
        self.notification_service = notification_service
        self.path_service = PathService(config)
        # Renames from Explore (RenamesService), wired in app.py: told about
        # what a webhook changed so the title check does not go stale.
        self.renames = None
    
    def process_rename_webhook(self, webhook_data: Dict, media_type: str) -> Tuple[bool, Dict]:
        """
        Main entry point for processing rename webhooks.
        
        Args:
            webhook_data: Raw webhook JSON from Sonarr
            media_type: 'tvshows' or 'anime'
        
        Returns:
            Tuple of (success, result_dict) where result_dict contains:
            - notification_id: Unique ID for this rename operation
            - series_title: Name of the series
            - total_files: Total number of files to rename
            - success_count: Number of files successfully renamed
            - failed_count: Number of files that failed to rename
            - status: 'completed', 'partial', 'failed', or 'not_here' when this
              disk has no folder for the series
            - renamed_files: List of file rename results
            - message: Human-readable summary
        """
        try:
            # Parse the rename webhook data
            rename_data = self._parse_rename_data(webhook_data, media_type)
            
            logger.info(f"Processing rename webhook for {rename_data['series_title']}")
            logger.debug(f"Total files to rename: {rename_data['total_files']}")
            
            # Store initial notification in database
            raw_webhook_json = json.dumps(webhook_data, indent=2)
            notification_id = self.rename_model.create(rename_data, raw_webhook_json)
            
            # Emit WebSocket event for UI update
            if self.socketio:
                self.socketio.emit('rename_webhook_received', {
                    'notification_id': notification_id,
                    'series_title': rename_data['series_title'],
                    'total_files': rename_data['total_files'],
                    'media_type': media_type,
                    'timestamp': datetime.now().isoformat()
                })
            
            # Execute the rename operations
            folder, folder_here = self._folder_here(rename_data)
            renamed_files, operation_logs = self._execute_renames(rename_data)
            
            # What Sonarr changed here retires any title taken from TMDB
            # for those episodes; noted before the run is stored, so Undo
            # can put it back.
            changed_titles = False
            if self.renames is not None and folder:
                try:
                    changed_titles = self.renames.note_webhook_renames(
                        media_type, folder, renamed_files)
                except Exception as e:  # noqa: BLE001 - the rename itself is done
                    logger.warning(f"Could not update the title state after a rename: {e}")

            # Calculate results
            success_count = sum(1 for f in renamed_files if f['status'] == 'success')
            failed_count = sum(1 for f in renamed_files if f['status'] == 'failed')
            not_here_count = sum(1 for f in renamed_files if f['status'] == 'not_here')
            
            # Determine overall status. A file this disk never had is not a
            # failure: Sonarr renames everything it holds, synced or not.
            if not folder_here and renamed_files and not_here_count == len(renamed_files):
                # Nothing was looked at, so "completed" would be untrue. Not
                # "failed" either: Sonarr would report an error for every
                # series that was never synced here.
                status = 'not_here'
                operation_logs.append(f"ℹ️  No folder here for {rename_data['series_title']}")
            elif failed_count == 0:
                status = 'completed'
            elif success_count == 0:
                status = 'failed'
            else:
                status = 'partial'
            
            # Store all operation logs (success, errors, already renamed, etc.)
            # This is stored in error_message field but contains all logs
            error_message = "\n".join(operation_logs) if operation_logs else None
            
            completed_at = datetime.now().isoformat()

            # Update notification in database
            update_succeeded = self.rename_model.update(notification_id, {
                'renamed_files': renamed_files,
                'success_count': success_count,
                'failed_count': failed_count,
                'status': status,
                'error_message': error_message,
                'completed_at': completed_at
            })
            
            # Build result
            result = {
                'notification_id': notification_id,
                'series_title': rename_data['series_title'],
                'media_type': rename_data['media_type'],
                'total_files': rename_data['total_files'],
                'success_count': success_count,
                'failed_count': failed_count,
                'not_here_count': not_here_count,
                'status': status,
                'renamed_files': renamed_files,
                'completed_at': completed_at,
                'message': self._build_result_message(rename_data['series_title'], success_count, failed_count)
            }

            if not update_succeeded:
                result['message'] = (
                    f"Rename completed on disk for {rename_data['series_title']}, but Rename History could not be updated"
                )
                result['persistence_error'] = True
                logger.warning(f"{result['message']}")

            # The files did change, so everybody hears of it either way.
            if self.socketio:
                self.socketio.emit('rename_completed', result)

            if changed_titles:
                self.renames.check_later(media_type, folder)
            
            # Log result
            job_ended(logger, 'rename.webhook', f"Sonarr renamed: {rename_data['series_title']}",
                      done=success_count, failed=failed_count, skipped=not_here_count,
                      not_here=not_here_count,
                      changed=sum(1 for f in renamed_files if f['status'] == 'success'
                                  and f.get('changed') is not False),
                      why='; '.join(sorted({str(f['message']) for f in renamed_files
                                            if f['status'] != 'success'})),
                      job=notification_id, saved=bool(update_succeeded),
                      already_named=sum(1 for f in renamed_files if f.get('changed') is False),
                      found_by_episode=sum(1 for f in renamed_files
                                           if f.get('matched_by_episode')))
            
            # Send Discord notification
            if self.notification_service:
                self.notification_service.send_rename_discord_notification(result)
            
            return (update_succeeded and status != 'failed', result)

        except Exception as e:
            logger.exception(f"Error processing rename webhook: {e}")
            return (False, {
                'status': 'failed',
                'message': f"Failed to process rename webhook: {str(e)}",
                'error': str(e)
            })

    def verify_rename_notification(self, notification_id: str) -> Tuple[bool, Dict]:
        """Verify that renamed files exist locally at the expected target paths."""
        notification = self.rename_model.get(notification_id)
        if not notification:
            return False, {
                'status': 'not_found',
                'message': 'Rename notification not found'
            }

        # A file this disk never had has nothing to verify.
        files_to_verify = [f for f in self._extract_verification_files(notification)
                           if f.get('status') != 'not_here']
        if not files_to_verify:
            return False, {
                'notification_id': notification_id,
                'series_title': notification.get('series_title', 'Unknown Series'),
                'status': 'failed',
                'message': 'No renamed files are available for verification'
            }

        verified_files = []
        verified_count = 0
        failed_count = 0

        for file_info in files_to_verify:
            verification = self._verify_local_rename(
                file_info,
                notification.get('series_path', ''),
                notification.get('media_type', ''),
            )
            verified_files.append(verification)
            if verification['status'] == 'verified':
                verified_count += 1
            else:
                failed_count += 1

        if failed_count == 0:
            status = 'verified'
        elif verified_count == 0:
            status = 'failed'
        else:
            status = 'partial'

        result = {
            'notification_id': notification_id,
            'series_title': notification.get('series_title', 'Unknown Series'),
            'media_type': notification.get('media_type'),
            'status': status,
            'total_files': len(verified_files),
            'verified_count': verified_count,
            'failed_count': failed_count,
            'verified_at': datetime.now().isoformat(),
            'files': verified_files,
            'message': self._build_verification_message(
                notification.get('series_title', 'Unknown Series'),
                verified_count,
                failed_count,
            ),
        }
        return True, result
    
    def _parse_rename_data(self, webhook_data: Dict, media_type: str) -> Dict:
        """
        Parse rename webhook JSON into structured data.
        
        Args:
            webhook_data: Raw webhook JSON from Sonarr
            media_type: 'tvshows' or 'anime'
        
        Returns:
            Parsed rename data dictionary
        """
        series = webhook_data.get('series', {})
        renamed_episode_files = webhook_data.get('renamedEpisodeFiles', [])
        
        # Extract series information
        series_title = series.get('title', 'Unknown Series')
        series_id = series.get('id')
        series_path = series.get('path', '')
        
        # Generate unique notification ID
        timestamp = int(datetime.now().timestamp() * 1000)  # Millisecond precision
        notification_id = f"rename_{series_id or 'unknown'}_{timestamp}"
        
        # Parse each renamed file
        renamed_files = []
        for file_info in renamed_episode_files:
            renamed_files.append({
                'id': file_info.get('id'),
                'previous_path': file_info.get('previousPath', ''),
                'previous_relative_path': file_info.get('previousRelativePath', ''),
                'new_path': file_info.get('path', ''),
                'new_relative_path': file_info.get('relativePath', ''),
                'previous_name': os.path.basename(file_info.get('previousPath', '')),
                'new_name': os.path.basename(file_info.get('path', '')),
                'status': 'pending',
                'error': None,
                'local_previous_path': None,
                'local_new_path': None
            })
        
        return {
            'notification_id': notification_id,
            'media_type': media_type,
            'series_title': series_title,
            'series_id': series_id,
            'tvdb_id': series.get('tvdbId'),
            'series_path': series_path,
            'renamed_files': renamed_files,
            'total_files': len(renamed_files),
            'success_count': 0,
            'failed_count': 0,
            'status': 'pending'
        }
    
    def _execute_renames(self, rename_data: Dict) -> Tuple[List[Dict], List[str]]:
        """
        Execute local file rename operations.
        
        Args:
            rename_data: Parsed rename data from _parse_rename_data
        
        Returns:
            Tuple of (results list, operation logs list)
            Each result has status, message, and error info
        """
        results = []
        operation_logs = []
        series_path = rename_data['series_path']
        media_type = rename_data['media_type']
        folders = self._title_folders(media_type)
        tvdb_id = rename_data.get('tvdb_id')
        
        for file_info in rename_data['renamed_files']:
            result = file_info.copy()
            
            try:
                # Map server paths to local paths
                local_previous_path = self._map_to_local_path(
                    file_info['previous_relative_path'],
                    series_path,
                    media_type, folders, tvdb_id
                )
                local_new_path = self._map_to_local_path(
                    file_info['new_relative_path'],
                    series_path,
                    media_type, folders, tvdb_id
                )
                
                result['local_previous_path'] = local_previous_path
                result['local_new_path'] = local_new_path
                
                source_path = local_previous_path
                if not os.path.exists(source_path) and not os.path.exists(local_new_path):
                    # Not under the name Sonarr remembers. Renamed here
                    # already, or synced under another name: the episode is
                    # what identifies it, never the old file name.
                    source_path = self._find_by_episode(local_new_path)
                    if source_path:
                        result['local_previous_path'] = source_path
                        result['matched_by_episode'] = True

                if not source_path or not os.path.exists(source_path):
                    if os.path.exists(local_new_path):
                        # Idempotency: already renamed, here or by Explore.
                        result['status'] = 'success'
                        result['message'] = 'File already renamed (exists at new path)'
                        result['error'] = None
                        # Nothing changed on disk, so Undo must leave it alone.
                        result['changed'] = False
                        log_msg = f"ℹ️  File already renamed: {result['new_name']}"
                    else:
                        # Sonarr renamed a file this disk never received or no
                        # longer keeps. Nothing went wrong here.
                        result['status'] = 'not_here'
                        result['message'] = 'Not on this disk'
                        result['error'] = None
                        log_msg = f"ℹ️  Not on this disk: {result['previous_name']}"
                    logger.debug('%s', log_msg)
                    operation_logs.append(log_msg)
                elif os.path.exists(local_new_path):
                    result['status'] = 'failed'
                    result['message'] = 'Target file already exists'
                    result['error'] = f"Target file already exists: {local_new_path}"
                    log_msg = f"❌ Target exists: {result['new_name']}"
                    logger.warning('%s', log_msg)
                    operation_logs.append(log_msg)
                else:
                    sidecars = self._sidecars(source_path, local_new_path)
                    if test_mode_enabled():
                        # Renaming is a real, irreversible change to someone's
                        # media library, so it is gated like every other write.
                        # Reported as a success, the way TEST_MODE reports a
                        # skipped delete, so the whole webhook flow can still be
                        # exercised end to end.
                        result['status'] = 'success'
                        result['message'] = 'Renamed successfully (dry run)'
                        result['error'] = None
                        result['dry_run'] = True
                        log_msg = (f"🧪 [DRY-RUN] Would rename: {os.path.basename(source_path)} "
                                   f"→ {result['new_name']}")
                    else:
                        # Ensure target directory exists
                        target_dir = os.path.dirname(local_new_path)
                        if not os.path.exists(target_dir):
                            os.makedirs(target_dir, exist_ok=True)

                        # Perform the rename
                        os.rename(source_path, local_new_path)
                        files = media_files_recorder()
                        if files is not None:
                            files.renamed(source_path, local_new_path, actor=current_actor(),
                                          summary='Renamed to match Sonarr',
                                          links={'webhook_source': 'rename'},
                                          detail={'rename': rename_data.get('notification_id')})
                        result['status'] = 'success'
                        result['message'] = 'Renamed successfully'
                        result['error'] = None
                        log_msg = f"✅ Renamed: {os.path.basename(source_path)} → {result['new_name']}"
                        result['sidecars'] = self._move_sidecars(sidecars)
                    logger.debug('%s', log_msg)
                    operation_logs.append(log_msg)
                        
            except PathTraversalError as e:
                # SECURITY: Path traversal attempt detected in webhook rename data
                result['status'] = 'failed'
                result['message'] = 'Path traversal rejected'
                result['error'] = f"Security: {str(e)}"
                log_msg = f"SECURITY: Path traversal blocked for {result['previous_name']}: {e}"
                logger.warning('%s', log_msg)
                operation_logs.append(log_msg)
            except PermissionError as e:
                result['status'] = 'failed'
                result['message'] = 'Permission denied'
                result['error'] = f"Permission denied: {str(e)}"
                log_msg = f"❌ Permission denied: {result['previous_name']}"
                logger.warning('%s', log_msg)
                operation_logs.append(log_msg)
            except OSError as e:
                result['status'] = 'failed'
                result['message'] = f"OS error: {str(e)}"
                result['error'] = f"OS error: {str(e)}"
                log_msg = f"❌ OS error renaming {result['previous_name']}: {e}"
                logger.warning('%s', log_msg)
                operation_logs.append(log_msg)
            except Exception as e:
                result['status'] = 'failed'
                result['message'] = f"Unexpected error: {str(e)}"
                result['error'] = f"Unexpected error: {str(e)}"
                log_msg = f"❌ Error renaming {result['previous_name']}: {e}"
                logger.warning('%s', log_msg)
                operation_logs.append(log_msg)
            
            results.append(result)
        
        return results, operation_logs
    
    def _find_by_episode(self, local_new_path: str) -> Optional[str]:
        """The one media file in the target folder holding the same episode(s)."""
        folder = os.path.dirname(local_new_path)
        wanted = parse_episode_keys(os.path.basename(local_new_path))
        if not wanted or not os.path.isdir(folder):
            return None
        found = []
        try:
            names = os.listdir(folder)
        except OSError:
            return None
        for name in names:
            if name == os.path.basename(local_new_path) or not is_media_file(name):
                continue
            if set(parse_episode_keys(name)) == set(wanted):
                found.append(os.path.join(folder, name))
        # Two copies of one episode is a choice for a person, not for this.
        return found[0] if len(found) == 1 else None

    @staticmethod
    def _sidecars(source_path: str, new_path: str) -> List[Tuple[str, str]]:
        """Subtitles, .nfo and artwork that share the video's name, and their new names."""
        folder = os.path.dirname(source_path)
        if os.path.dirname(new_path) != folder:
            return []
        try:
            names = os.listdir(folder)
        except OSError:
            return []
        return [(os.path.join(folder, old), os.path.join(folder, new))
                for old, new in sidecar_names(os.path.basename(source_path),
                                              os.path.basename(new_path), names)]

    @staticmethod
    def _move_sidecars(pairs: List[Tuple[str, str]]) -> List[Dict]:
        moved = []
        for old, new in pairs:
            entry = {'old': os.path.basename(old), 'new': os.path.basename(new)}
            try:
                if os.path.lexists(new):
                    entry.update(status='failed', error='Its new name is taken')
                else:
                    os.rename(old, new)
                    entry['status'] = 'success'
            except OSError as error:
                entry.update(status='failed', error=str(error))
            moved.append(entry)
        return moved

    def _title_folders(self, media_type: str) -> Optional[TitleFolders]:
        """How this library's folders are looked up, or None: then only by Sonarr's name."""
        try:
            return TitleFolders(self.rename_model.db, media_type,
                                self.path_service.get_base_destination(media_type) or '')
        except Exception as e:  # noqa: BLE001 - a lookup must never stop a rename
            logger.warning(f"Could not read which folders the titles have here: {e}")
            return None

    def _folder_here(self, rename_data: Dict) -> Tuple[str, bool]:
        """The series' folder on this disk, and whether it is there."""
        folder = os.path.basename(str(rename_data.get('series_path') or '').rstrip('/'))
        base = self.path_service.get_base_destination(rename_data['media_type']) or ''
        folders = self._title_folders(rename_data['media_type'])
        if folder and folders is not None:
            folder = folders.settle(folder, external_id=rename_data.get('tvdb_id')).folder_name
        return folder, bool(folder and base and os.path.isdir(os.path.join(base, folder)))

    def _map_to_local_path(self, relative_path: str, server_series_path: str, media_type: str,
                           folders: Optional[TitleFolders] = None, tvdb_id=None) -> str:
        """
        Convert a server relative path to a local filesystem path.

        The series and season folders are the ones this disk already has for
        them, which may be spelled differently (`TitleFolders`).

        Example:
            relative_path: "Season 01/Show - S01E01 - Title.mkv"
            server_series_path: "<TVSHOW_PATH>/Show Name (2025)"
            media_type: "tvshows"

            Result: "{TVSHOW_DEST_PATH}/Show Name (2025)/Season 01/Show - S01E01 - Title.mkv"

        Args:
            relative_path: Relative path from Sonarr (e.g., "Season 01/filename.mkv")
            server_series_path: Full server path to series folder
            media_type: 'tvshows' or 'anime'
            folders: The lookup of this run, so a long one reads it once
            tvdb_id: Sonarr's id for the series, when the message has it

        Returns:
            Full local filesystem path

        Raises:
            PathTraversalError: If the constructed path escapes the destination directory
        """
        # SECURITY: Validate the relative path from webhook doesn't contain traversal
        if not validate_relative_path(relative_path):
            raise PathTraversalError(
                f"Invalid relative path from webhook: {relative_path}"
            )

        # Get the series folder name from the server path
        series_folder_name = os.path.basename(server_series_path.rstrip('/'))

        # Get the local base destination path for this media type
        dest_base = self.path_service.get_base_destination(media_type)
        if not dest_base:
            raise ValueError(f"Destination path not configured for media type: {media_type}")

        # Normalize path separators for the current OS
        # Sonarr sends paths with forward slashes, but we need OS-appropriate separators
        relative_path_normalized = relative_path.replace('/', os.sep).replace('\\', os.sep)

        # Construct the full local path
        local_path = os.path.join(dest_base, series_folder_name, relative_path_normalized)
        folders = folders or self._title_folders(media_type)
        if folders is not None:
            season, inside, rest = relative_path_normalized.partition(os.sep)
            here = folders.settle(series_folder_name, season if inside else None, tvdb_id)
            local_path = os.path.join(here.dest_path, rest if inside else season)

        # SECURITY: Validate the constructed path stays within the destination base.
        # This is the critical check that prevents directory traversal via crafted
        # relative paths from webhook payloads (e.g., "../../etc/passwd").
        assert_path_within_bounds(local_path, [dest_base])

        return local_path

    def _extract_verification_files(self, notification: Dict) -> List[Dict]:
        """Prefer persisted rename results, then fall back to stored webhook JSON."""
        renamed_files = notification.get('renamed_files')
        if isinstance(renamed_files, list) and renamed_files:
            return renamed_files

        raw_webhook_data = notification.get('raw_webhook_data')
        if raw_webhook_data:
            try:
                parsed = self._parse_rename_data(json.loads(raw_webhook_data), notification.get('media_type', ''))
                return parsed.get('renamed_files', [])
            except (TypeError, ValueError, json.JSONDecodeError) as e:
                logger.warning(f"Failed to parse stored rename webhook JSON for verification: {e}")

        if isinstance(renamed_files, list):
            return renamed_files
        return []

    def _verify_local_rename(self, file_info: Dict, server_series_path: str, media_type: str) -> Dict:
        """Check whether the expected renamed file exists locally."""
        previous_name = file_info.get('previous_name') or os.path.basename(file_info.get('previous_path', ''))
        new_name = file_info.get('new_name') or os.path.basename(file_info.get('new_path', ''))

        def _traversal_failure(msg):
            """Build a failed verification result for path traversal rejections."""
            return {
                'previous_name': previous_name,
                'expected_name': new_name,
                'local_previous_path': None,
                'local_expected_path': None,
                'actual_name': None,
                'actual_path': None,
                'status': 'failed',
                'message': msg,
            }

        local_previous_path = file_info.get('local_previous_path')
        if not local_previous_path and file_info.get('previous_relative_path'):
            try:
                local_previous_path = self._map_to_local_path(
                    file_info['previous_relative_path'],
                    server_series_path,
                    media_type,
                )
            except PathTraversalError as e:
                # SECURITY: Path traversal in verification — record as failed
                return _traversal_failure(f'Path traversal rejected: {e}')

        local_new_path = file_info.get('local_new_path')
        if not local_new_path and file_info.get('new_relative_path'):
            try:
                local_new_path = self._map_to_local_path(
                    file_info['new_relative_path'],
                    server_series_path,
                    media_type,
                )
            except PathTraversalError as e:
                # SECURITY: Path traversal in verification — record as failed
                return _traversal_failure(f'Path traversal rejected: {e}')

        result = {
            'previous_name': previous_name,
            'expected_name': new_name,
            'local_previous_path': local_previous_path,
            'local_expected_path': local_new_path,
            'actual_name': None,
            'actual_path': None,
            'status': 'failed',
            'message': 'Expected renamed file was not found locally',
        }

        if local_new_path and os.path.exists(local_new_path):
            result['actual_name'] = os.path.basename(local_new_path)
            result['actual_path'] = local_new_path
            result['status'] = 'verified'
            result['message'] = 'Expected renamed file exists locally'
            return result

        if local_previous_path and os.path.exists(local_previous_path):
            result['actual_name'] = os.path.basename(local_previous_path)
            result['actual_path'] = local_previous_path
            result['message'] = 'File still exists at the previous path'
            return result

        return result
    
    def _build_result_message(self, series_title: str, success_count: int, failed_count: int) -> str:
        """
        Build a human-readable result message.
        
        Args:
            series_title: Name of the series
            success_count: Number of successfully renamed files
            failed_count: Number of failed renames
        
        Returns:
            Human-readable message
        """
        total = success_count + failed_count
        
        if failed_count == 0 and success_count == 0:
            return f"Nothing of {series_title} that Sonarr renamed is on this disk"
        if failed_count == 0:
            return f"Successfully renamed {success_count} file(s) for {series_title}"
        elif success_count == 0:
            return f"Failed to rename {failed_count} file(s) for {series_title}"
        else:
            return f"Renamed {success_count}/{total} file(s) for {series_title} ({failed_count} failed)"

    def _build_verification_message(self, series_title: str, verified_count: int, failed_count: int) -> str:
        """Build a human-readable verification summary."""
        total = verified_count + failed_count

        if failed_count == 0:
            return f"Verified {verified_count}/{total} renamed file(s) for {series_title}"
        if verified_count == 0:
            return f"Could not verify any renamed files for {series_title}"
        return f"Verified {verified_count}/{total} renamed file(s) for {series_title} ({failed_count} missing)"
