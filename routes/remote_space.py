#!/usr/bin/env python3
"""
Remote space: the list of what is on the remote server, the review of what an
admin ticked, and the delete run.

Reading the list asks Sonarr and Radarr and nothing over SSH. The delete is
the one place this application removes anything from the remote server, and
it asks for the signed-in admin's password again before it starts: production
is reachable from outside, and a remote delete cannot be undone.
"""

import logging

from flask import Blueprint, g, jsonify, request

import login_guard
from activity_log import record_refusal
from auth import authenticate, require_auth
from services.remote_space import Refused

remote_space_bp = Blueprint('remote_space', __name__)
logger = logging.getLogger('dragoncp.routes.remote_space')

_service = None


def init_remote_space_routes(service):
    global _service
    _service = service


def _refuse(error: str, status: int, code: str = ''):
    body = {'success': False, 'error': error, 'message': error}
    if code:
        body['code'] = code
    return jsonify(body), status


def _guard():
    if _service is None:
        return _refuse('Remote space is not available', 503)
    return None


def _address() -> str:
    forwarded = request.headers.get('X-Forwarded-For', '')
    return forwarded.split(',')[0].strip() if forwarded else (request.remote_addr or '')


def _body():
    """The request's JSON object, or None when it is anything else."""
    payload = request.get_json(silent=True)
    return payload if isinstance(payload, dict) else None


def _items(payload):
    """The ticked keys as a list of text, or None when that is not what was sent."""
    items = payload.get('items')
    if items is None:
        return []
    if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
        return None
    return items


_BAD_BODY = 'That request could not be read. Reload the page and try again.'


def confirm_password(payload, action: str, summary: str, nothing: str,
                     target_type: str = 'remote_space'):
    """Check the signed-in admin's password again. A refusal to return, or None.

    Shared by every delete, on the remote server and on the media server: a
    wrong password counts towards the sign-in lockout and is written to the
    activity log.
    """
    password = payload.get('password') or ''
    username = (g.current_account or {}).get('username') or ''
    if not isinstance(password, str) or not password:
        return _refuse('Enter your password to confirm.', 400, 'PASSWORD_NEEDED')

    address = _address()
    wait = login_guard.retry_after(username, address)
    if wait is not None:
        return _refuse(f"Too many wrong passwords. Try again in {wait} seconds.", 429,
                       'TOO_MANY_ATTEMPTS')
    if authenticate(username, password) is None:
        login_guard.record_failure(username, address)
        record_refusal(action, summary, target_type=target_type)
        # 403, not 401: the browser treats a 401 as an expired session and
        # signs the admin out, which would lose what they had ticked.
        return _refuse(f"That password is not right. {nothing}", 403,
                       'INVALID_CREDENTIALS')
    # As a sign-in does: a right password clears the count, so a typo last
    # week and another today do not add up to a lockout.
    login_guard.record_success(username, address)
    return None


def _answer(call):
    try:
        return jsonify({'success': True, **call()})
    except Refused as refused:
        return _refuse(refused.message, refused.status, refused.code)
    except Exception:  # noqa: BLE001 - the page must say something, not 500 blankly
        logger.exception('Remote space request failed')
        return _refuse('Remote space could not be read. See the application log.', 500)


@remote_space_bp.route('/remote-space')
@require_auth
def api_remote_space():
    """Every season and film on the remote server, with what DragonCP suggests."""
    problem = _guard()
    if problem:
        return problem
    refresh = str(request.args.get('refresh', '')).lower() in ('1', 'true', 'yes')
    return _answer(lambda: _service.overview(refresh=refresh))


@remote_space_bp.route('/remote-space/seeding', methods=['POST'])
@require_auth
def api_remote_space_seeding():
    """Read once, over SSH, how much of each remote folder a download still holds."""
    problem = _guard()
    if problem:
        return problem
    return _answer(_service.refresh_links)


@remote_space_bp.route('/remote-space/review', methods=['POST'])
@require_auth
def api_remote_space_review():
    """Check the ticked seasons and films again, file by file. Deletes nothing."""
    problem = _guard()
    if problem:
        return problem
    payload = _body()
    items = _items(payload) if payload is not None else None
    if items is None:
        return _refuse(_BAD_BODY, 400)
    return _answer(lambda: _service.review(items))


@remote_space_bp.route('/remote-space/rename', methods=['POST'])
@require_auth
def api_remote_space_rename():
    """Give one season's TBA episodes the titles Sonarr has. Deletes nothing."""
    problem = _guard()
    if problem:
        return problem
    payload = _body()
    if payload is None or not isinstance(payload.get('item') or '', str):
        return _refuse(_BAD_BODY, 400)
    return _answer(lambda: _service.rename_titles(payload.get('item') or ''))


@remote_space_bp.route('/remote-space/delete', methods=['POST'])
@require_auth
def api_remote_space_delete():
    """Start a delete run. Needs the signed-in admin's password again."""
    problem = _guard()
    if problem:
        return problem
    payload = _body()
    items = _items(payload) if payload is not None else None
    if items is None:
        return _refuse(_BAD_BODY, 400)
    refused = confirm_password(payload, 'storage.remote_delete',
                               'Refused a remote cleanup: the password was wrong',
                               'Nothing was deleted.')
    if refused:
        return refused

    def start():
        job = _service.start(items, payload.get('typed'), payload.get('seen'),
                             payload.get('downloads'))
        return {'job': job}
    return _answer(start)


@remote_space_bp.route('/remote-space/jobs/latest')
@require_auth
def api_remote_space_latest_job():
    problem = _guard()
    if problem:
        return problem
    return _answer(lambda: {'job': _service.latest_job()})


@remote_space_bp.route('/remote-space/jobs/<job_id>')
@require_auth
def api_remote_space_job(job_id):
    problem = _guard()
    if problem:
        return problem
    job = _service.job(job_id)
    if job is None:
        return _refuse('No such run', 404)
    return jsonify({'success': True, 'job': job})
