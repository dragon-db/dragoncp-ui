#!/usr/bin/env python3
"""
Media tools: which are installed on each server, and a file's basic information.

Everything needs a sign-in. Reading the status never runs a tool; a check or
a probe does, at low priority, and on the remote server only through the
shared browse session. Track edits (below) are the one part that writes, and
only on the media server.
"""

import logging

from flask import Blueprint, jsonify, request

from actor import current_actor
from auth import require_auth
from services.media_tools import MediaToolsError
from services.media_tools.track_edits import (
    TrackEditError, parse_overrides, parse_recipe,
)

media_tools_bp = Blueprint('media_tools', __name__)
logger = logging.getLogger('dragoncp.routes.media_tools')

_service = None


def init_media_tools_routes(service):
    global _service
    _service = service


def _refuse(error: str, status: int):
    return jsonify({'success': False, 'error': error, 'message': error}), status


def _body():
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else None


@media_tools_bp.route('/media-tools')
@require_auth
def api_status():
    """What the last check on each server found. Runs nothing."""
    if _service is None:
        return _refuse('Media tools are not available', 503)
    return jsonify({'success': True, **_service.status()})


@media_tools_bp.route('/media-tools/check', methods=['POST'])
@require_auth
def api_check():
    """Look for the tools on one server and read a file from each library with them."""
    if _service is None:
        return _refuse('Media tools are not available', 503)
    body = _body()
    if body is None:
        return _refuse('Send a JSON object', 400)
    try:
        result = _service.check(str(body.get('side') or ''), auto=bool(body.get('auto')))
    except MediaToolsError as error:
        return _refuse(error.message, error.status)
    except Exception:  # noqa: BLE001 - the panel must say something, not 500
        logger.exception('Media tools check failed')
        return _refuse('The check failed; see the backend log', 500)
    return jsonify({'success': True, 'result': result})


@media_tools_bp.route('/media-tools/probe', methods=['POST'])
@require_auth
def api_probe():
    """The container, duration and tracks of one file in a library, on either server."""
    if _service is None:
        return _refuse('Media tools are not available', 503)
    body = _body()
    if body is None:
        return _refuse('Send a JSON object', 400)
    tool = body.get('tool')
    try:
        result = _service.probe(
            str(body.get('side') or ''), str(body.get('library') or ''),
            body.get('path') if isinstance(body.get('path'), str) else '',
            tool=str(tool) if tool else None, raw=bool(body.get('raw')))
    except MediaToolsError as error:
        return _refuse(error.message, error.status)
    except Exception:  # noqa: BLE001
        logger.exception('Reading a file with the media tools failed')
        return _refuse('Could not read that file; see the backend log', 500)
    return jsonify({'success': True, **result})


# ------------------------------------------------------------------ track edits
#
# Tidy track names and remove subtitle tracks in the media server's library.
# The only writing part of the media tools: a preview first, then a job that
# edits the files one at a time, then Undo. Test mode rehearses.

_edits = None


def init_track_edit_routes(service):
    global _edits
    _edits = service


def _edits_call(fn):
    if _edits is None:
        return _refuse('Track edits are not available', 503)
    try:
        return fn()
    except TrackEditError as error:
        return _refuse(error.message, error.status)
    except Exception:  # noqa: BLE001 - the dialog must say something, not 500
        logger.exception('Track edit request failed')
        return _refuse('The track edit failed; see the backend log', 500)


def _edit_request(body):
    recipe = parse_recipe(body.get('recipe'))
    overrides = parse_overrides(body.get('overrides'))
    paths = body.get('paths')
    if not isinstance(paths, list):
        raise TrackEditError('"paths" must be a list of files.')
    return str(body.get('library') or ''), paths, recipe, overrides


@media_tools_bp.route('/media-tools/edits/preview', methods=['POST'])
@require_auth
def api_edit_preview():
    """What a track edit would do to each file. Reads only."""
    body = _body()
    if body is None:
        return _refuse('Send a JSON object', 400)

    def run():
        library, paths, recipe, overrides = _edit_request(body)
        return jsonify({'success': True, **_edits.preview(library, paths, recipe, overrides)})
    return _edits_call(run)


@media_tools_bp.route('/media-tools/edits', methods=['POST'])
@require_auth
def api_edit_apply():
    """Start editing the files; answers at once with the job to follow."""
    body = _body()
    if body is None:
        return _refuse('Send a JSON object', 400)

    def run():
        library, paths, recipe, overrides = _edit_request(body)
        job = _edits.apply(library, paths, recipe, overrides, body.get('stamps'),
                           actor=current_actor())
        return jsonify({'success': True, 'job': job}), 202
    return _edits_call(run)


@media_tools_bp.route('/media-tools/edits/<job_id>')
@require_auth
def api_edit_job(job_id):
    """One job's progress, file by file."""
    return _edits_call(lambda: jsonify({'success': True, 'job': _edits.job(job_id)}))


@media_tools_bp.route('/media-tools/edits/<job_id>/undo', methods=['POST'])
@require_auth
def api_edit_undo(job_id):
    """Put back what a job changed: names with mkvpropedit, rewritten files from Backups."""
    def run():
        return jsonify({'success': True, 'job': _edits.undo(job_id, actor=current_actor())}), 202
    return _edits_call(run)


@media_tools_bp.route('/media-tools/edits')
@require_auth
def api_edit_history():
    """The last few edits of one title, newest first, for Undo after a reload."""
    library = request.args.get('library', '')
    folder = request.args.get('folder', '')

    def run():
        if not library or not folder:
            raise TrackEditError('Say which library and title.')
        return jsonify({'success': True, 'jobs': _edits.history(library, folder)})
    return _edits_call(run)
