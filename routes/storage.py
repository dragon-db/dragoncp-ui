#!/usr/bin/env python3
"""
Storage: how full every disk is, from the stored readings.

Reading this never asks a disk or the remote server; the scheduler's storage
check does that every 15 minutes. Two things a person can start from here:
a fresh check (at most one a minute) and a restart of the remote server's
disk API.
"""

import logging

from flask import Blueprint, jsonify

from activity_log import record, record_failure
from auth import require_auth

storage_bp = Blueprint('storage', __name__)
logger = logging.getLogger('dragoncp.routes.storage')

_monitor = None


def init_storage_routes(monitor):
    global _monitor
    _monitor = monitor


def _refuse(error: str, status: int):
    return jsonify({'success': False, 'error': error, 'message': error}), status


@storage_bp.route('/storage')
@require_auth
def api_storage():
    """Every disk's last reading, its week, the traffic and the alert lines."""
    if _monitor is None:
        return _refuse('The storage monitor is not available', 503)
    try:
        return jsonify({'success': True, **_monitor.overview()})
    except Exception:  # noqa: BLE001 - the dashboard must say something, not 500
        logger.exception('Reading the storage overview failed')
        return _refuse('Could not read the storage figures', 500)


@storage_bp.route('/storage/check', methods=['POST'])
@require_auth
def api_storage_check():
    """Read every disk now. Refused when one ran less than a minute ago."""
    if _monitor is None:
        return _refuse('The storage monitor is not available', 503)
    ok, message = _monitor.check_now()
    if not ok:
        return _refuse(message, 429)
    return jsonify({'success': True, 'message': message})


@storage_bp.route('/storage/disk-api/restart', methods=['POST'])
@require_auth
def api_storage_restart_disk_api():
    """Restart the remote server's disk API over the shared SSH session."""
    if _monitor is None:
        return _refuse('The storage monitor is not available', 503)
    try:
        ok, message = _monitor.restart_disk_api()
    except Exception as error:  # noqa: BLE001
        logger.exception('Restarting the disk API failed')
        ok, message = False, f"The restart failed ({error})."
    if not ok:
        record_failure('storage.disk_api_restart',
                       'Tried to restart the remote server\'s disk API',
                       target_type='storage', target_id='disk_api',
                       detail={'result': message})
        return _refuse(message, 409)
    record('storage.disk_api_restart', 'Restarted the remote server\'s disk API',
           target_type='storage', target_id='disk_api')
    return jsonify({'success': True, 'message': message})
