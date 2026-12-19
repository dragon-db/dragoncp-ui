#!/usr/bin/env python3
"""
File manager: the folders of the media server's libraries, the review of a
rename, move, merge, new folder or delete, and the run.

Everything here reads and changes the media server's own disks; nothing asks
the remote server. A delete asks for the signed-in admin's password again
before it starts, the same as a delete on the remote server: production is
reachable from outside, and a delete here cannot be undone.
"""

import logging

from flask import Blueprint, jsonify, request

from auth import require_auth
from routes.remote_space import confirm_password
from services.local_files import Refused

local_files_bp = Blueprint('local_files', __name__)
logger = logging.getLogger('dragoncp.routes.local_files')

_service = None

_BAD_BODY = 'That request could not be read. Reload the page and try again.'


def init_local_files_routes(service):
    global _service
    _service = service


def _refuse(error: str, status: int, code: str = ''):
    body = {'success': False, 'error': error, 'message': error}
    if code:
        body['code'] = code
    return jsonify(body), status


def _guard():
    if _service is None:
        return _refuse('The file manager is not available', 503)
    return None


def _body():
    """The request's JSON object, or None when it is anything else."""
    payload = request.get_json(silent=True)
    return payload if isinstance(payload, dict) else None


def _answer(call):
    try:
        return jsonify({'success': True, **call()})
    except Refused as refused:
        return _refuse(refused.message, refused.status, refused.code)
    except Exception:  # noqa: BLE001 - the page must say something, not 500 blankly
        logger.exception('File manager request failed')
        return _refuse('The file manager could not do that. See the application log.', 500)


@local_files_bp.route('/file-manager')
@require_auth
def api_local_files():
    """What is in one folder of one library on the media server."""
    problem = _guard()
    if problem:
        return problem
    library = request.args.get('library') or ''
    path = request.args.get('path') or ''
    if not library:
        return _answer(lambda: {'libraries': _service.libraries(),
                                'rehearsal': _service.rehearsing,
                                'job': _service.latest_job()})
    return _answer(lambda: _service.listing(library, path))


@local_files_bp.route('/file-manager/facts')
@require_auth
def api_local_files_facts():
    """Per title: on the remote server or not (from the saved comparison) and nested files."""
    problem = _guard()
    if problem:
        return problem
    library = request.args.get('library') or ''
    return _answer(lambda: _service.facts(library))


@local_files_bp.route('/file-manager/review', methods=['POST'])
@require_auth
def api_local_files_review():
    """Work out what an action would do, step by step. Changes nothing."""
    problem = _guard()
    if problem:
        return problem
    payload = _body()
    if payload is None:
        return _refuse(_BAD_BODY, 400)
    return _answer(lambda: _service.review(payload))


@local_files_bp.route('/file-manager/run', methods=['POST'])
@require_auth
def api_local_files_run():
    """Start the run that was reviewed. A delete needs the password again."""
    problem = _guard()
    if problem:
        return problem
    payload = _body()
    if payload is None:
        return _refuse(_BAD_BODY, 400)
    if payload.get('action') == 'delete':
        refused = confirm_password(payload, 'files.delete',
                                   'Refused a delete on the media server: the password '
                                   'was wrong', 'Nothing was deleted.',
                                   target_type='local_files')
        if refused:
            return refused
    return _answer(lambda: {'job': _service.start(payload, payload.get('seen'),
                                                  payload.get('typed'))})


@local_files_bp.route('/file-manager/jobs/latest')
@require_auth
def api_local_files_latest_job():
    problem = _guard()
    if problem:
        return problem
    return _answer(lambda: {'job': _service.latest_job()})


@local_files_bp.route('/file-manager/jobs/<job_id>')
@require_auth
def api_local_files_job(job_id):
    problem = _guard()
    if problem:
        return problem
    job = _service.job(job_id)
    if job is None:
        return _refuse('No such run', 404)
    return jsonify({'success': True, 'job': job})


@local_files_bp.route('/file-manager/jobs/<job_id>/stop', methods=['POST'])
@require_auth
def api_local_files_stop(job_id):
    """Stop the run after the file it is on. What is done stays done."""
    problem = _guard()
    if problem:
        return problem
    return _answer(lambda: _service.stop(job_id))
