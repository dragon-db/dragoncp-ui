#!/usr/bin/env python3
"""
DragonCP Backup Routes

The API is shaped around slots and versions, and around the Backup Engine's
runs. Reading goes to the index (`transfer_coordinator.backups`). Everything
that changes a file, in Backups or in a library, goes through the Backup
Engine (`transfer_coordinator.backup_engine`) and leaves a run behind.

SECURITY: relative paths in a restore selection are validated here with
security.validate_relative_path and again inside the engine. Everything else
the client sends is an identifier looked up in the index — no path from a
request is ever joined onto the filesystem directly.
"""

import logging
from typing import Any, Dict, List, Optional

from flask import Blueprint, jsonify, request

from activity_log import record
from actor import current_actor
from auth import require_auth
from security import validate_path_component, validate_relative_path
from services.backup_engine import stages as S
from services.backups.identity import library_for_media_type
from services.backups.reporting import summarise, summary_line
from services.sizes import size_words

logger = logging.getLogger(__name__)

backups_bp = Blueprint('backups', __name__)

# Set by app.py
transfer_coordinator = None


def init_backup_routes(app_transfer_coordinator):
    global transfer_coordinator
    transfer_coordinator = app_transfer_coordinator


def _service():
    return transfer_coordinator.backups


def _engine():
    return transfer_coordinator.backup_engine


def _decorate(capture: Dict[str, Any]) -> Dict[str, Any]:
    """A version as the screen shows it: why it exists, in words."""
    capture['reason_label'] = S.REASON_LABELS.get(capture.get('reason') or '',
                                                  'Kept by DragonCP')
    capture['origin_label'] = S.kind_label(capture['origin']) if capture.get('origin') else None
    return capture


def _flag(name: str) -> bool:
    """A yes/no query parameter: `?pinned=1` or `?pinned=true`."""
    return (request.args.get(name) or '').strip().lower() in ('1', 'true', 'yes')


def _fail(message: str, code: int = 400):
    return jsonify({'status': 'error', 'message': message}), code


def _body() -> Dict:
    """
    The request's JSON object, or an empty one. A body that is missing, is
    not JSON, or is JSON of another shape (a list, a string) reads as empty,
    so the route answers 400 for what is missing and never breaks on it.
    """
    payload = request.get_json(silent=True)
    return payload if isinstance(payload, dict) else {}


def _error(what: str, error: Exception):
    """An answer for something that broke on the server, with the reason."""
    logger.error(f"{what}: {error}")
    return _fail(f"{what}: {error}", 500)


def _capture_label(capture_id: str) -> str:
    """
    Name a backup version for the activity trail.

    Read before the action wherever the action removes it: once the files and
    the index entry are gone, the recorded entry is the only place that says
    what was deleted, and an id on its own tells nobody anything.
    """
    try:
        capture = _service().captures.get(capture_id)
        if capture:
            parts = [capture.get('title') or capture.get('slot_key') or capture_id]
            season = capture.get('season_number')
            episode = capture.get('episode_number')
            if season is not None and episode is not None:
                parts.append(f"S{int(season):02d}E{int(episode):02d}")
            elif season is not None:
                parts.append(f"Season {int(season)}")
            return ' '.join(str(p) for p in parts if p)
    except Exception:  # noqa: BLE001 - the id below will do as a name
        pass
    return capture_id


def _retention_phrase(rule: Dict) -> str:
    """The retention rule as a sentence fragment, for the activity trail."""
    if not rule or not rule.get('enabled'):
        return 'off'
    keep = rule.get('keep')
    grace = rule.get('grace_hours')
    parts = [f"keep {keep} version(s) per item" if keep is not None else 'enabled']
    if grace:
        parts.append(f"after a {grace}h grace period")
    return ', '.join(parts)


def _selected_files(payload: Dict) -> Optional[List[str]]:
    """
    The file selection from a request body.

    None means every file in the capture. An explicitly empty list is rejected
    rather than silently meaning "all" — the old plan endpoint treated `[]` as
    falsy and planned a restore of everything, which is the opposite of what
    ticking nothing means.
    """
    files = payload.get('files')
    if files is None:
        return None
    if not isinstance(files, list):
        raise ValueError("'files' must be a list of relative paths")
    if not files:
        raise ValueError('Nothing was selected')
    for entry in files:
        if not isinstance(entry, str) or not validate_relative_path(entry):
            raise ValueError(f'Invalid file path rejected: {entry}')
    return files


# ===========================================================================
# Overview and browsing
# ===========================================================================

@backups_bp.route('/backups/overview')
@require_auth
def api_backups_overview():
    """Totals, disk pressure, the retention rule, and what is on the disk."""
    try:
        # Two DragonCPs share the Backups folder and each has its own index.
        # So the index is brought in step with the folder before it is read:
        # at most once a minute, and it writes only to this one's database.
        _engine().check_quietly()
        overview = _service().overview()
        overview['retention'] = _engine().auto_delete_rule()
        overview['breakdown'] = _service().captures.breakdown()
        overview['reasons'] = dict(S.REASON_LABELS)
        overview['links'] = _engine().link_counts()
        return jsonify({'status': 'success', **overview})
    except Exception as error:  # noqa: BLE001
        logger.error(f"Error building the backups overview: {error}")
        return _fail(f'Failed to load the overview: {error}', 500)


@backups_bp.route('/backups/titles')
@require_auth
def api_backups_titles():
    try:
        library = request.args.get('library') or None
        return jsonify({'status': 'success', 'titles': _service().titles(
            library, pinned=_flag('pinned'))})
    except Exception as error:  # noqa: BLE001
        return _fail(f'Failed to list titles: {error}', 500)


@backups_bp.route('/backups/seasons')
@require_auth
def api_backups_seasons():
    library = request.args.get('library')
    title = request.args.get('title')
    if not library or not title:
        return _fail('library and title are required')
    try:
        return jsonify({
            'status': 'success',
            'seasons': _service().seasons(library, title),
        })
    except Exception as error:  # noqa: BLE001
        return _fail(f'Failed to list seasons: {error}', 500)


@backups_bp.route('/backups/slots')
@require_auth
def api_backups_slots():
    try:
        season = request.args.get('season', type=int)
        return jsonify({
            'status': 'success',
            **_service().slots(
                library=request.args.get('library') or None,
                title=request.args.get('title') or None,
                season=season,
                search=request.args.get('search') or None,
                # Clamped at both ends: a negative limit reaches SQLite as
                # "no limit", which is the opposite of what it asks for.
                limit=max(1, min(request.args.get('limit', 200, type=int) or 200, 1000)),
                offset=max(request.args.get('offset', 0, type=int) or 0, 0),
                # 'size' puts the biggest first, which is the order you want
                # when the question is "what do I delete to get space back".
                sort='size' if request.args.get('sort') == 'size' else 'recent',
                pinned=_flag('pinned'),
            ),
        })
    except Exception as error:  # noqa: BLE001
        return _fail(f'Failed to list backups: {error}', 500)


@backups_bp.route('/backups/slot')
@require_auth
def api_backups_slot():
    slot_key = request.args.get('slot_key')
    if not slot_key:
        return _fail('slot_key is required')
    try:
        result = _service().slot(slot_key)
        if not result['captures']:
            return _fail('No backups for this item', 404)
        for capture in result['captures']:
            _decorate(capture)
        return jsonify({'status': 'success', **result})
    except Exception as error:  # noqa: BLE001
        return _fail(f'Failed to load the version history: {error}', 500)


@backups_bp.route('/backups/captures/<capture_id>')
@require_auth
def api_backups_capture(capture_id):
    try:
        # Named `capture`, not `record`: the module-level `record` is the
        # activity recorder, and a local of the same name would silently shadow
        # it for the whole function the moment anyone added a call here.
        capture = _service().capture(capture_id)
        if not capture:
            return _fail('Backup not found', 404)
        capture['runs'] = _engine().runs_for_version(capture_id)
        capture['link'] = _engine().link_of(capture, capture.get('files'))
        return jsonify({'status': 'success', 'capture': _decorate(capture)})
    except Exception as error:  # noqa: BLE001
        return _fail(f'Failed to load the backup: {error}', 500)


@backups_bp.route('/backups/unsorted')
@require_auth
def api_backups_unsorted():
    """Files that could not be identified. Kept, listed, never guessed at."""
    try:
        return jsonify({'status': 'success', 'captures': _service().unsorted()})
    except Exception as error:  # noqa: BLE001
        return _fail(f'Failed to list unsorted files: {error}', 500)


# ===========================================================================
# For one title: what Explore shows beside each episode
# ===========================================================================

@backups_bp.route('/backups/for-media')
@require_auth
def api_backups_for_media():
    """
    Every kept version of one title (or one season of it), for Explore.

    `media_type` and `folder` name the title the way Explore does. A title
    whose folder was renamed is still found, through the title table.
    """
    media_type = request.args.get('media_type') or ''
    folder = request.args.get('folder') or ''
    library = request.args.get('library') or library_for_media_type(media_type)
    if not library or not folder or not validate_path_component(folder):
        return _fail('media_type and folder are required')
    try:
        return jsonify({'status': 'success', **_engine().versions_for(
            library, folder, request.args.get('season', type=int))})
    except Exception as error:  # noqa: BLE001
        logger.error(f"Error listing the kept versions of {folder!r}: {error}")
        return _fail(f'Failed to list the kept versions: {error}', 500)


@backups_bp.route('/backups/captures/<capture_id>/compare', methods=['POST'])
@require_auth
def api_backups_compare(capture_id):
    """
    One kept file and the file the library holds now, read side by side.

    Each side has its container, length and every video, audio and subtitle
    track. `current` is null when nothing is in the library in its place.
    Reads only.
    """
    body = request.json or {}
    chosen = body.get('file')
    if chosen is not None and (not isinstance(chosen, str)
                               or not validate_relative_path(chosen)):
        return _fail('Invalid file path')
    try:
        return jsonify({'status': 'success', **_engine().compare(capture_id, chosen)})
    except LookupError as error:
        return _fail(str(error), 404)
    except Exception as error:  # noqa: BLE001
        status = getattr(error, 'status', 500)
        message = getattr(error, 'message', None) or str(error)
        if status >= 500:
            logger.error(f"Error comparing {capture_id}: {error}")
        return _fail(message if status < 500 else f'Could not read the files: {message}',
                     status)


# ===========================================================================
# Restore and Undo
# ===========================================================================

def _restore_ids(payload: Dict) -> List[str]:
    ids = _id_list(payload, 'capture_ids')
    if not ids:
        raise ValueError('Choose at least one version to restore')
    if len(ids) > 200:
        raise ValueError('That is more than 200 versions; restore them in smaller groups')
    return ids


def _restore_answer(ok: bool, message: str, detail: Dict):
    if not ok:
        return jsonify({'status': 'error', 'message': message, 'plan': detail,
                        'run_id': detail.get('run_id')}), 400
    return jsonify({'status': 'success', 'message': message, **detail})


@backups_bp.route('/backups/restore/plan', methods=['POST'])
@require_auth
def api_backups_plan_many():
    """Preview a restore of one or more versions. Reads only."""
    payload = request.json or {}
    try:
        ids = _restore_ids(payload)
        files = _selected_files(payload) if len(ids) == 1 else None
    except ValueError as error:
        return _fail(str(error))
    try:
        return jsonify({'status': 'success', 'plan': _engine().plan_restore(ids, files)})
    except Exception as error:  # noqa: BLE001
        logger.error(f"Error planning a restore: {error}")
        return _fail(f'Failed to plan the restore: {error}', 500)


@backups_bp.route('/backups/restore', methods=['POST'])
@require_auth
def api_backups_restore_many():
    """
    Restore one or more versions, as one Backup Engine run.

    Each kept version and the file the library holds now swap places. Refused
    while a file it replaces is being watched in Jellyfin: the answer then
    carries `plan.playback: "watched"` and who is watching. Sent again with
    `ignore_playback: true`, it restores anyway.
    """
    payload = request.json or {}
    try:
        ids = _restore_ids(payload)
        files = _selected_files(payload) if len(ids) == 1 else None
    except ValueError as error:
        return _fail(str(error))
    try:
        return _restore_answer(*_engine().restore(
            ids, files, ignore_playback=payload.get('ignore_playback') is True))
    except Exception as error:  # noqa: BLE001
        logger.error(f"Error restoring {ids}: {error}")
        return _fail(f'Failed to restore: {error}', 500)


@backups_bp.route('/backups/captures/<capture_id>/plan', methods=['POST'])
@require_auth
def api_backups_plan(capture_id):
    """
    Preview. Reads only.

    The same plan backs this and the restore itself, so what is approved is
    what runs.
    """
    try:
        files = _selected_files(request.json or {})
    except ValueError as error:
        return _fail(str(error))
    try:
        return jsonify({'status': 'success', 'plan': _engine().plan_restore([capture_id], files)})
    except Exception as error:  # noqa: BLE001
        logger.error(f"Error planning a restore for {capture_id}: {error}")
        return _fail(f'Failed to plan the restore: {error}', 500)


@backups_bp.route('/backups/captures/<capture_id>/restore', methods=['POST'])
@require_auth
def api_backups_restore(capture_id):
    """Restore one version. See `/backups/restore`."""
    body = request.json or {}
    try:
        files = _selected_files(body)
    except ValueError as error:
        return _fail(str(error))
    try:
        return _restore_answer(*_engine().restore(
            [capture_id], files, ignore_playback=body.get('ignore_playback') is True))
    except Exception as error:  # noqa: BLE001
        logger.error(f"Error restoring {capture_id}: {error}")
        return _fail(f'Failed to restore: {error}', 500)


@backups_bp.route('/backups/runs/<run_id>/undo', methods=['POST'])
@require_auth
def api_backups_undo(run_id):
    """
    Undo a restore: every file goes back to where it was before it.

    Offered only while the library still holds exactly what the restore put
    there; the run's `undo.reason` says why when it is not.
    """
    body = request.json or {}
    try:
        ok, message, detail = _engine().undo(
            run_id, ignore_playback=body.get('ignore_playback') is True)
        if not ok:
            return jsonify({'status': 'error', 'message': message, **detail}), 400
        return jsonify({'status': 'success', 'message': message, **detail})
    except Exception as error:  # noqa: BLE001
        logger.error(f"Error undoing {run_id}: {error}")
        return _fail(f'Failed to undo: {error}', 500)


# ===========================================================================
# Back up now
# ===========================================================================

def _wanted_videos(payload: Dict) -> tuple:
    """(library, paths inside it) from a request, or ValueError saying what is wrong."""
    library = library_for_media_type(str(payload.get('library') or ''))
    paths = payload.get('paths')
    if not library:
        raise ValueError('That library does not exist.')
    if not isinstance(paths, list) or not paths or \
            not all(isinstance(path, str) and validate_relative_path(path) for path in paths):
        raise ValueError('Pick at least one video.')
    return library, paths


@backups_bp.route('/backups/manual/plan', methods=['POST'])
@require_auth
def api_backups_manual_plan():
    """
    What "Back up now" would copy: each video with its size, the free space,
    and the versions it pushes out of the newest ones. Reads only.
    """
    try:
        return jsonify({'status': 'success',
                        'plan': _engine().plan_backup(*_wanted_videos(_body()))})
    except ValueError as error:
        return _fail(str(error))
    except Exception as error:  # noqa: BLE001
        return _error('Failed to look at the files', error)


@backups_bp.route('/backups/manual', methods=['POST'])
@require_auth
def api_backups_manual():
    """
    Copy library videos into Backups. The library files stay as they are.

    `library` is `movies`, `tvshows` or `anime`, `paths` are inside it, `seen`
    is the plan's. Pinned unless `pin` is false. Answers 202 with the `run_id`
    while the copy goes on, 200 when there was nothing to wait for (test mode),
    409 with a `code` when it was refused.
    """
    payload = _body()
    try:
        library, paths = _wanted_videos(payload)
        ok, message, detail = _engine().back_up(
            library, paths, pin=payload.get('pin') is not False,
            seen=str(payload.get('seen') or ''),
            pin_also=_id_list(payload, 'pin_also') or [] if payload.get('pin_also') else ())
    except ValueError as error:
        return _fail(str(error))
    except Exception as error:  # noqa: BLE001
        return _error('Failed to start the backup', error)
    if not ok:
        return jsonify({'status': 'error', 'message': message, **detail}), 409
    return jsonify({'status': 'success', 'message': message, **detail}), \
        202 if detail.get('running') else 200


@backups_bp.route('/backups/runs/<run_id>/stop', methods=['POST'])
@require_auth
def api_backups_stop(run_id):
    """Stop a "Back up now" that is copying. Copies it already finished stay."""
    if not _engine().stop_backup(run_id):
        return _fail('That backup is not copying any more.', 409)
    return jsonify({'status': 'success', 'message': 'Stopping.'})


# ===========================================================================
# The Backup Engine's runs
# ===========================================================================

def _csv(name: str) -> Optional[List[str]]:
    values = [part.strip() for part in (request.args.get(name) or '').split(',') if part.strip()]
    return values or None


@backups_bp.route('/backups/engine')
@require_auth
def api_backups_engine():
    """The flow the engine runs: its stages, the kinds of run, the event names."""
    return jsonify({'status': 'success', **_engine().catalogue()})


@backups_bp.route('/backups/engine/coverage')
@require_auth
def api_backups_coverage():
    """What has really run on this machine, counted from the records."""
    try:
        return jsonify({'status': 'success', **_engine().coverage()})
    except Exception as error:  # noqa: BLE001
        return _fail(f'Failed to read the records: {error}', 500)


@backups_bp.route('/backups/runs')
@require_auth
def api_backups_runs():
    try:
        return jsonify({'status': 'success', **_engine().runs(
            limit=max(1, min(request.args.get('limit', 50, type=int) or 50, 200)),
            offset=max(request.args.get('offset', 0, type=int) or 0, 0),
            kinds=_csv('kind'), states=_csv('state'),
            search=request.args.get('search') or None,
            library=request.args.get('library') or None,
            title=request.args.get('title') or None,
            season=request.args.get('season', type=int))})
    except Exception as error:  # noqa: BLE001
        return _fail(f'Failed to list the runs: {error}', 500)


@backups_bp.route('/backups/runs/<run_id>')
@require_auth
def api_backups_run(run_id):
    try:
        run = _engine().run(run_id)
        if not run:
            return _fail('No such run', 404)
        return jsonify({'status': 'success', 'run': run})
    except Exception as error:  # noqa: BLE001
        return _fail(f'Failed to load the run: {error}', 500)


# ===========================================================================
# Managing captures
# ===========================================================================

@backups_bp.route('/backups/captures/<capture_id>/pin', methods=['POST'])
@require_auth
def api_backups_pin(capture_id):
    """Pinned versions are never removed by auto-delete."""
    payload = request.json or {}
    pinned = bool(payload.get('pinned', True))
    try:
        label = _capture_label(capture_id)
        ok, message = _engine().set_pinned(capture_id, pinned)
        if ok:
            record('backup.pin' if pinned else 'backup.unpin',
                   f"{'Pinned' if pinned else 'Unpinned'} the backup of {label}",
                   target_type='backup_capture', target_id=capture_id, target_label=label)
        return (jsonify({'status': 'success', 'message': message})
                if ok else _fail(message, 404))
    except Exception as error:  # noqa: BLE001
        return _fail(f'Failed to update the pin: {error}', 500)


def _deleted_message(result: Dict) -> str:
    if result.get('rehearsed'):
        return ('Test mode: nothing was deleted. The Backups folder is shared with the '
                'live server.')
    pinned_note = (f", {result['skipped_pinned']} pinned version(s) left alone"
                   if result.get('skipped_pinned') else '')
    held = result.get('held_back') or []
    held_note = (f". {len(held)} left alone: {held[0]['reason']}" if held else '')
    return (f"Deleted {result['deleted_count']} version(s), "
            f"reclaiming {size_words(result['reclaimed'])}{pinned_note}{held_note}")


@backups_bp.route('/backups/captures/<capture_id>/delete', methods=['POST'])
@require_auth
def api_backups_delete(capture_id):
    """
    Remove one version — its files and its index entry, always together.

    There is no record-only option. The index is derived from the tree, so
    deleting a row on its own frees nothing and the entry returns at the next
    rebuild.
    """
    try:
        label = _capture_label(capture_id)
        if not _service().captures.get(capture_id):
            return _fail('Backup not found', 404)
        seen = (request.json or {}).get('seen_link')
        if not isinstance(seen, str) or not seen:
            return _fail(_NEEDS_SEEN)
        # Naming one version is choosing it, pinned or not.
        result = _engine().delete(capture_ids=[capture_id], include_pinned=True,
                                  seen_links={capture_id: seen})
        if result.get('rehearsed'):
            return jsonify({'status': 'success', 'message': _deleted_message(result), **result})
        if result['deleted']:
            record('backup.delete', f"Deleted the backup of {label}",
                   target_type='backup_capture', target_id=capture_id, target_label=label,
                   detail=summarise(result.get('deleted_items') or [],
                                    extra={'backup_run': result.get('run_id')}))
            return jsonify({'status': 'success', 'message': 'Backup deleted',
                            'run_id': result.get('run_id')})
        held = [entry['reason'] for entry in result.get('held_back') or []]
        return _fail((held or result.get('errors') or ['The backup could not be deleted'])[0],
                     400)
    except Exception as error:  # noqa: BLE001
        return _fail(f'Failed to delete the backup: {error}', 500)


# ===========================================================================
# Housekeeping
# ===========================================================================

#: A delete by id without the state its screen showed.
_NEEDS_SEEN = ('This delete did not say what the list showed for each backup, so '
               'nothing was deleted. Reload the page and try again.')


def _id_list(payload: Dict, key: str) -> Optional[List[str]]:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError(f"'{key}' must be a list")
    cleaned = [v for v in value if isinstance(v, str) and v.strip()]
    if not cleaned:
        raise ValueError(f"'{key}' was empty")
    return cleaned


@backups_bp.route('/backups/delete/preview', methods=['POST'])
@require_auth
def api_backups_delete_preview():
    """
    What a deletion would remove, and how much space it would free.

    Reads only. Deleting a backup has no undo — those files are the last copy of
    that version — so the numbers go in front of the operator first.
    """
    payload = _body()
    try:
        capture_ids = _id_list(payload, 'capture_ids')
    except ValueError as error:
        return _fail(str(error))
    if not capture_ids:
        return _fail('Select something to delete')

    try:
        return jsonify({
            'status': 'success',
            **_service().preview_delete(
                capture_ids=capture_ids,
                include_pinned=bool(payload.get('include_pinned')),
            ),
        })
    except Exception as error:  # noqa: BLE001
        return _fail(f'Failed to work out what would be deleted: {error}', 500)


@backups_bp.route('/backups/delete', methods=['POST'])
@require_auth
def api_backups_delete_many():
    """
    Remove several versions at once — the space-reclaiming action.

    Takes explicit `capture_ids` only. Pinned versions are held back unless
    `include_pinned` is set, and the count held back is reported. To clear
    episodes down to their newest N, use `/backups/keep-newest/*`.

    `seen_links` is required and must name every id with the link state its
    screen showed. A version whose state has changed since, or whose library
    cannot be read now, is held back.
    """
    payload = _body()
    try:
        capture_ids = _id_list(payload, 'capture_ids')
    except ValueError as error:
        return _fail(str(error))
    if not capture_ids:
        return _fail('Select something to delete')
    seen = payload.get('seen_links')
    if seen is not None and not (isinstance(seen, dict) and all(
            isinstance(key, str) and isinstance(value, str) for key, value in seen.items())):
        return _fail("'seen_links' must map version ids to link states")
    # Every version chosen by id comes with what the screen said about it, so
    # no screen can delete on an old view of the library.
    if any(capture_id not in (seen or {}) for capture_id in capture_ids):
        return _fail(_NEEDS_SEEN)

    try:
        result = _engine().delete(
            capture_ids=capture_ids,
            include_pinned=bool(payload.get('include_pinned')),
            seen_links=seen,
        )
        removed = result.get('deleted_items') or []
        if removed:
            record('backup.bulk_delete',
                   f"Deleted {result['deleted_count']} backup version(s) "
                   f"({summary_line(removed)}), "
                   f"reclaiming {size_words(result['reclaimed'])}",
                   target_type='backup_capture',
                   detail=summarise(removed, reclaimed=result['reclaimed'],
                                    extra={'skipped_pinned': result['skipped_pinned'],
                                           'backup_run': result.get('run_id')}))
        return jsonify({'status': 'success', 'message': _deleted_message(result), **result})
    except Exception as error:  # noqa: BLE001
        logger.error(f"Error deleting backups: {error}")
        return _fail(f'Failed to delete: {error}', 500)


@backups_bp.route('/backups/rebuild', methods=['POST'])
@require_auth
def api_backups_rebuild():
    """
    Regenerate the index from the tree.

    Reads the disk and writes only the index — it moves no files and deletes no
    media. Safe to run at any time, and running it twice leaves the same index.

    A Backups folder that holds none of its folders while versions are listed
    looks like a disk that is not mounted. Then nothing is changed and the
    answer is `status: "needs_confirm"` with how many versions are `listed`;
    sending `accept_empty: true` empties the index to match the folder.
    """
    payload = request.get_json(silent=True)
    accept_empty = isinstance(payload, dict) and payload.get('accept_empty') is True
    try:
        result = _engine().rebuild_index(accept_empty=accept_empty)
        if result.get('needs_confirm'):
            return jsonify({'status': 'needs_confirm', 'listed': result['needs_confirm'],
                            'message': result['errors'][0], 'run_id': result.get('run_id')})
        record('backup.rebuild_index', 'Rebuilt the backup index from the files on disk',
               target_type='backup_capture', detail=dict(result) if isinstance(result, dict) else None)
        return jsonify({
            'status': 'success',
            'message': (
                f"Indexed {result['indexed']} version(s), "
                f"{result['files']} file(s)"
                + (f", removed {result['removed']} stale entry(s)" if result['removed'] else '')
                + (f", repaired {result['repaired']} duplicate id(s)"
                   if result.get('repaired') else '')
            ),
            **result,
        })
    except Exception as error:  # noqa: BLE001
        logger.error(f"Error rebuilding the backup index: {error}")
        return _fail(f'Failed to rebuild the index: {error}', 500)


# ===========================================================================
# The index, its links, and what to look at
# ===========================================================================

@backups_bp.route('/backups/index')
@require_auth
def api_backups_index():
    """
    Every kept version with its files and its restore link.

    Each file says which library, path, season and episode it belongs to.
    Filters: `library`, `state` (a restore-link state), `group` (ok, review,
    reclaim, unknown), `reason`, `kind`, `search`, `pinned`, `media_title_id`,
    `title` (the title's folder), `season`, `episode` (`S01E02`, `movie`,
    `extras`) and `same_as` (a version id: the versions of its movie or
    episode).

    Paging: `titles_limit` and `titles_offset` page by whole titles, sorted
    over everything that matches by `sort` (`recent` or `size`); the answer
    says `titles_total`. Without `titles_limit`, `limit` and `offset` count
    versions, 2,000 at most.
    """
    try:
        sort = request.args.get('sort') or 'recent'
        if sort not in ('recent', 'size'):
            return _fail('sort must be recent or size.')
        _engine().check_quietly()
        return jsonify({'status': 'success', **_engine().index_view(
            library=request.args.get('library') or None,
            state=request.args.get('state') or None,
            group=request.args.get('group') or None,
            reason=request.args.get('reason') or None,
            kind=request.args.get('kind') or None,
            search=request.args.get('search') or None,
            pinned=_flag('pinned'),
            media_title_id=request.args.get('media_title_id', type=int),
            limit=request.args.get('limit', 500, type=int),
            offset=request.args.get('offset', 0, type=int),
            title=request.args.get('title') or None,
            season=request.args.get('season', type=int),
            episode=request.args.get('episode') or None,
            same_as=request.args.get('same_as') or None,
            sort=sort,
            titles_limit=request.args.get('titles_limit', type=int),
            titles_offset=request.args.get('titles_offset', 0, type=int))})
    except Exception as error:  # noqa: BLE001
        logger.error(f"Error reading the backups index: {error}")
        return _fail(f'Failed to read the index: {error}', 500)


@backups_bp.route('/backups/review')
@require_auth
def api_backups_review():
    """
    What an admin should look at: versions with no clean place to go back to,
    versions that are the same as the library file, and things in the Backups
    folder that are no kept version. Nothing listed here is removed by itself.
    """
    try:
        _engine().check_quietly()
        return jsonify({'status': 'success', **_engine().review()})
    except Exception as error:  # noqa: BLE001
        logger.error(f"Error building the backups review: {error}")
        return _fail(f'Failed to build the review: {error}', 500)


@backups_bp.route('/backups/check', methods=['POST'])
@require_auth
def api_backups_check():
    """
    Compare the Backups folder with the index now, and fill in what is missing.

    Reads the folder and writes only this DragonCP's index (and, outside test
    mode, a manifest for a version folder that has none). It moves and deletes
    no file. Written down as a run.
    """
    try:
        result = _engine().check(actor=current_actor(), asked=True, deep=True)
        if result.get('busy'):
            return jsonify({'status': 'success', 'message': 'A check is already running.',
                            **result})
        if result.get('changed'):
            record('backup.index_check', result['summary'], target_type='backup_capture',
                   detail={'added': len(result['added']), 'dropped': len(result['dropped']),
                           'reread': len(result['reread']), 'links': result['links'],
                           'manifests': result['manifests'],
                           'backup_run': result.get('run_id')})
        return jsonify({'status': 'success' if result['ok'] else 'error',
                        'message': result['summary'], **result}), (200 if result['ok'] else 409)
    except Exception as error:  # noqa: BLE001
        logger.error(f"Error checking the backups index: {error}")
        return _fail(f'The check failed: {error}', 500)


@backups_bp.route('/backups/leftovers/delete', methods=['POST'])
@require_auth
def api_backups_remove_leftovers():
    """
    Remove chosen leftovers: things in the Backups folder that belong to no
    kept version. `paths` are the ones `GET /backups/review` listed. Each is
    read again on the disk before it is removed, so nothing that is not a
    leftover at that moment can be deleted through here.
    """
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _fail('Send the chosen paths as JSON')
    paths = payload.get('paths')
    if not isinstance(paths, list) or not paths:
        return _fail('Select something to remove')
    for entry in paths:
        if not isinstance(entry, str) or not validate_relative_path(entry):
            return _fail(f'Invalid path rejected: {entry}')
    if not payload.get('confirm'):
        return _fail('Removing leftovers must be confirmed')
    try:
        result = _engine().remove_leftovers(paths, actor=current_actor())
        if result['removed']:
            record('backup.remove_leftovers',
                   f"Removed {len(result['removed'])} leftover(s) from the Backups folder, "
                   f"freeing {size_words(result['reclaimed'])}",
                   target_type='backup_capture',
                   detail={'removed': result['removed'][:50],
                           'reclaimed_bytes': result['reclaimed'],
                           'refused': result['refused'][:20],
                           'backup_run': result.get('run_id')})
        if result['rehearsed']:
            message = ('Test mode: nothing was removed. The Backups folder is shared with '
                       'the live server.')
        elif result['removed']:
            message = (f"Removed {len(result['removed'])} leftover(s), freeing "
                       f"{size_words(result['reclaimed'])}."
                       + (f" {len(result['refused']) + len(result['errors'])} could not be "
                          f"removed." if result['refused'] or result['errors'] else ''))
        else:
            first = (result['refused'] or [{}])[0].get('why') or \
                (result['errors'] or ['nothing was chosen'])[0]
            message = f"Nothing was removed: {first}"
        return jsonify({'status': 'success', 'message': message, **result})
    except Exception as error:  # noqa: BLE001
        logger.error(f"Error removing leftovers: {error}")
        return _fail(f'Failed to remove the leftovers: {error}', 500)


# ===========================================================================
# The auto-delete rule
# ===========================================================================

#: What the rule can be given, by request. Each is a whole number.
_RULE_NUMBERS = ('keep', 'grace_hours', 'keep_movies', 'keep_shows', 'keep_anime',
                 'max_age_days', 'extras_days', 'unidentified_days', 'max_gb')
_RULE_SWITCHES = ('enabled', 'daily')


def _rule_values(payload: Dict, switches: bool = True) -> Dict[str, Any]:
    """
    The rule's values from a request body, as integers and booleans.

    The engine clamps them, but it cannot clamp a string: `"5"` arriving from
    a form would sail past the bounds and reach the comparison as text.
    Converted here, so preview, run and save cannot disagree.
    """
    values: Dict[str, Any] = {}
    for name in _RULE_NUMBERS:
        if payload.get(name) is not None:
            values[name] = int(payload[name])
    if switches:
        for name in _RULE_SWITCHES:
            if payload.get(name) is not None:
                values[name] = bool(payload[name])
    return values


@backups_bp.route('/backups/retention')
@require_auth
def api_backups_retention():
    try:
        return jsonify({
            'status': 'success',
            'retention': _engine().auto_delete_rule(),
            'disk': _service().retention.disk_usage(),
        })
    except Exception as error:  # noqa: BLE001
        return _fail(f'Failed to read the auto-delete rule: {error}', 500)


@backups_bp.route('/backups/retention', methods=['POST'])
@require_auth
def api_backups_save_retention():
    """
    Save the auto-delete rule.

    Stored in the database, so it survives a restart AND is visible to the
    background thread that applies it after a transfer — neither of which is
    true of a value kept in the browser session.
    """
    payload = request.json or {}
    try:
        rule = _engine().save_auto_delete(**_rule_values(payload))
        record('backup.retention_save',
               f"Changed the backup retention rule to {_retention_phrase(rule)}",
               target_type='setting', target_id='backup_retention',
               detail={key: value for key, value in rule.items() if key != 'in_words'})
        return jsonify({'status': 'success', 'message': 'Auto-delete rule saved',
                        'retention': rule})
    except (TypeError, ValueError) as error:
        return _fail(f'Invalid value: {error}')
    except RuntimeError as error:
        return _fail(str(error))
    except Exception as error:  # noqa: BLE001
        return _fail(f'Failed to save the rule: {error}', 500)


def _keep_newest_request(payload: Dict):
    """(ids, keep) of a "keep the newest N" request, or a refusal."""
    try:
        ids = _id_list(payload, 'capture_ids')
    except ValueError:
        ids = None
    if not ids:
        return None, _fail('Tick the backups to clean up first.')
    keep = payload.get('keep')
    if isinstance(keep, bool) or not isinstance(keep, int) or not 1 <= keep <= 50:
        return None, _fail('keep must be a whole number from 1 to 50.')
    return (ids, keep), None


@backups_bp.route('/backups/keep-newest/preview', methods=['POST'])
@require_auth
def api_backups_keep_newest_preview():
    """
    What "keep the newest N" would delete out of the ticked versions
    (`capture_ids`, `keep`). Reads only. Counted the way auto-delete counts,
    with every protection it has; only ticked versions can be listed.
    """
    asked, refusal = _keep_newest_request(_body())
    if refusal:
        return refusal
    try:
        return jsonify({'status': 'success', **_engine().keep_newest_preview(*asked)})
    except Exception as error:  # noqa: BLE001
        return _error('Could not preview the cleanup', error)


@backups_bp.route('/backups/keep-newest/apply', methods=['POST'])
@require_auth
def api_backups_keep_newest_apply():
    """
    Delete what the preview listed. `approved` is required: the ids the
    preview showed. Only those are removed, and only the ones still chosen.
    """
    payload = _body()
    asked, refusal = _keep_newest_request(payload)
    if refusal:
        return refusal
    approved = payload.get('approved')
    if not isinstance(approved, list) or not all(isinstance(i, str) for i in approved):
        return _fail('Preview the list first. Only the versions the preview showed '
                     'are removed.')
    try:
        result = _engine().keep_newest(*asked, approved=approved, actor=current_actor())
        extra = len(result.get('not_previewed') or [])
        more = (f" {extra} more would go now and were not in the list you saw. They were "
                f"left alone: preview again to see them." if extra else '')
        if not result.get('deleted_count'):
            why = (result.get('why') or (result.get('errors') or [''])[0]
                   or 'nothing in the list is chosen any more')
            return jsonify({'status': 'success',
                            'message': f"Nothing was removed: {why}.{more}", **result})
        held = len(result.get('held_back') or [])
        kept = f" {held} left alone, see the run for why." if held else ''
        return jsonify({
            'status': 'success',
            'message': (f"Removed {result['deleted_count']} older version(s), freeing "
                        f"{size_words(result['reclaimed'])}.{kept}{more}"), **result})
    except Exception as error:  # noqa: BLE001
        return _error('Could not run the cleanup', error)


@backups_bp.route('/backups/retention/queue')
@require_auth
def api_backups_retention_queue():
    """
    What the saved rule removes on its next run, and within `days` (0 to 90,
    default 7) if nothing changed until then. Reads only. The rule works it
    out; the Backups page only shows it.
    """
    try:
        days = request.args.get('days', '7')
        if not days.isdigit():
            return jsonify({'status': 'error', 'message': 'days must be a whole number.'}), 400
        return jsonify({'status': 'success', **_engine().auto_delete_queue(int(days))})
    except Exception as error:  # noqa: BLE001
        return _error('Could not read the auto-delete queue', error)


@backups_bp.route('/backups/retention/preview', methods=['POST'])
@require_auth
def api_backups_retention_preview():
    """What the rule (as saved, or with the values sent) would remove now. Reads only."""
    try:
        values = _rule_values(request.json or {}, switches=False)
    except (TypeError, ValueError) as error:
        return _fail(f'Invalid value: {error}')
    try:
        return jsonify({'status': 'success', **_engine().auto_delete_preview(**values)})
    except Exception as error:  # noqa: BLE001
        return _fail(f'Failed to preview the rule: {error}', 500)


@backups_bp.route('/backups/retention/apply', methods=['POST'])
@require_auth
def api_backups_retention_apply():
    """
    Run the rule now, by hand. Runs even when the rule is switched off.

    `approved` is required: the ids of the versions the preview listed. Only
    those are removed, and only the ones the rule still chooses. Anything the
    rule chooses now that was not in the list is left alone and counted in
    `not_previewed`, so the admin can preview again.
    """
    payload = request.json or {}
    try:
        values = _rule_values(payload, switches=False)
    except (TypeError, ValueError) as error:
        return _fail(f'Invalid value: {error}')
    approved = payload.get('approved')
    if not isinstance(approved, list) or not all(isinstance(i, str) for i in approved):
        return _fail('Preview the list first. "Run now" removes only the versions '
                     'the preview showed.')
    try:
        result = _engine().auto_delete(trigger='by an admin', by_hand=True,
                                       actor=current_actor(), approved=approved, **values)
        extra = len(result.get('not_previewed') or [])
        more = (f" {extra} more match the rule now and were not in the list you saw. "
                f"They were left alone: preview again to see them." if extra else '')
        if not result.get('deleted_count'):
            why = (result.get('why') or (result.get('errors') or [''])[0]
                   or 'the rule selected nothing')
            return jsonify({'status': 'success',
                            'message': f"Nothing was removed: {why}.{more}", **result})
        return jsonify({
            'status': 'success',
            'message': (f"Removed {result['deleted_count']} old version(s), "
                        f"reclaiming {size_words(result['reclaimed'])}.{more}"),
            **result,
        })
    except Exception as error:  # noqa: BLE001
        return _fail(f'Failed to run the rule: {error}', 500)
