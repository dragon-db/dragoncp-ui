#!/usr/bin/env python3
"""
Every download on the remote server, and what DragonCP makes of each.

Pure: it is handed the last measurement and what the clients said, and
answers with one entry per torrent, per usenet job and per folder no client
lists. No network, no disk, no clock of its own.

The verdicts, in the order they are decided:

  private    a private-tracker torrent, or a torrent whose files a private
             torrent also seeds. Never pickable, whatever else is true.
  unread     something needed to judge it could not be read. Never pickable.
  unchecked  a torrent whose tracker type is not known yet. Treated as private.
  busy       still arriving, being unpacked, changed in the last day, or
             Sonarr or Radarr is still handling it. Never pickable.
  library    at least one of its files is a library file under another name.
             Removed with its season on the Library tab, not here.
  stuck      failed, in error, or unfinished with nothing arriving for a week.
  leftover   finished, more than a day old, and no library file uses it.

Only `stuck` and `leftover` can be picked. With a measurement that could not
read every folder, whatever would be library, stuck or leftover is `unread`: a
name nobody saw may be the library's.

Two torrents can seed the same files (a cross-seed, or a single episode that
also sits inside a season pack). Each such torrent is given the files, so
neither looks empty, and each knows the others (`_sharers`). The space is
counted on one of them only, so the totals add up, and the remove run takes a
torrent off its client without its files while another still seeds them.

A finished usenet job with nothing left on the remote server (Sonarr or
Radarr moved it into the library) is not an entry: there is nothing to free.
"""

import hashlib
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from services.downloads import clients as c
from services.downloads import trackers as t
from services.downloads.measure import Measure, inside

UNREAD = 'unread'
PRIVATE = 'private'
UNCHECKED = 'unchecked'
BUSY = 'busy'
LIBRARY = 'library'
STUCK = 'stuck'
LEFTOVER = 'leftover'

STATES = (LEFTOVER, STUCK, LIBRARY, PRIVATE, UNCHECKED, BUSY, UNREAD)
PICKABLE = frozenset({LEFTOVER, STUCK})

TORRENT = 'torrent'
USENET = 'usenet'
FOLDER = 'folder'

DAY = 86400.0
RECENT_SECONDS = DAY
STALLED_SECONDS = 7 * DAY
OLD_DAYS = 90

_PARTLY_READ = ('Part of the remote folders could not be read in the last measurement, so '
                'DragonCP cannot tell what uses it.')

#: Titles named on one entry; the count is always whole.
USED_BY_SHOWN = 3


def folder_key(path: str) -> str:
    return f"{FOLDER}:{hashlib.sha1(path.encode('utf-8', 'replace')).hexdigest()[:20]}"


def _iso(moment: Optional[float]) -> Optional[str]:
    if not moment:
        return None
    return datetime.fromtimestamp(moment, timezone.utc).isoformat()


def _days(seconds: float) -> str:
    days = int(seconds // DAY)
    return f"{days} day{'s' if days != 1 else ''}"


def _new_entry(key: str, kind: str, client: str, name: str, path: str) -> Dict[str, Any]:
    return {
        'key': key, 'kind': kind, 'client': client, 'client_name': c.NAMES.get(client, ''),
        'name': name, 'path': path, 'category': '',
        'files': 0, 'bytes': 0, 'frees_bytes': 0, 'linked_bytes': 0, 'other_bytes': 0,
        'used_by': [], 'used_by_count': 0,
        'state': UNREAD, 'why': '', 'can_pick': False, 'old': False,
        'private': None, 'client_state': '', 'phase': '', 'progress': None,
        'ratio': None, 'seeding_seconds': None, 'tracker': '',
        # Since 2.4.4. `tracker_name` and `tracker_privacy` are Prowlarr's
        # words for the tracker; `privacy_by` says who called it private or
        # public: qbittorrent, prowlarr (it alone locked it), or both.
        'tracker_name': '', 'tracker_privacy': '', 'privacy_by': '',
        'uploaded_bytes': None, 'up_speed': 0, 'seeding': None,
        'added_at': None, 'completed_at': None, 'age_days': None,
        '_id': '', '_paths': [], '_single': 0, '_multi': {}, '_newest': 0.0,
        '_disk_extra': 0, '_disk_ids': {}, '_download': None, '_root': '', '_owners_live': True,
        '_unlisted': False, '_blind': False, '_protected': False,
        '_sharers': set(), '_dup_single': 0, '_dup_ids': set(), '_frees_all': 0,
        '_drop': False, 'shared_with': 0, '_prowlarr_lock': False, '_client_private': None,
        # Other downloads holding hard links to its files, in folders of their
        # own: what the cross-seed tools make. Each has its own names for the
        # bytes, so removing one never breaks another. Shown, never judged by.
        '_linked': set(), 'linked_with': 0,
        # Why Sonarr, Radarr or a client still has a hand on it, whatever its
        # verdict: an unread torrent can be mid-import too.
        '_held': '',
    }


def _ancestors(path: str, stop: str) -> Iterable[str]:
    """Each folder above `path`, up to and including `stop`."""
    while True:
        cut = path.rfind('/')
        if cut <= 0:
            return
        path = path[:cut]
        if len(path) < len(stop):
            return
        yield path
        if path == stop:
            return


def build(measure: Optional[Measure], reads: Dict[str, c.ClientRead],
          privacy: Dict[str, Optional[bool]], torrent_files: Dict[str, List[str]],
          tracked: Dict[str, Dict[str, Any]], tracked_unread: List[str],
          now: float,
          trackers: Optional[Dict[str, Dict[str, str]]] = None,
          emptied: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Every entry, judged. `now` is seconds since the epoch.

    `emptied`, when given, is filled with the finished usenet jobs that have
    nothing left on the remote server. They are not on the list: only their
    line in SABnzbd's history remains, which a season's cleanup can take off.

    `trackers` is what Prowlarr knows of each tracker's domain, when it is
    connected. It names a torrent's tracker and can lock a torrent; it never
    unlocks one.
    """
    roots = measure.download_roots() if measure else []
    library = measure.library_files() if measure else {}
    measured_at = _epoch(measure.at) if measure else None

    def root_of(path: str) -> Optional[Dict[str, Any]]:
        for root in roots:
            if inside(path, root['path']):
                return root
        return None

    entries: Dict[str, Dict[str, Any]] = {}
    #: path -> every download that says it is its own.
    claims: Dict[str, List[str]] = {}

    def claim(path: str, key: str) -> None:
        held = claims.setdefault(path, [])
        if key not in held:
            held.append(key)
    containers = set()
    blind = set()
    protected: List[str] = []

    for read in reads.values():
        if not read.live:
            continue
        containers.update(read.folders)
        protected.extend(read.protected)

    for read in reads.values():
        if not read.live:
            continue
        for download in read.downloads:
            kind = TORRENT if read.client == c.QBITTORRENT else USENET
            key = f"{read.client}:{download['id']}"
            entry = _new_entry(key, kind, read.client, download['name'],
                               download.get('content_path') or download.get('work_path') or '')
            entry.update(
                category=download.get('category') or '', client_state=download['client_state'],
                phase=download['phase'], progress=download.get('progress'),
                ratio=download.get('ratio'), seeding_seconds=download.get('seeding_seconds'),
                tracker=download.get('tracker') or '',
                added_at=_iso(download.get('added_at')),
                completed_at=_iso(download.get('completed_at')))
            entry['_id'] = download['id']
            entry['_download'] = download
            if kind == TORRENT:
                flag = download.get('private')
                flag = flag if flag is not None else privacy.get(download['id'])
                entry.update(private=flag, _client_private=flag,
                             uploaded_bytes=download.get('uploaded'),
                             up_speed=download.get('up_speed') or 0,
                             seeding=download.get('seeding'),
                             privacy_by='' if flag is None else 'qbittorrent')
                known = t.match(entry['tracker'], trackers)
                if known:
                    entry.update(tracker_name=known['name'],
                                 tracker_privacy=known['privacy'])
                    if t.locks(known):
                        entry['privacy_by'] = 'both' if flag is True else 'prowlarr'
                        if flag is not True:
                            entry['private'] = True
                            entry['_prowlarr_lock'] = True
            else:
                entry['private'] = False
            entries[key] = entry

            for path in (download.get('content_path'), download.get('work_path')):
                if not path:
                    continue
                root = root_of(path)
                if root is None:
                    continue
                entry['_root'] = root['path']
                if path == root['path'] or path in containers:
                    # A torrent with no folder of its own: its files sit loose
                    # in the client's folder, among everyone else's.
                    listed = torrent_files.get(download['id']) if kind == TORRENT else None
                    if listed is None:
                        entry['_unlisted'] = True
                        blind.add(root['path'])
                        continue
                    for file_path in listed:
                        claim(file_path, key)
                        entry['_paths'].append(file_path)
                    continue
                claim(path, key)
                entry['_paths'].append(path)

    for path in list(claims):
        root = root_of(path)
        if root is not None:
            containers.update(_ancestors(path, root['path']))

    #: file id -> every download with a name for it, for files with several names.
    linked: Dict[str, set] = {}
    for root in roots:
        base = root['path']
        owners = root.get('owners') or []
        owners_live = bool(owners) and all(
            reads.get(owner) is not None and reads[owner].live for owner in owners)
        for rel, size, disk, names, file_id, changed in (measure.files.get(base, [])
                                                         if measure else []):
            full = f"{base}/{rel}"
            # Everyone who claims this file: by its own path, or by any folder
            # above it. Two torrents seeding the same files both get it.
            keys = list(claims.get(full, ()))
            for parent in _ancestors(full, base):
                for key in claims.get(parent, ()):
                    if key not in keys:
                        keys.append(key)
            if not keys:
                current = base
                for part in rel.split('/'):
                    current = f"{current}/{part}"
                    if current not in containers:
                        break
                key = folder_key(current)
                if key not in entries:
                    entry = _new_entry(key, FOLDER, '', current[len(base) + 1:], current)
                    entry.update(_root=base, _owners_live=owners_live,
                                 _blind=base in blind)
                    entry['_paths'] = [current]
                    entry['_owner_names'] = [c.NAMES.get(owner, owner) for owner in owners]
                    entries[key] = entry
                keys = [key]
            if names >= 2:
                linked.setdefault(file_id, set()).update(keys)
            # Its space is counted on one of them, so the totals add up.
            owner = min(keys)
            for key in keys:
                entry = entries[key]
                if len(keys) > 1:
                    entry['_sharers'].update(other for other in keys if other != key)
                entry['files'] += 1
                if changed > entry['_newest']:
                    entry['_newest'] = changed
                mine = key == owner
                if names < 2:
                    entry['bytes'] += size
                    if mine:
                        entry['_single'] += size
                        entry['_disk_extra'] += disk
                    else:
                        entry['_dup_single'] += size
                else:
                    seen = entry['_multi'].get(file_id)
                    if seen is None:
                        entry['_multi'][file_id] = [1, size, names, disk]
                        entry['bytes'] += size
                        if not mine:
                            entry['_dup_ids'].add(file_id)
                    else:
                        seen[0] += 1

    for together in linked.values():
        if len(together) < 2:
            continue
        for key in together:
            entry = entries[key]
            entry['_linked'].update(other for other in together
                                    if other != key and other not in entry['_sharers'])
    for entry in entries.values():
        entry['linked_with'] = len(entry['_linked'])
        # With nothing measured for it yet, where its client says it is.
        if any(inside(path, guarded) or inside(guarded, path)
               for path in (entry['_paths'] or [entry['path']]) if path
               for guarded in protected):
            entry['_protected'] = True
        _settle(entry, library)
    for entry in entries.values():
        _judge(entry, tracked, tracked_unread, now, measured_at, entries,
               partly=bool(measure and measure.unread))
    kept = [entry for entry in entries.values() if not entry['_drop']]
    if emptied is not None:
        emptied.extend(entry for entry in entries.values() if entry['_drop'])
    return sorted(kept, key=lambda e: (-e['frees_bytes'], e['name'].lower()))


def _epoch(value: Any) -> Optional[float]:
    try:
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def _settle(entry: Dict[str, Any], library: Dict[str, Tuple]) -> None:
    """Turn the per-file sums into the figures the page shows."""
    frees = entry['_single']
    # What deleting its files would free if no other download shared them.
    alone = entry['_single'] + entry['_dup_single']
    linked = other = 0
    used: Dict[Tuple[str, str, Optional[int]], int] = {}
    for file_id, (count, size, names, disk) in entry['_multi'].items():
        holder = library.get(file_id)
        counted = file_id not in entry['_dup_ids']
        if holder is not None:
            linked += size
            where = (holder[0], holder[1], holder[2])
            used[where] = used.get(where, 0) + size
        elif count >= names:
            alone += size       # every name it has is inside this one download
            if counted:
                frees += size
                entry['_disk_extra'] += disk
        else:
            other += size
            # Its other names may be inside another download: the space is
            # placed once, by `breakdown`, whoever else has a name for it.
            entry['_disk_ids'][file_id] = disk
    entry.update(frees_bytes=frees, linked_bytes=linked, other_bytes=other,
                 _frees_all=alone, shared_with=len(entry['_sharers']))
    ranked = sorted(used.items(), key=lambda pair: -pair[1])
    entry['used_by_count'] = len(ranked)
    entry['used_by'] = [{'library': where[0], 'title': where[1].rsplit('/', 1)[-1],
                         'season': where[2]} for where, _ in ranked[:USED_BY_SHOWN]]
    download = entry['_download']
    if entry['files'] == 0 and download:
        entry['bytes'] = int(download.get('size') or 0)


def _used_words(entry: Dict[str, Any]) -> str:
    names = []
    for use in entry['used_by']:
        season = use['season']
        names.append(use['title'] + ('' if season is None else
                                     (' · Specials' if season == 0 else f" · Season {season}")))
    more = entry['used_by_count'] - len(names)
    return ', '.join(names) + (f" and {more} more" if more > 0 else '')


def _judge(entry: Dict[str, Any], tracked: Dict[str, Dict[str, Any]],
           tracked_unread: List[str], now: float, measured_at: Optional[float],
           entries: Optional[Dict[str, Dict[str, Any]]] = None,
           partly: bool = False) -> None:
    download = entry['_download'] or {}
    kind = entry['kind']
    client = entry['client_name']
    phase = download.get('phase')
    sharers = [entries[key] for key in sorted(entry['_sharers'])
               if entries and key in entries]
    reference = (download.get('completed_at') or download.get('added_at')
                 or entry['_newest'] or None)
    if reference:
        entry['age_days'] = max(0, int((now - reference) // DAY))

    def say(state: str, why: str) -> None:
        if partly and (state in PICKABLE or state == LIBRARY):
            state, why = UNREAD, _PARTLY_READ
        entry['state'] = state
        entry['why'] = why
        entry['can_pick'] = state in PICKABLE
        entry['old'] = bool(entry['can_pick'] and (entry['age_days'] or 0) >= OLD_DAYS)
        if entry['can_pick'] and sharers:
            others = len(sharers)
            entry['why'] += (f" {others} other torrent{'s' if others != 1 else ''} "
                             f"seed{'s' if others == 1 else ''} the same files: the space "
                             f"is freed when the last of them goes.")

    # Worked out before any verdict, so a delete from qBittorrent's own page
    # can ask it of a torrent that ends up unread.
    track = tracked.get(str(entry['_id']).lower()) if kind != FOLDER else None
    if track and track.get('holds'):
        entry['_held'] = (f"{track.get('service') or 'Sonarr or Radarr'} is still "
                          f"downloading or importing it.")
    elif kind != FOLDER and tracked_unread:
        entry['_held'] = (f"{' and '.join(tracked_unread)} did not answer, so DragonCP "
                          f"cannot tell whether this is still being imported.")
    elif entry['_protected']:
        entry['_held'] = f"{client or 'A download client'} is still working on it."

    if kind == TORRENT and entry['_prowlarr_lock']:
        said = ('calls it public' if entry['_client_private'] is False
                else 'has not said whether it is private')
        return say(PRIVATE, f"Prowlarr lists its tracker, {entry['tracker_name']}, as "
                            f"private, so it is kept. qBittorrent {said}.")
    if kind == TORRENT and entry['private'] is True:
        return say(PRIVATE, 'Private tracker: kept seeding. DragonCP never removes it.')
    if any(other['kind'] == TORRENT and other['private'] is not False for other in sharers):
        return say(PRIVATE, 'A private torrent seeds the same files, so they are kept. '
                            'Removing this one would free nothing.')
    if entry['_unlisted']:
        return say(UNREAD, 'qBittorrent could not list its files, so DragonCP cannot tell '
                           'which files are its own.')
    if kind == FOLDER:
        owners = ' and '.join(entry.get('_owner_names') or []) or 'The download client'
        if not entry['_owners_live']:
            return say(UNREAD, f"{owners} did not answer, so DragonCP cannot tell whether "
                               f"this is still in use.")
        if entry['_blind']:
            return say(UNREAD, 'A torrent in this folder could not be listed, so its files '
                               'cannot be told apart from loose ones.')
    elif entry['files'] == 0:
        newest = max(download.get('added_at') or 0, download.get('completed_at') or 0)
        if measured_at is None:
            return say(UNREAD, 'The remote server has not been measured yet.')
        if newest and newest > measured_at:
            return say(BUSY, 'Added after the last measurement.')
        if kind == USENET and phase == c.DONE:
            # Finished, and Sonarr or Radarr moved it into the library:
            # nothing of it is left to free.
            entry['_drop'] = True
            return say(UNREAD, 'Nothing of it is left on the remote server.')
        if not ((kind == TORRENT and phase in (c.PROBLEM, c.ARRIVING))
                or (kind == USENET and phase == c.FAILED)):
            return say(UNREAD, 'Its files were not found in the last measurement. '
                               'Measure again to read it.')
        # A torrent whose files are missing, or that never got any, has
        # nothing on the disk to read. Neither has a failed usenet job that
        # left nothing behind. Both are judged by what their client says.

    if kind == TORRENT and entry['private'] is None:
        return say(UNCHECKED, 'Not yet known whether its tracker is private, so it is '
                              'treated as private.')

    if entry['_held']:
        return say(BUSY, entry['_held'])

    if phase == c.WORKING:
        return say(BUSY, 'SABnzbd is still working on it.')
    quiet = None
    if phase == c.ARRIVING:
        last = max(download.get('active_at') or 0, download.get('added_at') or 0,
                   entry['_newest'] or 0)
        quiet = now - last if last else None
        if quiet is None or quiet < STALLED_SECONDS:
            return say(BUSY, 'Still downloading.')
    newest = max(entry['_newest'] or 0, download.get('completed_at') or 0)
    if newest and now - newest < RECENT_SECONDS:
        return say(BUSY, 'Finished or changed in the last 24 hours.')

    if entry['linked_bytes'] > 0:
        return say(LIBRARY, f"The library uses it: {_used_words(entry)}. Remove it with "
                            f"{'that' if entry['used_by_count'] == 1 else 'those'} on the "
                            f"Library tab.")

    if phase == c.PROBLEM:
        missing = str(download.get('client_state') or '').lower() == 'missingfiles'
        return say(STUCK, 'qBittorrent cannot find its files. Removing it only takes it '
                          'off qBittorrent.' if missing
                   else 'qBittorrent reports an error for it.')
    if phase == c.FAILED:
        reason = download.get('fail_message') or ''
        nothing = (' It left nothing on the remote server. Removing it only takes it off '
                   'SABnzbd.' if entry['files'] == 0 else '')
        return say(STUCK, f"Failed in SABnzbd{': ' + reason[:160] if reason else '.'}"
                          f"{nothing}")
    if phase == c.ARRIVING:
        return say(STUCK, f"Not finished, and nothing has arrived for {_days(quiet or 0)}.")
    if track:
        return say(STUCK, f"{track.get('service') or 'Sonarr or Radarr'} could not import "
                          f"it: {track.get('why') or 'it needs a person'}.")
    if kind == FOLDER:
        return say(LEFTOVER, 'No download client lists it and no library file uses it.')
    return say(LEFTOVER, 'No library file uses it.')


def public(entry: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in entry.items() if not key.startswith('_')}


def summary(entries: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Counts and sizes per verdict, and what the one-tap pick would take."""
    counts = {state: 0 for state in STATES}
    sizes = {state: 0 for state in STATES}
    for entry in entries:
        counts[entry['state']] += 1
        sizes[entry['state']] += entry['frees_bytes'] if entry['can_pick'] else entry['bytes']
    pickable = [entry for entry in entries if entry['can_pick']]
    old = [entry for entry in pickable if entry['old']]
    return {
        'counts': counts,
        'bytes': sizes,
        'removable': {'count': len(pickable),
                      'bytes': sum(entry['frees_bytes'] for entry in pickable)},
        'old': {'count': len(old), 'bytes': sum(entry['frees_bytes'] for entry in old),
                'days': OLD_DAYS},
    }


def breakdown(measure: Measure, entries: List[Dict[str, Any]],
              clients_live: bool) -> List[Dict[str, Any]]:
    """Where the measured space is, each file counted once, as bytes on disk."""
    only = seeding = 0
    seen = set()
    for root in measure.library_roots():
        for _rel, _size, disk, names, file_id, _changed in measure.files.get(root['path'], []):
            if names < 2:
                only += disk
            elif file_id not in seen:
                seen.add(file_id)
                seeding += disk
    # 0 leftover, 1 other, 2 private. A file two downloads both have a name
    # for is counted once, under whichever of them keeps it longest.
    sums = [0, 0, 0]
    shared: Dict[str, Tuple[int, int]] = {}
    for entry in entries:
        level = (0 if entry['can_pick']
                 else 2 if entry['state'] in (PRIVATE, UNCHECKED) else 1)
        sums[level] += entry['_disk_extra']
        for file_id, disk in entry['_disk_ids'].items():
            if file_id in seen:
                continue        # a library file: counted above
            held = shared.get(file_id)
            if held is None or level > held[0]:
                shared[file_id] = (level, disk)
    for level, disk in shared.values():
        sums[level] += disk
    removable, other, kept = sums
    buckets = [
        {'key': 'library', 'label': 'Library, the only copy', 'bytes': only,
         'hint': 'Seasons and films no download holds. Deleting one frees it at once.'},
        {'key': 'seeding', 'label': 'Library, still seeding', 'bytes': seeding,
         'hint': 'Library files a download still holds. Freed when both are removed.'},
    ]
    if clients_live:
        buckets += [
            {'key': 'leftover', 'label': 'Leftover downloads', 'bytes': removable,
             'hint': 'Downloads no library file uses. Remove them on Remote space.'},
            {'key': 'private', 'label': 'Private torrents', 'bytes': kept,
             'hint': 'Kept seeding. DragonCP never removes them.'},
            {'key': 'downloads', 'label': 'Other downloads', 'bytes': other,
             'hint': 'Still arriving, recent, or extra files of downloads the library uses.'},
        ]
    else:
        buckets.append(
            {'key': 'downloads', 'label': 'Downloads not in the library',
             'bytes': removable + kept + other,
             'hint': 'The download clients did not answer, so this is not split further.'})
    return buckets
