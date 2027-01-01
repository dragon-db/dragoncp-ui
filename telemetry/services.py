#!/usr/bin/env python3
"""
Who a log line or a record comes from.

One list of every part of DragonCP and every outside service it talks to. The
log, the records, the report and the Logs page all take their names from here.
The words are for the admin: an outside service has its own name, an inner part
has the name the screens use.

Two ways to find the service of a line, in this order:

  * the file it was written in (`service_of_path`), because a file belongs to
    one part of the app;
  * for a shared file, which every integration uses, whoever is using it now
    (`telemetry/context.py`).

A new file needs a line in `_FILES`; `tests/test_telemetry.py` fails without it.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent

INTEGRATIONS_GROUP = 'Integrations'


@dataclass(frozen=True)
class Service:
    id: str
    #: What a person reads on the line.
    tag: str
    group: str
    #: One sentence for somebody who does not know the part.
    about: str

    def as_dict(self) -> Dict[str, str]:
        return {'id': self.id, 'tag': self.tag, 'group': self.group, 'about': self.about}


def _integration(service_id: str, name: str, about: str) -> Service:
    return Service(service_id, f'Integration: {name}', INTEGRATIONS_GROUP, about)


_LIST: Tuple[Service, ...] = (
    _integration('sonarr', 'Sonarr', 'Series and anime: what Sonarr answers, and what is asked of it.'),
    _integration('radarr', 'Radarr', 'Films: what Radarr answers, and what is asked of it.'),
    _integration('jellyfin', 'Jellyfin', 'Who is watching, library scans and the play history.'),
    _integration('seerr', 'Seerr', 'Requests and issues.'),
    _integration('prowlarr', 'Prowlarr', 'Searching the indexers.'),
    _integration('qbittorrent', 'qBittorrent', 'Torrents on the remote server.'),
    _integration('sabnzbd', 'SABnzbd', 'Usenet downloads on the remote server.'),
    _integration('discord', 'Discord', 'Messages sent to Discord.'),
    _integration('tmdb', 'TMDB', 'Titles and ids asked from themoviedb.org.'),
    Service('integrations', 'Integrations', INTEGRATIONS_GROUP,
            'What all integrations share: their settings, keys and tests.'),

    Service('remote_login', 'Remote server: Login', 'Remote server',
            'The SSH connection to the remote server.'),
    Service('fast_transfer', 'Remote server: Fast transfer', 'Remote server',
            'The transfer server on the remote server, faster than SSH.'),
    Service('disk_api', 'Remote server: Disk space', 'Remote server',
            'The question how full the remote server is.'),
    Service('remote_space', 'Remote server: Clean-up', 'Remote server',
            'What Sonarr and Radarr hold there, and deleting it.'),

    Service('sync', 'Sync Engine', 'Syncing',
            'Decides what is copied, when, and which old file it replaces.'),
    Service('queue', 'Queue', 'Syncing', 'Whose turn it is, and which folders are busy.'),
    Service('copy', 'Copy', 'Syncing', 'The copy itself: rsync, its speed, pause and retry.'),
    Service('auto_scanner', 'Auto-scanner', 'Syncing',
            'Looks for imports no webhook told us about.'),
    Service('webhooks', 'Webhooks', 'Syncing', 'What Sonarr and Radarr send here.'),

    Service('backup', 'Backup Engine', 'Files', 'Keeping, restoring and deleting old versions.'),
    Service('explore', 'Explore', 'Files', 'Comparing the two servers, plans and Repair.'),
    Service('file_manager', 'File manager', 'Files',
            'Move, rename, delete and upload on the media server.'),
    Service('media_tools', 'Media Tools', 'Files', "Reading and editing a file's tracks."),
    Service('renames', 'Renames', 'Files', 'Episode titles, and renames copied from Sonarr.'),
    Service('titles', 'Titles', 'Files', 'Which show or film a folder is, and the Library tab.'),
    Service('file_history', 'File history', 'Files', 'What happened to every video file.'),
    Service('storage', 'Storage', 'Files', 'How full each disk is.'),
    Service('downloads', 'Downloads', 'Files', 'Leftover downloads on the remote server.'),

    Service('notifications', 'Notifications', 'App', 'Alerts, and which message goes where.'),
    Service('scheduler', 'Scheduler', 'App', 'Work done on a clock.'),
    Service('sign_in', 'Sign-in', 'App', 'Accounts, sign-in and the activity trail.'),
    Service('settings', 'Settings', 'App', 'Where settings are read and saved.'),
    Service('live', 'Live updates', 'App', 'The connection that keeps open pages up to date.'),
    Service('web', 'Web page', 'App', 'Requests from the browser, and errors in it.'),
    Service('database', 'Database', 'App', 'Creating, changing and locking tables.'),
    Service('simulation', 'Simulation', 'App', 'Practice syncs with throwaway files.'),
    Service('app', 'DragonCP', 'App', 'Starting, stopping, health, and the logs themselves.'),
)

SERVICES: Dict[str, Service] = {service.id: service for service in _LIST}

#: No part of its own: the line belongs to whoever is using the file now.
SHARED = None

#: The longest match wins. A folder ends with a slash.
_FILES: Dict[str, Optional[str]] = {
    # The outside services
    'services/connectors/': 'integrations',
    'services/connectors/transport.py': SHARED,
    'services/connectors/base.py': SHARED,
    'services/connectors/dispatch.py': 'notifications',
    'services/connectors/events.py': 'notifications',
    'services/connectors/routing.py': 'notifications',
    'services/connectors/adapters/_arr.py': SHARED,
    'services/connectors/adapters/discord.py': 'discord',
    'services/connectors/adapters/jellyfin.py': 'jellyfin',
    'services/connectors/adapters/prowlarr.py': 'prowlarr',
    'services/connectors/adapters/qbittorrent.py': 'qbittorrent',
    'services/connectors/adapters/radarr.py': 'radarr',
    'services/connectors/adapters/sabnzbd.py': 'sabnzbd',
    'services/connectors/adapters/seerr.py': 'seerr',
    'services/connectors/adapters/sonarr.py': 'sonarr',
    'models/connector.py': 'integrations',
    'routes/connectors.py': 'integrations',
    'services/jellyfin/': 'jellyfin',
    'routes/jellyfin.py': 'jellyfin',
    'services/seerr/': 'seerr',
    'routes/seerr.py': 'seerr',
    'services/prowlarr/': 'prowlarr',
    'routes/prowlarr.py': 'prowlarr',
    'services/renames/tmdb.py': 'tmdb',
    'routes/qbittorrent.py': 'qbittorrent',
    'services/downloads/qbittorrent_page.py': 'qbittorrent',
    'services/downloads/trackers.py': 'qbittorrent',
    'routes/sabnzbd.py': 'sabnzbd',
    'services/downloads/sabnzbd_page.py': 'sabnzbd',
    # The remote server
    'ssh.py': 'remote_login',
    'services/remote_session.py': 'remote_login',
    'services/remote_daemon/': 'fast_transfer',
    'routes/remote_daemon.py': 'fast_transfer',
    'services/remote_space/': 'remote_space',
    'models/remote_space.py': 'remote_space',
    'routes/remote_space.py': 'remote_space',
    # Syncing
    'services/sync_engine/': 'sync',
    'models/sync_run.py': 'sync',
    'routes/sync_engine.py': 'sync',
    'services/queue_manager.py': 'queue',
    'services/transfer_coordinator.py': 'queue',
    'services/transfer_service.py': 'copy',
    'services/transfer_records.py': 'copy',
    'services/transfer_resume.py': 'copy',
    'models/telemetry.py': 'app',
    'models/transfer.py': 'copy',
    'routes/transfers.py': 'copy',
    'services/auto_scanner.py': 'auto_scanner',
    'services/webhook_service.py': 'webhooks',
    'models/webhook.py': 'webhooks',
    'routes/webhooks.py': 'webhooks',
    'webhook_auth.py': 'webhooks',
    # Files
    'services/backup_engine/': 'backup',
    'services/backups/': 'backup',
    'models/backup_capture.py': 'backup',
    'models/backup_run.py': 'backup',
    'routes/backups.py': 'backup',
    'services/explore/': 'explore',
    'services/title_folders.py': 'explore',
    'routes/explore.py': 'explore',
    'services/local_files/': 'file_manager',
    'models/local_files.py': 'file_manager',
    'routes/local_files.py': 'file_manager',
    'services/media_tools/': 'media_tools',
    'routes/media_tools.py': 'media_tools',
    'services/renames/': 'renames',
    'services/rename_service.py': 'renames',
    'models/title_store.py': 'renames',
    'routes/renames.py': 'renames',
    'services/media_index.py': 'titles',
    'services/media_titles.py': 'titles',
    'services/library_compare.py': 'titles',
    'services/local_library.py': 'titles',
    'services/edited_ledger.py': 'titles',
    'models/media_title.py': 'titles',
    'routes/media_library.py': 'titles',
    'routes/media_titles.py': 'titles',
    'services/media_files/': 'file_history',
    'models/media_file.py': 'file_history',
    'routes/media_files.py': 'file_history',
    'services/storage/': 'storage',
    'models/storage.py': 'storage',
    'routes/storage.py': 'storage',
    'services/downloads/': 'downloads',
    'models/downloads.py': 'downloads',
    'routes/downloads.py': 'downloads',
    # The app itself
    'services/alert_service.py': 'notifications',
    'services/notification_service.py': 'notifications',
    'models/alert.py': 'notifications',
    'services/scheduler.py': 'scheduler',
    'auth.py': 'sign_in',
    'login_guard.py': 'sign_in',
    'client_address.py': 'sign_in',
    'actor.py': 'sign_in',
    'activity_log.py': 'sign_in',
    'models/activity.py': 'sign_in',
    'models/admin_account.py': 'sign_in',
    'routes/auth.py': 'sign_in',
    'routes/activity.py': 'sign_in',
    'config.py': 'settings',
    'env_file.py': 'settings',
    'env_flags.py': 'settings',
    'settings_registry.py': 'settings',
    'services/settings_service.py': 'settings',
    'models/settings.py': 'settings',
    'websocket.py': 'live',
    'frontend_serving.py': 'web',
    'security_headers.py': 'web',
    'models/database.py': 'database',
    'services/simulation_service.py': 'simulation',
    'routes/simulation.py': 'simulation',
    'app.py': 'app',
    'start.py': 'app',
    'logging_setup.py': 'app',
    'routes/logs.py': 'app',
    'routes/debug.py': 'app',
    'telemetry/': 'app',
    # Helpers any part may call
    'security.py': SHARED,
    'timeutil.py': SHARED,
    'services/path_service.py': SHARED,
    'services/records.py': SHARED,
    'services/sizes.py': SHARED,
}

#: Loggers of libraries, by the start of their name.
_LIBRARIES: Dict[str, Optional[str]] = {
    'paramiko': 'remote_login',
    'engineio': 'live',
    'socketio': 'live',
    'werkzeug': 'web',
    'flask': 'web',
    'gunicorn': 'web',
    'urllib3': SHARED,
    'requests': SHARED,
    'py.warnings': 'app',
}

_own: Dict[str, str] = {}


def get(service_id: Optional[str]) -> Service:
    """The service with this id. An unknown id is the app itself, never an error."""
    return SERVICES.get(service_id or '', SERVICES['app'])


def knows_file(relative_path: str) -> bool:
    """Whether a file of this project has a place in the list."""
    return _match(relative_path) is not None


def _match(relative_path: str) -> Optional[str]:
    if relative_path in _FILES:
        return relative_path
    folders = [key for key in _FILES if key.endswith('/') and relative_path.startswith(key)]
    return max(folders, key=len) if folders else None


def own_path(path: str) -> str:
    """A source file's path inside this project. Empty for a library's file."""
    if path not in _own:
        try:
            relative = Path(path).resolve().relative_to(PROJECT_ROOT).as_posix()
        except (ValueError, OSError):
            relative = ''
        _own[path] = '' if relative.startswith('venv/') else relative
    return _own[path]


def service_of_path(path: str) -> Optional[str]:
    """The service a source file belongs to, or None when it is shared or not ours."""
    key = _match(own_path(path))
    return _FILES[key] if key else None


def service_of_logger(name: str) -> Optional[str]:
    """The service of a library's logger, or None."""
    for start, service_id in _LIBRARIES.items():
        if name == start or name.startswith(start + '.'):
            return service_id
    return None


def as_list() -> List[Dict[str, str]]:
    return [service.as_dict() for service in _LIST]
