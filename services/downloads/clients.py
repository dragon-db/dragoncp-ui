#!/usr/bin/env python3
"""
What the two download clients say, in one shape.

Each read answers with a `ClientRead`: whether the client is connected at all,
whether it answered just now, and its downloads in words both clients share.
Nothing here decides what may be removed; `entries` does that.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from services.connectors.adapters.qbittorrent import private_flag
from services.connectors.adapters.sabnzbd import WORKING_STATES
from services.downloads.measure import clean

QBITTORRENT = 'qbittorrent'
SABNZBD = 'sabnzbd'

NAMES = {QBITTORRENT: 'qBittorrent', SABNZBD: 'SABnzbd'}

#: qBittorrent states, by what they mean here. Version 5 renamed the paused
#: ones to stopped; both spellings are read.
_SEEDING = frozenset({'uploading', 'forcedup', 'stalledup', 'queuedup', 'checkingup',
                      'pausedup', 'stoppedup'})
_PROBLEM = frozenset({'error', 'missingfiles'})
#: Finished and offered to peers right now, as against stopped or queued.
_OFFERING = frozenset({'uploading', 'forcedup', 'stalledup'})

DONE = 'done'
ARRIVING = 'arriving'
PROBLEM = 'problem'
FAILED = 'failed'
WORKING = 'working'


@dataclass
class ClientRead:
    client: str
    #: Set up and switched on in Integrations.
    connected: bool = False
    #: It answered this read.
    live: bool = False
    error: str = ''
    version: str = ''
    downloads: List[Dict[str, Any]] = field(default_factory=list)
    #: Every folder the client keeps downloads in, as full paths.
    folders: List[str] = field(default_factory=list)
    #: Folders of work in progress that no download row names.
    protected: List[str] = field(default_factory=list)
    #: What the client says about itself: paused, in error, disconnected.
    health: Dict[str, Any] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return NAMES.get(self.client, self.client)

    def public(self) -> Dict[str, Any]:
        return {'id': self.client, 'name': self.name, 'connected': self.connected,
                'live': self.live, 'message': self.error, 'version': self.version}


def _number(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _moment(value: Any) -> Optional[float]:
    """A client's timestamp in seconds, or None when it has none (0 or -1)."""
    number = _number(value, -1.0)
    return number if number > 0 else None


def _host(url: Any) -> str:
    try:
        return (urlparse(str(url or '')).hostname or '').lower()
    except ValueError:
        return ''


def torrent(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One qBittorrent row in the shared shape, or None when it has no hash."""
    torrent_hash = str(row.get('hash') or '').strip().lower()
    if not torrent_hash:
        return None
    state = str(row.get('state') or '').strip()
    progress = _number(row.get('progress'))
    low = state.lower()
    if low in _PROBLEM:
        phase = PROBLEM
    elif low in _SEEDING or progress >= 1.0:
        phase = DONE
    else:
        phase = ARRIVING
    save_path = clean(row.get('save_path'))
    return {
        'id': torrent_hash,
        'client': QBITTORRENT,
        'name': str(row.get('name') or torrent_hash),
        'client_state': state,
        'phase': phase,
        'progress': progress,
        'size': int(_number(row.get('size') or row.get('total_size'))),
        'category': str(row.get('category') or ''),
        'save_path': save_path,
        'content_path': clean(row.get('content_path')),
        'added_at': _moment(row.get('added_on')),
        'completed_at': _moment(row.get('completion_on')),
        'active_at': _moment(row.get('last_activity')),
        'ratio': round(_number(row.get('ratio')), 2),
        'seeding_seconds': int(_number(row.get('seeding_time'))),
        'tracker': _host(row.get('tracker')),
        'private': private_flag(row),
        'uploaded': int(_number(row.get('uploaded'))),
        'up_speed': int(_number(row.get('upspeed'))),
        # active: uploading this moment. idle: offered, nobody is taking.
        # stopped: not offered at all. None: not finished, or in error.
        'seeding': ('active' if _number(row.get('upspeed')) > 0 and low in _SEEDING
                    else 'idle' if low in _OFFERING
                    else 'stopped' if low in _SEEDING else None),
    }


def read_qbittorrent(adapter) -> ClientRead:
    read = ClientRead(QBITTORRENT, connected=adapter is not None)
    if adapter is None:
        return read
    listed = adapter.torrents()
    if not listed.ok:
        read.error = listed.error or 'qBittorrent did not answer'
        return read
    read.live = True
    read.downloads = [t for t in (torrent(row) for row in listed.data
                                  if isinstance(row, dict)) if t]

    folders = {t['save_path'] for t in read.downloads if t['save_path']}
    preferences = adapter.preferences()
    default = ''
    if preferences.ok:
        default = clean(preferences.data.get('save_path'))
        if default:
            folders.add(default)
        if preferences.data.get('temp_path_enabled'):
            temp = clean(preferences.data.get('temp_path'))
            if temp:
                folders.add(temp)
    categories = adapter.categories()
    if categories.ok:
        for name, row in (categories.data or {}).items():
            path = str((row or {}).get('savePath') or '').strip() if isinstance(row, dict) else ''
            if path and not path.startswith('/') and default:
                path = f"{default}/{path}"
            elif not path and default:
                path = f"{default}/{name}"
            path = clean(path)
            if path:
                folders.add(path)
    read.folders = sorted(folders)

    # A torrent in error is what a full disk looks like. One whose files are
    # missing is old clutter: listed as stuck, not something to wake anyone for.
    errors = sum(1 for t in read.downloads if t['client_state'].lower() == 'error')
    missing = sum(1 for t in read.downloads if t['client_state'].lower() == 'missingfiles')
    transfer = adapter.transfer_info()
    status = ''
    if transfer.ok and isinstance(transfer.data, dict):
        status = str(transfer.data.get('connection_status') or '').lower()
    read.health = {'errors': errors, 'missing': missing, 'connection': status,
                   'torrents': len(read.downloads)}
    version = adapter.version()
    if version.ok:
        read.version = str(version.data or '').strip()
    return read


def job(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One SABnzbd history row in the shared shape, or None when it has no id."""
    job_id = str(row.get('nzo_id') or '').strip()
    if not job_id:
        return None
    status = str(row.get('status') or '').strip()
    low = status.lower()
    if low == 'completed':
        phase = DONE
    elif low == 'failed':
        phase = FAILED
    elif low in WORKING_STATES:
        phase = WORKING
    else:
        phase = WORKING     # a state this version does not know is left alone
    return {
        'id': job_id,
        'client': SABNZBD,
        'name': str(row.get('name') or row.get('nzb_name') or job_id),
        'client_state': status,
        'phase': phase,
        'progress': 1.0 if phase == DONE else 0.0,
        'size': int(_number(row.get('bytes'))),
        'category': str(row.get('category') or ''),
        'save_path': '',
        'content_path': clean(row.get('storage')),
        'work_path': clean(row.get('path')),
        'added_at': _moment(row.get('time_added')),
        'completed_at': _moment(row.get('completed')),
        'active_at': _moment(row.get('completed')),
        'ratio': None,
        'seeding_seconds': None,
        'tracker': '',
        'private': False,
        'fail_message': str(row.get('fail_message') or '').strip(),
    }


def read_sabnzbd(adapter) -> ClientRead:
    read = ClientRead(SABNZBD, connected=adapter is not None)
    if adapter is None:
        return read
    queue = adapter.queue()
    if not queue.ok:
        read.error = queue.error or 'SABnzbd did not answer'
        return read
    history = adapter.history()
    if not history.ok:
        read.error = history.error or 'SABnzbd did not answer'
        return read
    folders = adapter.folders()
    if not folders.ok:
        read.error = folders.error or 'SABnzbd did not say where its folders are'
        return read
    read.live = True
    read.version = str(queue.data.get('version') or '')
    read.downloads = [j for j in (job(row) for row in history.data) if j]

    complete = folders.data.get('complete') or ''
    incomplete = folders.data.get('incomplete') or ''
    found = {path for path in (complete, incomplete) if path}
    found.update(adapter.category_folders(complete))
    read.folders = sorted(found)

    slots = [slot for slot in queue.data.get('slots') or [] if isinstance(slot, dict)]
    if incomplete:
        # A job still arriving has no history row yet; its folder in the
        # unfinished folder carries the job's name.
        read.protected = [f"{incomplete}/{slot['filename']}" for slot in slots
                          if slot.get('filename') and '/' not in str(slot['filename'])]
    paused = bool(queue.data.get('paused')) or bool(queue.data.get('paused_all'))
    read.health = {'paused': paused, 'waiting': len(slots),
                   'status': str(queue.data.get('status') or ''),
                   'warnings': bool(queue.data.get('have_warnings'))}
    return read
