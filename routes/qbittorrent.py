#!/usr/bin/env python3
"""
qBittorrent's page in Integrations: its torrents, and the changes its own web
page offers (2.4.4).

Reads ask qBittorrent and nothing else. Stop, start, force start and
reannounce touch no file. Deleting a torrent can remove files on the remote
server, so it asks for the signed-in admin's password again, like the Remote
space deletes, and is refused for every private torrent.
"""

import gzip
import logging

from flask import Blueprint, jsonify, request

from auth import require_auth
from routes.remote_space import _BAD_BODY, _body, _refuse, confirm_password
from services.downloads import Refused

qbittorrent_bp = Blueprint('qbittorrent', __name__)
logger = logging.getLogger('dragoncp.routes.qbittorrent')

_page = None
#: Answers longer than this many bytes are sent compressed.
_PACK_OVER = 20_000

#: The address's last part, and what the page calls it.
_ACTIONS = {'stop': 'stop', 'start': 'start', 'force-start': 'force_start',
            'reannounce': 'reannounce'}


def init_qbittorrent_routes(page):
    global _page
    _page = page


def _guard():
    if _page is None:
        return _refuse('qBittorrent is not available', 503)
    return None


def _answer(call):
    try:
        return jsonify({'success': True, **call()})
    except Refused as refused:
        return _refuse(refused.message, refused.status, refused.code)
    except Exception:  # noqa: BLE001 - the page must say something, not 500 blankly
        logger.exception('qBittorrent request failed')
        return _refuse('qBittorrent could not be read. See the application log.', 500)


def _packed(response):
    """Send a long list compressed: several hundred torrents are half a megabyte."""
    if response.status_code != 200 or 'gzip' not in request.headers.get('Accept-Encoding', ''):
        return response
    body = response.get_data()
    if len(body) < _PACK_OVER:
        return response
    response.set_data(gzip.compress(body, compresslevel=5))
    response.headers['Content-Encoding'] = 'gzip'
    response.headers['Vary'] = 'Accept-Encoding'
    return response


@qbittorrent_bp.route('/qbittorrent/torrents')
@require_auth
def api_qbittorrent_torrents():
    """Every torrent, with private or public and who shares its files."""
    fresh = str(request.args.get('fresh', '')).lower() in ('1', 'true', 'yes')
    problem = _guard()
    if problem:
        return problem
    return _packed(_answer(lambda: _page.torrents(fresh=fresh)))


@qbittorrent_bp.route('/qbittorrent/torrents/<torrent_hash>')
@require_auth
def api_qbittorrent_torrent(torrent_hash):
    """One torrent: its tracker list and the torrents on the same files."""
    return _guard() or _answer(lambda: _page.details(torrent_hash))


@qbittorrent_bp.route('/qbittorrent/torrents/<torrent_hash>/<action>', methods=['POST'])
@require_auth
def api_qbittorrent_act(torrent_hash, action):
    """Stop, start, force-start or reannounce one torrent. No file is touched."""
    problem = _guard()
    if problem:
        return problem
    if action == 'delete':
        return _delete(torrent_hash)
    if action not in _ACTIONS:
        return _refuse('Not found', 404)
    return _answer(lambda: _page.act(torrent_hash, _ACTIONS[action]))


def _delete(torrent_hash):
    """Remove one torrent, with its files when asked. Needs the password again."""
    payload = _body()
    if payload is None or not isinstance(payload.get('with_files', False), bool):
        return _refuse(_BAD_BODY, 400)
    refused = confirm_password(payload, 'storage.qbittorrent_delete',
                               'Refused removing a torrent from qBittorrent: the password '
                               'was wrong', 'Nothing was removed.', target_type='downloads')
    if refused:
        return refused
    return _answer(lambda: _page.delete(torrent_hash, bool(payload.get('with_files'))))
