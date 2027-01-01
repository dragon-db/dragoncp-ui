#!/usr/bin/env python3
"""
qBittorrent.

The torrent client on the remote server. DragonCP reads it to know which
downloads still hold space, and removes a torrent only when an admin picked
it, read what would happen and entered their password. Since 2.4.4 its own
page in Integrations can also stop a torrent, start it, force it to start
and ask its trackers again.

Three rules live here rather than with the callers, so no caller can forget
them:

  * Signing in is never repeated with a password that was just refused.
    qBittorrent bans an address after a handful of wrong passwords, and a
    background check running every few minutes would reach that in an hour.
    A refused sign-in is remembered until the saved details change, or a
    person presses Test.
  * Every write is refused in test mode and never sent twice.
  * Whether a torrent is private is read from qBittorrent's own flag and
    nothing else. No answer means "not known", which callers treat as
    private.
"""

import hashlib
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlencode, urlparse

from env_flags import test_mode_enabled
from services.connectors import transport
from services.connectors.base import (
    CAP_COMMAND,
    CAP_QUERY,
    CheckResult,
    ConfigField,
    Connector,
)
from services.connectors.registry import register

logger = logging.getLogger(__name__)

READ_TIMEOUT = 20.0
#: The torrent list of a busy client is a few megabytes.
LIST_TIMEOUT = 45.0
WRITE_TIMEOUT = 45.0

#: How long a sign-in is reused before a new one is made.
SESSION_SECONDS = 20 * 60
#: How long a refused sign-in stands before the same details are tried again.
REFUSED_SECONDS = 6 * 60 * 60

#: Torrents in one remove call. qBittorrent takes them in one form field.
REMOVE_BATCH = 50

_lock = threading.Lock()
#: {identity: (cookies, signed in at)}
_sessions: Dict[str, Tuple[Dict[str, str], float]] = {}
#: {identity: (sentence, refused at)}
_refused: Dict[str, Tuple[str, float]] = {}


@dataclass(frozen=True)
class Answer:
    """One answer from qBittorrent: what it said, or what went wrong, in words."""

    ok: bool
    data: Any = None
    error: str = ''
    status: Optional[int] = None


def _reset_sessions() -> None:
    """Forget every sign-in. Tests only."""
    with _lock:
        _sessions.clear()
        _refused.clear()


@register
class QBittorrentConnector(Connector):
    id = 'qbittorrent'
    display_name = 'qBittorrent'
    description = ('Torrent client on the remote server. Shows which downloads still hold '
                   'space, and removes the ones you pick on Remote space.')
    capabilities = frozenset({CAP_QUERY, CAP_COMMAND})
    views = ('qbit_torrents',)

    config_fields = (
        ConfigField(
            'base_url', 'Address',
            'Where qBittorrent\'s web page is reachable from the DragonCP host.',
            kind='url', required=True, placeholder='https://example.host/qbittorrent',
        ),
        ConfigField(
            'username', 'User name',
            'The one you sign in to qBittorrent\'s web page with.',
            required=True,
        ),
        ConfigField(
            'password', 'Password',
            'Stored here and sent only to qBittorrent. A wrong one is tried once, '
            'not again: qBittorrent blocks an address after a few.',
            kind='password', secret=True, required=True,
        ),
    )

    settings_description = 'How DragonCP reaches it.'

    # -- settings ------------------------------------------------------------

    def _base(self) -> str:
        base = self.setting('base_url').rstrip('/')
        if base.endswith('/api/v2'):
            base = base[:-len('/api/v2')]
        return base

    def _identity(self) -> str:
        """The saved details as one value, so a change of any starts afresh."""
        text = '\n'.join((self._base(), self.setting('username'), self.secret('password')))
        return hashlib.sha256(text.encode('utf-8')).hexdigest()

    def _origin(self) -> str:
        parsed = urlparse(self._base())
        return f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ''

    def _headers(self) -> Dict[str, str]:
        # qBittorrent refuses a request whose Referer is another site's.
        return {'Referer': self._origin() or self._base(), 'Accept': 'application/json'}

    # -- signing in ----------------------------------------------------------

    def _sign_in(self, force: bool = False) -> Tuple[Optional[Dict[str, str]], str]:
        """(cookies, '') or (None, why). At most one attempt per call."""
        identity = self._identity()
        now = time.monotonic()
        with _lock:
            held = _sessions.get(identity)
            if held and not force and now - held[1] < SESSION_SECONDS:
                return held[0], ''
            refused = _refused.get(identity)
            if refused and not force and now - refused[1] < REFUSED_SECONDS:
                return None, refused[0]

        result = transport.send(
            'POST', f"{self._base()}/api/v2/auth/login",
            service=self.id,
            data={'username': self.setting('username'), 'password': self.secret('password')},
            headers=self._headers(), timeout=READ_TIMEOUT, max_retries=0,
            operation='POST /auth/login',
            judge=lambda answer: '' if _let_in(answer) else 'login_refused',
        )
        if result.ok and _let_in(result):
            with _lock:
                _sessions[identity] = (dict(result.cookies), time.monotonic())
                _refused.pop(identity, None)
            return dict(result.cookies), ''

        if result.ok or result.status_code == 401:
            why = 'qBittorrent rejected the user name or password'
        elif result.status_code == 403:
            why = ('qBittorrent is blocking this address after too many wrong passwords. '
                   'It lifts the block by itself, usually within an hour')
        else:
            # Not reachable is not a refusal: the next call may try again.
            return None, result.error or 'Could not reach qBittorrent'
        with _lock:
            _sessions.pop(identity, None)
            _refused[identity] = (why, time.monotonic())
        return None, why

    def _forget_session(self) -> None:
        with _lock:
            _sessions.pop(self._identity(), None)

    # -- talking to qBittorrent ----------------------------------------------

    def _call(self, method: str, path: str, *, params: Optional[Dict[str, Any]] = None,
              data: Optional[Dict[str, Any]] = None, timeout: float = READ_TIMEOUT,
              force_sign_in: bool = False) -> Answer:
        if not self._base():
            return Answer(False, error='No address set')
        cookies, why = self._sign_in(force=force_sign_in)
        if cookies is None:
            return Answer(False, error=why)
        url = f"{self._base()}/api/v2{path}"
        if params:
            clean = {k: v for k, v in params.items() if v not in (None, '')}
            if clean:
                url = f"{url}?{urlencode(clean)}"
        operation = transport.operation(method, path)
        result = self._send(method, url, data, cookies, timeout, operation)
        if result.status_code in (401, 403) and not force_sign_in:
            # The sign-in ran out on qBittorrent's side. One new one, then the
            # same request once more.
            self._forget_session()
            cookies, why = self._sign_in()
            if cookies is None:
                return Answer(False, error=why, status=result.status_code)
            result = self._send(method, url, data, cookies, timeout, operation)
        if not result.ok:
            if result.status_code in (401, 403):
                return Answer(False, error='qBittorrent did not accept the sign-in',
                              status=result.status_code)
            return Answer(False, error=result.error or 'Could not reach qBittorrent',
                          status=result.status_code)
        parsed = result.json
        return Answer(True, data=parsed if parsed is not None else (result.body or '').strip(),
                      status=result.status_code)

    def _send(self, method: str, url: str, data: Optional[Dict[str, Any]],
              cookies: Dict[str, str], timeout: float,
              operation: str = '') -> transport.TransportResult:
        return transport.send(method, url, service=self.id, data=data, headers=self._headers(),
                              cookies=cookies, timeout=timeout, max_retries=0,
                              operation=operation)

    def check(self) -> CheckResult:
        if not self._base():
            return CheckResult(False, 'No address set')
        # A person pressed Test: try the saved details even if they were
        # refused earlier, since fixing them is the usual reason to press it.
        answer = self._call('GET', '/app/version', force_sign_in=True)
        if not answer.ok:
            return CheckResult(False, answer.error)
        version = str(answer.data or '').strip()
        if not version or len(version) > 40 or '<' in version:
            return CheckResult(False, 'Something answered, but it was not qBittorrent. '
                                      'Check the address.')
        return CheckResult(True, f"Connected to qBittorrent {version}",
                           detail={'version': version})

    # -- reads ---------------------------------------------------------------

    def version(self) -> Answer:
        return self._call('GET', '/app/version')

    def torrents(self, hashes: Iterable[str] = ()) -> Answer:
        """Every torrent, or only the ones named. A list of rows on success."""
        wanted = '|'.join(h for h in hashes if h)
        answer = self._call('GET', '/torrents/info', params={'hashes': wanted},
                            timeout=LIST_TIMEOUT)
        if answer.ok and not isinstance(answer.data, list):
            return Answer(False, error='qBittorrent answered in a form DragonCP does not know')
        return answer

    def files(self, torrent_hash: str) -> Answer:
        """The files of one torrent, each with its path inside the torrent."""
        answer = self._call('GET', '/torrents/files', params={'hash': torrent_hash})
        if answer.ok and not isinstance(answer.data, list):
            return Answer(False, error='qBittorrent listed no files for it')
        return answer

    def properties(self, torrent_hash: str) -> Answer:
        return self._call('GET', '/torrents/properties', params={'hash': torrent_hash})

    def trackers(self, torrent_hash: str) -> Answer:
        answer = self._call('GET', '/torrents/trackers', params={'hash': torrent_hash})
        if answer.ok and not isinstance(answer.data, list):
            return Answer(False, error='qBittorrent listed no trackers for it')
        return answer

    def preferences(self) -> Answer:
        answer = self._call('GET', '/app/preferences')
        if answer.ok and not isinstance(answer.data, dict):
            return Answer(False, error='qBittorrent answered in a form DragonCP does not know')
        return answer

    def categories(self) -> Answer:
        answer = self._call('GET', '/torrents/categories')
        if answer.ok and not isinstance(answer.data, dict):
            return Answer(True, data={})
        return answer

    def transfer_info(self) -> Answer:
        return self._call('GET', '/transfer/info')

    def is_private(self, torrent_hash: str, row: Optional[Dict[str, Any]] = None
                   ) -> Optional[bool]:
        """Whether a torrent is from a private tracker. None when not known.

        qBittorrent 5 says so on the torrent's own row. Older ones say it on
        the torrent's properties, and before that only through its tracker
        list: a private torrent has DHT, PeX and LSD switched off with a note
        saying why. Anything short of a clear answer is None.
        """
        flag = private_flag(row)
        if flag is not None:
            return flag
        properties = self.properties(torrent_hash)
        if properties.ok:
            flag = private_flag(properties.data)
            if flag is not None:
                return flag
        trackers = self.trackers(torrent_hash)
        if not trackers.ok:
            return None
        return private_from_trackers(trackers.data)

    # -- the writes ----------------------------------------------------------

    def _write(self, what: str, path: str, hashes: Iterable[str],
               **fields: Any) -> Tuple[bool, str]:
        """One change to the torrents named. (sent, words). Never retried.

        Refused in test mode. qBittorrent answers 200 whether or not it knew
        the torrent, so a caller that needs to be sure reads again.
        """
        wanted: List[str] = [h for h in hashes if h]
        if not wanted:
            return False, 'No torrent was named'
        if test_mode_enabled():
            logger.info(f"TEST_MODE: did not {what} {len(wanted)} torrent(s) in qBittorrent")
            return False, 'Test mode: qBittorrent was not changed'
        for start in range(0, len(wanted), REMOVE_BATCH):
            chunk = wanted[start:start + REMOVE_BATCH]
            answer = self._call('POST', path, timeout=WRITE_TIMEOUT,
                                data=dict({'hashes': '|'.join(chunk)}, **fields))
            if not answer.ok:
                return False, answer.error or 'qBittorrent refused it'
        return True, 'qBittorrent accepted it'

    def stop(self, hashes: Iterable[str]) -> Tuple[bool, str]:
        """Stop torrents: no more downloading, no more seeding."""
        return self._write('stop', '/torrents/stop', hashes)

    def start(self, hashes: Iterable[str]) -> Tuple[bool, str]:
        """Start stopped torrents, within qBittorrent's own queue limits.

        The force switch is turned off first, so a torrent that was forced
        goes back under those limits whatever this version does on a start.
        """
        wanted = [h for h in hashes if h]
        done, words = self._write('unforce', '/torrents/setForceStart', wanted, value='false')
        if not done:
            return done, words
        return self._write('start', '/torrents/start', wanted)

    def force_start(self, hashes: Iterable[str]) -> Tuple[bool, str]:
        """Start torrents whatever the queue and seeding limits say."""
        return self._write('force start', '/torrents/setForceStart', hashes, value='true')

    def reannounce(self, hashes: Iterable[str]) -> Tuple[bool, str]:
        """Ask each torrent's trackers again now."""
        return self._write('reannounce', '/torrents/reannounce', hashes)

    def remove(self, hashes: Iterable[str], delete_files: bool = True) -> Tuple[bool, str]:
        """Remove torrents, with their data. Returns (sent, words).

        Refused in test mode. Never retried: qBittorrent answers 200 whether
        or not it knew the torrent, so the caller confirms by reading again.
        """
        wanted: List[str] = [h for h in hashes if h]
        if not wanted:
            return False, 'Nothing to remove'
        if test_mode_enabled():
            logger.info(f"TEST_MODE: did not remove {len(wanted)} torrent(s) from qBittorrent")
            return False, 'Test mode: qBittorrent was not changed'
        for start in range(0, len(wanted), REMOVE_BATCH):
            chunk = wanted[start:start + REMOVE_BATCH]
            answer = self._call('POST', '/torrents/delete', timeout=WRITE_TIMEOUT, data={
                'hashes': '|'.join(chunk),
                'deleteFiles': 'true' if delete_files else 'false',
            })
            if not answer.ok:
                return False, answer.error or 'qBittorrent refused it'
        return True, 'qBittorrent accepted it'


def _let_in(answer: Any) -> bool:
    """A refused sign-in is a 200 too: it says "Fails." and sets no cookie."""
    return bool(answer.cookies) and (answer.body or '').strip().lower() != 'fails.'


def private_flag(row: Any) -> Optional[bool]:
    """The private flag on a torrent's row or properties, under any of its names."""
    if not isinstance(row, dict):
        return None
    for name in ('private', 'isPrivate', 'is_private'):
        value = row.get(name)
        if isinstance(value, bool):
            return value
    return None


def private_from_trackers(rows: Any) -> Optional[bool]:
    """Private or not, from a torrent's tracker list. None when it does not say.

    The list always starts with DHT, PeX and LSD. On a private torrent all
    three are off and carry a note; on a public one at least one is in use.
    All three off without a note is a client with them switched off for
    everything, which says nothing about this torrent. So does a row whose
    status cannot be read: it is never taken as "in use".
    """
    special = [row for row in rows or []
               if isinstance(row, dict) and str(row.get('url') or '').startswith('** [')]
    if not special:
        return None
    states = [_status(row) for row in special]
    if any(state < 0 for state in states):
        return None
    if any(state > 0 for state in states):
        return False
    if all(str(row.get('msg') or '').strip() for row in special):
        return True
    return None


def _status(row: Dict[str, Any]) -> int:
    try:
        return int(row.get('status'))
    except (TypeError, ValueError):
        return -1
