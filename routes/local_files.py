#!/usr/bin/env python3
"""
File manager: the folders of the media server's libraries, the review of a
rename, move, merge, new folder or delete, and the run.

Everything here reads and changes the media server's own disks; nothing asks
the remote server. A delete asks for the signed-in admin's password again
before it starts, the same as a delete on the remote server: the app is
built as if a stranger can reach it. The default delete moves files to Backups;
"Delete for good" cannot be undone.

An upload is the one request in DragonCP whose body is not JSON: it is the
file itself, read off the connection as it arrives. That keeps a film out of
memory, and keeps the upload outside the small size limit every other request
has, without lifting that limit for anything else.

A picture is the one answer that is not JSON: the file as it is, for the page
to show. Only a picture is ever sent this way, and only after its first bytes
were checked.
"""

import logging

from flask import Blueprint, Response, jsonify, request
from werkzeug.wsgi import wrap_file

from auth import require_auth
from routes.remote_space import confirm_password
from services.local_files import Refused

local_files_bp = Blueprint('local_files', __name__)
logger = logging.getLogger('dragoncp.routes.local_files')

_service = None

_BAD_BODY = 'That request could not be read. Reload the page and try again.'

#: How long an upload may send nothing before it is taken as cut off.
_STALL_SECONDS = 120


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


@local_files_bp.route('/file-manager/picture')
@require_auth
def api_local_files_picture():
    """One picture from a library folder, as it is on the disk."""
    problem = _guard()
    if problem:
        return problem
    try:
        stream, what = _service.pictures.open(request.args.get('library') or '',
                                              request.args.get('path') or '')
    except Refused as refused:
        return _refuse(refused.message, refused.status, refused.code)
    except Exception:  # noqa: BLE001 - the page must say something, not 500 blankly
        logger.exception('Could not open a picture')
        return _refuse('That picture could not be read. See the application log.', 500)
    response = Response(wrap_file(request.environ, stream), mimetype=what['type'],
                        direct_passthrough=True)
    response.headers['Content-Length'] = str(what['size'])
    # The type was read from the file's own bytes. The browser must not guess
    # another one, and must not run anything if the address is opened directly.
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Content-Security-Policy'] = "default-src 'none'; sandbox"
    response.headers['Content-Disposition'] = 'inline'
    response.headers['Cache-Control'] = 'private, no-store'
    return response


@local_files_bp.route('/file-manager/upload/types')
@require_auth
def api_local_files_upload_types():
    """Which kinds of file may be uploaded, and their endings."""
    problem = _guard()
    if problem:
        return problem
    return _answer(_service.uploads.types)


@local_files_bp.route('/file-manager/upload/review', methods=['POST'])
@require_auth
def api_local_files_upload_review():
    """Check each chosen file by name, size and first bytes. Changes nothing."""
    problem = _guard()
    if problem:
        return problem
    payload = _body()
    if payload is None:
        return _refuse(_BAD_BODY, 400)
    return _answer(lambda: {'review': _service.uploads.review(payload)})


@local_files_bp.route('/file-manager/upload', methods=['PUT'])
@require_auth
def api_local_files_upload():
    """Take one file into one folder. The body is the file, nothing else."""
    problem = _guard()
    if problem:
        return problem
    try:
        size = int(request.headers.get('Content-Length', ''))
    except ValueError:
        size = -1
    if size < 0 or request.headers.get('Transfer-Encoding'):
        return _refuse('The upload did not say how big the file is.', 411)

    # Straight off the connection: `request.stream` would refuse anything over
    # the size limit the rest of the API has, and hold nothing back for us.
    stream = request.environ['wsgi.input']
    left = [size]

    def read(count: int) -> bytes:
        count = min(count, left[0])
        if count <= 0:
            return b''
        block = stream.read(count)
        left[0] -= len(block)
        return block

    # A phone that falls asleep stops sending without closing anything. Without
    # a limit the upload would wait for ever and keep every later one out.
    sock = request.environ.get('gunicorn.socket')
    if sock is not None:
        sock.settimeout(_STALL_SECONDS)
    try:
        return _answer(lambda: {'file': _service.uploads.take(
            request.args.get('library') or '', request.args.get('path') or '',
            request.args.get('name'), size, read)})
    finally:
        if sock is not None and left[0] == 0:
            sock.settimeout(None)
