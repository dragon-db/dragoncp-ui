#!/usr/bin/env python3
"""
qBittorrent's own page in Integrations (2.4.4): every torrent it has, what
each is doing, whether it is private, and who else is on the same files.

The list is asked of qBittorrent over its API. What DragonCP already worked
out for Leftover downloads is laid over it: who says a torrent is private
(qBittorrent, Prowlarr or both), its tracker by name, which torrents share
its files, and whether the library still uses it. Nothing here goes over SSH.

The changes are qBittorrent's own, the ones its web page offers:

  * stop a torrent, start it, force it to start, ask its trackers again.
    None of them touches a file;
  * delete a torrent, with or without its files. This asks for the admin's
    password, like every delete on the remote server.

What a delete will never do, whatever was pressed:

  * remove a private torrent, one whose tracker type is not known, or one on
    a tracker Prowlarr lists as private. qBittorrent is asked about that one
    torrent again at the last moment;
  * delete files another torrent still seeds. The torrent goes, the files
    stay for the other one;
  * delete files when nothing says which files are the torrent's own;
  * remove a torrent Sonarr or Radarr is still downloading or importing, or
    one they could not be asked about.

Each is a person pressing a button. In test mode every check is made and
nothing is sent.
"""

import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from activity_log import record, record_failure
from services.connectors.adapters.qbittorrent import private_flag
from services.downloads import clients as c
from services.downloads import entries as e
from services.downloads import measure as m
from services.downloads import trackers as t

#: How long one read of the torrent list answers every open page.
LIVE_SECONDS = 5.0
#: Trackers listed in a torrent's pop-up. A public torrent can carry a hundred.
TRACKERS_SHOWN = 150
#: After a delete with files, how long to wait for another before the remote
#: folders are measured again: ten deletes in a row are one measurement.
REMEASURE_AFTER_SECONDS = 300.0

_OFF = 'qBittorrent is off or not set up in DragonCP.'
_HASH = re.compile(r'^[0-9a-f]{40}([0-9a-f]{24})?$')

#: qBittorrent's states, as the page groups and words them.
_STATUS = {
    'error': ('problem', 'Error'),
    'missingfiles': ('problem', 'Files missing'),
    'uploading': ('seeding', 'Seeding'),
    'forcedup': ('seeding', 'Seeding, forced'),
    'stalledup': ('seeding', 'Seeding, idle'),
    'queuedup': ('seeding', 'Queued to seed'),
    'checkingup': ('checking', 'Checking'),
    'stoppedup': ('stopped', 'Stopped'),
    'pausedup': ('stopped', 'Stopped'),
    'downloading': ('downloading', 'Downloading'),
    'forceddl': ('downloading', 'Downloading, forced'),
    'metadl': ('downloading', 'Fetching its details'),
    'forcedmetadl': ('downloading', 'Fetching its details'),
    'stalleddl': ('downloading', 'Downloading, nothing arriving'),
    'queueddl': ('downloading', 'Queued to download'),
    'allocating': ('downloading', 'Making room on the disk'),
    'checkingdl': ('checking', 'Checking'),
    'checkingresumedata': ('checking', 'Checking'),
    'moving': ('checking', 'Moving'),
    'stoppeddl': ('stopped', 'Stopped, not finished'),
    'pauseddl': ('stopped', 'Stopped, not finished'),
}

_ACTIONS = {
    'stop': ('stop', 'storage.qbittorrent_stop', 'Stopped', 'stopped',
             'It is stopped. It no longer downloads or seeds.'),
    'start': ('start', 'storage.qbittorrent_start', 'Started', 'started',
              'It is started, within qBittorrent\'s own limits.'),
    'force_start': ('force_start', 'storage.qbittorrent_force_start', 'Force-started',
                    'force-started',
                    'It is forced to start, whatever qBittorrent\'s limits say.'),
    'reannounce': ('reannounce', 'storage.qbittorrent_reannounce', 'Asked the trackers of',
                   'reannounced', 'Its trackers are being asked again.'),
}


def _number(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _iso(value: Any) -> Optional[str]:
    moment = _number(value, -1.0)
    if moment <= 0:
        return None
    return datetime.fromtimestamp(moment, timezone.utc).isoformat()


def _hash_of(key: str) -> str:
    return key.split(':', 1)[1] if key.startswith(f"{c.QBITTORRENT}:") else ''


class QbittorrentPage:
    """`downloads` is the Leftover downloads service: its adapter lookup, its
    judged list, its removal of one torrent, and its `Refused`."""

    def __init__(self, downloads, monotonic: Callable[[], float] = time.monotonic,
                 timer=threading.Timer):
        self.downloads = downloads
        self._monotonic = monotonic
        self._timer = timer
        self._lock = threading.Lock()
        self._live: Optional[Tuple[float, List[Dict[str, Any]]]] = None
        self._remeasure = None

    # ------------------------------------------------------------ plumbing

    def _adapter(self):
        return self.downloads._adapter(c.QBITTORRENT)

    def _refuse(self, message: str, status: int = 409):
        from services.downloads.service import Refused
        return Refused(message, status)

    def _need(self):
        adapter = self._adapter()
        if adapter is None:
            raise self._refuse(_OFF)
        return adapter

    @property
    def rehearsing(self) -> bool:
        return bool(self.downloads.rehearsing)

    def _changed(self, gone: bool = False) -> None:
        """qBittorrent was changed: the next read asks it again.

        Only a torrent that went changes what Leftover downloads lists, so
        only then is its list built again too.
        """
        with self._lock:
            self._live = None
        if gone:
            self.downloads._built = None

    def _rehearsed(self, summary: str, would: str, torrent_hash: str, name: str
                   ) -> Dict[str, Any]:
        record('storage.qbittorrent_rehearsal', summary, target_type='downloads',
               target_id=f"{c.QBITTORRENT}:{torrent_hash}", target_label=name)
        return {'rehearsal': True,
                'message': f"Test mode: qBittorrent was not changed. {would}"}

    @staticmethod
    def _clean(torrent_hash: Any) -> str:
        return str(torrent_hash or '').strip().lower()

    def _hash(self, torrent_hash: Any) -> str:
        cleaned = self._clean(torrent_hash)
        if not _HASH.match(cleaned):
            raise self._refuse('That is not a torrent DragonCP knows.', 400)
        return cleaned

    def _rows(self, adapter, fresh: bool = False) -> List[Dict[str, Any]]:
        stamp = self._monotonic()
        with self._lock:
            held = self._live
        if held and not fresh and stamp - held[0] < LIVE_SECONDS:
            return held[1]
        answer = adapter.torrents()
        if not answer.ok:
            raise self._refuse(answer.error or 'qBittorrent did not answer', 502)
        rows = [row for row in answer.data if isinstance(row, dict) and row.get('hash')]
        with self._lock:
            self._live = (self._monotonic(), rows)
        return rows

    def _names(self) -> Dict[str, Dict[str, str]]:
        """Prowlarr's list of trackers, read from the database after a restart."""
        try:
            return self.downloads.tracker_names() or {}
        except Exception:  # noqa: BLE001 - the last list still locks
            return self.downloads._tracker_map or {}

    def _judged(self, refresh: bool = False) -> Dict[str, Any]:
        """DragonCP's own list, for what it adds to each torrent. Never fatal."""
        try:
            return self.downloads._current(refresh=refresh)
        except Exception:  # noqa: BLE001 - the page still lists what qBittorrent has
            return {'by_key': {}, 'at': None}

    # ------------------------------------------------- one torrent's shape

    def _privacy(self, row: Dict[str, Any], entry: Optional[Dict[str, Any]],
                 names: Dict[str, Dict[str, str]]) -> Dict[str, Any]:
        """Private or public, who says so, and the tracker by name. No address."""
        if entry is not None:
            return {'private': entry['private'], 'privacy_by': entry['privacy_by'],
                    'tracker': entry['tracker'], 'tracker_name': entry['tracker_name']}
        # A torrent added since DragonCP last built its list: judged from its row.
        flag = private_flag(row)
        hostname = t.host(row.get('tracker'))
        known = t.match(hostname, names)
        by = '' if flag is None else 'qbittorrent'
        if t.locks(known):
            by = 'both' if flag is True else 'prowlarr'
            flag = True
        return {'private': flag, 'privacy_by': by, 'tracker': hostname,
                'tracker_name': known['name'] if known else ''}

    @staticmethod
    def _delete_rule(private: Optional[bool], privacy_by: str, tracker_name: str,
                     entry: Optional[Dict[str, Any]]) -> Tuple[str, str]:
        """(why this torrent cannot be deleted from here, in one word and in words).

        Two empty strings when it can.
        """
        if privacy_by == 'prowlarr':
            return 'private', (f"Prowlarr lists its tracker, {tracker_name or 'this one'}, as "
                               f"private. DragonCP never removes it.")
        if private is True:
            return 'private', 'Private tracker. DragonCP never removes it.'
        if private is None:
            return 'unknown', ('Not yet known whether its tracker is private, so it is '
                               'treated as private.')
        if entry is None:
            return 'unjudged', 'DragonCP has not looked at it yet. Refresh in a minute.'
        if entry['state'] == e.BUSY:
            return 'busy', entry['why']
        if entry.get('_held'):
            # Unread, and Sonarr or Radarr still has a hand on it (or is silent).
            return 'busy', entry['_held']
        return '', ''

    def _shape(self, row: Dict[str, Any], entry: Optional[Dict[str, Any]],
               names: Dict[str, Dict[str, str]], same_path: Dict[str, List[str]]
               ) -> Dict[str, Any]:
        torrent_hash = str(row.get('hash')).lower()
        state = str(row.get('state') or '').strip()
        group, words = _STATUS.get(state.lower(), ('other', state or 'Unknown'))
        shaped = c.torrent(row) or {}
        privacy = self._privacy(row, entry, names)
        content = m.clean(row.get('content_path'))
        # Who else is on its files: by DragonCP's measurement, and by the same
        # folder in qBittorrent, which also covers a torrent added since.
        same = {_hash_of(key) for key in (entry['_sharers'] if entry else ())}
        same.update(same_path.get(content, ()))
        same.discard('')
        same.discard(torrent_hash)
        links = {_hash_of(key) for key in (entry['_linked'] if entry else ())} - {''} - same
        lock, refused = self._delete_rule(privacy['private'], privacy['privacy_by'],
                                          privacy['tracker_name'], entry)
        if same:
            stay = ('shared', 'Cross-seeded by another torrent, so the files stay on disk.')
        elif state.lower() == 'missingfiles':
            stay = ('missing', 'Files are missing on disk, so only the torrent entry will be '
                               'removed.')
        elif self.downloads._in_library([content]):
            stay = ('library', 'Files are inside the library folder, so they stay on disk.')
        else:
            stay = ('', '')
        seeds, peers = int(_number(row.get('num_complete'), -1)), \
            int(_number(row.get('num_incomplete'), -1))
        eta = int(_number(row.get('eta'), -1))
        return dict(privacy, **{
            'hash': torrent_hash,
            'key': f"{c.QBITTORRENT}:{torrent_hash}",
            'name': str(row.get('name') or torrent_hash),
            'category': str(row.get('category') or ''),
            'tags': [tag.strip() for tag in str(row.get('tags') or '').split(',')
                     if tag.strip()][:8],
            'client_state': state,
            'status': group,
            'status_words': words,
            'forced': bool(row.get('force_start')),
            'progress': max(0.0, min(1.0, _number(row.get('progress')))),
            'size_bytes': int(_number(row.get('size') or row.get('total_size'))),
            'left_bytes': int(_number(row.get('amount_left'))),
            'down_speed': int(_number(row.get('dlspeed'))),
            'up_speed': int(_number(row.get('upspeed'))),
            # qBittorrent answers 8640000 for "no end in sight".
            'eta_seconds': eta if 0 <= eta < 8640000 else None,
            'ratio': shaped.get('ratio'),
            'uploaded_bytes': shaped.get('uploaded'),
            'seeding': shaped.get('seeding'),
            'seeding_seconds': shaped.get('seeding_seconds'),
            'seeds': seeds, 'peers': peers,
            'trackers_count': int(_number(row.get('trackers_count'))),
            'added_at': _iso(row.get('added_on')),
            'completed_at': _iso(row.get('completion_on')),
            'active_at': _iso(row.get('last_activity')),
            'same_files': sorted(same),
            'hard_links': sorted(links),
            # What Leftover downloads makes of it, when it has looked.
            'verdict': entry['state'] if entry else '',
            'verdict_why': entry['why'] if entry else '',
            'used_by_library': bool(entry and entry['linked_bytes'] > 0),
            # Why it cannot be deleted from here: private, unknown, unjudged, busy.
            'lock': lock,
            'delete_refused': refused,
            # Why a delete would leave its files: shared, missing, library.
            'files_stay': stay[0],
            'files_stay_why': stay[1],
        })

    #: What the list leaves out: said in full when a torrent is opened.
    _DETAIL_ONLY = ('key', 'verdict_why', 'delete_refused', 'files_stay_why', 'same_files',
                    'hard_links', 'tags', 'completed_at', 'trackers_count')

    def _row(self, shaped: Dict[str, Any]) -> Dict[str, Any]:
        """One torrent as the list sends it: counts in place of lists and sentences."""
        row = {name: value for name, value in shaped.items()
               if name not in self._DETAIL_ONLY}
        row['same_count'] = len(shaped['same_files'])
        row['links_count'] = len(shaped['hard_links'])
        return row

    @staticmethod
    def _same_path(rows: List[Dict[str, Any]]) -> Dict[str, List[str]]:
        """{content path: hashes} for folders or files more than one torrent has."""
        found: Dict[str, List[str]] = {}
        for row in rows:
            content = m.clean(row.get('content_path'))
            # Loose files in the folder everything is saved to prove nothing.
            if not content or content == m.clean(row.get('save_path')):
                continue
            found.setdefault(content, []).append(str(row.get('hash')).lower())
        return {path: hashes for path, hashes in found.items() if len(hashes) > 1}

    # --------------------------------------------------------------- reads

    def torrents(self, fresh: bool = False) -> Dict[str, Any]:
        """Every torrent qBittorrent has, with what DragonCP knows of each."""
        adapter = self._adapter()
        if adapter is None:
            return {'state': 'off', 'message': _OFF}
        try:
            rows = self._rows(adapter, fresh)
        except Exception as refused:  # noqa: BLE001 - said on the page, not a 500
            return {'state': 'down',
                    'message': getattr(refused, 'message', '') or 'qBittorrent did not answer'}
        built = self._judged()
        names = self._names()
        same_path = self._same_path(rows)
        listed = [self._row(self._shape(
            row, built['by_key'].get(f"{c.QBITTORRENT}:{str(row.get('hash')).lower()}"),
            names, same_path)) for row in rows]
        listed.sort(key=lambda row: row['added_at'] or '', reverse=True)
        categories: Dict[str, int] = {}
        for row in listed:
            categories[row['category']] = categories.get(row['category'], 0) + 1
        taken = self.downloads.measurement()
        built_at = built.get('at')
        return {
            'state': 'ok', 'message': '',
            'torrents': listed,
            'totals': {
                'count': len(listed),
                'private': sum(1 for row in listed if row['private'] is True),
                'public': sum(1 for row in listed if row['private'] is False),
                'unknown': sum(1 for row in listed if row['private'] is None),
                'cross': sum(1 for row in listed if row['same_count'] or row['links_count']),
                'bytes': sum(row['size_bytes'] for row in listed),
                'down_speed': sum(row['down_speed'] for row in listed),
                'up_speed': sum(row['up_speed'] for row in listed),
                'uploading': sum(1 for row in listed if row['up_speed'] > 0),
            },
            'categories': [{'name': name, 'count': count}
                           for name, count in sorted(categories.items())],
            'tracker_names': len(names),
            'judged_at': built_at.isoformat() if built_at else None,
            'measured_at': taken.at if taken else None,
            'rehearsal': self.rehearsing,
        }

    def details(self, torrent_hash: str) -> Dict[str, Any]:
        """One torrent: its whole tracker list, and everyone else on its files."""
        adapter = self._need()
        wanted = self._hash(torrent_hash)
        rows = self._rows(adapter)
        row = next((r for r in rows if str(r.get('hash')).lower() == wanted), None)
        if row is None:
            raise self._refuse('qBittorrent no longer lists it.', 404)
        built = self._judged()
        entry = built['by_key'].get(f"{c.QBITTORRENT}:{wanted}")
        names = self._names()
        out = self._shape(row, entry, names, self._same_path(rows))
        out.update(same_count=len(out['same_files']), links_count=len(out['hard_links']))
        by_hash = {str(r.get('hash')).lower(): r for r in rows}

        def others(hashes: List[str], how: str) -> List[Dict[str, Any]]:
            found = []
            for other in hashes:
                raw = by_hash.get(other)
                if raw is None:
                    continue
                theirs = self._shape(raw, built['by_key'].get(f"{c.QBITTORRENT}:{other}"),
                                     names, {})
                found.append({name: theirs[name] for name in (
                    'hash', 'name', 'category', 'private', 'privacy_by', 'tracker',
                    'tracker_name', 'status', 'status_words', 'ratio', 'uploaded_bytes',
                    'up_speed', 'size_bytes')} | {'how': how})
            return found

        out['siblings'] = others(out['same_files'], 'same') + others(out['hard_links'],
                                                                     'links')
        out['save_path'] = m.clean(row.get('content_path')) or m.clean(row.get('save_path'))
        out['trackers'] = None
        answer = adapter.trackers(wanted)
        if answer.ok:
            out['trackers'] = t.health(answer.data, names, TRACKERS_SHOWN)
        out['rehearsal'] = self.rehearsing
        return out

    # ---------------------------------------------- changes without a file

    def act(self, torrent_hash: str, action: str) -> Dict[str, Any]:
        """Stop, start, force start or reannounce one torrent."""
        if action not in _ACTIONS:
            raise self._refuse('That is not something qBittorrent can be asked.', 400)
        method, kind, did, rehearsed, said = _ACTIONS[action]
        adapter = self._need()
        wanted = self._hash(torrent_hash)
        # Only this one is asked for: its name, and that it is still there.
        answer = adapter.torrents([wanted])
        if not answer.ok:
            raise self._refuse(answer.error or 'qBittorrent did not answer', 502)
        row = next((r for r in answer.data if isinstance(r, dict)
                    and str(r.get('hash')).lower() == wanted), None)
        if row is None:
            raise self._refuse('qBittorrent no longer lists it.', 404)
        name = str(row.get('name') or wanted)
        target = {'target_type': 'downloads', 'target_id': f"{c.QBITTORRENT}:{wanted}",
                  'target_label': name}
        if self.rehearsing:
            return self._rehearsed(f"Rehearsed: {rehearsed} {name} in qBittorrent",
                                   f"This torrent would have been {rehearsed}.", wanted, name)
        done, words = getattr(adapter, method)([wanted])
        if not done:
            record_failure(kind, f"qBittorrent did not accept it: {name} was not {rehearsed}",
                           detail={'error': words}, **target)
            raise self._refuse(f"qBittorrent did not do it: {words}.", 502)
        self._changed()
        record(kind, f"{did} {name} in qBittorrent", **target)
        return {'message': said}

    # ---------------------------------------------------------- the delete

    def delete(self, torrent_hash: str, with_files: bool) -> Dict[str, Any]:
        """Remove one public torrent from qBittorrent, with its files when asked."""
        self._need()
        wanted = self._hash(torrent_hash)
        # The lock every remote cleanup starts under, held until this is done,
        # so neither begins while the other is at work.
        with self.downloads._lock:
            return self._delete(wanted, with_files)

    def _delete(self, wanted: str, with_files: bool) -> Dict[str, Any]:
        if self.downloads.jobs.running_job() is not None:
            raise self._refuse('A remote cleanup is running. Wait for it to finish. '
                               'Nothing was removed.')
        # Everything is asked again now: both clients, Sonarr, Radarr.
        built = self.downloads._current(refresh=True)
        entry = built['by_key'].get(f"{c.QBITTORRENT}:{wanted}")
        if entry is None:
            raise self._refuse('qBittorrent no longer lists it.', 404)
        name = entry['name']
        target = {'target_type': 'downloads', 'target_id': entry['key'], 'target_label': name}
        _lock, refused = self._delete_rule(entry['private'], entry['privacy_by'],
                                           entry['tracker_name'], entry)
        if refused:
            record_failure('storage.qbittorrent_delete',
                           f"Refused removing {name} from qBittorrent",
                           detail={'why': refused}, **target)
            raise self._refuse(f"{refused} Nothing was removed.")
        if with_files and self.downloads._in_library(
                list(entry['_paths']) or [entry['path']]):
            raise self._refuse('Its files are inside the library folder, so DragonCP will '
                               'not delete them. Remove it without its files. Nothing was '
                               'removed.')
        if self.rehearsing:
            return self._rehearsed(
                f"Rehearsed removing {name} from qBittorrent",
                'This torrent would have been removed'
                + (', with its files unless another torrent still cross-seeds them or '
                   'DragonCP cannot tell which files are its own.'
                   if with_files else ', and its files left on disk.'),
                wanted, name)
        # Asks qBittorrent once more whether it is private, looks at
        # Prowlarr's list again, and keeps the files another torrent seeds.
        done, words, kept = self.downloads._remove(entry, with_files=with_files)
        self._changed(gone=True)
        if not done:
            record_failure('storage.qbittorrent_delete',
                           f"Could not remove {name} from qBittorrent",
                           detail={'error': words}, **target)
            raise self._refuse(f"It was not removed: {words}", 502)
        left, why = self.downloads._confirm_gone(entry, files_kept=True)
        if left is None or left:
            record_failure('storage.qbittorrent_delete',
                           f"Removing {name} from qBittorrent was not confirmed",
                           detail={'error': why}, **target)
            raise self._refuse(
                f"qBittorrent accepted it, but it is not confirmed: {why}. Refresh the list "
                f"to see whether it went." if left is None else
                f"qBittorrent accepted it, but {why}.", 502)
        files_gone = with_files and not kept
        record('storage.qbittorrent_delete',
               f"Removed {name} from qBittorrent" + (' with its files' if files_gone else ''),
               detail={'with_files': bool(with_files), 'files_kept': not files_gone,
                       'bytes': entry['bytes'] if files_gone else 0}, **target)
        if files_gone:
            self._measure_later()
            message = 'Removed from qBittorrent, with its files.'
        elif with_files and entry.get('_kept_why') == 'unknown':
            message = ('Removed from qBittorrent. Files kept on disk: DragonCP could not '
                       'tell which files are its own.')
        elif with_files and entry.get('_kept_why') == 'library':
            message = ('Removed from qBittorrent. Files kept on disk: they are inside a '
                       'library folder.')
        elif with_files:
            message = ('Removed from qBittorrent. Files kept on disk: another torrent still '
                       'cross-seeds them.')
        else:
            message = 'Removed from qBittorrent. Files were kept on disk.'
        return {'message': message, 'files_gone': files_gone}

    def _measure_later(self) -> None:
        """Measure the remote folders again once the deleting has stopped."""
        with self._lock:
            if self._remeasure is not None:
                self._remeasure.cancel()
            self._remeasure = self._timer(REMEASURE_AFTER_SECONDS, self.downloads.after_run)
            self._remeasure.daemon = True
            self._remeasure.start()
