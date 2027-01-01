#!/usr/bin/env python3
"""
What Sonarr and Radarr have in common.

Both are the same application with a different noun, down to the API shape:
`/api/v3/system/status` behind an `X-Api-Key` header. Writing the connection
handling twice would be the exact duplication this whole layer exists to
remove, so it is written once here and each adapter says only what differs.

It also answers the sync engine's question "is anything for this season still
downloading?" (`InFlight`, `classify_row`). Which downloads count is decided
here; how long to wait is decided by the engine.
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from env_flags import test_mode_enabled
from services.connectors import transport
from services.connectors.base import (
    CAP_QUERY,
    CheckResult,
    ConfigField,
    Connector,
)

logger = logging.getLogger(__name__)

#: Queue states that mean something is genuinely still on its way.
#:
#: `imported` is deliberately absent, and it is the load-bearing omission. A
#: torrent client keeps seeding long after the file has been filed, and the
#: queue row stays for the whole of it — so "the queue is empty" would make
#: every season sync wait out a seed ratio.
BLOCKING_STATES = frozenset({
    'downloading', 'importpending', 'importing', 'importblocked', 'failedpending',
})

#: A state this version has never heard of does **not** hold a sync.
#:
#: The two failure modes are not symmetrical. Blocking on an unrecognised state
#: stalls syncs indefinitely with no symptom; not blocking starts a sync early,
#: and the auto-scanner finds what that sync missed. An early sync beats a silent
#: stop.
UNKNOWN_STATE_BLOCKS = False


@dataclass(frozen=True)
class InFlight:
    """Whether anything is still on its way for one title.

    `known` is the field that matters. False means no usable answer was had —
    unconfigured, unreachable, rejected, nonsense response — and every caller
    must then behave exactly as it did before this feature existed. A sync must
    never fail, or stall, because a status check failed.
    """

    known: bool
    blocking: int = 0
    total: int = 0
    stalled: int = 0
    #: Operator-facing, already plain English.
    reason: str = ''
    #: How long the slowest download still holding the sync expects to take,
    #: from the service's own "time left". None when it gave no estimate.
    eta_seconds: Optional[int] = None
    detail: Tuple[str, ...] = field(default_factory=tuple)
    #: Downloads that will not finish on their own — stalled, failed, or
    #: blocked from importing. Counted so the sync can say it went without
    #: them; they never hold a season (decided 2026-10-02).
    stuck: int = 0
    stuck_detail: Tuple[str, ...] = field(default_factory=tuple)

    @property
    def clear(self) -> bool:
        """A definite "nothing is coming, go now"."""
        return self.known and self.blocking == 0

    def as_dict(self) -> Dict[str, Any]:
        return {
            'known': self.known, 'blocking': self.blocking, 'total': self.total,
            'stalled': self.stalled, 'reason': self.reason,
            'eta_seconds': self.eta_seconds, 'detail': list(self.detail),
            'stuck': self.stuck, 'stuck_detail': list(self.stuck_detail),
        }


UNKNOWN = InFlight(known=False, reason='No usable answer from the service')

#: The only verbs this connector is ever allowed to use.
#:
#: Sonarr and Radarr are read *from*, never written to. DragonCP has no reason
#: to add a series, trigger a search or delete a file on the other side — it
#: syncs what has already been imported. Holding an API key that could do those
#: things and simply never calling them is a property of today's code; this is
#: the same property written down where it cannot be lost in a later edit.
#:
#: The one exception is `command()`, and it is narrow on purpose: an adapter
#: names the commands it may send (`allowed_commands`), and nothing else ever
#: leaves as a write.
#:
#: 2.4.0 adds a second, just as narrow: `write()`, for the remote cleanup an
#: admin reviews and confirms with their password. An adapter lists the exact
#: verb and path shapes it may send (`allowed_writes`); everything else is
#: still refused, and all of it is refused in test mode.
READ_ONLY_METHODS = frozenset({'GET', 'HEAD'})


class ArrConnector(Connector):
    """Shared base for Sonarr and Radarr."""

    capabilities = frozenset({CAP_QUERY})

    config_fields = (
        ConfigField(
            'base_url', 'Address',
            'Where this service is reachable from the DragonCP host.',
            kind='url', required=True, placeholder='http://localhost:8989',
            group='connection',
        ),
        ConfigField(
            'api_key', 'API key',
            'Settings → General → Security → API Key in the service itself.',
            kind='password', secret=True, required=True, group='connection',
        ),
        # -- the scheduled auto-scanner --------------------------------------
        # These live on the connector rather than in app settings because they
        # describe this link: two services can be scanned on different
        # schedules, and one can be switched on while the other is not.
        ConfigField(
            'auto_scanner_enabled', 'Scheduled auto-scanner',
            'Every few minutes, ask this service what it imported — new episodes, '
            'new titles, upgrades — and find anything nothing has synced: a webhook '
            'that never arrived, or a sync that was skipped or cancelled. Also '
            'finds missing episodes of seasons this disk already keeps. Off by '
            'default.',
            kind='boolean', group='scanner',
        ),
        ConfigField(
            'auto_scanner_mode', 'When it finds something',
            'Alert only: say so in Notifications and on Discord, and copy nothing — '
            'sync it by hand from Explore when it is ready. Sync it: start the sync, '
            'through the same pipeline and safety checks as a webhook.',
            kind='choice', choices=(('alert', 'Alert only'), ('sync', 'Sync it')),
            default='alert', group='scanner', depends_on='auto_scanner_enabled',
        ),
        ConfigField(
            'auto_scanner_interval_minutes', 'Scan every (minutes)',
            'How often it asks: 60 is once an hour. Between 5 and 360; 15 when '
            'empty. Each scan is a few read-only requests to the service.',
            kind='number', placeholder='15', group='scanner',
            depends_on='auto_scanner_enabled',
        ),
        ConfigField(
            'auto_scanner_lookback_days', 'Look back (days)',
            'Alert only: how much of the import history every scan reads, so a '
            'sync skipped or cancelled within this many days is still found. '
            'Between 1 and 30; 7 when empty. Sync it reads only what arrived '
            'since its last scan.',
            kind='number', placeholder='7', group='scanner',
            depends_on='auto_scanner_enabled',
        ),
    )

    # The tab and the card keep the name Connection; the first group is named
    # for what it holds so the two headings do not repeat each other.
    config_groups = (
        ('connection', 'Address and key', 'Where DragonCP reaches it.'),
        ('scanner', 'Auto-scanner', 'Finds imports nothing has synced.'),
    )

    settings_description = 'How DragonCP reaches it, and what it does on its own.'

    # -- reading those back ------------------------------------------------

    def auto_scanner_enabled(self) -> bool:
        """Whether the scheduled auto-scanner runs for this service.

        One switch: on means scan and sync, and off until someone turns it on
        (decided 2026-10-02). The earlier missed-import check's two switches
        never shipped in a release, so nothing is read from them: a scanner
        that ran while its switch showed off would be worse than one that
        waits to be turned on.
        """
        return _truthy(self.setting('auto_scanner_enabled'))

    def auto_scanner_mode(self) -> str:
        """'alert' or 'sync'. Anything but an explicit 'sync' is Alert only.

        Alert only is the default (decided 2026-10-19): a download that is not
        ready to sync is stopped by hand, and a scanner that synced it anyway
        would undo that.
        """
        return 'sync' if (self.setting('auto_scanner_mode') or '').strip() == 'sync' \
            else 'alert'

    def auto_scanner_interval_minutes(self) -> int:
        raw = self.setting('auto_scanner_interval_minutes') or 15
        try:
            value = int(str(raw).strip())
        except (TypeError, ValueError):
            return 15
        return max(5, min(360, value))

    def auto_scanner_lookback_days(self) -> int:
        raw = self.setting('auto_scanner_lookback_days') or 7
        try:
            value = int(str(raw).strip())
        except (TypeError, ValueError):
            return 7
        return max(1, min(30, value))

    def season_folder(self, series_id: Any, season_number: int) -> Optional[str]:
        """What this season's folder is actually called on the remote server.

        Read from a file the service holds for the season ("Season 01/…"), so a
        library whose folders are named "Season 1" or "Specials" is copied from
        the folder that exists rather than one rebuilt by convention. None when
        the service holds no file for the season or cannot be asked.
        """
        ok, files = self._get('/api/v3/episodefile', {'seriesId': series_id}, timeout=20.0)
        if not ok or not isinstance(files, list):
            return None
        for item in files:
            if not isinstance(item, dict) or item.get('seasonNumber') != season_number:
                continue
            relative = str(item.get('relativePath') or '').replace('\\', '/')
            if '/' in relative:
                return relative.split('/', 1)[0]
        return None

    #: Overridden per service only if the path ever diverges.
    status_path = '/api/v3/system/status'

    #: The queue parameter that names one title. Radarr's is **singular**;
    #: the plural form is accepted, silently ignored, and answers 200 with the
    #: entire queue — which would have blocked every film whenever anything at
    #: all was downloading. Verified against the live services, not the docs.
    queue_filter_param = ''

    def base_url(self) -> str:
        return self.setting('base_url').rstrip('/')

    def api_key(self) -> str:
        return self.secret('api_key')

    def check_service(self) -> CheckResult:
        """
        Whether the service itself answers, and nothing else.

        `check` is what the Test button runs, and an adapter may add to it
        (Sonarr also tests its TMDB key). A sync asking "is Sonarr up?" must not
        be told no because some other service was slow.
        """
        return ArrConnector.check(self)

    def check(self) -> CheckResult:
        base = self.base_url()
        if not base:
            return CheckResult(False, 'No address set')

        result = transport.send(
            'GET', f"{base}{self.status_path}",
            service=self.id, headers={'X-Api-Key': self.api_key()},
            timeout=8, operation=transport.operation('GET', self.status_path),
            judge=_not_the_service,
        )

        if not result.ok:
            if result.status_code in (401, 403):
                return CheckResult(False, 'The API key was rejected')
            return CheckResult(False, result.error or 'Could not reach the service')

        payload = result.json or {}
        version = payload.get('version')
        name = payload.get('appName') or self.display_name
        if version:
            return CheckResult(
                True, f"Connected to {name} {version}",
                detail={'version': version, 'app_name': name},
            )
        # A 200 with a body that is not the status document usually means a
        # reverse proxy or a login page answered instead of the service.
        return CheckResult(
            False,
            'Something answered, but it was not this service. Check the address.',
        )

    # -- asking questions ----------------------------------------------------

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None,
             timeout: float = 12.0) -> Tuple[bool, Any]:
        """One read. Returns (usable, parsed). Never raises, never blocks long."""
        return self._request('GET', path, params, timeout)

    def _request(self, method: str, path: str,
                 params: Optional[Dict[str, Any]] = None,
                 timeout: float = 12.0) -> Tuple[bool, Any]:
        """One call to the service, refused unless it only reads.

        Two separate refusals, and they mean different things:

          * a verb outside `READ_ONLY_METHODS` is refused **always**. What may
            change something goes through `command` or `write`, which carry
            their own short lists.
          * in test mode the refusal is stated in the log, because test mode is
            precisely when someone is exercising paths they are not sure about,
            with a real API key that would really work.

        Refusal returns the same `(False, None)` an unreachable service returns,
        so a caller cannot accidentally treat it as an answer.
        """
        verb = (method or '').upper()
        if verb not in READ_ONLY_METHODS:
            if test_mode_enabled():
                logger.info(f"TEST_MODE: refused {verb} {path} to {self.display_name} "
                      f"— these connectors are read-only", extra={'service': self.id})
            else:
                logger.warning(f"Refused {verb} {path} to {self.display_name} "
                      f"— these connectors are read-only", extra={'service': self.id})
            return False, None

        base = self.base_url()
        if not base or not self.api_key():
            return False, None
        query = ''
        if params:
            from urllib.parse import urlencode

            # A list becomes the parameter repeated, which is how both services
            # read several values for one filter.
            query = '?' + urlencode({k: v for k, v in params.items()
                                     if v not in (None, '', [])}, doseq=True)
        result = transport.send(
            verb, f"{base}{path}{query}",
            service=self.id, headers={'X-Api-Key': self.api_key()}, timeout=timeout,
            operation=transport.operation(verb, path), judge=_not_the_service,
        )
        if not result.ok:
            return False, None
        parsed = result.json
        # A 200 carrying something that is not JSON is a reverse proxy or a
        # login page answering in the service's place. Not an answer.
        if parsed is None:
            return False, None
        return True, parsed

    #: The commands this service may be asked to run. Empty: it is only read.
    allowed_commands: frozenset = frozenset()

    def command(self, name: str, body: Optional[Dict[str, Any]] = None
                ) -> Tuple[bool, Optional[Dict[str, Any]], str]:
        """Ask the service to run one allowed command. Returns (sent, answer, words).

        Refused, with the reason in words, when the command is not allowed,
        in test mode, or when the service is not set up. Never retried: a
        command sent twice is queued twice.
        """
        if name not in self.allowed_commands:
            logger.warning(f"Refused command {name} to {self.display_name} "
                  f"— not one DragonCP may send", extra={'service': self.id})
            return False, None, f"DragonCP never asks {self.display_name} to run {name}"
        if test_mode_enabled():
            logger.info(f"TEST_MODE: did not send {name} to {self.display_name}", extra={'service': self.id})
            return False, None, f"Test mode: {self.display_name} was not asked"
        base = self.base_url()
        if not base or not self.api_key():
            return False, None, f"{self.display_name} is not set up"
        payload = dict(body or {})
        payload['name'] = name
        result = transport.send(
            'POST', f"{base}/api/v3/command", service=self.id, json=payload,
            headers={'X-Api-Key': self.api_key()}, timeout=15.0, max_retries=0,
            operation=f'POST /api/v3/command/{name}',
        )
        if not result.ok:
            return False, None, result.error or f"{self.display_name} refused it"
        answer = result.json if isinstance(result.json, dict) else {}
        return True, answer, f"{self.display_name} accepted it"

    #: The writes this service may be sent, as (verb, path pattern). Empty:
    #: none. A pattern is matched against the whole path.
    allowed_writes: Tuple[Tuple[str, str], ...] = ()

    def write(self, method: str, path: str, body: Any = None,
              timeout: float = 60.0) -> Tuple[bool, Any, str]:
        """Send one allowed write. Returns (done, answer, words).

        Refused, with the reason in words, when the verb and path are not on
        this adapter's list, in test mode, or when the service is not set up.
        Never retried: a delete sent twice is two deletes.
        """
        verb = (method or '').upper()
        if not any(verb == allowed and re.fullmatch(pattern, path or '')
                   for allowed, pattern in self.allowed_writes):
            logger.warning(f"Refused {verb} {path} to {self.display_name} "
                  f"— not a change DragonCP may make", extra={'service': self.id})
            return False, None, f"DragonCP never sends that change to {self.display_name}"
        if test_mode_enabled():
            logger.info(f"TEST_MODE: did not send {verb} {path} to {self.display_name}", extra={'service': self.id})
            return False, None, f"Test mode: {self.display_name} was not changed"
        base = self.base_url()
        if not base or not self.api_key():
            return False, None, f"{self.display_name} is not set up"
        result = transport.send(
            verb, f"{base}{path}", service=self.id, json=body,
            headers={'X-Api-Key': self.api_key()}, timeout=timeout, max_retries=0,
            operation=transport.operation(verb, path),
        )
        if not result.ok:
            return False, None, result.error or f"{self.display_name} refused it"
        return True, result.json, f"{self.display_name} accepted it"

    def recycle_bin(self) -> Optional[str]:
        """The recycle bin folder this service is set to use: '' when off.

        None when it could not be asked. While a bin is set, a delete only
        moves the file into it on the same disk and frees nothing.
        """
        ok, config = self._get('/api/v3/config/mediamanagement', timeout=10.0)
        if not ok or not isinstance(config, dict):
            return None
        return str(config.get('recycleBin') or '').strip()

    def web_url(self, row: Optional[Dict[str, Any]]) -> str:
        """Where a person opens this title in the service's own interface.

        '' when the address DragonCP uses is one only this machine can reach.
        """
        base = self.base_url()
        host = (urlparse(base).hostname or '').lower()
        if not base or not row or host in ('', 'localhost', '127.0.0.1', '::1'):
            return ''
        return self._web_path(base, row)

    def _web_path(self, base: str, row: Dict[str, Any]) -> str:
        return ''

    def command_status(self, command_id: Any) -> Optional[str]:
        """'queued', 'started', 'completed', 'failed'…, or None when unknown."""
        if command_id in (None, ''):
            return None
        ok, row = self._get(f"/api/v3/command/{command_id}", timeout=10.0)
        if not ok or not isinstance(row, dict):
            return None
        return str(row.get('status') or '').lower() or None

    def queue_rows(self, item_id: Any) -> Tuple[bool, List[Dict[str, Any]]]:
        """The queue rows this service attributes to one title."""
        if not self.queue_filter_param or item_id in (None, ''):
            return False, []
        ok, rows = self._get('/api/v3/queue/details',
                             {self.queue_filter_param: item_id})
        if not ok or not isinstance(rows, list):
            return False, []
        return True, [r for r in rows if isinstance(r, dict)]

    def _row_id(self, row: Dict[str, Any]) -> Any:
        """The title id a queue row belongs to, or None if it names none."""
        raise NotImplementedError

    @staticmethod
    def _is_stalled(row: Dict[str, Any]) -> bool:
        """A row that reads as active but is not moving.

        Seen live: a film sitting at 0% with "The download is stalled with no
        connections". Holding a sync for that burns the whole window for
        nothing, and the auto-scanner finds the file if it ever lands.

        0% alone is no sign: every download starts there. When it really does
        not move, the longest wait ends the hold.
        """
        message = (row.get('errorMessage') or '').lower()
        return 'stalled' in message or 'no connections' in message

    @staticmethod
    def _already_filed(row: Dict[str, Any]) -> bool:
        """The queue still lists it, but the library already has the file.

        Seen live: a row six days old, still `importPending`, whose episode
        reported `episodeHasFile` true. Trusting the queue alone would have
        held that season for ever.

        Not while it is still downloading: then the file in the library is the
        old one, and this row is its upgrade on the way.
        """
        state = (row.get('trackedDownloadState') or '').lower()
        return bool(row.get('episodeHasFile')) and state != 'downloading'

    def classify_row(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """What one queue row means, and whether it holds a sync.

        The single place that judgement is made. The gate and the queue view
        both call it, so the screen an operator reads and the decision the
        scheduler takes can never disagree — which they would, silently, if each
        grew its own copy of these rules.
        """
        state = (row.get('trackedDownloadState') or '').lower()

        if state not in BLOCKING_STATES:
            if state == 'imported':
                return {'verdict': 'imported', 'holds': False,
                        'why': 'Filed. The row stays while the client seeds'}
            if not state:
                return {'verdict': 'unknown', 'holds': False,
                        'why': 'No state reported'}
            return {'verdict': 'unrecognised', 'holds': UNKNOWN_STATE_BLOCKS,
                    'why': f"State '{state}' is not one this version knows"}

        if self._already_filed(row):
            return {'verdict': 'stale', 'holds': False,
                    'why': 'The library already has the file; this row is stale'}

        if self._is_stalled(row):
            return {'verdict': 'stalled', 'holds': False,
                    'why': (row.get('errorMessage')
                            or 'Downloading, but nothing is moving')}

        # Stuck does not block (decided 2026-10-02). A download blocked from
        # importing, or failed and waiting on a retry decision, will not finish
        # on its own — holding the whole season for it means the season never
        # syncs. The sync goes without it and says so; the episode arrives later
        # through its own webhook or the auto-scanner.
        if state == 'importblocked':
            return {'verdict': 'blocked', 'holds': False,
                    'why': (_first_status_message(row)
                            or 'Import is blocked and needs a person')}
        if state == 'failedpending':
            return {'verdict': 'failed', 'holds': False,
                    'why': 'Failed, waiting on a retry decision'}

        return {'verdict': state, 'holds': True, 'why': f'Still {state}'}

    #: Verdicts that mean "this will not finish by itself".
    STUCK_VERDICTS = frozenset({'stalled', 'blocked', 'failed'})

    def _assess(self, rows: List[Dict[str, Any]], label: str) -> InFlight:
        """Turn queue rows into a hold-or-go answer."""
        blocking, stalled, detail, etas = 0, 0, [], []
        stuck, stuck_detail = 0, []
        for row in rows:
            title = row.get('title') or 'an item'
            verdict = self.classify_row(row)

            if verdict['verdict'] == 'stalled':
                stalled += 1
            if verdict['verdict'] in self.STUCK_VERDICTS:
                stuck += 1
                stuck_detail.append(f"{title}: {verdict['why']}")
            if not verdict['holds']:
                if verdict['verdict'] not in ('imported',) + tuple(self.STUCK_VERDICTS):
                    detail.append(f"{title}: {verdict['why']}")
                continue

            blocking += 1
            eta = _seconds_left(row)
            if eta is not None:
                etas.append(eta)
            left = _describe_progress(row)
            detail.append(f"{title}: {verdict['why']}{left}")

        if blocking:
            reason = f"{blocking} still arriving for {label}"
            if stuck:
                reason += f" ({stuck} stuck, not waited for)"
        elif stuck:
            reason = f"nothing moving for {label} — {stuck} stuck"
        else:
            reason = f"nothing in flight for {label}"

        return InFlight(
            known=True, blocking=blocking, total=len(rows), stalled=stalled,
            reason=reason, detail=tuple(detail[:8]),
            eta_seconds=max(etas) if etas else None,
            stuck=stuck, stuck_detail=tuple(stuck_detail[:8]),
        )

    def imports_since(self, since_iso: str) -> Tuple[bool, List[Dict[str, Any]]]:
        """What this service says it imported since a moment.

        The auto-scanner's main source. A webhook that never arrived leaves no
        trace anywhere in this application, so the only way to notice is to ask
        the service what it did rather than to re-read our own record of being
        told. Event type 3 is "imported from the download folder" in both
        Sonarr and Radarr — new files and upgrades alike. Sonarr is asked to
        include each episode, which is what carries its season number.
        """
        ok, rows = self._get('/api/v3/history/since',
                             {'date': since_iso, 'eventType': 3,
                              'includeEpisode': 'true'}, timeout=25.0)
        if not ok or not isinstance(rows, list):
            return False, []
        return True, [r for r in rows if isinstance(r, dict)]

    def library(self) -> Tuple[bool, List[Dict[str, Any]]]:
        """Everything the service holds. Used to refresh the title index."""
        ok, rows = self._get(self.library_path, timeout=30.0)
        if not ok or not isinstance(rows, list):
            return False, []
        return True, [r for r in rows if isinstance(r, dict)]

    #: Where the full catalogue lives, and which external id anchors a row.
    library_path = ''
    external_id_field = ''

    #: What the history and queue screens ask to have folded into each row, so
    #: a row can say "Example Show 1x08 Episode Title" rather than only the
    #: release name. Each service names its own.
    history_include: Dict[str, str] = {}
    queue_include: Dict[str, str] = {}

    #: The service's own numbers for the kinds of event the History tab filters
    #: by. The two services number them differently past "failed", which is why
    #: each adapter carries its own table.
    history_event_types: Dict[str, int] = {}

    def history(self, page: int = 1, page_size: int = 50,
                event_type: Optional[int] = None) -> Tuple[bool, Dict[str, Any]]:
        """A page of what the service has done.

        Paged on the service's side — the history of a busy library is far too
        long to pull whole, and unlike the queue there is no filter that makes
        one page enough.
        """
        params: Dict[str, Any] = {
            'page': max(1, int(page or 1)),
            'pageSize': max(1, min(200, int(page_size or 50))),
            'sortKey': 'date',
            'sortDirection': 'descending',
        }
        params.update(self.history_include)
        if event_type is not None:
            params['eventType'] = event_type
        ok, payload = self._get('/api/v3/history', params, timeout=20.0)
        if not ok or not isinstance(payload, dict):
            return False, {}
        return True, payload

    def queue_all(self) -> Tuple[bool, List[Dict[str, Any]]]:
        """Every row in the service's queue, unfiltered.

        The view wants the whole thing — including the rows the service cannot
        attribute to any title, which are invisible in its own interface until
        you go looking and are exactly the kind that sit there for weeks.

        Only this read asks for the title and episode to be included. The
        Ready check's own read (`queue_rows`) is left exactly as it was: it
        needs nothing but the state of each row.
        """
        ok, rows = self._get('/api/v3/queue/details', dict(self.queue_include) or None,
                             timeout=20.0)
        if not ok or not isinstance(rows, list):
            return False, []
        return True, [r for r in rows if isinstance(r, dict)]

    def item(self, service_item_id: Any) -> Tuple[bool, Optional[Dict[str, Any]]]:
        """One title by the service's own id: a series, or a film with its file.

        A refusal and an unknown id look the same from here — (False, None) —
        so a caller holding a cached id falls back to finding the title by its
        external id before deciding the service is down.
        """
        if service_item_id in (None, '') or not self.library_path:
            return False, None
        ok, row = self._get(f"{self.library_path}/{service_item_id}", timeout=15.0)
        if not ok or not isinstance(row, dict):
            return False, None
        return True, row


def _not_the_service(answer: Any) -> str:
    """A good answer that is no JSON comes from a proxy or a login page."""
    return 'unknown_answer' if answer.json is None else ''


def _truthy(value: Any) -> bool:
    """Connector settings are stored as text; booleans have to be read back."""
    return str(value or '').strip().lower() in ('1', 'true', 'yes', 'on')


def _parse_timeleft(value: Any) -> Optional[int]:
    """Seconds from the service's "time left": "00:12:34" or "1.02:03:04"."""
    if value in (None, ''):
        return None
    text = str(value).strip()
    days = 0
    if '.' in text.split(':')[0]:
        day_part, text = text.split('.', 1)
        try:
            days = int(day_part)
        except ValueError:
            return None
    parts = text.split(':')
    if len(parts) != 3:
        return None
    try:
        hours, minutes = int(parts[0]), int(parts[1])
        seconds = int(float(parts[2]))
    except ValueError:
        return None
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def seconds_left(row: Dict[str, Any]) -> Optional[int]:
    """How long one queue row expects to take, in seconds, or None.

    The Queue tab's "12 min left". The same reading the Ready check uses to
    decide when to ask again, so the two cannot disagree about it.
    """
    return _seconds_left(row)


def _seconds_left(row: Dict[str, Any]) -> Optional[int]:
    """How long one download expects to take, or None if it does not say.

    "Time left" first, because it is the download client's own figure; the
    estimated completion time second, because it is the same figure dated.
    """
    left = _parse_timeleft(row.get('timeleft'))
    if left is not None:
        return max(0, left)
    eta = row.get('estimatedCompletionTime')
    if eta:
        from datetime import datetime, timezone
        try:
            moment = datetime.fromisoformat(str(eta).replace('Z', '+00:00'))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            return max(0, int((moment - datetime.now(timezone.utc)).total_seconds()))
        except (TypeError, ValueError):
            return None
    return None


def _describe_progress(row: Dict[str, Any]) -> str:
    """ " — 42%, about 3 min left" for one download, or nothing."""
    size, left = row.get('size') or 0, row.get('sizeleft') or 0
    bits = []
    if size:
        bits.append(f"{round(100 * (1 - left / size))}%")
    seconds = _seconds_left(row)
    if seconds is not None:
        if seconds < 90:
            bits.append(f"about {seconds} s left")
        else:
            bits.append(f"about {round(seconds / 60)} min left")
    return f" — {', '.join(bits)}" if bits else ''


def first_status_message(row: Dict[str, Any]) -> str:
    """The service's own sentence about a queue row, when it left one."""
    return _first_status_message(row)


def _first_status_message(row: Dict[str, Any]) -> str:
    """The service's own explanation, when it left one.

    `statusMessages` is where the useful sentence lives — "Movie title mismatch,
    automatic import is not possible" says what to do; `importBlocked` does not.
    """
    for entry in row.get('statusMessages') or []:
        if not isinstance(entry, dict):
            continue
        for message in entry.get('messages') or []:
            if message:
                return str(message)
    return ''
