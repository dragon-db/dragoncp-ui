#!/usr/bin/env python3
"""
Leftover downloads: what qBittorrent, SABnzbd and their folders hold on the
remote server, and the remove run an admin starts from it.

Reading the list asks the two clients, Sonarr and Radarr, and nothing over
SSH: the remote folders are measured by the scheduler every six hours, or
when an admin asks. The remove run asks for the signed-in admin's password
again, like the Remote space delete it sits beside. Its progress is read from
the same place: `/remote-space/jobs/<id>`.
"""

import logging

from flask import Blueprint, jsonify, request

from auth import require_auth
from routes.remote_space import _BAD_BODY, _body, _items, _refuse, confirm_password
from services.downloads import Refused
from services.remote_space import Refused as SpaceRefused

downloads_bp = Blueprint('downloads', __name__)
logger = logging.getLogger('dragoncp.routes.downloads')

_service = None


def init_downloads_routes(service):
    global _service
    _service = service


def _guard():
    if _service is None:
        return _refuse('Leftover downloads are not available', 503)
    return None


def _answer(call):
    try:
        return jsonify({'success': True, **call()})
    except (Refused, SpaceRefused) as refused:
        return _refuse(refused.message, refused.status, refused.code)
    except Exception:  # noqa: BLE001 - the page must say something, not 500 blankly
        logger.exception('Downloads request failed')
        return _refuse('The downloads could not be read. See the application log.', 500)


@downloads_bp.route('/downloads')
@require_auth
def api_downloads():
    """Every download on the remote server, with what DragonCP makes of each."""
    problem = _guard()
    if problem:
        return problem
    refresh = str(request.args.get('refresh', '')).lower() in ('1', 'true', 'yes')
    return _answer(lambda: _service.overview(refresh=refresh))


@downloads_bp.route('/downloads/details')
@require_auth
def api_downloads_details():
    """One download: how it is doing now, its trackers, who shares its files."""
    problem = _guard()
    if problem:
        return problem
    key = request.args.get('key', '')
    if not key:
        return _refuse('No download was named.', 400)
    return _answer(lambda: _service.details(key))


@downloads_bp.route('/downloads/measure', methods=['POST'])
@require_auth
def api_downloads_measure():
    """Measure the remote folders now. Refused within ten minutes of the last."""
    problem = _guard()
    if problem:
        return problem
    return _answer(_service.measure_now)


@downloads_bp.route('/downloads/review', methods=['POST'])
@require_auth
def api_downloads_review():
    """Read the ticked downloads again, on the remote server. Removes nothing."""
    problem = _guard()
    if problem:
        return problem
    payload = _body()
    items = _items(payload) if payload is not None else None
    if items is None:
        return _refuse(_BAD_BODY, 400)
    return _answer(lambda: _service.review(items))


@downloads_bp.route('/downloads/remove', methods=['POST'])
@require_auth
def api_downloads_remove():
    """Start a remove run. Needs the signed-in admin's password again."""
    problem = _guard()
    if problem:
        return problem
    payload = _body()
    items = _items(payload) if payload is not None else None
    if items is None:
        return _refuse(_BAD_BODY, 400)
    refused = confirm_password(payload, 'storage.download_remove',
                               'Refused removing downloads: the password was wrong',
                               'Nothing was removed.')
    if refused:
        return refused
    return _answer(lambda: {'job': _service.start(items, payload.get('seen'))})
