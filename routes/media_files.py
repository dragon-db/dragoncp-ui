#!/usr/bin/env python3
"""
The master media table: every video file on the media server, and its history.

Everything needs a sign-in. Reading never walks the disk; the index does, in
the background, and only on the media server's own disks.
"""

import logging

from flask import Blueprint, jsonify, request

from actor import current_actor

from auth import require_auth
from services.media_files.service import FixRefused

media_files_bp = Blueprint('media_files', __name__)
logger = logging.getLogger('dragoncp.routes.media_files')

_service = None


def init_media_files_routes(service):
    global _service
    _service = service


def _refuse(error: str, status: int):
    return jsonify({'success': False, 'error': error, 'message': error}), status


def _call(fn, status: int = 200):
    if _service is None:
        return _refuse('The master media table is not available', 503)
    try:
        return jsonify({'success': True, **fn()}), status
    except Exception:  # noqa: BLE001 - the screen must say something, not 500
        logger.exception('Media file request failed')
        return _refuse('The request failed; see the backend log', 500)


@media_files_bp.route('/media-files')
@require_auth
def api_overview():
    """Files per library, edited and removed counts, and the index's state."""
    return _call(lambda: _service.overview())


@media_files_bp.route('/media-files/index', methods=['POST'])
@require_auth
def api_index():
    """Fill the table (a library's first time) or check it (after), in the background."""
    def run():
        started, status = _service.start_index(current_actor())
        return {'started': started, 'index': status}
    return _call(run, 202)


@media_files_bp.route('/media-files/fix', methods=['POST'])
@require_auth
def api_fix():
    """
    Record one kind of check finding in one library, in the background.
    Body: `{"library", "finding", "expect", "token"}`; `expect` is how many
    were listed and `token` is that finding's entry in the check's `tokens`.
    """
    if _service is None:
        return _refuse('The master media table is not available', 503)
    body = request.get_json(silent=True) or {}
    try:
        started, status = _service.start_fix(current_actor(), str(body.get('library') or ''),
                                             str(body.get('finding') or ''), body.get('expect'),
                                             body.get('token'))
    except FixRefused as refused:
        return _refuse(str(refused), 400)
    except Exception:  # noqa: BLE001 - the screen must say something, not 500
        logger.exception('Starting a check fix failed')
        return _refuse('The request failed; see the backend log', 500)
    return jsonify({'success': True, 'started': started, 'index': status}), 202


@media_files_bp.route('/media-files/index', methods=['DELETE'])
@require_auth
def api_stop():
    """Stop the index. Files already read stay in the table."""
    return _call(lambda: {'stopping': _service.stop_index()})


#: Filters the file list accepts; anything else lists every file.
_LIBRARIES = ('movies', 'tvshows', 'anime')
_FILE_STATES = ('here', 'changed', 'edited', 'removed', 'tba')


@media_files_bp.route('/media-files/list')
@require_auth
def api_list():
    """One page of files: search, library, state and title filters, with counts."""
    library = request.args.get('library')
    state = request.args.get('state')

    def run():
        page = _service.store.search(
            q=request.args.get('q'),
            media_type=library if library in _LIBRARIES else None,
            state=state if state in _FILE_STATES else None,
            media_title_id=request.args.get('title', type=int),
            limit=request.args.get('limit', default=50, type=int),
            offset=request.args.get('offset', default=0, type=int))
        return {'files': page.pop('rows'), **page}
    return _call(run)


@media_files_bp.route('/media-files/by-path')
@require_auth
def api_file_by_path():
    """One file's history, found by where the file is (2.4.5).

    For Explore, which knows a file by its library and its path inside it and
    not by its row. `file` is null when nothing is recorded for that path yet:
    the answer is still a success, with no events.
    """
    library = request.args.get('library')
    path = (request.args.get('path') or '').strip().strip('/')
    if library not in _LIBRARIES or not path or '..' in path.split('/'):
        return _refuse('Name a library and a file inside it', 400)
    limit = request.args.get('limit', default=100, type=int)

    def run():
        row = _service.store.get_by_path(library, path)
        if row is None:
            return {'file': None, 'events': []}
        return {'file': row, 'events': _service.store.events(row['id'], limit)}
    return _call(run)


@media_files_bp.route('/media-files/replaced-edits')
@require_auth
def api_replaced_edits():
    """The edited files one sync replaced, each with the edit it lost (2.4.5).

    For the "edited file replaced" alert's Re-apply link: Explore opens Edit
    tracks on exactly these files. Read from the file history.
    """
    transfer_id = (request.args.get('transfer') or '').strip()
    if not transfer_id:
        return _refuse('Name the transfer', 400)
    return _call(lambda: {'files': _service.edits_replaced_by(transfer_id)})


@media_files_bp.route('/media-files/<int:file_id>')
@require_auth
def api_file(file_id: int):
    """One file's row, the title it belongs to, and its history, newest first."""
    row = _service.store.get(file_id) if _service else None
    if row is None:
        return _refuse('No such file', 404)
    limit = request.args.get('limit', default=100, type=int)

    def run():
        title = _service.titles.get_by_id(row['media_title_id']) \
            if row.get('media_title_id') else None
        brief = None
        if title:
            brief = {'id': title['id'], 'folder': title.get('local_folder'),
                     'title': title.get('title'), 'year': title.get('year'),
                     'source': title.get('source'), 'tmdb_id': title.get('tmdb_id'),
                     'tmdb_kind': title.get('tmdb_kind'), 'media_type': title.get('media_type'),
                     'poster': title.get('tmdb_poster') or None}
        return {'file': row, 'title': brief, 'events': _service.store.events(file_id, limit)}
    return _call(run)
