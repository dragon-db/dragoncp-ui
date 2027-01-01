#!/usr/bin/env python3
"""
Jellyfin.

What is playing, and from 2.3.4 a record of every play. Jellyfin keeps
neither the play method nor the transcode reasons of a finished play, so
DragonCP watches the live sessions and writes its own history
(`services/jellyfin/`). From 2.4.5 it also asks Jellyfin to scan a library when
DragonCP has put files in it (`services/jellyfin/refresh.py`): the one request
here that is not a read. Metadata editing comes later; the plan is
`planning/jellyfin-seerr.md`.

Jellyfin runs on the media server itself, so every call here is a local one.
Nothing in this adapter reaches the remote server.
"""

from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode

from services.connectors import transport
from services.connectors.base import CAP_QUERY, CheckResult, ConfigField, Connector
from services.connectors.registry import register

#: How long a session read may take. Jellyfin is on this machine and answers
#: in milliseconds; anything slower is Jellyfin in trouble, and the poller
#: should give up rather than queue behind it.
SESSIONS_TIMEOUT = 6.0


def _truthy(value: Any) -> bool:
    return str(value or '').strip().lower() in ('1', 'true', 'yes', 'on')


@register
class JellyfinConnector(Connector):
    id = 'jellyfin'
    display_name = 'Jellyfin'
    description = ('Media server. Shows what is playing, keeps a record of every play, '
                   'and is told to scan a library when new files arrive.')
    capabilities = frozenset({CAP_QUERY})
    views = ('now_playing', 'plays')

    config_fields = (
        ConfigField(
            'base_url', 'Address',
            'Where Jellyfin is reachable from the DragonCP host.',
            kind='url', required=True, placeholder='http://localhost:8096',
            group='connection',
        ),
        ConfigField(
            'api_key', 'API key',
            'Dashboard → API Keys in Jellyfin itself. Jellyfin keys have '
            'administrator rights; DragonCP reads with it, and asks for a '
            'library scan when that is switched on below.',
            kind='password', secret=True, required=True, group='connection',
        ),
        ConfigField(
            'record_plays', 'Record plays',
            'Keep every play in DragonCP: who watched what, on which device, '
            'and why Jellyfin transcoded it. Jellyfin keeps none of this itself. '
            'Checks every 10 seconds while something plays and every 30 when '
            'nothing does. Off by default.',
            kind='boolean', group='plays',
        ),
        ConfigField(
            'refresh_after_sync', 'Scan the library when files arrive',
            'When a sync, an upload or an edit puts files in Movies, Series or '
            'Anime, ask Jellyfin to scan that one library, so they show up '
            'within a minute instead of at its next scheduled scan. Several '
            'syncs finishing together ask once. On unless switched off.',
            kind='boolean', default='true', group='syncs',
        ),
        ConfigField(
            'hold_while_playing', 'Wait while a file is being watched',
            'Before a sync replaces a file, ask Jellyfin whether anyone is '
            'watching it, paused included. If so, the sync waits and asks again '
            'every minute; other syncs carry on. Go now on the sync skips the '
            'wait. On unless switched off.',
            kind='boolean', default='true', group='syncs',
        ),
    )

    config_groups = (
        ('connection', 'Address and key', 'Where DragonCP reaches it.'),
        ('plays', 'Plays', 'What DragonCP keeps by itself.'),
        ('syncs', 'Syncs', 'How a sync and Jellyfin work together.'),
    )

    settings_description = 'How DragonCP reaches it, and what it keeps.'

    # -- settings ------------------------------------------------------------

    def record_plays(self) -> bool:
        return _truthy(self.setting('record_plays'))

    def refresh_after_sync(self) -> bool:
        """On until someone switches it off (decided 2026-12-22)."""
        return _truthy(self.setting('refresh_after_sync', 'true'))

    def hold_while_playing(self) -> bool:
        """On until someone switches it off. See `services/jellyfin/playback.py`."""
        return _truthy(self.setting('hold_while_playing', 'true'))

    # -- talking to Jellyfin -------------------------------------------------

    def _base(self) -> str:
        return self.setting('base_url').rstrip('/')

    def _headers(self) -> Dict[str, str]:
        # The scheme Jellyfin 10.11 documents. `X-Emby-Token` also works today,
        # but only because the server's "legacy authorization" setting is on.
        return {
            'Authorization': f'MediaBrowser Token="{self.secret("api_key")}"',
            'Accept': 'application/json',
        }

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None,
             timeout: float = 10.0) -> transport.TransportResult:
        url = f"{self._base()}{path}"
        if params:
            url = f"{url}?{urlencode(params)}"
        return transport.send('GET', url, service=self.id, headers=self._headers(), timeout=timeout,
                              max_retries=0, operation=transport.operation('GET', path))

    def _post(self, path: str, params: Optional[Dict[str, Any]] = None,
              timeout: float = 10.0) -> transport.TransportResult:
        url = f"{self._base()}{path}"
        if params:
            url = f"{url}?{urlencode(params)}"
        return transport.send('POST', url, service=self.id, headers=self._headers(), timeout=timeout,
                              max_retries=0, operation=transport.operation('POST', path))

    def libraries(self) -> Tuple[bool, List[Dict[str, Any]], str]:
        """Jellyfin's libraries: (ok, [{id, name, kind, folders}], what went wrong).

        `folders` are the paths as Jellyfin sees them, which in a container
        are not the paths DragonCP writes to.
        """
        result = self._get('/Library/VirtualFolders', timeout=SESSIONS_TIMEOUT)
        if not result.ok:
            if result.status_code in (401, 403):
                return False, [], 'Jellyfin rejected the API key'
            return False, [], result.error or 'Could not reach Jellyfin'
        payload = result.json
        if not isinstance(payload, list):
            return False, [], 'Jellyfin answered, but not with a list of libraries'
        found = []
        for item in payload:
            if not isinstance(item, dict) or not item.get('ItemId'):
                continue
            found.append({
                'id': str(item['ItemId']),
                'name': str(item.get('Name') or ''),
                'kind': str(item.get('CollectionType') or ''),
                'folders': [str(p) for p in (item.get('Locations') or []) if p],
            })
        return True, found, ''

    def refresh_library(self, library_id: str) -> Tuple[bool, str]:
        """Ask Jellyfin to scan one library for new and changed files.

        What "Scan library" does in Jellyfin's own dashboard: it looks for new
        and changed files and fills in what is missing. Nothing Jellyfin
        already has is replaced. Returns at once; the scan runs in Jellyfin.
        """
        result = self._post(f'/Items/{quote(str(library_id))}/Refresh', {
            'Recursive': 'true',
            'MetadataRefreshMode': 'Default',
            'ImageRefreshMode': 'Default',
            'ReplaceAllMetadata': 'false',
            'ReplaceAllImages': 'false',
        }, timeout=SESSIONS_TIMEOUT)
        if result.ok:
            return True, ''
        if result.status_code in (401, 403):
            return False, 'Jellyfin rejected the API key'
        if result.status_code == 404:
            return False, 'Jellyfin no longer has that library'
        return False, result.error or 'Could not reach Jellyfin'

    def check(self) -> CheckResult:
        if not self._base():
            return CheckResult(False, 'No address set')

        result = self._get('/System/Info', timeout=8)
        if not result.ok:
            if result.status_code in (401, 403):
                return CheckResult(False, 'The API key was rejected')
            return CheckResult(False, result.error or 'Could not reach Jellyfin')

        payload = result.json or {}
        version = payload.get('Version') if isinstance(payload, dict) else None
        server = (payload.get('ServerName') if isinstance(payload, dict) else None) or 'Jellyfin'
        if version:
            return CheckResult(
                True, f"Connected to {server} {version}",
                detail={'version': version, 'server_name': server},
            )
        return CheckResult(
            False,
            'Something answered, but it was not Jellyfin. Check the address.',
        )

    def sessions(self) -> Tuple[bool, List[Dict[str, Any]], str]:
        """Every session Jellyfin knows, raw: (ok, sessions, what went wrong).

        Includes the ones playing nothing; telling them apart is the caller's
        job, because "signed in, playing nothing" is still a device in use.
        """
        result = self._get('/Sessions', {'activeWithinSeconds': 960},
                           timeout=SESSIONS_TIMEOUT)
        if not result.ok:
            if result.status_code in (401, 403):
                return False, [], 'Jellyfin rejected the API key'
            return False, [], result.error or 'Could not reach Jellyfin'
        payload = result.json
        if not isinstance(payload, list):
            return False, [], 'Jellyfin answered, but not with a list of sessions'
        return True, [s for s in payload if isinstance(s, dict)], ''

    def item_path(self, item_id: str) -> str:
        """The file behind one item, as Jellyfin names it, or '' when it cannot say."""
        result = self._get('/Items', {'Ids': str(item_id), 'Fields': 'Path,MediaSources'},
                           timeout=SESSIONS_TIMEOUT)
        payload = result.json if result.ok else None
        items = payload.get('Items') if isinstance(payload, dict) else None
        if not isinstance(items, list) or not items or not isinstance(items[0], dict):
            return ''
        item = items[0]
        if item.get('Path'):
            return str(item['Path'])
        sources = item.get('MediaSources')
        if isinstance(sources, list) and sources and isinstance(sources[0], dict):
            return str(sources[0].get('Path') or '')
        return ''

    def episode_counts(self, series_id: str) -> Optional[Dict[int, int]]:
        """How many episodes of each season Jellyfin has files for, or None.

        `isMissing=false` leaves out the placeholder episodes Jellyfin lists
        for ones it knows of but has no file for.
        """
        result = self._get(f'/Shows/{quote(series_id)}/Episodes', {
            'isMissing': 'false', 'enableImages': 'false', 'enableUserData': 'false',
        }, timeout=SESSIONS_TIMEOUT)
        payload = result.json if result.ok else None
        items = payload.get('Items') if isinstance(payload, dict) else None
        if not isinstance(items, list):
            return None
        counts: Dict[int, int] = {}
        for item in items:
            if not isinstance(item, dict) or item.get('LocationType') == 'Virtual':
                continue
            season = item.get('ParentIndexNumber')
            if isinstance(season, int):
                counts[season] = counts.get(season, 0) + 1
        return counts

    def image(self, item_id: str, kind: str = 'Primary',
              width: int = 240) -> transport.BytesResult:
        """One of an item's images, scaled down by Jellyfin before it is sent."""
        query = urlencode({'fillWidth': width, 'quality': 85})
        url = f"{self._base()}/Items/{quote(item_id)}/Images/{quote(kind)}?{query}"
        return transport.fetch_bytes(url, service=self.id, headers=self._headers(), timeout=8.0,
                                     operation='GET /Items/*/Images',
                                     max_bytes=4 * 1024 * 1024)
