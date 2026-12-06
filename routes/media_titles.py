#!/usr/bin/env python3
"""
The title table: every show and film on the media server, with its TMDB id.

Everything needs a sign-in. Reading never walks the disk or asks TMDB; the
scan does both in the background, and a pick asks TMDB for one entry.
"""

import logging

from flask import Blueprint, jsonify, request

from actor import current_actor
from auth import require_auth
from services.media_titles import MediaTitlesError

media_titles_bp = Blueprint('media_titles', __name__)
logger = logging.getLogger('dragoncp.routes.media_titles')

_service = None


def init_media_titles_routes(service):
    global _service
    _service = service


def _refuse(error: str, status: int):
    return jsonify({'success': False, 'error': error, 'message': error}), status


def _call(fn, status: int = 200):
    if _service is None:
        return _refuse('The title table is not available', 503)
    try:
        return jsonify({'success': True, **fn()}), status
    except MediaTitlesError as error:
        return _refuse(str(error), error.status)
    except Exception:  # noqa: BLE001 - the screen must say something, not 500
        logger.exception('Title request failed')
        return _refuse('The request failed; see the backend log', 500)


def _actor_name() -> str:
    return current_actor().name


@media_titles_bp.route('/media-titles')
@require_auth
def api_overview():
    """How many titles there are, how many have a TMDB id, and the scan's state."""
    return _call(lambda: _service.overview())


@media_titles_bp.route('/media-titles/scan', methods=['POST'])
@require_auth
def api_scan():
    """List the library folders, then match TMDB ids, in the background."""
    def run():
        started, status = _service.start_scan(actor=_actor_name())
        return {'started': started, 'scan': status}
    return _call(run, 202)


#: Filters the title list accepts; anything else lists every title.
_LIBRARIES = ('movies', 'tvshows', 'anime')
_TITLE_STATES = ('matched', 'split', 'pick', 'waiting', 'none')
_TITLE_SORTS = ('name', 'size', 'files', 'year')


@media_titles_bp.route('/media-titles/list')
@require_auth
def api_list():
    """One page of titles: search, library and TMDB-state filters, a sort, with counts."""
    library = request.args.get('library')
    state = request.args.get('state')
    sort = request.args.get('sort')
    return _call(lambda: _service.list_titles(
        q=request.args.get('q'),
        media_type=library if library in _LIBRARIES else None,
        state=state if state in _TITLE_STATES else None,
        sort=sort if sort in _TITLE_SORTS else None,
        limit=request.args.get('limit', default=50, type=int),
        offset=request.args.get('offset', default=0, type=int)))


@media_titles_bp.route('/media-titles/unmatched')
@require_auth
def api_unmatched():
    """Titles with a folder here and no TMDB id, for a person to pick."""
    return _call(lambda: {'titles': _service.unmatched()})


@media_titles_bp.route('/media-titles/<int:title_id>/tmdb-search')
@require_auth
def api_candidates(title_id: int):
    """What TMDB has for one title; the folder's name unless `q` is given."""
    year = request.args.get('year', type=int)
    return _call(lambda: _service.candidates(title_id, request.args.get('q'), year))


@media_titles_bp.route('/media-titles/<int:title_id>/tmdb', methods=['PUT'])
@require_auth
def api_pick(title_id: int):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _refuse('Send a JSON object', 400)
    return _call(lambda: _service.pick(title_id, body.get('tmdb_id'), actor=_actor_name()))


@media_titles_bp.route('/media-titles/<int:title_id>/tmdb', methods=['DELETE'])
@require_auth
def api_clear(title_id: int):
    """`?none=1`: TMDB has nothing for it, stop asking. Otherwise: search again."""
    if request.args.get('none') in ('1', 'true', 'yes'):
        return _call(lambda: {'title': _service.no_match(title_id, actor=_actor_name())})
    return _call(lambda: {'title': _service.search_again(title_id)})
