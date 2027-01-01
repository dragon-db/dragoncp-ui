#!/usr/bin/env python3
"""
DragonCP WebSocket Manager
WebSocket event handlers for real-time communication with authentication
"""

import logging
import time
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, Optional
from flask import request, session
from flask_socketio import join_room, leave_room, disconnect
import telemetry
from auth import validate_websocket_token, websocket_identity_still_valid


# WebSocket timeout configuration
WEBSOCKET_TIMEOUT_MAX = 65 * 60   # 65 minutes maximum (5 minutes longer than max client timeout)
WEBSOCKET_TIMEOUT_DEFAULT = 35 * 60  # 35 minutes default

# How much longer the server holds an unused connection than the browser is
# told to keep it, so one about to reconnect is not cut off mid-handshake. A
# live browser closes its own at the configured time; this is the backstop for
# one that went away without saying so.
SERVER_GRACE_SECONDS = 5 * 60

# How often a live connection's account is re-checked while it keeps pinging.
# Small enough that a disabled administrator loses their updates promptly,
# large enough that a frequent ping does not turn into a read per ping.
AUTH_RECHECK_SECONDS = 60

# Account changes are made by a separate CLI process, so the web process cannot
# be called directly at the mutation boundary. Sweep the handful of live admin
# sockets frequently instead; with 1-3 operators this is well below one SQLite
# read per second and gives revocation a small, deterministic upper bound.
AUTH_SWEEP_SECONDS = 5


# WebSocket connection tracking
websocket_connections = {}
websocket_connections_lock = threading.RLock()

# Which clients are watching which transfer's log output:
#   {transfer_id: {sid, sid, ...}}
#
# rsync output is by far the largest thing this app pushes - a progress event
# carrying the log tail is roughly fifteen times the size of the same event
# without it - and it is only of interest to whoever has that transfer's row
# open. Rooms keep it off everyone else's socket, and this registry lets the
# producer skip building the payload at all when nobody is listening.
transfer_log_subscribers: dict[str, set[str]] = {}
transfer_log_subscribers_lock = threading.RLock()


def transfer_log_room(transfer_id: str) -> str:
    """Room name for one transfer's log stream."""
    return f"transfer_logs:{transfer_id}"


def has_log_subscribers(transfer_id: str) -> bool:
    """
    Whether anyone is watching this transfer's output.

    Callers check this before assembling a log payload, so an unwatched
    transfer costs nothing beyond the small progress broadcast.
    """
    with transfer_log_subscribers_lock:
        return bool(transfer_log_subscribers.get(transfer_id))


def _drop_subscriber(session_id: str, transfer_id: str = None):
    """Remove one subscription, or every subscription held by a session."""
    with transfer_log_subscribers_lock:
        targets = [transfer_id] if transfer_id else list(transfer_log_subscribers)
        for key in targets:
            watchers = transfer_log_subscribers.get(key)
            if not watchers:
                continue
            watchers.discard(session_id)
            if not watchers:
                transfer_log_subscribers.pop(key, None)


cleanup_thread = None
cleanup_thread_lock = threading.Lock()

logger = logging.getLogger('dragoncp.websocket')



def get_websocket_connection_count():
    """Return current websocket connection count."""
    with websocket_connections_lock:
        return len(websocket_connections)


def get_websocket_connection_snapshot():
    """Return a shallow copy of websocket connection state."""
    with websocket_connections_lock:
        return {
            sid: info.copy()
            for sid, info in websocket_connections.items()
        }


#: Set when the handlers are registered, so a status read can ask the transport
#: layer which connections have moved from polling to WebSocket.
_socketio = None


#: A page whose connection ended less than this ago lost it, and comes back.
AGAIN_SECONDS = 60
#: When each sign-in lost its last connection.
_lost_at: Dict[str, float] = {}


def _say_closed(session_id: str, info: Dict[str, Any], why: str) -> None:
    """How long it was open, and why it ended. `why` is a fixed word of the library or ours."""
    now = time.monotonic()
    for signed_in, at in list(_lost_at.items()):
        if now - at > AGAIN_SECONDS:
            _lost_at.pop(signed_in, None)
    if info.get('session'):
        _lost_at[info['session']] = now
    opened = info.get('connected_at')
    telemetry.tally('live.closed', 'live', telemetry.OK, facts={
        'transport': _current_transport(session_id, info.get('transport', 'unknown')),
        'why': why.replace(' ', '_'),
        'open_seconds': round((datetime.now() - opened).total_seconds()) if opened else None})


def _again_or_new(signed_in: Optional[str]) -> str:
    lost_at = _lost_at.pop(signed_in or '', None)
    return 'again' if lost_at is not None and time.monotonic() - lost_at <= AGAIN_SECONDS else 'new'


def _current_transport(session_id: str, opened_with: str) -> str:
    """
    The transport a connection uses now, not the one it opened with.

    Browsers open over polling and upgrade a moment later, so the transport
    recorded at connect says "polling" for nearly every connection. One that
    never upgrades is the thing worth seeing: it works, more slowly, and
    usually means WebSocket support is missing on this server.
    """
    if opened_with == 'websocket' or _socketio is None:
        return opened_with
    try:
        server = _socketio.server
        eio_sid = server.manager.eio_sid_from_sid(session_id, '/')
        eio_socket = server.eio.sockets.get(eio_sid) if eio_sid else None
    except Exception:  # noqa: BLE001 - a diagnostic read must never raise
        return opened_with
    if eio_socket is None:
        return opened_with
    return 'websocket' if getattr(eio_socket, 'upgraded', False) else 'polling'


def describe_connections(current_time=None):
    """
    Every live connection as the status endpoints report it, most recently
    used first.

    Minutes stay for older readers; seconds are what the diagnostics card
    counts down from. The id is cut to eight characters, enough to tell a
    browser its own row and no more.
    """
    current_time = current_time or datetime.now()
    rows = []
    for session_id, info in get_websocket_connection_snapshot().items():
        connected = max(0, int((current_time - info['connected_at']).total_seconds()))
        idle = max(0, int((current_time - info['last_activity']).total_seconds()))
        timeout = info.get('timeout_seconds', WEBSOCKET_TIMEOUT_DEFAULT)
        rows.append({
            'session_id': session_id[:8] + '...',
            'username': info.get('username', 'unknown'),
            'connected_minutes_ago': connected // 60,
            'last_activity_minutes_ago': idle // 60,
            'timeout_minutes': timeout // 60,
            'connected_seconds': connected,
            'idle_seconds': idle,
            'timeout_seconds': timeout,
            # When the browser closes it itself: the number a person was told.
            'idle_limit_seconds': max(0, timeout - SERVER_GRACE_SECONDS),
            'transport': _current_transport(session_id, info.get('transport', 'unknown')),
        })
    rows.sort(key=lambda row: row['idle_seconds'])
    return rows


def _pop_connection_if_unchanged(session_id: str, stale_snapshot: dict,
                                 *, identity_only: bool = False):
    """Remove a connection if the relevant checked state has not changed."""
    with websocket_connections_lock:
        current = websocket_connections.get(session_id)
        if identity_only:
            identity_fields = ('account_id', 'token_version', 'auth_source', 'session')
            unchanged = current is not None and all(
                current.get(field) == stale_snapshot.get(field)
                for field in identity_fields
            )
        else:
            unchanged = current == stale_snapshot
        if not unchanged:
            return None
        return websocket_connections.pop(session_id)


def get_cleanup_thread_status():
    """Return whether the websocket cleanup thread is currently running."""
    with cleanup_thread_lock:
        return cleanup_thread is not None and cleanup_thread.is_alive()


#: Set by app.py once the settings service exists. Left as None in tests and
#: any context without one, where the default applies.
_settings_service = None


def set_settings_service(service):
    """Give the websocket layer a way to read the configured idle timeout."""
    global _settings_service
    _settings_service = service


def get_websocket_timeout_for_session(session=None):
    """
    How long a realtime connection may sit idle before the server drops it.

    Read from the application settings, not from the caller's browser session.
    It used to come from a per-browser overlay, which meant the timeout applied
    to whoever happened to save it and to nobody else — and was invisible to the
    cleanup thread that enforces it, because that thread has no request context.

    `session` is still accepted so callers do not all have to change; it is no
    longer read.
    """
    del session
    try:
        if _settings_service is None:
            return WEBSOCKET_TIMEOUT_DEFAULT
        minutes = _settings_service.get_int('WEBSOCKET_TIMEOUT_MINUTES', 0)
        if not minutes:
            return WEBSOCKET_TIMEOUT_DEFAULT
        # The server holds on a little longer than the client is told to.
        return min(WEBSOCKET_TIMEOUT_MAX, minutes * 60 + SERVER_GRACE_SECONDS)
    except (TypeError, ValueError, AttributeError):
        return WEBSOCKET_TIMEOUT_DEFAULT


def require_token_to_open(socketio):
    """
    Refuse a live connection that brings no good token, before it holds a thread.

    Every open WebSocket keeps one of the server's few threads (8) for as long as
    it lives, and the token inside the connect message is only read after that.
    So a stranger with a handful of connections could stop the whole app. The
    first request, which is an ordinary one, must carry the token in its
    Authorization header; the browser moves to a WebSocket after it.

    The connect message is checked as well, in `handle_connect`: this asks who may
    open a connection, that one records whose it is.
    """
    engine = socketio.server.eio
    open_it = engine.handlers['connect']

    def checked(engine_id, environ):
        header = environ.get('HTTP_AUTHORIZATION', '')
        token = header[7:] if header.startswith('Bearer ') else ''
        if not token or validate_websocket_token({'token': token}) is None:
            telemetry.tally('live.refused', 'live', telemetry.SKIPPED)
            return 'Sign in first'
        return open_it(engine_id, environ)

    engine.on('connect', checked)


def register_websocket_handlers(socketio):
    """Register WebSocket event handlers with authentication"""
    global _socketio
    _socketio = socketio

    @socketio.on('connect')
    def handle_connect(auth=None):
        """Handle WebSocket connection with authentication"""
        session_id = str(getattr(request, 'sid', ''))
        transport = request.args.get('transport', 'unknown')
        
        # The token comes in the message, never in the address, which gets logged.
        auth_data: dict[str, Any] | None = auth if isinstance(auth, dict) else None
        if not auth_data:
            logger.warning(
                'WebSocket connection rejected: sid=%s transport=%s reason=missing-auth-payload',
                session_id[:8],
                transport,
            )
            telemetry.tally('live.refused', 'live', telemetry.SKIPPED)
            return False
        identity = validate_websocket_token(auth_data)

        if not identity:
            logger.warning(
                'WebSocket connection rejected: sid=%s transport=%s reason=invalid-or-missing-token',
                session_id[:8],
                transport,
            )
            telemetry.tally('live.refused', 'live', telemetry.SKIPPED)
            # Reject the connection
            return False

        username = identity['username']

        # Store connection with authenticated user info. The account id and
        # token version come along so the cleanup thread can tell whether this
        # connection is still backed by a live account - a socket authenticates
        # once at handshake, and without this a disabled admin would keep
        # receiving updates until they happened to disconnect.
        with websocket_connections_lock:
            websocket_connections[session_id] = {
                'connected_at': datetime.now(),
                'last_activity': datetime.now(),
                'timeout_seconds': get_websocket_timeout_for_session(session),
                'username': username,
                'account_id': identity.get('account_id'),
                'token_version': identity.get('token_version', 0),
                'auth_source': identity.get('source', 'env'),
                'session': identity.get('session_id'),
                'transport': transport,
                'origin': request.headers.get('Origin', ''),
            }
            active_connections = len(websocket_connections)
        telemetry.tally('live.opened', 'live', telemetry.OK, facts={
            'transport': transport, 'how': _again_or_new(identity.get('session_id'))})
        logger.info(
            'WebSocket connected: sid=%s user=%s transport=%s active_connections=%s',
            session_id[:8],
            username,
            transport,
            active_connections,
        )
        
        return True

    @socketio.on('disconnect')
    def handle_disconnect(reason=None):
        """Handle WebSocket disconnection"""
        session_id = str(getattr(request, 'sid', ''))
        with websocket_connections_lock:
            connection_info = websocket_connections.pop(session_id, {})
            active_connections = len(websocket_connections)
        # Rooms are torn down with the socket, but this registry is ours to
        # clear - otherwise a dropped client keeps a transfer looking watched
        # and the producer keeps building payloads for nobody.
        _drop_subscriber(session_id)
        username = connection_info.get('username', 'unknown')
        transport = connection_info.get('transport', 'unknown')
        if connection_info:  # Closed by us: said already, where the reason was known
            _say_closed(session_id, connection_info, str(reason or 'not said'))
        logger.info(
            'WebSocket disconnected: sid=%s user=%s transport=%s active_connections=%s',
            session_id[:8],
            username,
            transport,
            active_connections,
        )

    @socketio.on('activity')
    def handle_activity():
        """
        Handle client activity ping, and take the chance to re-check the account.

        A connection authenticates once at handshake. Re-checking here provides
        another prompt check between independent cleanup sweeps. The activity
        path is throttled because this ping is frequent and the account row is
        read fresh each time.
        """
        session_id = str(getattr(request, 'sid', ''))
        now = datetime.now()

        with websocket_connections_lock:
            connection = websocket_connections.get(session_id)
            if connection is None:
                return
            connection['last_activity'] = now

            last_check = connection.get('last_auth_check')
            if last_check is not None and (now - last_check).total_seconds() < AUTH_RECHECK_SECONDS:
                return

            connection['last_auth_check'] = now
            account_id = connection.get('account_id')
            token_version = connection.get('token_version', 0)
            auth_source = connection.get('auth_source', 'env')
            signed_in_as = connection.get('session')
            username = connection.get('username', 'unknown')
            checked_snapshot = connection.copy()

        if websocket_identity_still_valid(account_id, token_version, auth_source, signed_in_as):
            return

        logger.info(
            'WebSocket dropped, account no longer valid: sid=%s user=%s',
            session_id[:8],
            username,
        )
        if _pop_connection_if_unchanged(
            session_id, checked_snapshot, identity_only=True,
        ) is None:
            return
        _say_closed(session_id, checked_snapshot, 'signed out')
        _drop_subscriber(session_id)
        disconnect()

    @socketio.on('transfer_logs_subscribe')
    def handle_transfer_logs_subscribe(data):
        """
        Start receiving one transfer's log output.

        The connect handler rejects unauthenticated sockets outright, so a
        session that reaches here is already authenticated; the membership
        check only guards against a socket that has since been reaped.
        """
        session_id = str(getattr(request, 'sid', ''))
        transfer_id = (data or {}).get('transfer_id')
        if not transfer_id:
            return
        with websocket_connections_lock:
            if session_id not in websocket_connections:
                return

        join_room(transfer_log_room(transfer_id))
        with transfer_log_subscribers_lock:
            transfer_log_subscribers.setdefault(transfer_id, set()).add(session_id)
        logger.debug('Log subscribe: sid=%s transfer=%s', session_id[:8], transfer_id)

    @socketio.on('transfer_logs_unsubscribe')
    def handle_transfer_logs_unsubscribe(data):
        """Stop receiving a transfer's log output."""
        session_id = str(getattr(request, 'sid', ''))
        transfer_id = (data or {}).get('transfer_id')
        if not transfer_id:
            return
        leave_room(transfer_log_room(transfer_id))
        _drop_subscriber(session_id, transfer_id)
        logger.debug('Log unsubscribe: sid=%s transfer=%s', session_id[:8], transfer_id)

    @socketio.on('authenticate')
    def handle_authenticate(data):
        """Handle re-authentication after token refresh"""
        session_id = str(getattr(request, 'sid', ''))
        
        if not data or not isinstance(data, dict):
            return {'success': False, 'message': 'Invalid auth data'}
        
        identity = validate_websocket_token(data)

        if identity:
            username = identity['username']
            with websocket_connections_lock:
                if session_id in websocket_connections:
                    connection = websocket_connections[session_id]
                    connection['username'] = username
                    connection['account_id'] = identity.get('account_id')
                    connection['token_version'] = identity.get('token_version', 0)
                    connection['auth_source'] = identity.get('source', 'env')
                    connection['session'] = identity.get('session_id')
                    connection['last_activity'] = datetime.now()
            logger.info('WebSocket re-authenticated: sid=%s user=%s', session_id[:8], username)
            return {'success': True, 'user': username}
        else:
            logger.warning('WebSocket re-authentication failed: sid=%s', session_id[:8])
            return {'success': False, 'message': 'Invalid token'}


def reap_stale_connections(socketio, current_time=None):
    """Disconnect idle sockets and sockets whose account is no longer valid."""
    current_time = current_time or datetime.now()
    stale_connections = []

    for session_id, connection_info in get_websocket_connection_snapshot().items():
        session_timeout = connection_info.get('timeout_seconds', WEBSOCKET_TIMEOUT_DEFAULT)
        timeout_threshold = current_time - timedelta(seconds=session_timeout)

        if connection_info['last_activity'] < timeout_threshold:
            stale_connections.append((session_id, connection_info, False))
            continue

        if not websocket_identity_still_valid(
            connection_info.get('account_id'),
            connection_info.get('token_version', 0),
            connection_info.get('auth_source', 'env'),
            connection_info.get('session'),
        ):
            logger.info(
                'Closing WebSocket for revoked account: sid=%s user=%s',
                session_id[:8],
                connection_info.get('username', 'unknown'),
            )
            stale_connections.append((session_id, connection_info, True))

    cleaned = 0
    for session_id, stale_snapshot, identity_only in stale_connections:
        connection_info = _pop_connection_if_unchanged(
            session_id, stale_snapshot, identity_only=identity_only,
        )
        if connection_info is None:
            continue
        username = connection_info.get('username', 'unknown')
        try:
            socketio.server.disconnect(sid=session_id, namespace='/')
        except Exception:
            with websocket_connections_lock:
                websocket_connections.setdefault(session_id, connection_info)
            logger.exception(
                'Failed to disconnect stale WebSocket connection: sid=%s user=%s',
                session_id[:8],
                username,
            )
            continue

        _drop_subscriber(session_id)
        with websocket_connections_lock:
            active_connections = len(websocket_connections)
        cleaned += 1
        _say_closed(session_id, connection_info, 'signed out' if identity_only else 'idle')
        logger.info(
            'Cleaning stale WebSocket connection: sid=%s user=%s active_connections=%s',
            session_id[:8],
            connection_info.get('username', username),
            active_connections,
        )

    if cleaned:
        logger.info('Cleaned up %s stale WebSocket connection(s)', cleaned)
    return cleaned


def cleanup_stale_connections(socketio):
    """Continuously enforce socket idle timeouts and account revocation."""
    while True:
        try:
            reap_stale_connections(socketio)
        except Exception as error:  # noqa: BLE001 - the reaper must stay alive
            logger.exception('Error in cleanup_stale_connections: %s', error)

        time.sleep(AUTH_SWEEP_SECONDS)


def start_cleanup_thread(socketio):
    """Start the WebSocket cleanup thread"""
    global cleanup_thread

    with cleanup_thread_lock:
        if cleanup_thread is not None and cleanup_thread.is_alive():
            return cleanup_thread

        cleanup_thread = threading.Thread(
            target=cleanup_stale_connections,
            args=(socketio,),
            daemon=True,
            name='dragoncp-websocket-cleanup',
        )
        cleanup_thread.start()

    logger.info('Started WebSocket cleanup thread')
    return cleanup_thread
