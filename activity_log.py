#!/usr/bin/env python3
"""
DragonCP Activity Recording
The one call the rest of the application makes to say what just happened.

    from activity_log import record
    record('backup.restore', f"Restored {label}", target_type='backup_capture',
           target_id=capture_id, target_label=label)

Who did it is not passed in. It is resolved from context — the signed-in
administrator on this request, or whatever a background thread declared with
`acting_as` — so a call site cannot attribute an action to the wrong person by
passing the wrong argument, and adding a new action does not mean threading an
actor down to it.

Nothing here raises. A restore that happened is a fact whether or not the trail
caught it, and a failure to write bookkeeping must not turn into a failed
request.
"""

import logging
from typing import Dict, Optional

import telemetry
from actor import Actor, current_actor
from models.activity import OUTCOME_FAILED, OUTCOME_OK, OUTCOME_REFUSED

logger = logging.getLogger(__name__)


#: Set by app.py once the database exists. Left as None in tests and any context
#: without one, where recording is a no-op.
_store = None


def set_store(store) -> None:
    """Give the recorder its table. Called once during startup."""
    global _store
    _store = store


def get_store():
    """The activity table, or None when running without a database."""
    return _store


def _request_ip() -> Optional[str]:
    """The caller's address, or None outside a request."""
    try:
        from client_address import client_address
        from flask import has_request_context

        return client_address() if has_request_context() else None
    except Exception:  # noqa: BLE001 - no address is better than no row
        return None


def record(
    action: str,
    summary: str,
    target_type: Optional[str] = None,
    target_id: Optional[str] = None,
    target_label: Optional[str] = None,
    detail: Optional[Dict] = None,
    outcome: str = OUTCOME_OK,
    actor: Optional[Actor] = None,
) -> Optional[bool]:
    """
    Record one action against whoever is responsible for it.

    `summary` should be a finished sentence in the past tense, naming what was
    affected — it is what a person reads on the activity screen, and it has to
    still make sense after the thing it refers to is gone.

    `actor` is an escape hatch for the rare case where the responsible party is
    known but is not the one running the code. Leave it unset otherwise.

    Returns whether the entry is there now, for a caller that says so somewhere.
    None: there is no list to write to.
    """
    if _store is None:
        return None

    actor = actor or current_actor()
    _tell_the_log(action, summary, target_type, target_id, detail, outcome, actor)
    try:
        return _store.record(
            actor=actor,
            action=action,
            summary=summary,
            target_type=target_type,
            target_id=target_id,
            target_label=target_label,
            detail=detail,
            outcome=outcome,
            request_ip=_request_ip(),
        ) is not None
    except Exception as error:  # noqa: BLE001 - see module docstring
        logger.warning(f"Activity recording failed for '{action}': {error}")
        return False


#: The part of the app an action belongs to, by the start of its name.
_SERVICES = {
    'transfer': 'copy', 'sweep': 'auto_scanner', 'scanner': 'auto_scanner', 'sync': 'sync',
    'alert': 'notifications', 'scheduler': 'scheduler', 'storage': 'storage',
    'files': 'file_manager', 'backup': 'backup', 'notification': 'webhooks',
    'explore': 'explore', 'rename': 'renames', 'settings': 'settings',
    'connector': 'integrations', 'seerr': 'seerr', 'prowlarr': 'prowlarr',
    'ssh': 'remote_login', 'remote_transfer': 'fast_transfer', 'simulation': 'simulation',
    'auth': 'sign_in', 'account': 'sign_in', 'media': 'media_tools', 'library': 'titles',
}
#: Actions that began on the Storage page and are the work of another part.
_STARTS = {'storage.download_': 'downloads', 'storage.sabnzbd_': 'downloads',
           'storage.qbittorrent_': 'downloads', 'storage.remote_': 'remote_space'}
_OUTCOMES = {OUTCOME_OK: telemetry.OK, OUTCOME_FAILED: telemetry.FAILED}


def _service_of(action: str) -> str:
    for start, service in _STARTS.items():
        if action.startswith(start):
            return service
    return _SERVICES.get(action.partition('.')[0], 'app')


def _tell_the_log(action, summary, target_type, target_id, detail, outcome, actor) -> None:
    """The same action for the log and the report. By a kind of actor, not by name."""
    said = _OUTCOMES.get(outcome, telemetry.SKIPPED)
    telemetry.event(
        logger, 'activity.recorded', summary, said,
        reason=None if said == telemetry.OK else summary,
        level=logging.WARNING if said == telemetry.FAILED else None,
        service=_service_of(action),
        facts={'action': action, 'target_type': target_type, 'target_id': target_id,
               'by': actor.kind, 'detail': detail})


def record_failure(
    action: str,
    summary: str,
    **kwargs,
) -> None:
    """Record an action that was attempted and did not succeed."""
    kwargs['outcome'] = OUTCOME_FAILED
    record(action, summary, **kwargs)


def record_refusal(
    action: str,
    summary: str,
    **kwargs,
) -> None:
    """Record an action the application declined to carry out."""
    kwargs['outcome'] = OUTCOME_REFUSED
    record(action, summary, **kwargs)


__all__ = [
    'record',
    'record_failure',
    'record_refusal',
    'set_store',
    'get_store',
    'OUTCOME_OK',
    'OUTCOME_FAILED',
    'OUTCOME_REFUSED',
]
