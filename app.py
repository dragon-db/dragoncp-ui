#!/usr/bin/env python3
"""
DragonCP Web UI - Flask application initialization
Refactored version with modular architecture
"""

import importlib.util
import logging
import os
import sys
import time
from typing import Any, cast

from flask import Flask, request, jsonify, session, g
from flask_socketio import SocketIO

from logging_setup import configure_logging, get_log_file_path
from frontend_serving import serve_frontend
import timeutil

# Import configuration and managers
from config import DragonCPConfig
from services.remote_session import RemoteSession
from websocket import (
    register_websocket_handlers,
    set_settings_service as set_websocket_settings_service,
    start_cleanup_thread,
    websocket_connections,
)
from auth import require_auth, set_account_store, get_auth_config
import login_guard
import activity_log
from activity_log import record

# Import models
from models import DatabaseManager, AdminAccount, Activity
from models.webhook import RenameNotification

from env_flags import env_flag, test_mode_enabled

# Import services
from services import TransferCoordinator
from services.rename_service import RenameService
from services.simulation_service import SimulationService
from services.explore.service import ExploreService
from services.explore.store import ExploreStore
from services.renames.service import RenamesService
from models.title_store import TitleStore
from models.media_title import MediaTitleStore
from routes.renames import init_renames_routes, renames_bp
from routes.media_library import init_media_library_routes, media_library_bp
from routes.jellyfin import init_jellyfin_routes, jellyfin_bp
from routes.seerr import init_seerr_routes, seerr_bp
from routes.prowlarr import init_prowlarr_routes, prowlarr_bp
from routes.remote_space import init_remote_space_routes, remote_space_bp
from routes.local_files import init_local_files_routes, local_files_bp
from routes.downloads import downloads_bp, init_downloads_routes
from routes.sabnzbd import init_sabnzbd_routes, sabnzbd_bp
from routes.qbittorrent import init_qbittorrent_routes, qbittorrent_bp
from routes.storage import init_storage_routes, storage_bp
from routes.media_tools import init_media_tools_routes, init_track_edit_routes, media_tools_bp
from routes.media_titles import init_media_titles_routes, media_titles_bp
from routes.media_files import init_media_files_routes, media_files_bp
from services.jellyfin import JellyfinService, LibraryRefresher, PlaybackGuard
from services.jellyfin import refresh as jellyfin_refresh_registry
from services.seerr import SeerrService
from services.prowlarr import ProwlarrService
from services.remote_space import RemoteSpace
from services.local_files import LocalFiles
from services.downloads import Downloads
from services.downloads.sabnzbd_page import SabnzbdPage
from services.downloads.qbittorrent_page import QbittorrentPage
from services.storage import StorageMonitor
from services.media_tools import MediaToolsService
from services.media_tools.track_edits import TrackEditService
from services.media_tools.service import LIBRARIES as MEDIA_TOOL_LIBRARIES
from services import edited_ledger
from services.edited_ledger import EditedLedger
from services.media_titles import MediaTitlesService
from services.media_files import configure as configure_media_files
from services.media_files.service import MediaFilesService
from services.connectors import configure as configure_connectors
from models.connector import ConnectorStore
from models.remote_space import RemoteSpaceStore
from models.local_files import LocalFilesStore
from models.downloads import DownloadsStore
from models.storage import StorageStore

# Import routes
from routes import (
    auth_bp, media_bp, transfers_bp, backups_bp, webhooks_bp, debug_bp, logs_bp,
    simulation_bp,
    init_media_routes, init_transfer_routes, init_backup_routes,
    explore_bp, init_explore_routes,
    activity_bp, init_activity_routes,
    remote_daemon_bp, init_remote_daemon_routes,
    connectors_bp, init_connector_routes,
    sync_engine_bp, init_sync_engine_routes,
    init_webhook_routes, init_debug_routes, init_simulation_routes
)


# ===== EARLY CONFIG LOADING =====

def _load_env_file_early() -> dict:
    """
    Load configuration from dragoncp_env.env or .env file early
    (before DragonCPConfig is instantiated) for Flask/SocketIO setup.
    """
    config = {}
    script_dir = os.path.dirname(os.path.abspath(__file__))
    
    env_files = [
        os.path.join(script_dir, 'dragoncp_env.env'),
        os.path.join(script_dir, '.env'),
    ]
    
    for env_file in env_files:
        if os.path.exists(env_file):
            try:
                with open(env_file, 'r') as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith('#') and '=' in line:
                            key, value = line.split('=', 1)
                            config[key.strip()] = value.strip().strip('"').strip("'")
                break
            except Exception as e:
                print(f"⚠️  Error loading early config from {env_file}: {e}")
    
    return config


# Load early config for Flask/SocketIO setup
_early_config = _load_env_file_early()

# Expose early env-file values to process env before logging setup
for _config_key, _config_value in _early_config.items():
    os.environ.setdefault(_config_key, _config_value)

configure_logging()
LOG_FILE_PATH = get_log_file_path()
logger = logging.getLogger("dragoncp.app")

_early_secret_key = _early_config.get('SECRET_KEY') or os.environ.get('SECRET_KEY')
if not _early_secret_key:
    raise RuntimeError(
        "Missing SECRET_KEY. Set SECRET_KEY in dragoncp_env.env, .env, or environment."
    )


def get_cors_origins():
    """Get CORS allowed origins from config file"""
    cors_origins = _early_config.get('CORS_ORIGINS', '*')
    if cors_origins == '*':
        return '*'
    # Parse comma-separated origins
    origins = [origin.strip() for origin in cors_origins.split(',') if origin.strip()]
    return origins if origins else '*'


# No local env_flag here. Every key in the env file is pushed into os.environ by
# the loop above before any flag is read, so a _early_config fallback would be
# unreachable - and a second parser is exactly the divergence that let
# TEST_MODE=true mean two different things. env_flags.env_flag is the reader.


def _socketio_verbose_logging_enabled() -> bool:
    return env_flag('SOCKETIO_VERBOSE_LOGGING', default=False) or env_flag('TEST_MODE', default=False) or env_flag('FLASK_DEBUG', default=False)


def _is_simple_websocket_available() -> bool:
    return importlib.util.find_spec('simple_websocket') is not None


# Redaction and the constant/variable boundary both live in
# `settings_registry.py` now, so there is one definition of "sensitive" rather
# than a marker list here and a different judgement in each route.


# Initialize Flask without its implicit `/static` route. The production browser
# app is the Vite build under frontend/dist; the retired client happened to use
# a directory named static and must not remain reachable by accident.
app = Flask(__name__, static_folder=None)
# Every jsonify response and every Socket.IO packet goes out with its times
# zone-marked; see timeutil.normalise_payload.
timeutil.install_json_boundary(app)
app.config['SECRET_KEY'] = _early_secret_key
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB max file size
app.config['LOG_FILE_PATH'] = str(get_log_file_path())
app.logger.handlers.clear()
app.logger.propagate = True

# Get CORS origins
cors_origins = get_cors_origins()
logger.info("CORS allowed origins: %s", cors_origins)

SOCKETIO_ASYNC_MODE = 'threading'
SOCKETIO_PING_INTERVAL_SECONDS = 25
SOCKETIO_PING_TIMEOUT_SECONDS = 60
SOCKETIO_VERBOSE_LOGGING = _socketio_verbose_logging_enabled()
SOCKETIO_WEBSOCKET_TRANSPORT_READY = _is_simple_websocket_available()
TEST_MODE_ENABLED = env_flag('TEST_MODE', default=False)
FLASK_DEBUG_ENABLED = env_flag('FLASK_DEBUG', default=False)

# Initialize SocketIO with CORS configuration
socketio = SocketIO(
    app, 
    async_mode=SOCKETIO_ASYNC_MODE,
    json=timeutil.SocketJSON,
    cors_allowed_origins=cors_origins,
    ping_timeout=SOCKETIO_PING_TIMEOUT_SECONDS,
    ping_interval=SOCKETIO_PING_INTERVAL_SECONDS,
    logger=SOCKETIO_VERBOSE_LOGGING,
    engineio_logger=SOCKETIO_VERBOSE_LOGGING,
)

socketio_runtime_info = {
    'async_mode': SOCKETIO_ASYNC_MODE,
    'ping_interval_seconds': SOCKETIO_PING_INTERVAL_SECONDS,
    'ping_timeout_seconds': SOCKETIO_PING_TIMEOUT_SECONDS,
    'verbose_logging': SOCKETIO_VERBOSE_LOGGING,
    'websocket_transport_ready': SOCKETIO_WEBSOCKET_TRANSPORT_READY,
    'test_mode': TEST_MODE_ENABLED,
    'flask_debug': FLASK_DEBUG_ENABLED,
    'entrypoint': os.path.basename(sys.argv[0]) if sys.argv else 'unknown',
    'recommended_prod_server': 'gunicorn --config deploy/gunicorn.conf.py app:app',
}

logger.info(
    'Socket.IO runtime initialized: async_mode=%s, websocket_transport_ready=%s, ping_interval=%ss, ping_timeout=%ss, verbose_logging=%s',
    socketio_runtime_info['async_mode'],
    socketio_runtime_info['websocket_transport_ready'],
    socketio_runtime_info['ping_interval_seconds'],
    socketio_runtime_info['ping_timeout_seconds'],
    socketio_runtime_info['verbose_logging'],
)

logger.info(
    'Runtime profile initialized: entrypoint=%s, test_mode=%s, flask_debug=%s, socketio_verbose_logging=%s',
    socketio_runtime_info['entrypoint'],
    socketio_runtime_info['test_mode'],
    socketio_runtime_info['flask_debug'],
    socketio_runtime_info['verbose_logging'],
)

if TEST_MODE_ENABLED or FLASK_DEBUG_ENABLED:
    logger.warning(
        'Runtime is using development/test flags: test_mode=%s, flask_debug=%s',
        TEST_MODE_ENABLED,
        FLASK_DEBUG_ENABLED,
    )
else:
    logger.info('Runtime is using production-safe flags: test_mode=False, flask_debug=False')

if SOCKETIO_ASYNC_MODE == 'threading' and not SOCKETIO_WEBSOCKET_TRANSPORT_READY:
    logger.warning(
        'simple-websocket is not installed. Socket.IO will fall back to polling and websocket upgrades may fail until the dependency is installed.'
    )

# Initialize global objects
config = DragonCPConfig()
ssh_manager = None
db_manager = DatabaseManager()
transfer_coordinator = TransferCoordinator(config, db_manager, socketio)

# The master media table: every video file on the media server and what
# happened to it. Registered before anything that changes a file can run, so
# the sync, Explore, Edit tracks, renames and Restore all record into it. The
# Index button reads only the local disks and waits while a transfer copies.
media_files_service = MediaFilesService(
    db_manager, config, should_pause=transfer_coordinator.transfers_copying)
configure_media_files(media_files_service)

# Who is allowed to sign in. Accounts live in the database and are maintained
# from the server with scripts/manage_admins.py; the credentials in the
# environment file stay as a fallback for as long as no account there can sign
# in. Wiring the store into the auth layer is what switches the application from
# a single environment-file operator to named administrators.
admin_accounts = AdminAccount(db_manager)
set_account_store(admin_accounts)

# The record of who did what. Wiring the store here is what switches recording
# on; without it every call to activity_log.record() is a no-op, which is what
# keeps tests and any database-less context working.
activity_model = Activity(db_manager)
activity_log.set_store(activity_model)
init_activity_routes(activity_model)

try:
    _auth_config = get_auth_config()
    login_guard.configure(
        max_attempts=_auth_config['login_max_attempts'],
        window_seconds=_auth_config['login_window_minutes'] * 60,
        lockout_seconds=_auth_config['login_lockout_minutes'] * 60,
    )
except Exception as error:  # noqa: BLE001 - fall back to the built-in limits
    logger.warning('Could not read sign-in throttle settings (%s); using defaults.', error)

if admin_accounts.count_enabled() == 0:
    logger.warning(
        'No administrator accounts exist in the database. Sign-in is using the '
        'fallback credentials from the environment file. Create real accounts '
        'with: venv/bin/python scripts/manage_admins.py add <username>'
    )
else:
    logger.info(
        '%d administrator account(s) enabled.', admin_accounts.count_enabled()
    )

# Settings read across both stores — the env file for what an installation is
# built with, the database for what an operator changes while running it. The
# coordinator owns it so every background service reads through the same one.
settings_service = transfer_coordinator.settings_service

# Copy any database-eligible values still sitting in the env file into the
# database, once. Without this, moving a setting across the boundary would
# change behaviour on the way over: the env value keeps working as a fallback
# until something is saved, then silently stops being the source of truth.
#
# A failure here must not stop the process starting. This runs at import time,
# so a locked or briefly unavailable database would otherwise take the whole
# application down over a one-off convenience — and the resolver already falls
# back to the env file for any key with no row, which is exactly what adoption
# would have written.
try:
    _adopted = settings_service.adopt_env_defaults()
except Exception as error:  # noqa: BLE001 - startup must survive this
    logger.warning(
        'Could not adopt environment defaults into app settings (%s). '
        'Startup continues; database-backed settings fall back to the env file '
        'until this succeeds on a later start.', error,
    )
else:
    if _adopted:
        logger.info(
            'Adopted %d setting(s) from the environment file into app settings: %s',
            len(_adopted), ', '.join(_adopted),
        )

# Initialize rename service
rename_model = RenameNotification(db_manager)
rename_service = RenameService(config, rename_model, socketio, transfer_coordinator.notification_service)

# The websocket cleanup thread enforces the idle timeout and has no request
# context, so it needs the settings service directly.
set_websocket_settings_service(settings_service)

# Register WebSocket handlers (with auth support)
register_websocket_handlers(socketio)
start_cleanup_thread(socketio)

# Initialize route dependencies
init_media_routes(config, ssh_manager, transfer_coordinator)
init_transfer_routes(config, transfer_coordinator)
init_backup_routes(transfer_coordinator)
init_webhook_routes(config, transfer_coordinator, rename_service)
init_debug_routes(config, ssh_manager, db_manager, transfer_coordinator, websocket_connections, socketio_runtime_info)

# Simulations run the real transfer pipeline against throwaway local files.
# Anything a previous process left behind is cleared before serving.
simulation_service = SimulationService(config, transfer_coordinator, socketio)
simulation_service.purge_leftovers()
init_simulation_routes(simulation_service)

# Explore compares the remote library against the local one and turns the
# difference into a reviewable plan. It holds its own pointer to the browse
# session because that session is rebuilt on every connect.
explore_service = ExploreService(config, db_manager, transfer_coordinator, ssh_manager)
init_explore_routes(explore_service)

# Renames from Explore: episodes still named TBA get their real titles, here and
# in Sonarr's copy. Local only, like Repair, so it works with SSH down. The
# title check is one more scheduler job.
renames_service = RenamesService(
    config, db_manager, rename_model, TitleStore(db_manager),
    active_transfers=transfer_coordinator.get_active_transfers,
    media_titles=MediaTitleStore(db_manager), socketio=socketio,
    notification_service=transfer_coordinator.notification_service,
    alerts=transfer_coordinator.alerts)
init_renames_routes(renames_service)
rename_service.renames = renames_service
transfer_coordinator.scheduler.register(renames_service.scheduler_job())


def _session_changed(manager):
    """The browse session was opened, reopened or closed: every holder gets it."""
    global ssh_manager
    ssh_manager = manager
    init_media_routes(config, ssh_manager, transfer_coordinator)
    explore_service.set_ssh_manager(ssh_manager)
    init_debug_routes(config, ssh_manager, db_manager, transfer_coordinator,
                      websocket_connections, socketio_runtime_info)


# Every way of opening the browse session goes through this, so the rules that
# keep the remote server from banning this address hold for all of them.
remote_session = RemoteSession(config, settings=transfer_coordinator.settings_service,
                               on_change=_session_changed)
explore_service.set_session(remote_session)

# Media tools (TASK-029 ground work): which of MKVToolNix, ffprobe and MediaInfo
# each server has, and whether they read the library. Read only on both; the
# remote server is read through the same browse session, never a new login of
# its own.
media_tools_service = MediaToolsService(config, remote_session)
init_media_tools_routes(media_tools_service)
# The Backup Engine reads a kept file with the same tools, to compare it with
# the file the library holds now.
transfer_coordinator.backup_engine.media_tools = media_tools_service

# Track edits from Explore: tidy track names, remove subtitle tracks. The one
# writing part of the media tools, on the media server only. A rewritten file's
# original is kept in Backups; while a job runs the title's folder is held in
# the transfer queue. Explore reads its record so an edited file is not an
# "Upgrade".
track_edit_service = TrackEditService(config, db_manager, media_tools_service,
                                      coordinator=transfer_coordinator)
track_edit_service.purge_work_dir()
track_edit_service.recover_interrupted_jobs()
init_track_edit_routes(track_edit_service)
explore_service.set_edit_ledger(track_edit_service.edited_sizes)
# The same record for everything else that compares by size: the Library tab
# and the safety check's report read an edited file as the file it was made
# from (services/edited_ledger.py).
edited_ledger.configure(EditedLedger(
    track_edit_service.ledger_rows,
    lambda: {library: (config.get(key) or '').strip()
             for library, _label, key, _remote in MEDIA_TOOL_LIBRARIES}))

# The title table: every show and film folder on the media server, with its
# TMDB id. A scan reads Sonarr's and Radarr's title lists (one request each),
# lists the library folders (no file is opened) and asks TMDB about the ones it
# cannot name. No SSH, no walk of the remote server.
media_titles_service = MediaTitlesService(db_manager, config,
                                          media_index=transfer_coordinator.media_index)
init_media_titles_routes(media_titles_service)
init_media_files_routes(media_files_service)

# The transfer server on the remote host — the fast route past SSH's own speed
# limit. The coordinator owns it so the Settings panel and the transfers share
# ONE instance: it caches the health answer and holds the lock that keeps an
# idle shutdown from racing a starting transfer, and neither works with two.
init_remote_daemon_routes(transfer_coordinator.remote_daemon)

# The connector layer — one way to talk to an outside service. Configured
# before anything can announce something, because `notify()` is a no-op until
# it is, and a startup that announced into nowhere would be silent in exactly
# the situation the operator most wants to hear about.
connector_store = ConnectorStore(db_manager)
connector_service = configure_connectors(connector_store)
init_connector_routes(connector_service, connector_store)

# Jellyfin: what is playing, and a record of every play (TASK-030). One more
# scheduler job, off until "Record plays" is switched on in its Connection tab.
jellyfin_service = JellyfinService(db_manager, secret=app.config['SECRET_KEY'])
# And, from 2.4.5, a library scan when a sync has put files in that library.
jellyfin_refresh = LibraryRefresher(jellyfin_service.adapter, config.get_destination_paths)
transfer_coordinator.sync_engine.jellyfin_refresh = jellyfin_refresh
# And who is watching: a sync does not replace a file someone is playing.
playback_guard = PlaybackGuard(jellyfin_service.adapter, config.get_destination_paths)
transfer_coordinator.sync_engine.playback_guard = playback_guard
# The Backup Engine asks the same two: it moves no file someone is watching,
# and it has Jellyfin read a library again after it put a file there.
transfer_coordinator.backup_engine.playback_guard = playback_guard
transfer_coordinator.backup_engine.jellyfin_refresh = jellyfin_refresh
# Uploads and track edits reach the same one, so a sync and an upload into one
# library within a few seconds still ask for a single scan.
jellyfin_refresh_registry.configure(jellyfin_refresh)
init_jellyfin_routes(jellyfin_service, jellyfin_refresh)
transfer_coordinator.scheduler.register(jellyfin_service.scheduler_job())

# Seerr: requests, where approved ones have got to, and issues (TASK-030). Its
# job only runs with "Check every 5 minutes" on; its webhook needs a password.
# Jellyfin's adapter is lent for episode counts on half-finished series.
seerr_service = SeerrService(db_manager, jellyfin=jellyfin_service.adapter, socketio=socketio)
init_seerr_routes(seerr_service)
transfer_coordinator.scheduler.register(seerr_service.scheduler_job())

# Prowlarr: search every indexer from a phone, and see which are healthy. It
# runs nothing on a schedule; every search is one the operator started.
prowlarr_service = ProwlarrService()
init_prowlarr_routes(prowlarr_service)

# The storage monitor (2.4.0): every disk read every 15 minutes, the remote
# server through its disk API and over the browse session when that is down.
# It announces a disk at 90% and 95%, and reminds at the set times.
storage_monitor = StorageMonitor(config, settings_service, StorageStore(db_manager),
                                 session=remote_session, alerts=transfer_coordinator.alerts,
                                 socketio=socketio)
storage_monitor.scheduler = transfer_coordinator.scheduler
init_storage_routes(storage_monitor)
transfer_coordinator.scheduler.register(storage_monitor.scheduler_job())

# Remote space (2.4.0): what Sonarr and Radarr hold on the remote server, what
# is safe to remove, and the delete an admin runs from it. Nothing here runs on
# a schedule and nothing is deleted without a review and the admin's password.
# A run a restart cut short is closed here and never picked up again.
remote_space = RemoteSpace(config, transfer_coordinator.media_index,
                           RemoteSpaceStore(db_manager), session=remote_session,
                           monitor=storage_monitor, media_files=media_files_service.store,
                           renames=renames_service, socketio=socketio)
remote_space.recover()
init_remote_space_routes(remote_space)

# The file manager (2.4.3): rename, move, merge, make and delete inside the
# library folders on the media server. Local only, so it works with SSH down.
# Nothing runs on a schedule; every run is one an admin reviewed, and a delete
# needs their password again. A run a restart cut short is closed here and
# never picked up again.
local_files = LocalFiles(config, LocalFilesStore(db_manager),
                         coordinator=transfer_coordinator,
                         media_titles=MediaTitleStore(db_manager), socketio=socketio,
                         backups=transfer_coordinator.backup_engine,
                         snapshots=ExploreStore(db_manager))
local_files.recover()
init_local_files_routes(local_files)

# Leftover downloads (2.4.1): what qBittorrent, SABnzbd and their folders hold
# on the remote server that no library file uses. Every 15 minutes it asks the
# two clients whether they are well; every six hours it measures the remote
# folders in one command over the browse session. It removes nothing by
# itself: a remove run needs a review and the admin's password, and shares
# Remote space's one-run-at-a-time lock.
downloads_service = Downloads(config, DownloadsStore(db_manager), remote_space.store,
                              index=transfer_coordinator.media_index, session=remote_session,
                              monitor=storage_monitor, alerts=transfer_coordinator.alerts,
                              settings=settings_service, socketio=socketio,
                              lock=remote_space._lock)
downloads_service.scheduler = transfer_coordinator.scheduler
downloads_service.on_measured = lambda: setattr(remote_space, '_list', None)
remote_space.downloads = downloads_service
storage_monitor.freeable = downloads_service.reminder_hint
storage_monitor.breakdown = downloads_service.breakdown
init_downloads_routes(downloads_service)
# SABnzbd's own page (2.4.4): its queue, history, orphaned jobs and warnings.
init_sabnzbd_routes(SabnzbdPage(downloads_service))
transfer_coordinator.scheduler.register(downloads_service.scheduler_job())

# Background work starts only now, with the connector layer up: the sync
# engine's restart recovery and the completion watchers for transfers that
# survived a restart can both announce what they find, and before this point
# those announcements would go nowhere.
transfer_coordinator.start_background()

# The pipeline view, the Notifications tab and the scheduler's jobs.
init_sync_engine_routes(transfer_coordinator)

# The library and history views read through the same index the scheduler uses,
# so what the page shows and what the gate decides can never drift apart.
init_media_library_routes(transfer_coordinator.media_index,
                          scanner=transfer_coordinator.auto_scanner)

# Register route blueprints
app.register_blueprint(auth_bp, url_prefix='/api')
app.register_blueprint(media_bp, url_prefix='/api')
app.register_blueprint(transfers_bp, url_prefix='/api')
app.register_blueprint(backups_bp, url_prefix='/api')
app.register_blueprint(webhooks_bp, url_prefix='/api')
app.register_blueprint(debug_bp, url_prefix='/api')
app.register_blueprint(logs_bp, url_prefix='/api')
app.register_blueprint(simulation_bp, url_prefix='/api')
app.register_blueprint(explore_bp, url_prefix='/api')
app.register_blueprint(renames_bp, url_prefix='/api')
app.register_blueprint(activity_bp, url_prefix='/api')
app.register_blueprint(remote_daemon_bp, url_prefix='/api')
app.register_blueprint(media_library_bp, url_prefix='/api')
app.register_blueprint(connectors_bp, url_prefix='/api')
app.register_blueprint(sync_engine_bp, url_prefix='/api')
app.register_blueprint(jellyfin_bp, url_prefix='/api')
app.register_blueprint(seerr_bp, url_prefix='/api')
app.register_blueprint(prowlarr_bp, url_prefix='/api')
app.register_blueprint(storage_bp, url_prefix='/api')
app.register_blueprint(remote_space_bp, url_prefix='/api')
app.register_blueprint(local_files_bp, url_prefix='/api')
app.register_blueprint(downloads_bp, url_prefix='/api')
app.register_blueprint(sabnzbd_bp, url_prefix='/api')
# qBittorrent's own page (2.4.4): its torrents, and stop, start, reannounce, delete.
init_qbittorrent_routes(QbittorrentPage(downloads_service))
app.register_blueprint(qbittorrent_bp, url_prefix='/api')
app.register_blueprint(media_tools_bp, url_prefix='/api')
app.register_blueprint(media_titles_bp, url_prefix='/api')
app.register_blueprint(media_files_bp, url_prefix='/api')

logger.info('Backend logging file: %s', LOG_FILE_PATH)


# ===== CORS HEADERS FOR PREFLIGHT =====

@app.before_request
def start_request_timer():
    """Track request latency for backend request logging."""
    g.request_started_at = time.perf_counter()

@app.after_request
def after_request(response):
    """Add CORS headers to all responses"""
    origin = request.headers.get('Origin')
    
    if cors_origins == '*':
        response.headers['Access-Control-Allow-Origin'] = '*'
    elif origin and (origin in cors_origins):
        response.headers['Access-Control-Allow-Origin'] = origin
        response.headers['Access-Control-Allow-Credentials'] = 'true'
        # When echoing a specific origin, make cache behavior origin-aware.
        vary_values = [v.strip() for v in response.headers.get('Vary', '').split(',') if v.strip()]
        if 'Origin' not in vary_values:
            vary_values.append('Origin')
            response.headers['Vary'] = ', '.join(vary_values)
    
    response.headers['Access-Control-Allow-Headers'] = 'Content-Type, Authorization'
    response.headers['Access-Control-Allow-Methods'] = 'GET, POST, PUT, DELETE, OPTIONS'

    if not request.path.startswith('/assets/'):
        request_started_at = getattr(g, 'request_started_at', None)
        elapsed_ms = -1
        if request_started_at is not None:
            elapsed_ms = int((time.perf_counter() - request_started_at) * 1000)
        if not request.path.startswith('/api/logs'):
            logging.getLogger('dragoncp.http').info(
                '%s %s -> %s (%sms)',
                request.method,
                request.path,
                response.status_code,
                elapsed_ms,
            )
    
    return response


# ===== SIMPLE ROUTES (non-blueprint) =====

@app.route('/', defaults={'frontend_path': ''})
@app.route('/<path:frontend_path>')
def frontend_app(frontend_path):
    """Serve the built React SPA and fall client-side routes back to index.html."""
    return serve_frontend(frontend_path)


@app.route('/api/time-rule')
def api_time_rule():
    """How every time is shown: zone and patterns. No sign-in needed.

    The served page already carries this rule inline (frontend_serving); this
    endpoint is for a page that something else served, the Vite dev server or
    the Docker frontend image, which asks before it draws anything.
    """
    response = jsonify({'status': 'success', 'time_rule': timeutil.display_rule()})
    response.cache_control.no_cache = True
    return response


@app.route('/api/config', methods=['GET', 'POST'])
@require_auth
def api_config():
    """
    Settings, on both sides of the boundary.

    GET returns every setting grouped, with `store` and `editable` on each, so
    the UI can show the environment-file half read-only and say where it comes
    from rather than offering a field that silently does nothing.

    POST writes only the database-backed half. Environment keys are refused BY
    NAME — the previous version accepted anything, wrote it to a per-browser
    session, and reported success for settings no background thread would ever
    read.
    """
    if request.method == 'GET':
        return jsonify({"status": "success", **settings_service.describe()})

    data = request.json or {}
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Invalid configuration payload"}), 400

    saved, refused, errors = settings_service.set_many(data)
    if errors:
        return jsonify({"status": "error", "message": "; ".join(errors)}), 400

    if saved:
        record('settings.update',
               f"Changed settings: {', '.join(sorted(saved))}",
               target_type='setting', detail={'keys': sorted(saved)})

    message = f"Saved {len(saved)} setting(s)" if saved else "Nothing to save"
    if refused:
        message += (
            f". {len(refused)} setting(s) come from the environment file and were "
            f"not changed: {', '.join(sorted(refused))}"
        )
    return jsonify({
        "status": "success",
        "message": message,
        "saved": sorted(saved),
        "refused": sorted(refused),
        **settings_service.describe(),
    })


@app.route('/api/connect', methods=['POST'])
@require_auth
def api_connect():
    """Connect to the remote server with the given login - Protected"""
    raw_data = request.get_json(silent=True)
    if raw_data is None:
        data: dict[str, Any] = {}
    elif not isinstance(raw_data, dict):
        return jsonify({"status": "error", "message": "Invalid JSON payload; expected an object"}), 400
    else:
        data = cast(dict[str, Any], raw_data)
    host = str(data.get('host') or '')
    username = str(data.get('username') or '')
    if not host or not username:
        return jsonify({"status": "error", "message": "Host and username are required"})

    ok, message = remote_session.connect(credentials={
        'host': host, 'username': username,
        'password': str(data.get('password') or ''),
        'key_path': str(data.get('key_path') or ''),
    })
    if ok:
        session['ssh_connected'] = True
        record('ssh.connect', f"Connected to the remote server at {host}",
               target_type='connection', target_label=host)
        return jsonify({"status": "success", "message": "Connected successfully"})
    return jsonify({"status": "error", "message": message})


@app.route('/api/disconnect', methods=['POST'])
@require_auth
def api_disconnect():
    """Disconnect from the remote server - Protected"""
    if remote_session.manager is not None:
        record('ssh.disconnect', 'Disconnected from the remote server',
               target_type='connection')
    remote_session.disconnect()
    session['ssh_connected'] = False
    return jsonify({"status": "success", "message": "Disconnected"})


@app.route('/api/auto-connect')
@require_auth
def api_auto_connect():
    """Connect now with the saved login (Settings → Connect) - Protected"""
    if not config.get("REMOTE_IP") or not config.get("REMOTE_USER"):
        return jsonify({"status": "error", "message": "SSH credentials not configured"})
    ok, message = remote_session.connect()
    if ok:
        session['ssh_connected'] = True
        return jsonify({"status": "success", "message": "Auto-connected successfully"})
    return jsonify({"status": "error", "message": message})


@app.route('/api/ssh-config')
@require_auth
def api_ssh_config():
    """Get SSH configuration from environment - Protected"""
    remote_password = config.get("REMOTE_PASSWORD", "")
    ssh_config = {
        "host": config.get("REMOTE_IP", ""),
        "username": config.get("REMOTE_USER", ""),
        "key_path": config.get("SSH_KEY_PATH", ""),
        "has_password": bool(remote_password),
    }
    return jsonify(ssh_config)


# ===== MAIN ENTRY POINT =====

def _get_runtime_port() -> int:
    port_value = os.environ.get('PORT', '5000').strip()
    try:
        parsed_port = int(port_value)
    except ValueError:
        logger.warning('Invalid PORT value %r, defaulting to 5000', port_value)
        return 5000

    if not 1 <= parsed_port <= 65535:
        logger.warning('PORT %s is outside valid range, defaulting to 5000', parsed_port)
        return 5000

    return parsed_port

if __name__ == '__main__':
    runtime_port = _get_runtime_port()
    debug_mode = os.environ.get('FLASK_DEBUG', '0') == '1'
    test_mode = test_mode_enabled()
    allow_unsafe_werkzeug = debug_mode or test_mode

    logger.info('DragonCP Web UI starting on port %s (debug=%s)', runtime_port, debug_mode)
    logger.info('Access the application at: http://localhost:%s', runtime_port)
    logger.info('Socket.IO runtime mode for direct startup: %s', SOCKETIO_ASYNC_MODE)

    if allow_unsafe_werkzeug:
        logger.info('allow_unsafe_werkzeug is enabled for local debug/test startup')
    else:
        logger.warning(
            'Direct python app.py startup is not the supported production path. Use the systemd + gunicorn service configuration for long-term production stability.'
        )
    
    socketio.run(
        app,
        host='0.0.0.0',
        port=runtime_port,
        debug=debug_mode,
        use_reloader=False,
        allow_unsafe_werkzeug=allow_unsafe_werkzeug,
    )
