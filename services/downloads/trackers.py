#!/usr/bin/env python3
"""
Which tracker a torrent belongs to, by name, and what Prowlarr says of it
(2.4.4).

qBittorrent names a torrent's tracker by its announce address. Prowlarr knows
the same sites as indexers, each with a name and whether it is public,
semi-private or private. Matching the two by domain gives a torrent's tracker
a name a person recognises, and a second opinion on whether it is private.

That second opinion may only ever make a torrent more locked. A torrent
qBittorrent calls public whose tracker Prowlarr lists as private is treated
as private. Nothing Prowlarr says makes a torrent removable: only
qBittorrent's own clear "public" does, as before.

Pure: no network, no clock. The service reads Prowlarr and hands the map in.
"""

from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlparse

PRIVATE = 'private'
SEMI = 'semiprivate'
PUBLIC = 'public'

#: Most locked first: two indexers on one domain take the stricter word.
_RANK = {PRIVATE: 0, SEMI: 1, PUBLIC: 2}

#: Second-level labels that are part of a country suffix, as in `example.co.uk`.
_SUFFIX_SECOND = frozenset({'co', 'com', 'net', 'org', 'ac', 'gov', 'edu'})


def host(url: Any) -> str:
    try:
        return (urlparse(str(url or '')).hostname or '').lower()
    except ValueError:
        return ''


def site(hostname: str) -> str:
    """The domain a host belongs to: `tracker.example.org` is `example.org`."""
    parts = [part for part in str(hostname or '').lower().strip('.').split('.') if part]
    if len(parts) < 2:
        return ''
    if all(part.isdigit() for part in parts):
        return '.'.join(parts)          # an address, not a name
    take = 3 if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in _SUFFIX_SECOND else 2
    return '.'.join(parts[-take:])


def from_indexers(rows: Iterable[Any]) -> Dict[str, Dict[str, str]]:
    """{domain: {'name', 'privacy'}} from Prowlarr's torrent indexers.

    Every address an indexer has is used: the ones it answers on now, the
    ones it used to have, and the one typed into its settings.
    """
    found: Dict[str, Dict[str, str]] = {}
    for row in rows or []:
        if not isinstance(row, dict) or str(row.get('protocol') or '').lower() != 'torrent':
            continue
        name = str(row.get('name') or row.get('definitionName') or '').strip()
        privacy = str(row.get('privacy') or '').lower()
        if not name or privacy not in _RANK:
            continue
        urls: List[Any] = list(row.get('indexerUrls') or []) + list(row.get('legacyUrls') or [])
        for field in row.get('fields') or []:
            if isinstance(field, dict) and 'baseurl' in str(field.get('name') or '').lower():
                urls.append(field.get('value'))
        for url in urls:
            domain = site(host(url))
            if not domain:
                continue
            held = found.get(domain)
            if held is None or _RANK[privacy] < _RANK[held['privacy']]:
                found[domain] = {'name': name, 'privacy': privacy}
    return found


def match(hostname: str, known: Optional[Dict[str, Dict[str, str]]]) -> Optional[Dict[str, str]]:
    """What Prowlarr knows of a tracker's host, or None."""
    if not known or not hostname:
        return None
    return known.get(site(hostname))


def locks(found: Optional[Dict[str, str]]) -> bool:
    """Whether Prowlarr's word alone keeps a torrent from being removed."""
    return bool(found) and found.get('privacy') in (PRIVATE, SEMI)


# -- one torrent's tracker list, as qBittorrent gives it ------------------------

#: qBittorrent's tracker states.
_WORKING, _NOT_WORKING = 2, 4

_UNREGISTERED = ('unregistered', 'not registered', 'torrent not found', 'not found',
                 'torrent does not exist', 'not exist', 'deleted', 'trumped', 'nuked',
                 'infohash not found', 'unknown torrent')


_STATE = {0: 'off', 1: 'waiting', 2: 'working', 3: 'updating', 4: 'failing'}


def special(rows: Any) -> List[Dict[str, str]]:
    """DHT, PeX and LSD as qBittorrent lists them above a torrent's trackers.

    On a private torrent all three are off, each with a note saying so. It is
    what a person looks at to see for themselves that a torrent is private.
    """
    out = []
    for row in rows or []:
        url = str(row.get('url') or '') if isinstance(row, dict) else ''
        if not url.startswith('** ['):
            continue
        try:
            status = int(row.get('status'))
        except (TypeError, ValueError):
            status = -1
        out.append({'name': url.strip('* []') or url,
                    'state': _STATE.get(status, 'waiting'),
                    'message': str(row.get('msg') or '').strip()[:200]})
    return out


def health(rows: Any, known: Optional[Dict[str, Dict[str, str]]] = None,
           limit: int = 8) -> Dict[str, Any]:
    """How a torrent's trackers are doing, in words, without any passkey.

    `state` is one of: working, unregistered (the tracker no longer knows the
    torrent), down (none answers), waiting (none was asked yet, as on a
    stopped torrent), none (it has no tracker).
    """
    real = [row for row in rows or [] if isinstance(row, dict)
            and not str(row.get('url') or '').startswith('** [')]
    listed: List[Dict[str, Any]] = []
    working = failing = 0
    unregistered = ''
    for row in real:
        hostname = host(row.get('url'))
        try:
            status = int(row.get('status'))
        except (TypeError, ValueError):
            status = -1
        said = str(row.get('msg') or '').strip()[:200]
        if status == _WORKING:
            working += 1
        elif status == _NOT_WORKING:
            failing += 1
        if said and any(word in said.lower() for word in _UNREGISTERED):
            unregistered = unregistered or said
        found = match(hostname, known)
        listed.append({
            'host': hostname or 'unknown',
            'name': found['name'] if found else '',
            # What Prowlarr lists this tracker as: private, semiprivate, public or ''.
            'listed': found['privacy'] if found else '',
            'state': ('working' if status == _WORKING else 'failing' if status == _NOT_WORKING
                      else 'updating' if status == 3 else 'off' if status == 0 else 'waiting'),
            'message': said,
        })
    if not real:
        state, words = 'none', 'It has no tracker.'
    elif unregistered:
        state, words = 'unregistered', f"The tracker no longer knows this torrent: {unregistered}"
    elif working:
        state, words = 'working', (f"{working} of {len(real)} trackers answer." if len(real) > 1
                                   else 'The tracker answers.')
    elif failing:
        first = next((row['message'] for row in listed if row['message']), '')
        state, words = 'down', ('No tracker answers.' if len(real) > 1
                                else 'The tracker does not answer.') + (
                                    f" It said: {first}" if first else '')
    else:
        state, words = 'waiting', 'Not asked yet. A stopped torrent does not announce.'
    # The ones with something to say first; a public torrent can list a hundred.
    order = {'failing': 0, 'working': 1, 'updating': 2, 'waiting': 3, 'off': 4}
    listed.sort(key=lambda row: (0 if row['name'] else 1, order.get(row['state'], 5)))
    return {'state': state, 'words': words, 'count': len(real), 'working': working,
            'failing': failing, 'trackers': listed[:max(1, limit)], 'special': special(rows)}
