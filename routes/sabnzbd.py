#!/usr/bin/env python3
"""
SABnzbd's page in Integrations: what is arriving now, its history, its
orphaned jobs and warnings (2.4.4).

Reads ask SABnzbd and nothing else. The changes are SABnzbd's own: try a
failed job again, take a job off its history, put an orphaned job back or
delete it, clear its warnings. Deleting orphaned jobs removes files on the
remote server, so it asks for the signed-in admin's password again, like the
Remote space deletes.
"""

import logging

from flask import Blueprint, jsonify, request

from auth import require_auth
from routes.remote_space import _BAD_BODY, _body, _refuse, confirm_password
from services.downloads import Refused

sabnzbd_bp = Blueprint('sabnzbd', __name__)
logger = logging.getLogger('dragoncp.routes.sabnzbd')

_page = None


def init_sabnzbd_routes(page):
    global _page
    _page = page


def _guard():
    if _page is None:
        return _refuse('SABnzbd is not available', 503)
    return None


def _answer(call):
    try:
        return jsonify({'success': True, **call()})
    except Refused as refused:
        return _refuse(refused.message, refused.status, refused.code)
    except Exception:  # noqa: BLE001 - the page must say something, not 500 blankly
        logger.exception('SABnzbd request failed')
        return _refuse('SABnzbd could not be read. See the application log.', 500)


def _whole(name: str, default: int) -> int:
    try:
        return int(request.args.get(name, default))
    except (TypeError, ValueError):
        return default


def _yes(name: str) -> bool:
    return str(request.args.get(name, '')).lower() in ('1', 'true', 'yes')


@sabnzbd_bp.route('/sabnzbd/live')
@require_auth
def api_sabnzbd_live():
    """The queue and what is being unpacked, as SABnzbd has it now."""
    return _guard() or _answer(_page.live)


@sabnzbd_bp.route('/sabnzbd/history')
@require_auth
def api_sabnzbd_history():
    """One page of SABnzbd's history, newest first."""
    return _guard() or _answer(lambda: _page.history(
        start=_whole('start', 0), limit=_whole('limit', 50),
        search=request.args.get('search', ''), failed_only=_yes('failed')))


@sabnzbd_bp.route('/sabnzbd/problems')
@require_auth
def api_sabnzbd_problems():
    """Orphaned job folders and SABnzbd's warnings."""
    return _guard() or _answer(lambda: _page.problems(fresh=_yes('fresh')))


@sabnzbd_bp.route('/sabnzbd/history/<job_id>/retry', methods=['POST'])
@require_auth
def api_sabnzbd_retry(job_id):
    """Ask SABnzbd to try a failed job again."""
    return _guard() or _answer(lambda: _page.retry_job(job_id))


@sabnzbd_bp.route('/sabnzbd/history/<job_id>/forget', methods=['POST'])
@require_auth
def api_sabnzbd_forget(job_id):
    """Take a job off SABnzbd's history. Its files are not touched."""
    return _guard() or _answer(lambda: _page.forget_job(job_id))


@sabnzbd_bp.route('/sabnzbd/orphans/retry', methods=['POST'])
@require_auth
def api_sabnzbd_orphan_retry():
    """Put one orphaned job folder back in SABnzbd's queue."""
    problem = _guard()
    if problem:
        return problem
    payload = _body()
    name = payload.get('name') if payload is not None else None
    if not isinstance(name, str) or not name:
        return _refuse(_BAD_BODY, 400)
    return _answer(lambda: _page.retry_orphan(name))


@sabnzbd_bp.route('/sabnzbd/orphans/delete', methods=['POST'])
@require_auth
def api_sabnzbd_orphan_delete():
    """Have SABnzbd delete orphaned job folders. Needs the password again."""
    problem = _guard()
    if problem:
        return problem
    payload = _body()
    names = payload.get('names') if payload is not None else None
    if not isinstance(names, list) or not names \
            or not all(isinstance(name, str) and name for name in names):
        return _refuse(_BAD_BODY, 400)
    refused = confirm_password(payload, 'storage.sabnzbd_orphan_delete',
                               'Refused deleting orphaned SABnzbd jobs: the password was wrong',
                               'Nothing was deleted.', target_type='downloads')
    if refused:
        return refused
    return _answer(lambda: _page.delete_orphans(names))


@sabnzbd_bp.route('/sabnzbd/warnings/clear', methods=['POST'])
@require_auth
def api_sabnzbd_warnings_clear():
    """Clear SABnzbd's list of warnings."""
    return _guard() or _answer(_page.clear_warnings)
