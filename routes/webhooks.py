#!/usr/bin/env python3
"""
DragonCP Webhook Routes
Handles webhook receivers for Radarr/Sonarr and webhook management
"""

import logging
from datetime import datetime
from functools import wraps
from flask import Blueprint, jsonify, request, Response, g
import json
import telemetry
from activity_log import record, record_failure
from actor import AUTO_WEBHOOK_RENAME, webhook_actor
from auth import require_auth
from webhook_auth import require_webhook_auth
from models.webhook import NotificationCatalog

webhooks_bp = Blueprint('webhooks', __name__)

# A page the UI would never render is a payload nobody reads.
MAX_PAGE_SIZE = 200

# Global references to be set by app.py
config = None
transfer_coordinator = None
rename_service = None

logger = logging.getLogger(__name__)


def emit_socketio_event(event_name, payload, **context):
    """Emit websocket notifications best-effort without breaking webhook success."""
    socketio_instance = getattr(transfer_coordinator, 'socketio', None) if transfer_coordinator else None
    if not socketio_instance:
        return

    try:
        socketio_instance.emit(event_name, payload)
    except Exception:
        logger.exception(
            "Socket.IO emit failed for %s (notification_id=%s, title=%s, media_type=%s, is_test=%s)",
            event_name,
            context.get('notification_id'),
            context.get('title'),
            context.get('media_type'),
            context.get('is_test', False),
        )


def init_webhook_routes(app_config, app_transfer_coordinator, app_rename_service=None):
    """Initialize route dependencies"""
    global config, transfer_coordinator, rename_service
    config = app_config
    transfer_coordinator = app_transfer_coordinator
    rename_service = app_rename_service


def _submit_webhook(kind, source, table, media_type, notification_id, auto_sync_enabled):
    """Hand a stored webhook to the sync engine.

    Always handed over, automatic sync or not: with it off, the engine opens
    the batch and holds it for a person, so the webhook is visible in the
    pipeline either way and a later press of Sync picks up the whole batch.
    """
    from services.sync_engine.engine import SyncRequest
    transfer_coordinator.index_notification(table, notification_id, media_type)
    return transfer_coordinator.sync_engine.submit(SyncRequest(
        kind=kind, source=source, media_type=media_type,
        webhooks=[(table, notification_id)], hold=not auto_sync_enabled,
    ))


def _manual_sync(notification_ids):
    """An admin pressed Sync: the engine groups by folder and does the rest."""
    return transfer_coordinator.sync_engine.sync_notifications(notification_ids)


_notification_catalog = None


def notification_catalog():
    """The movie + series notification list, built once the models exist."""
    global _notification_catalog
    if _notification_catalog is None:
        _notification_catalog = NotificationCatalog(
            transfer_coordinator.db,
            transfer_coordinator.webhook_model,
            transfer_coordinator.series_webhook_model,
        )
    return _notification_catalog


# ===== WEBHOOK RECEIVER ENDPOINTS =====

def _recorded(source):
    """One record for each webhook that got past the gate: what it was, what became of it."""
    def wrap(receiver):
        @wraps(receiver)
        def run():
            answer = receiver()
            try:
                _say_received(source, *(answer if isinstance(answer, tuple) else (answer, 200)))
            except Exception:  # noqa: BLE001 - the webhook has been handled either way
                logger.exception('Could not write down what became of a webhook')
            return answer
        return run
    return wrap


def _say_received(source, response, status):
    said = response.get_json(silent=True) or {}
    sent = request.get_json(silent=True)
    sent = sent if isinstance(sent, dict) else {}
    # A rename's answer has its own shape: what was done is in `result`.
    result = said.get('result') if isinstance(said.get('result'), dict) else {}
    good = status < 400 and said.get('status') == 'success'
    ignored = bool(said.get('ignored'))
    telemetry.event(
        logger, 'webhook.received', f"{source.title()} sent {sent.get('eventType') or 'something'}",
        telemetry.FAILED if not good else telemetry.SKIPPED if ignored else telemetry.OK,
        reason=(None if good and not ignored else said.get('message') or result.get('message')
                or f'Answer {status}'),
        trace=said.get('run_id'), job=said.get('notification_id') or result.get('notification_id'),
        facts={'source': source, 'event_type': sent.get('eventType'), 'answer': status,
               'path': request.path, 'test': bool(said.get('is_test')),
               'upgrade': sent.get('isUpgrade'), 'auto_sync': said.get('auto_sync'),
               'run_id': said.get('run_id'), 'said': said.get('message')})


#: The one Sonarr / Radarr event that means "a file was imported": On Import
#: and On Upgrade both arrive as `Download`. Test and Rename are handled before
#: this is asked; every other event is recorded and starts nothing.
SYNC_EVENT_TYPES = frozenset({'Download'})


def _not_a_download(event_type, title, media_type):
    """The answer for an event that is not an import, or None when it is one.

    Sonarr and Radarr can also send grabs, file and title deletions, health
    checks and more, if someone ticks those triggers on the connection. None
    of them is a new file to fetch: a grab comes before the file exists, and a
    delete read as a download would start a sync of a folder that just lost a
    file. So they are written to the activity trail and answered 200 (Sonarr
    retries and then disables a connection that answers with an error), and
    never stored as a notification or handed to the sync engine.
    """
    if event_type in SYNC_EVENT_TYPES:
        return None
    shown = event_type or 'no event type'
    logger.info(f"{media_type} webhook with event {shown!r} for {title or 'an unknown title'} "
          f"— recorded, nothing synced")
    record(
        'notification.ignored',
        f"Received a {media_type} webhook that is not an import ({shown}) for "
        f"{title or 'an unknown title'}; nothing was synced",
        target_type='notification', target_label=title or None,
        detail={'media_type': media_type, 'event_type': event_type or None},
    )
    return jsonify({
        "status": "success",
        "event_type": event_type or None,
        "ignored": True,
        "message": f"Recorded. Only imports start a sync, so nothing was synced for "
                   f"this {shown} event.",
    })


@webhooks_bp.route('/webhook/movies', methods=['POST'])
@require_webhook_auth
@_recorded('radarr')
def api_webhook_movies_receiver():
    """Webhook receiver endpoint for movie notifications from Radarr"""
    # Nobody signs in to a webhook. Naming the actor for the whole
    # request means everything this handler goes on to do — storing
    # the notification, and the sync it may start automatically —
    # is attributed to the receiver instead of to nobody.
    g.current_actor = webhook_actor('movies')

    try:
        logger.info("Webhook received")
        
        # Validate content type
        if not request.is_json:
            return jsonify({"status": "error", "message": "Content-Type must be application/json"}), 400
        
        webhook_data = request.json
        if not webhook_data:
            return jsonify({"status": "error", "message": "Empty JSON payload"}), 400
        
        logger.debug(f"Webhook data received: {webhook_data.get('movie', {}).get('title', 'Unknown')}")
        
        # Check if this is a TEST notification first
        movie = webhook_data.get('movie', {})
        event_type = webhook_data.get('eventType', '')
        title = movie.get('title', '')
        folder_path = movie.get('folderPath', '')
        
        is_test = (
            event_type == 'Test' or
            title == 'Test Title' or
            'testpath' in folder_path
        )
        
        if is_test:
            logger.info("TEST webhook received - webhook connectivity verified")
            # Emit toast notification via WebSocket
            emit_socketio_event(
                'test_webhook_received',
                {
                    'message': 'TEST webhook received - webhook connectivity verified',
                    'timestamp': datetime.now().isoformat()
                },
                notification_id=None,
                title=title,
                media_type='movies',
                is_test=True,
            )
            return jsonify({
                "status": "success",
                "message": "TEST webhook received - webhook connectivity verified",
                "is_test": True
            })

        # Radarr sends a Rename notification when it renames a film. There is
        # no film rename replay (no film here has ever needed one), and read as
        # a download it would have synced the film again.
        if event_type == 'Rename':
            logger.info(f"Movie RENAME notification for {title} — not replayed, nothing synced")
            return jsonify({
                "status": "success",
                "event_type": "Rename",
                "ignored": True,
                "message": "Film renames are not replayed here; nothing was synced",
            })

        ignored = _not_a_download(event_type, title, 'movies')
        if ignored is not None:
            return ignored

        # Parse webhook data according to specification
        parsed_data = transfer_coordinator.parse_webhook_data(webhook_data)
        
        # Store notification in database (with raw webhook JSON)
        raw_webhook_json = json.dumps(webhook_data, indent=2)
        notification_id = transfer_coordinator.webhook_model.create(parsed_data, raw_webhook_json)
        # Nobody is signed in on a webhook, so the receiver names
        # itself — otherwise everything it kicks off, including an
        # automatic sync, would be recorded as coming from nowhere.
        record(
                'notification.received',
                f"Received a movies notification for "
                f"{parsed_data.get('title') or 'an unknown title'}",
                target_type='notification', target_id=notification_id,
                target_label=parsed_data.get('title'),
                detail={'media_type': 'movies'},
            )
        
        # One reader, one store — the same call the series and anime paths make.
        # This used to sit behind a try/except that fell back to the env file,
        # so the same setting resolved two different ways depending on media
        # type, and the resolver already treats the env file as the default.
        auto_sync_enabled = transfer_coordinator.settings_service.get_bool('AUTO_SYNC_MOVIES')

        emit_socketio_event(
            'webhook_received',
            {
                'notification_id': notification_id,
                'title': parsed_data.get('title'),
                'media_type': 'movies',
                'auto_sync': auto_sync_enabled,
                'message': f"Webhook captured for {parsed_data.get('title', 'movie')}",
                'timestamp': datetime.now().isoformat(),
            },
            notification_id=notification_id,
            title=parsed_data.get('title'),
            media_type='movies',
            auto_sync=auto_sync_enabled,
        )
        
        result = _submit_webhook('radarr_webhook', 'radarr', 'radarr_webhook', 'movies',
                                 notification_id, auto_sync_enabled)
        if auto_sync_enabled:
            logger.info(f"Auto-sync enabled: {result.message}")
            return jsonify({
                "status": "success" if result.ok else "warning",
                "message": (f"Webhook received. {result.message}" if result.ok
                            else f"Webhook received but auto-sync failed: {result.message}"),
                "notification_id": notification_id,
                "auto_sync": result.ok,
                "run_id": result.run_id,
            })
        else:
            logger.info("Auto-sync disabled, holding notification for manual sync")
            return jsonify({
                "status": "success",
                "message": f"Webhook received for {parsed_data['title']}. Manual sync required.",
                "notification_id": notification_id,
                "auto_sync": False,
                "run_id": result.run_id,
            })
        
    except Exception as e:
        logger.exception(f"Error processing webhook: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to process webhook: {str(e)}"
        }), 500


@webhooks_bp.route('/webhook/series', methods=['POST'])
@require_webhook_auth
@_recorded('sonarr')
def api_webhook_series_receiver():
    """Webhook receiver endpoint for series notifications from Sonarr"""
    # Nobody signs in to a webhook. Naming the actor for the whole
    # request means everything this handler goes on to do — storing
    # the notification, and the sync it may start automatically —
    # is attributed to the receiver instead of to nobody.
    g.current_actor = webhook_actor('series')

    try:
        logger.debug("Series webhook received")
        
        # Validate content type
        if not request.is_json:
            return jsonify({"status": "error", "message": "Content-Type must be application/json"}), 400
        
        webhook_data = request.json
        if not webhook_data:
            return jsonify({"status": "error", "message": "Empty JSON payload"}), 400
        
        logger.debug(f"Series webhook data received: {webhook_data.get('series', {}).get('title', 'Unknown')}")
        
        # Check if this is a TEST notification first
        series = webhook_data.get('series', {})
        event_type = webhook_data.get('eventType', '')
        title = series.get('title', '')
        series_path = series.get('path', '')
        
        is_test = (
            event_type == 'Test' or
            title == 'Test Title' or
            'testpath' in series_path
        )
        
        if is_test:
            logger.info("TEST series webhook received - webhook connectivity verified")
            emit_socketio_event(
                'test_webhook_received',
                {
                    'message': 'TEST series webhook received - webhook connectivity verified',
                    'timestamp': datetime.now().isoformat()
                },
                notification_id=None,
                title=title,
                media_type='tvshows',
                is_test=True,
            )
            return jsonify({
                "status": "success",
                "message": "TEST series webhook received - webhook connectivity verified",
                "is_test": True
            })
        
        # Check if this is a RENAME event
        if event_type == 'Rename':
            logger.info(f"Series RENAME webhook received for {title}")
            if rename_service:
                # A rename arrives on the series/anime endpoint but is its own
                # kind of automated work, with its own failure modes. Naming it
                # separately is what lets the trail answer "what has the rename
                # path been doing" without wading through ordinary syncs.
                g.current_actor = AUTO_WEBHOOK_RENAME
                success, result = rename_service.process_rename_webhook(webhook_data, 'tvshows')
                return jsonify({
                    "status": "success" if success else "error",
                    "event_type": "Rename",
                    "result": result
                }), 200 if success else 400
            else:
                logger.warning("Rename service not initialized, skipping rename webhook")
                return jsonify({
                    "status": "error",
                    "message": "Rename service not initialized"
                }), 500
        
        ignored = _not_a_download(event_type, title, 'tvshows')
        if ignored is not None:
            return ignored

        # Parse series webhook data
        parsed_data = transfer_coordinator.parse_series_webhook_data(webhook_data, 'tvshows')
        
        # Store notification in database (with raw webhook JSON)
        raw_webhook_json = json.dumps(webhook_data, indent=2)
        notification_id = transfer_coordinator.series_webhook_model.create(parsed_data, raw_webhook_json)
        # Nobody is signed in on a webhook, so the receiver names
        # itself — otherwise everything it kicks off, including an
        # automatic sync, would be recorded as coming from nowhere.
        record(
                'notification.received',
                f"Received a series notification for "
                f"{parsed_data.get('series_title') or 'an unknown title'}",
                target_type='notification', target_id=notification_id,
                target_label=parsed_data.get('series_title'),
                detail={'media_type': 'series'},
            )
        
        # Check if auto-sync is enabled for series
        auto_sync_enabled = transfer_coordinator.settings_service.get_bool('AUTO_SYNC_SERIES')

        emit_socketio_event(
            'webhook_received',
            {
                'notification_id': notification_id,
                'title': parsed_data.get('series_title'),
                'media_type': 'tvshows',
                'auto_sync': auto_sync_enabled,
                'message': f"Webhook captured for {parsed_data.get('series_title', 'series')}",
                'timestamp': datetime.now().isoformat(),
            },
            notification_id=notification_id,
            title=parsed_data.get('series_title'),
            media_type='tvshows',
            auto_sync=auto_sync_enabled,
        )
        
        result = _submit_webhook('sonarr_webhook', 'sonarr', 'sonarr_webhook', 'tvshows',
                                 notification_id, auto_sync_enabled)
        if auto_sync_enabled:
            logger.info(f"Series auto-sync: {result.message}")
            return jsonify({
                "status": "success" if result.ok else "warning",
                "message": f"Series webhook received for {parsed_data['series_title']} Season {parsed_data.get('season_number', 'Unknown')}. {result.message}",
                "notification_id": notification_id,
                "auto_sync": result.ok,
                "run_id": result.run_id,
            })
        else:
            logger.info("Series auto-sync disabled, holding notification for manual sync")
            return jsonify({
                "status": "success",
                "message": f"Series webhook received for {parsed_data['series_title']} Season {parsed_data.get('season_number', 'Unknown')}. Manual sync required.",
                "notification_id": notification_id,
                "auto_sync": False,
                "run_id": result.run_id,
            })
        
    except Exception as e:
        logger.exception(f"Error processing series webhook: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to process series webhook: {str(e)}"
        }), 500


@webhooks_bp.route('/webhook/anime', methods=['POST'])
@require_webhook_auth
@_recorded('sonarr')
def api_webhook_anime_receiver():
    """Webhook receiver endpoint for anime notifications from Sonarr"""
    # Nobody signs in to a webhook. Naming the actor for the whole
    # request means everything this handler goes on to do — storing
    # the notification, and the sync it may start automatically —
    # is attributed to the receiver instead of to nobody.
    g.current_actor = webhook_actor('anime')

    try:
        logger.debug("Anime webhook received")
        
        # Validate content type
        if not request.is_json:
            return jsonify({"status": "error", "message": "Content-Type must be application/json"}), 400
        
        webhook_data = request.json
        if not webhook_data:
            return jsonify({"status": "error", "message": "Empty JSON payload"}), 400
        
        logger.debug(f"Anime webhook data received: {webhook_data.get('series', {}).get('title', 'Unknown')}")
        
        # Check if this is a TEST notification first
        series = webhook_data.get('series', {})
        event_type = webhook_data.get('eventType', '')
        title = series.get('title', '')
        series_path = series.get('path', '')
        
        is_test = (
            event_type == 'Test' or
            title == 'Test Title' or
            'testpath' in series_path
        )
        
        if is_test:
            logger.info("TEST anime webhook received - webhook connectivity verified")
            emit_socketio_event(
                'test_webhook_received',
                {
                    'message': 'TEST anime webhook received - webhook connectivity verified',
                    'timestamp': datetime.now().isoformat()
                },
                notification_id=None,
                title=title,
                media_type='anime',
                is_test=True,
            )
            return jsonify({
                "status": "success",
                "message": "TEST anime webhook received - webhook connectivity verified",
                "is_test": True
            })
        
        # Check if this is a RENAME event
        if event_type == 'Rename':
            logger.info(f"Anime RENAME webhook received for {title}")
            if rename_service:
                # A rename arrives on the series/anime endpoint but is its own
                # kind of automated work, with its own failure modes. Naming it
                # separately is what lets the trail answer "what has the rename
                # path been doing" without wading through ordinary syncs.
                g.current_actor = AUTO_WEBHOOK_RENAME
                success, result = rename_service.process_rename_webhook(webhook_data, 'anime')
                return jsonify({
                    "status": "success" if success else "error",
                    "event_type": "Rename",
                    "result": result
                }), 200 if success else 400
            else:
                logger.warning("Rename service not initialized, skipping rename webhook")
                return jsonify({
                    "status": "error",
                    "message": "Rename service not initialized"
                }), 500
        
        ignored = _not_a_download(event_type, title, 'anime')
        if ignored is not None:
            return ignored

        # Parse anime webhook data
        parsed_data = transfer_coordinator.parse_series_webhook_data(webhook_data, 'anime')
        
        # Store notification in database (with raw webhook JSON)
        raw_webhook_json = json.dumps(webhook_data, indent=2)
        notification_id = transfer_coordinator.series_webhook_model.create(parsed_data, raw_webhook_json)
        # Nobody is signed in on a webhook, so the receiver names
        # itself — otherwise everything it kicks off, including an
        # automatic sync, would be recorded as coming from nowhere.
        record(
                'notification.received',
                f"Received an anime notification for "
                f"{parsed_data.get('series_title') or 'an unknown title'}",
                target_type='notification', target_id=notification_id,
                target_label=parsed_data.get('series_title'),
                detail={'media_type': 'anime'},
            )
        
        # Check if auto-sync is enabled for anime
        auto_sync_enabled = transfer_coordinator.settings_service.get_bool('AUTO_SYNC_ANIME')

        emit_socketio_event(
            'webhook_received',
            {
                'notification_id': notification_id,
                'title': parsed_data.get('series_title'),
                'media_type': 'anime',
                'auto_sync': auto_sync_enabled,
                'message': f"Webhook captured for {parsed_data.get('series_title', 'anime')}",
                'timestamp': datetime.now().isoformat(),
            },
            notification_id=notification_id,
            title=parsed_data.get('series_title'),
            media_type='anime',
            auto_sync=auto_sync_enabled,
        )
        
        result = _submit_webhook('sonarr_webhook', 'sonarr', 'sonarr_webhook', 'anime',
                                 notification_id, auto_sync_enabled)
        if auto_sync_enabled:
            logger.info(f"Anime auto-sync: {result.message}")
            return jsonify({
                "status": "success" if result.ok else "warning",
                "message": f"Anime webhook received for {parsed_data['series_title']} Season {parsed_data.get('season_number', 'Unknown')}. {result.message}",
                "notification_id": notification_id,
                "auto_sync": result.ok,
                "run_id": result.run_id,
            })
        else:
            logger.info("Anime auto-sync disabled, holding notification for manual sync")
            return jsonify({
                "status": "success",
                "message": f"Anime webhook received for {parsed_data['series_title']} Season {parsed_data.get('season_number', 'Unknown')}. Manual sync required.",
                "notification_id": notification_id,
                "auto_sync": False,
                "run_id": result.run_id,
            })
        
    except Exception as e:
        logger.exception(f"Error processing anime webhook: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to process anime webhook: {str(e)}"
        }), 500


# ===== WEBHOOK NOTIFICATION MANAGEMENT =====

@webhooks_bp.route('/webhook/notifications')
@require_auth
def api_webhook_notifications():
    """
    Movie, series and anime notifications as one paged list.

    Ordering and paging run across both tables in SQL. Reading each table with
    the same limit and merging afterwards - what this used to do - returned the
    newest N of each source rather than the newest N overall, so once one source
    outpaced the other the older source's recent rows fell off the list.
    """
    try:
        status_filter = request.args.get('status')
        media_type = request.args.get('media_type')
        search = (request.args.get('search') or '').strip() or None
        limit = max(1, min(request.args.get('limit', 50, type=int), MAX_PAGE_SIZE))
        offset = max(0, request.args.get('offset', 0, type=int))

        catalog = notification_catalog()
        notifications = catalog.page(
            status=status_filter, media_type=media_type, search=search,
            limit=limit, offset=offset,
        )

        return jsonify({
            "status": "success",
            "notifications": notifications,
            # `total` counts every match; `count` is what this page holds.
            "total": catalog.count(status=status_filter, media_type=media_type, search=search),
            "count": len(notifications),
            "limit": limit,
            "offset": offset,
            "status_counts": catalog.status_counts(media_type=media_type, search=search),
            # Separate from status_counts: a flagged arrival keeps its real
            # status, so counting it as one would double it in any total.
            "manual_sync_count": catalog.manual_sync_count(
                media_type=media_type, search=search
            ),
            # Everything on record regardless of the current question, so a tab
            # badge does not count down as someone types.
            "unfiltered_total": catalog.count(media_type=media_type),
        })
        
    except Exception as e:
        logger.error(f"Error getting webhook notifications: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to get notifications: {str(e)}"
        }), 500


@webhooks_bp.route('/webhook/notifications/bulk-delete', methods=['POST'])
@require_auth
def api_bulk_delete_notifications():
    """
    Delete several webhook notifications at once.

    Accepts either an explicit list of ids, or `all_matching` with the same
    filter the list was showing, in which case the filter is re-run here. That
    is what makes "select all" mean every match rather than every row the client
    happened to have loaded.
    """
    try:
        payload = request.get_json(silent=True) or {}
        catalog = notification_catalog()

        if payload.get('all_matching'):
            deleted = catalog.delete_matching(
                status=payload.get('status'),
                media_type=payload.get('media_type'),
                search=(payload.get('search') or '').strip() or None,
            )
        else:
            notification_ids = payload.get('ids') or []
            if not isinstance(notification_ids, list):
                return jsonify({"status": "error", "message": "ids must be a list"}), 400
            deleted = catalog.delete(notification_ids)

        record('notification.bulk_delete',
               f"Deleted {deleted} notification{'s' if deleted != 1 else ''}",
               target_type='notification', detail={'deleted_count': deleted})

        return jsonify({
            "status": "success",
            "deleted_count": deleted,
            "message": f"Deleted {deleted} notification{'s' if deleted != 1 else ''}",
        })
    except Exception as e:
        logger.error(f"Error bulk deleting notifications: {e}")
        return jsonify({"status": "error", "message": f"Failed to delete notifications: {str(e)}"}), 500


@webhooks_bp.route('/webhook/notifications/<notification_id>')
@require_auth
def api_webhook_notification_details(notification_id):
    """Get specific webhook notification details (handles both movies and series/anime)"""
    try:
        # First try movie notifications
        notification = transfer_coordinator.webhook_model.get(notification_id)
        if notification:
            notification['media_type'] = 'movie'  # Add media type for consistency
            return jsonify({
                "status": "success",
                "notification": notification
            })
        
        # If not found, try series/anime notifications
        notification = transfer_coordinator.series_webhook_model.get(notification_id)
        if notification:
            return jsonify({
                "status": "success",
                "notification": notification
            })
        
        return jsonify({"status": "error", "message": "Notification not found"}), 404
        
    except Exception as e:
        logger.error(f"Error getting notification details: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to get notification details: {str(e)}"
        }), 500


@webhooks_bp.route('/webhook/notifications/<notification_id>/json')
@require_auth
def api_webhook_notification_json(notification_id):
    """Get raw webhook JSON for a notification (movies, series, or anime)"""
    try:
        # First try movie notifications
        notification = transfer_coordinator.webhook_model.get(notification_id)
        if not notification:
            # If not found, try series/anime notifications
            notification = transfer_coordinator.series_webhook_model.get(notification_id)
        
        if not notification:
            return Response(
                json.dumps({"error": "Notification not found"}, indent=2),
                mimetype='application/json',
                status=404
            )
        
        # Get the raw webhook data
        raw_webhook_data = notification.get('raw_webhook_data')
        
        if not raw_webhook_data:
            return Response(
                json.dumps({"error": "Raw webhook data not available for this notification"}, indent=2),
                mimetype='application/json',
                status=404
            )
        
        # Return the raw webhook JSON with proper formatting
        return Response(
            raw_webhook_data,
            mimetype='application/json',
            headers={
                'Content-Disposition': f'inline; filename="webhook_{notification_id}.json"'
            }
        )
        
    except Exception as e:
        logger.error(f"Error getting webhook JSON: {e}")
        return Response(
            json.dumps({"error": f"Failed to get webhook JSON: {str(e)}"}, indent=2),
            mimetype='application/json',
            status=500
        )


# ===== WEBHOOK SYNC OPERATIONS =====

@webhooks_bp.route('/webhook/notifications/<notification_id>/sync', methods=['POST'])
@require_auth
def api_webhook_sync(notification_id):
    """Manually trigger sync for a webhook notification (movies)"""
    try:
        result = _manual_sync([notification_id])

        if result['ok']:
            record('notification.sync', f"Synced the movie notification {notification_id}",
                   target_type='notification', target_id=notification_id,
                   detail={'media_type': 'movie', 'manual': True,
                           'run_ids': result['run_ids']})
            return jsonify({
                "status": "success",
                "message": result['message'],
                "run_ids": result['run_ids'],
            })
        else:
            return jsonify({
                "status": "error",
                "message": result['message']
            }), 400
            
    except Exception as e:
        logger.error(f"Error triggering webhook sync: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to trigger sync: {str(e)}"
        }), 500


@webhooks_bp.route('/webhook/series/notifications/<notification_id>/sync', methods=['POST'])
@require_auth
def api_series_webhook_sync(notification_id):
    """Manually trigger sync for a series webhook notification"""
    try:
        result = _manual_sync([notification_id])

        if result['ok']:
            record('notification.sync', f"Synced the series notification {notification_id}",
                   target_type='notification', target_id=notification_id,
                   detail={'media_type': 'series', 'manual': True,
                           'run_ids': result['run_ids']})
            return jsonify({
                "status": "success",
                "message": result['message'],
                "run_ids": result['run_ids'],
            })
        else:
            return jsonify({
                "status": "error",
                "message": result['message']
            }), 400
            
    except Exception as e:
        logger.error(f"Error triggering series webhook sync: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to trigger series sync: {str(e)}"
        }), 500


@webhooks_bp.route('/webhook/series/notifications/sync-batch', methods=['POST'])
@require_auth
def api_series_webhook_sync_batch():
    """
    Sync a group of series/anime notifications as one transfer per season.

    The UI groups a season's episode webhooks into a single row; this is the
    endpoint behind that row's "Sync all". The server re-derives the grouping
    from the notifications themselves, so the request cannot decide which
    folder gets synced — it only says which notifications to consider.
    """
    try:
        data = request.get_json(silent=True) or {}
        notification_ids = data.get('notification_ids') or []

        if not isinstance(notification_ids, list) or not notification_ids:
            return jsonify({
                "status": "error",
                "message": "notification_ids must be a non-empty list"
            }), 400

        if not all(isinstance(n, str) and n for n in notification_ids):
            return jsonify({
                "status": "error",
                "message": "notification_ids must be strings"
            }), 400

        result = _manual_sync(notification_ids)
        success = result['ok']

        # After the call, and reflecting what it actually returned: recording
        # "synced" up front made a refused or failed batch read as a success.
        (record if success else record_failure)(
            'notification.sync_batch',
            f"{'Synced' if success else 'Failed to sync'} a group of "
            f"{len(notification_ids)} notification(s) as one transfer",
            target_type='notification',
            detail={'notification_count': len(notification_ids),
                    'run_ids': result['run_ids']},
        )

        return jsonify({
            "status": "success" if success else "error",
            "message": result['message'],
            # Transfers are created once each batch passes its safety check,
            # so a fresh request has run ids to follow, not transfer ids yet.
            "transfer_ids": [],
            "run_ids": result['run_ids'],
        }), (200 if success else 400)

    except Exception as e:
        logger.exception(f"Error in batch webhook sync: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to start batch sync: {str(e)}"
        }), 500


@webhooks_bp.route('/webhook/anime/notifications/<notification_id>/sync', methods=['POST'])
@require_auth
def api_anime_webhook_sync(notification_id):
    """Manually trigger sync for an anime webhook notification"""
    try:
        result = _manual_sync([notification_id])

        if result['ok']:
            record('notification.sync', f"Synced the anime notification {notification_id}",
                   target_type='notification', target_id=notification_id,
                   detail={'media_type': 'anime', 'manual': True,
                           'run_ids': result['run_ids']})
            return jsonify({
                "status": "success",
                "message": result['message'],
                "run_ids": result['run_ids'],
            })
        else:
            return jsonify({
                "status": "error",
                "message": result['message']
            }), 400
            
    except Exception as e:
        logger.error(f"Error triggering anime webhook sync: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to trigger anime sync: {str(e)}"
        }), 500


# ===== WEBHOOK DELETION =====

@webhooks_bp.route('/webhook/series/notifications/<notification_id>/delete', methods=['POST'])
@require_auth
def api_series_webhook_delete_notification(notification_id):
    """Delete a series webhook notification"""
    try:
        success = transfer_coordinator.series_webhook_model.delete(notification_id)
        
        if success:
            record('notification.delete', f"Deleted the series notification {notification_id}",
                   target_type='notification', target_id=notification_id)
            return jsonify({
                "status": "success",
                "message": "Series notification deleted successfully"
            })
        else:
            return jsonify({
                "status": "error",
                "message": "Failed to delete series notification"
            }), 400
            
    except Exception as e:
        logger.error(f"Error deleting series notification: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to delete series notification: {str(e)}"
        }), 500


@webhooks_bp.route('/webhook/anime/notifications/<notification_id>/delete', methods=['POST'])
@require_auth
def api_anime_webhook_delete_notification(notification_id):
    """Delete an anime webhook notification"""
    try:
        success = transfer_coordinator.series_webhook_model.delete(notification_id)
        
        if success:
            record('notification.delete', f"Deleted the anime notification {notification_id}",
                   target_type='notification', target_id=notification_id)
            return jsonify({
                "status": "success",
                "message": "Anime notification deleted successfully"
            })
        else:
            return jsonify({
                "status": "error",
                "message": "Failed to delete anime notification"
            }), 400
            
    except Exception as e:
        logger.error(f"Error deleting anime notification: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to delete anime notification: {str(e)}"
        }), 500


@webhooks_bp.route('/webhook/notifications/<notification_id>/delete', methods=['POST'])
@require_auth
def api_webhook_delete_notification(notification_id):
    """Delete a webhook notification"""
    try:
        success = transfer_coordinator.webhook_model.delete(notification_id)
        
        if success:
            record('notification.delete', f"Deleted the movie notification {notification_id}",
                   target_type='notification', target_id=notification_id)
            return jsonify({
                "status": "success",
                "message": "Notification deleted successfully"
            })
        else:
            return jsonify({
                "status": "error",
                "message": "Failed to delete notification"
            }), 400
            
    except Exception as e:
        logger.error(f"Error deleting notification: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to delete notification: {str(e)}"
        }), 500


# ===== WEBHOOK MARK AS COMPLETE =====

@webhooks_bp.route('/webhook/notifications/<notification_id>/complete', methods=['POST'])
@require_auth
def api_webhook_mark_notification_complete(notification_id):
    """Mark a movie webhook notification as complete"""
    try:
        # Get the notification first to verify it exists
        notification = transfer_coordinator.webhook_model.get(notification_id)
        
        if not notification:
            return jsonify({
                "status": "error",
                "message": "Notification not found"
            }), 404
        
        # Update the status to completed
        from datetime import datetime
        success = transfer_coordinator.webhook_model.update(notification_id, {
            'status': 'completed',
            'completed_at': datetime.now().isoformat()
        })
        
        if success:
            logger.info(f"Movie notification {notification_id} manually marked as complete")
            record('notification.complete', f"Marked the movie notification {notification_id} complete",
                   target_type='notification', target_id=notification_id)
            return jsonify({
                "status": "success",
                "message": "Movie notification marked as complete successfully"
            })
        else:
            return jsonify({
                "status": "error",
                "message": "Failed to mark notification as complete"
            }), 400
            
    except Exception as e:
        logger.error(f"Error marking movie notification as complete: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to mark notification as complete: {str(e)}"
        }), 500


@webhooks_bp.route('/webhook/series/notifications/<notification_id>/complete', methods=['POST'])
@require_auth
def api_series_webhook_mark_notification_complete(notification_id):
    """Mark a series webhook notification as complete"""
    try:
        # Get the notification first to verify it exists
        notification = transfer_coordinator.series_webhook_model.get(notification_id)
        
        if not notification:
            return jsonify({
                "status": "error",
                "message": "Series notification not found"
            }), 404
        
        # Update the status to completed
        from datetime import datetime
        success = transfer_coordinator.series_webhook_model.update(notification_id, {
            'status': 'completed',
            'completed_at': datetime.now().isoformat()
        })
        
        if success:
            series_title = notification.get('series_title', 'Unknown')
            logger.info(f"Series notification {notification_id} ({series_title}) manually marked as complete")
            record('notification.complete', f"Marked the series notification {notification_id} complete",
                   target_type='notification', target_id=notification_id)
            return jsonify({
                "status": "success",
                "message": "Series notification marked as complete successfully"
            })
        else:
            return jsonify({
                "status": "error",
                "message": "Failed to mark series notification as complete"
            }), 400
            
    except Exception as e:
        logger.error(f"Error marking series notification as complete: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to mark series notification as complete: {str(e)}"
        }), 500


@webhooks_bp.route('/webhook/anime/notifications/<notification_id>/complete', methods=['POST'])
@require_auth
def api_anime_webhook_mark_notification_complete(notification_id):
    """Mark an anime webhook notification as complete"""
    try:
        # Get the notification first to verify it exists
        notification = transfer_coordinator.series_webhook_model.get(notification_id)
        
        if not notification:
            return jsonify({
                "status": "error",
                "message": "Anime notification not found"
            }), 404
        
        # Update the status to completed
        from datetime import datetime
        success = transfer_coordinator.series_webhook_model.update(notification_id, {
            'status': 'completed',
            'completed_at': datetime.now().isoformat()
        })
        
        if success:
            series_title = notification.get('series_title', 'Unknown')
            logger.info(f"Anime notification {notification_id} ({series_title}) manually marked as complete")
            record('notification.complete', f"Marked the anime notification {notification_id} complete",
                   target_type='notification', target_id=notification_id)
            return jsonify({
                "status": "success",
                "message": "Anime notification marked as complete successfully"
            })
        else:
            return jsonify({
                "status": "error",
                "message": "Failed to mark anime notification as complete"
            }), 400
            
    except Exception as e:
        logger.error(f"Error marking anime notification as complete: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to mark anime notification as complete: {str(e)}"
        }), 500


# ===== WEBHOOK SETTINGS =====

@webhooks_bp.route('/webhook/settings', methods=['GET', 'POST'])
@require_auth
def api_webhook_settings():
    """Get or update webhook settings"""
    if request.method == 'GET':
        try:
            # All four are database settings; the resolver applies the same
            # defaults and bounds the writer below does.
            store = transfer_coordinator.settings_service
            settings = {
                "auto_sync_movies": store.get_bool('AUTO_SYNC_MOVIES'),
                "auto_sync_series": store.get_bool('AUTO_SYNC_SERIES'),
                "auto_sync_anime": store.get_bool('AUTO_SYNC_ANIME'),
                "series_anime_sync_wait_time": store.get_int('SERIES_ANIME_SYNC_WAIT_TIME'),
            }
            return jsonify({
                "status": "success",
                "settings": settings
            })
        except Exception as e:
            return jsonify({
                "status": "error",
                "message": f"Failed to get settings: {str(e)}"
            }), 500
    
    else:  # POST
        try:
            data = request.json
            if not data:
                return jsonify({"status": "error", "message": "No data provided"}), 400
            
            # Written through the resolver, which owns the bounds. The wait
            # time used to be clamped here and nowhere else, so a value set by
            # any other path went unchecked.
            store = transfer_coordinator.settings_service
            payload = {
                key: data[form_key]
                for key, form_key in (
                    ('AUTO_SYNC_MOVIES', 'auto_sync_movies'),
                    ('AUTO_SYNC_SERIES', 'auto_sync_series'),
                    ('AUTO_SYNC_ANIME', 'auto_sync_anime'),
                    ('SERIES_ANIME_SYNC_WAIT_TIME', 'series_anime_sync_wait_time'),
                )
                if form_key in data
            }
            saved, _refused, errors = store.set_many(payload)
            if errors:
                return jsonify({"status": "error", "message": "; ".join(errors)}), 400
            # After the error gate: a rejected save must not be recorded as a
            # change, and `saved` is what actually persisted.
            record('settings.webhook_update',
                   f"Changed webhook settings: {', '.join(sorted(saved)) or 'nothing'}",
                   target_type='setting', target_id='webhook',
                   detail={'keys': sorted(saved)})
            for key, value in saved.items():
                logger.info(f"{key} updated (DB): {value}")
            
            return jsonify({
                "status": "success",
                "message": "Settings updated successfully"
            })
            
        except Exception as e:
            logger.error(f"Error updating webhook settings: {e}")
            return jsonify({
                "status": "error",
                "message": f"Failed to update settings: {str(e)}"
            }), 500


# ===== DISCORD =====
#
# Discord used to be configured here: /discord/settings and /discord/test,
# reading and writing five DISCORD_* settings keys. It is a connector now —
# see routes/connectors.py — because one webhook URL could only ever mean one
# destination, and every announcement the app makes landed in it.


# ===== DRY-RUN ENDPOINTS =====

@webhooks_bp.route('/webhook/notifications/<notification_id>/dry-run', methods=['POST'])
@require_auth
def api_webhook_dry_run(notification_id):
    """Perform manual dry-run for a movie webhook notification"""
    try:
        # Get the notification
        notification = transfer_coordinator.webhook_model.get(notification_id)
        
        if not notification:
            return jsonify({
                "status": "error",
                "message": "Notification not found"
            }), 404
        
        logger.info(f"Manual dry-run requested for movie: {notification['title']}")
        
        # Get source path
        source_path = notification['folder_path']
        if not source_path:
            return jsonify({
                "status": "error",
                "message": "Missing folder_path in notification"
            }), 400
        
        # Use PathService to construct destination path (consistent with actual sync)
        try:
            dest_path = transfer_coordinator.destination_for_webhook(
                'radarr_webhook', notification, source_path, 'movies')
        except ValueError as e:
            return jsonify({
                "status": "error",
                "message": str(e)
            }), 400
        
        logger.debug(f"Source: {source_path}")
        logger.debug(f"Dest: {dest_path}")
        
        # Perform dry-run using transfer service
        dry_run_result = transfer_coordinator.transfer_service.perform_dry_run_rsync(
            source_path=source_path,
            dest_path=dest_path,
            media_type='movies',
        )
        
        logger.info(f"Dry-run completed: {dry_run_result.get('safe_to_sync', False)}")
        
        return jsonify({
            "status": "success",
            "dry_run_result": dry_run_result
        })
        
    except Exception as e:
        logger.exception(f"Error performing dry-run: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to perform dry-run: {str(e)}"
        }), 500


@webhooks_bp.route('/webhook/series/notifications/<notification_id>/dry-run', methods=['POST'])
@require_auth
def api_series_webhook_dry_run(notification_id):
    """Perform manual dry-run for a series webhook notification"""
    try:
        # Get the notification
        notification = transfer_coordinator.series_webhook_model.get(notification_id)
        
        if not notification:
            return jsonify({
                "status": "error",
                "message": "Series notification not found"
            }), 404
        
        logger.info(f"Manual dry-run requested for series: {notification['series_title']} Season {notification.get('season_number', 'Unknown')}")
        
        # Extract paths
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
            logger.info(f"Using actual season_path from webhook: {source_path}")
        elif series_path and season_number is not None:
            # FALLBACK: Reconstruct season path if season_path is not available
            # This is a fallback only, assumes Sonarr's standard "Season XX" format
            source_path = f"{series_path.rstrip('/')}/Season {season_number:02d}"
            logger.warning(f"season_path not in notification, reconstructed: {source_path}")
        elif series_path:
            # Whole series sync (rare case, no season specified)
            source_path = series_path
            logger.info(f"Using series_path for whole series sync: {source_path}")
        else:
            return jsonify({
                "status": "error",
                "message": "Missing series_path and season_path in notification"
            }), 400
        
        # Use PathService to construct destination path (consistent with actual sync)
        try:
            dest_path = transfer_coordinator.destination_for_webhook(
                'sonarr_webhook', notification, source_path, media_type)
        except ValueError as e:
            return jsonify({
                "status": "error",
                "message": str(e)
            }), 400
        
        logger.debug(f"Source: {source_path}")
        logger.debug(f"Dest: {dest_path}")
        
        # Perform dry-run using transfer service
        dry_run_result = transfer_coordinator.transfer_service.perform_dry_run_rsync(
            source_path=source_path,
            dest_path=dest_path,
            media_type=media_type,
        )
        
        logger.info(f"Dry-run completed: {dry_run_result.get('safe_to_sync', False)}")
        
        return jsonify({
            "status": "success",
            "dry_run_result": dry_run_result
        })
        
    except Exception as e:
        logger.exception(f"Error performing series dry-run: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to perform dry-run: {str(e)}"
        }), 500


@webhooks_bp.route('/webhook/anime/notifications/<notification_id>/dry-run', methods=['POST'])
@require_auth
def api_anime_webhook_dry_run(notification_id):
    """Perform manual dry-run for an anime webhook notification (same as series)"""
    return api_series_webhook_dry_run(notification_id)


# ===== RENAME NOTIFICATION ENDPOINTS =====

@webhooks_bp.route('/webhook/rename/notifications')
@require_auth
def api_rename_notifications():
    """Get all rename notifications"""
    try:
        status_filter = request.args.get('status')
        media_type_filter = request.args.get('media_type')
        limit = request.args.get('limit', 50, type=int)
        
        if not rename_service:
            return jsonify({
                "status": "error",
                "message": "Rename service not initialized"
            }), 500
        
        notifications = rename_service.rename_model.get_all(
            status_filter=status_filter,
            media_type_filter=media_type_filter,
            limit=limit
        )
        
        return jsonify({
            "status": "success",
            "notifications": notifications,
            "total": len(notifications)
        })
        
    except Exception as e:
        logger.error(f"Error getting rename notifications: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to get rename notifications: {str(e)}"
        }), 500


@webhooks_bp.route('/webhook/rename/notifications/<notification_id>')
@require_auth
def api_rename_notification_details(notification_id):
    """Get specific rename notification details"""
    try:
        if not rename_service:
            return jsonify({
                "status": "error",
                "message": "Rename service not initialized"
            }), 500
        
        notification = rename_service.rename_model.get(notification_id)
        
        if not notification:
            return jsonify({
                "status": "error",
                "message": "Rename notification not found"
            }), 404
        
        return jsonify({
            "status": "success",
            "notification": notification
        })
        
    except Exception as e:
        logger.error(f"Error getting rename notification details: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to get rename notification details: {str(e)}"
        }), 500


@webhooks_bp.route('/webhook/rename/notifications/<notification_id>/json')
@require_auth
def api_rename_notification_json(notification_id):
    """Get raw webhook JSON for a rename notification"""
    try:
        if not rename_service:
            return Response(
                json.dumps({"error": "Rename service not initialized"}, indent=2),
                mimetype='application/json',
                status=500
            )
        
        notification = rename_service.rename_model.get(notification_id)
        
        if not notification:
            return Response(
                json.dumps({"error": "Rename notification not found"}, indent=2),
                mimetype='application/json',
                status=404
            )
        
        raw_webhook_data = notification.get('raw_webhook_data')
        
        if not raw_webhook_data:
            return Response(
                json.dumps({"error": "Raw webhook data not available for this notification"}, indent=2),
                mimetype='application/json',
                status=404
            )
        
        return Response(
            raw_webhook_data,
            mimetype='application/json',
            headers={
                'Content-Disposition': f'inline; filename="rename_webhook_{notification_id}.json"'
            }
        )
        
    except Exception as e:
        logger.error(f"Error getting rename webhook JSON: {e}")
        return Response(
            json.dumps({"error": f"Failed to get rename webhook JSON: {str(e)}"}, indent=2),
            mimetype='application/json',
            status=500
        )


@webhooks_bp.route('/webhook/rename/notifications/<notification_id>/delete', methods=['POST'])
@require_auth
def api_rename_notification_delete(notification_id):
    """Delete a rename notification"""
    try:
        if not rename_service:
            return jsonify({
                "status": "error",
                "message": "Rename service not initialized"
            }), 500
        
        success = rename_service.rename_model.delete(notification_id)
        
        if success:
            record('notification.delete', f"Deleted the rename notification {notification_id}",
                   target_type='notification', target_id=notification_id)
            return jsonify({
                "status": "success",
                "message": "Rename notification deleted successfully"
            })
        else:
            return jsonify({
                "status": "error",
                "message": "Failed to delete rename notification"
            }), 400
            
    except Exception as e:
        logger.error(f"Error deleting rename notification: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to delete rename notification: {str(e)}"
        }), 500


@webhooks_bp.route('/webhook/rename/notifications/<notification_id>/verify', methods=['POST'])
@require_auth
def api_rename_notification_verify(notification_id):
    """Verify renamed files against the expected Sonarr target filenames."""
    try:
        if not rename_service:
            return jsonify({
                "status": "error",
                "message": "Rename service not initialized"
            }), 500

        success, result = rename_service.verify_rename_notification(notification_id)

        if not success and result.get('status') == 'not_found':
            return jsonify({
                "status": "error",
                "message": result.get('message', 'Rename notification not found')
            }), 404

        (record if success else record_failure)(
            'notification.verify_rename',
            f"{'Verified' if success else 'Could not verify'} the renamed files "
            f"for {notification_id}",
            target_type='notification', target_id=notification_id,
        )
        return jsonify({
            "status": "success" if success else "error",
            "result": result
        }), 200 if success else 400

    except Exception as e:
        logger.error(f"Error verifying rename notification: {e}")
        return jsonify({
            "status": "error",
            "message": f"Failed to verify rename notification: {str(e)}"
        }), 500
