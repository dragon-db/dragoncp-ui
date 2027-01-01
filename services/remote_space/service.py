#!/usr/bin/env python3
"""
Remote space: what is on the remote server, what is safe to remove, and the
delete an admin runs from it (2.4.0).

Three things, each stricter than the one before:

  * the list (`overview`): every season and film Sonarr and Radarr hold a
    file for, with one suggestion each. Built from reads the library view
    already makes: no call per title, nothing over SSH.
  * the review (`review`): the same questions asked again, file by file, for
    only what was ticked, plus one SSH read of exactly those files.
  * the run (`start`): each item is checked a third time right before it is
    touched, then unmonitored, deleted through Sonarr or Radarr, and confirmed
    gone. One at a time, in the background.

Rules that do not bend:

  * Nothing is ever deleted on DragonCP's own initiative. A run exists only
    because an admin ticked items, read the review and entered their password.
  * The media server's copy is never touched. Only the remote one goes.
  * Deletes go through Sonarr and Radarr, never `rm`, so their records stay
    right. Only the season deleted is unmonitored; the series stays monitored.
  * What stops an item outright: a sync, download or import in motion for it,
    a recycle bin that would keep the bytes on the disk, and a torrent not
    known to be public that seeds from these very files. The other checks are
    advice, and an admin overrides them by typing the title.
  * In test mode a run is a rehearsal: every check is made, nothing is sent.
  * Episodes still named TBA are checked before a delete: when Sonarr has
    their real titles, the review says so and offers the rename (the same one
    Browse media runs). It is advice like the rest; it never renames by itself.
  * A run cut short by a restart is closed and left for a person.
  * A download that still holds a season's files (2.4.1) is removed in the
    same run only when the admin ticked it in the review (no box is ticked to
    begin with), it is
    not from a private tracker, and nothing outside the run still uses it. It
    is removed after the library delete is confirmed, never before.
"""

import hashlib
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from actor import acting_as, current_actor
from activity_log import record, record_failure, record_refusal
from env_flags import test_mode_enabled
from models.media_file import KIND_REMOTE_REMOVED, STATE_REMOVED
from services.local_library import season_of_folder
from services.renames.naming import is_placeholder
from models.media_title import SOURCE_RADARR, SOURCE_SONARR
from models.remote_space import DONE, RUNNING
from services import library_compare as cmp
from services.remote_space import checks, links
from services.storage.service import format_size
import telemetry
from telemetry import carry, job_ended, job_step

log = logging.getLogger('dragoncp.remote_space')

MAX_ITEMS = 60
LIST_TTL_SECONDS = 120
READ_WORKERS = 4
WALK_SPACING_SECONDS = 60
CONFIRM_TRIES = 3
CONFIRM_WAIT_SECONDS = 2.0
#: How long a rename waits for Sonarr to finish renaming its own copies, so
#: the review that follows compares the new names on both sides.
RENAME_WAIT_SECONDS = 20.0
RENAME_POLL_SECONDS = 2.0
#: New names shown in the review for one season; the count is always whole.
RENAMES_SHOWN = 30

_ROOT_KEYS = (('movies', 'MOVIE_PATH'), ('tvshows', 'TVSHOW_PATH'), ('anime', 'ANIME_PATH'))


class Refused(Exception):
    """A request that cannot go ahead, with the sentence to show and its status."""

    def __init__(self, message: str, status: int = 400, code: str = ''):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def parse_key(key: str) -> Tuple[str, str, Optional[int]]:
    """'sonarr:<tvdb id>:<season>' or 'radarr:<tmdb id>'."""
    parts = str(key or '').split(':')
    if len(parts) == 3 and parts[0] == SOURCE_SONARR and parts[1].isdigit() \
            and parts[2].isdigit():
        return SOURCE_SONARR, parts[1], int(parts[2])
    if len(parts) == 2 and parts[0] == SOURCE_RADARR and parts[1].isdigit():
        return SOURCE_RADARR, parts[1], None
    raise Refused(f"'{key}' is not a season or film DragonCP knows.", 400)


def _still_seeding(item: Dict[str, Any]) -> int:
    """What of a deleted season a download still holds, after its downloads went.

    A download removed with its files no longer holds its part, on every
    season it was on, whichever of them the freed space was written to.
    """
    seeding = int(item.get('seeding_bytes') or 0)
    released = sum(int(row.get('held_bytes') or 0) for row in item.get('downloads') or []
                   if row.get('status') == 'removed' and row.get('files_gone'))
    return max(0, seeding - released)


def _public(plan: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in plan.items() if not k.startswith('_')}


def _no_id(service: str, count: int) -> str:
    return (f"{service} lists {count} file{'s' if count != 1 else ''} of it without an id, "
            f"so {'they' if count != 1 else 'it'} cannot be deleted through {service}. "
            f"Nothing is deleted or unmonitored.")


def _names(torrents: List[Dict[str, Any]]) -> str:
    """“Example.Pack” and 2 more torrents."""
    more = len(torrents) - 1
    return (f"The torrent “{torrents[0]['name']}”"
            + (f" and {more} more" if more else ''))


def _kinds(plan: Dict[str, Any]) -> frozenset:
    return frozenset(w.get('kind') for w in plan.get('warnings') or [])


def _seen(plan: Dict[str, Any]) -> str:
    """What a review showed of one item: its warnings, and exactly which files.

    Sent back with the delete, so a title typed for one warning cannot confirm
    another, and files that appeared afterwards are not deleted unseen. Not a
    secret: it ties the request to what was on the screen.
    """
    ids = sorted(str(i) for i in plan.get('_file_ids') or [])
    digest = hashlib.sha256('\n'.join(ids).encode('utf-8')).hexdigest()[:16]
    return f"{','.join(sorted(_kinds(plan)))}|{len(ids)}|{digest}"


def _changed_since(seen: Any, plan: Dict[str, Any]) -> str:
    """Why this item is not what the admin reviewed, or '' when it still is."""
    parts = seen.split('|') if isinstance(seen, str) else []
    if len(parts) != 3:
        return 'It has not been reviewed.'
    if parts[1:] != _seen(plan).split('|')[1:]:
        return 'The files on the remote server are not the ones the review listed.'
    shown = {kind for kind in parts[0].split(',') if kind}
    for warning in plan.get('warnings') or []:
        if warning.get('kind') not in shown:
            return f"{warning.get('text') or 'It has a new warning.'}"
    return ''


def _same_title(typed: Any, title: str) -> bool:
    return bool(title) and str(typed or '').strip().casefold() == title.strip().casefold()


class RemoteSpace:
    def __init__(self, config, index, store, *, session=None, monitor=None, media_files=None,
                 renames=None,
                 socketio=None, clock: Optional[Callable[[], datetime]] = None,
                 notify=None, test_mode: Optional[bool] = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.config = config
        self.index = index
        self.store = store
        self.session = session
        self.monitor = monitor
        self.media_files = media_files
        self.renames = renames
        self.socketio = socketio
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._notify = notify
        self._test_mode = test_mode
        self._sleep = sleep
        self._lock = threading.Lock()
        #: The downloads service (2.4.1), when there is one: it knows which
        #: download still holds a library file and how to remove it.
        self.downloads = None
        #: Downloads handled in the run in progress: {key: result}, and the
        #: ones something else still used when their turn came.
        self._holders_done: Dict[str, Dict[str, Any]] = {}
        self._holders_pending: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        self._list: Optional[Tuple[float, Dict[str, Any]]] = None
        self._walk_at = 0.0
        self._thread: Optional[threading.Thread] = None

    @property
    def rehearsing(self) -> bool:
        return test_mode_enabled() if self._test_mode is None else bool(self._test_mode)

    def recover(self) -> int:
        """Close runs a restart cut short. Called once at start-up."""
        try:
            closed = self.store.interrupt_running(
                'DragonCP restarted during this run. Nothing was resumed.')
            if closed:
                telemetry.event(log, 'app.job_cut_short', 'The remote clean-up that a restart cut short was '
                                'closed', telemetry.FAILED, level=logging.WARNING,
                                reason='DragonCP restarted during it', facts={'runs': closed})
            return closed
        except Exception:  # noqa: BLE001 - start-up must not fail on bookkeeping
            log.exception('Could not close interrupted remote cleanup runs')
            return 0

    # ------------------------------------------------------------ plumbing

    def _adapter(self, source: str):
        return self.index._adapter(source)

    def _roots(self) -> Dict[str, str]:
        roots = {}
        for media_type, key in _ROOT_KEYS:
            try:
                value = str(self.config.get_all_config().get(key) or '').strip()
            except Exception:  # noqa: BLE001 - unreadable reads as not set
                value = ''
            if value:
                roots[media_type] = value.rstrip('/')
        return roots

    def _library_of(self, path: str, fallback: str) -> str:
        for media_type, root in self._roots().items():
            if (path or '').startswith(root + '/'):
                return media_type
        return fallback

    def _manager(self):
        """The shared SSH session, or (None, why) when it cannot be used now."""
        if self.session is None:
            return None, 'No SSH session to the remote server'
        try:
            return self.session.ensure(), ''
        except Exception as error:  # noqa: BLE001 - SessionUnavailable carries the sentence
            return None, getattr(error, 'message', '') or str(error)

    def _stat(self, paths: List[str]) -> Tuple[Optional[Dict[str, Tuple[int, int]]], str]:
        """Link count and size of exact remote paths. (None, why) when unreadable."""
        found, _ids, why = self._stat_ids(paths)
        return found, why

    def _stat_ids(self, paths: List[str]
                  ) -> Tuple[Optional[Dict[str, Tuple[int, int]]], Dict[str, str], str]:
        """`_stat`, and each path's file id: the same for every name of one file."""
        if not paths:
            return {}, {}, ''
        manager, why = self._manager()
        if manager is None:
            return None, {}, why
        found: Dict[str, Tuple[int, int]] = {}
        ids: Dict[str, str] = {}
        for command in links.stat_commands(paths):
            try:
                code, out, err = manager.run_command(command, timeout=45)
            except Exception as error:  # noqa: BLE001
                return None, {}, f"Could not read the remote server ({error})"
            if code != 0:
                # The command itself always ends 0 (a missing file is not an
                # error), so anything else is the session: a timeout, a dropped
                # link. What arrived before it is a partial list, and a file
                # missing from a partial list is not a file that is gone.
                return None, {}, f"Could not read the remote server ({err or f'exit {code}'})"
            found.update(links.parse_stat(out))
            ids.update(links.parse_file_ids(out))
        return found, ids, ''

    def _emit(self, event: str, payload: Dict[str, Any]) -> None:
        if self.socketio is None:
            return
        try:
            self.socketio.emit(event, payload)
        except Exception:  # noqa: BLE001 - a missed live update; the poll catches up
            pass

    # -------------------------------------------------------------- the list

    def overview(self, refresh: bool = False) -> Dict[str, Any]:
        stamp = time.monotonic()
        if not refresh and self._list and stamp - self._list[0] < LIST_TTL_SECONDS:
            return self._with_job(self._list[1])
        built = self._build()
        self._list = (time.monotonic(), built)
        return self._with_job(built)

    def _with_job(self, built: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(built)
        running = self.store.running_job()
        out['running_job'] = running['job_id'] if running else None
        read = checks.parse_when(out.get('seeding_read_at'))
        out['seeding_age_seconds'] = (
            max(0, int((self.clock() - read).total_seconds())) if read else None)
        return out

    def _busy_from_queue(self, adapter, source: str) -> Optional[Dict[Tuple[Any, Any], int]]:
        """{(service's title id, season): rows holding it}, or None when unasked."""
        ok, rows = adapter.queue_all()
        if not ok:
            return None
        busy: Dict[Tuple[Any, Any], int] = {}
        for row in rows:
            if not adapter.classify_row(row).get('holds'):
                continue
            if source == SOURCE_SONARR:
                key = (row.get('seriesId'), row.get('seasonNumber'))
            else:
                key = (row.get('movieId'), None)
            busy[key] = busy.get(key, 0) + 1
        return busy

    def _sync_here(self, live: List[Dict[str, Any]], folder: str,
                   season: Optional[int]) -> bool:
        for row in live:
            if not checks.same_folder(row.get('source_path') or '', folder):
                continue
            theirs = row.get('season_number')
            if theirs is None and row.get('season_name'):
                theirs = season_of_folder(row['season_name'])
            if theirs is None:
                inside = (row.get('source_path') or '').rstrip('/')[len(folder.rstrip('/')):]
                first = inside.strip('/').split('/', 1)[0] if inside.strip('/') else ''
                theirs = season_of_folder(first) if first else None
            if season is None or theirs is None or theirs == season:
                return True
        return False

    def _build(self) -> Dict[str, Any]:
        now = self.clock()
        link_state = self.store.links()
        folders = link_state.get('folders') or {}
        live = self.store.live_syncs()
        named = self._named_tba()
        items: List[Dict[str, Any]] = []
        services: Dict[str, Dict[str, Any]] = {}
        stops: List[Dict[str, str]] = []

        for source in (SOURCE_SONARR, SOURCE_RADARR):
            name = source.title()
            adapter = self._adapter(source)
            if adapter is None:
                services[source] = {'name': name, 'live': False,
                                    'message': f'{name} is not connected.'}
                continue
            try:
                view = self.index.library_view(source)
            except Exception as error:  # noqa: BLE001 - one service must not hide the other
                log.exception('Library view failed for %s', source)
                view = {'live': False, 'items': [], 'error': str(error)}
            if not view.get('live'):
                services[source] = {'name': name, 'live': False,
                                    'message': f'{name} did not answer.'}
                continue
            services[source] = {'name': name, 'live': True, 'message': ''}

            bin_folder = adapter.recycle_bin()
            if bin_folder:
                stops.append({
                    'service': name, 'kind': 'recycle_bin',
                    'title': f"Deletes are off for {name}: its recycle bin is on",
                    'text': (f"A delete would only move files into the bin on the same disk "
                             f"and free nothing. In {name}, open Settings › Media Management "
                             f"and empty the Recycling Bin box, then check again.")})
            elif bin_folder is None:
                stops.append({
                    'service': name, 'kind': 'unknown',
                    'title': f"Deletes are off for {name}: its settings could not be read",
                    'text': (f"DragonCP could not ask {name} whether its recycle bin is on, so "
                             f"it cannot tell whether a delete would free anything. "
                             f"Check again in a moment.")})
            busy = self._busy_from_queue(adapter, source) or {}

            for entry in view.get('items') or []:
                if not entry.get('service_answered') or not entry.get('service_has_files'):
                    continue
                if source == SOURCE_SONARR:
                    items.extend(self._series_rows(entry, adapter, busy, live, folders, now,
                                                   named))
                else:
                    row = self._film_row(entry, adapter, busy, live, folders)
                    if row:
                        items.append(row)

        counts = {state: 0 for state in checks.STATES}
        for item in items:
            counts[item['state']] += 1
        clear = [item for item in items if item['state'] == checks.CLEAR]
        return {
            'items': items,
            'counts': counts,
            'clear': {'count': len(clear),
                      'bytes': sum(i['bytes'] for i in clear),
                      'frees_bytes': sum(i['frees_bytes'] for i in clear),
                      'seeding_bytes': sum(i['seeding_bytes'] or 0 for i in clear)},
            'services': services,
            'stops': stops,
            'seeding_read_at': link_state.get('at'),
            'rehearsal': self.rehearsing,
            'max_items': MAX_ITEMS,
            'built_at': now.isoformat(),
        }

    def _row(self, source: str, entry: Dict[str, Any], adapter, season: Optional[int],
             files: int, size: int, judged: Dict[str, Any], folders: Dict[str, Any],
             monitored: bool) -> Dict[str, Any]:
        held = links.held_bytes(folders, entry.get('service_path') or '', season)
        seeding = min(int(held), int(size)) if held is not None else None
        key = f"{source}:{entry['external_id']}" + ('' if season is None else f":{season}")
        fallback = 'movies' if source == SOURCE_RADARR else 'tvshows'
        return {
            'key': key,
            'source': source,
            'service': source.title(),
            'library': entry.get('media_type') or self._library_of(
                entry.get('service_path') or '', fallback),
            'title': entry.get('title') or '',
            'year': entry.get('year'),
            'what': checks.season_label(season),
            'season_number': season,
            'files': files,
            'bytes': int(size),
            'seeding_bytes': seeding,
            'frees_bytes': int(size) - (seeding or 0),
            'state': judged['state'],
            'why': judged['why'],
            'warnings': judged['warnings'],
            # Episodes here still named TBA, from the file records. The
            # review asks Sonarr whether their titles are ready.
            'tba': 0,
            'poster': entry.get('poster') or '',
            'service_url': adapter.web_url({'titleSlug': entry.get('title_slug'),
                                            'tmdbId': entry.get('external_id')
                                            if source == SOURCE_RADARR else None}),
            'monitored': monitored,
        }

    def _named_tba(self) -> Dict[Tuple[str, str, Optional[int]], int]:
        """{(library, series folder, season): episodes here still named TBA}.

        Read from the file records, so the list needs no walk of the disk.
        """
        out: Dict[Tuple[str, str, Optional[int]], int] = {}
        if self.media_files is None:
            return out
        try:
            rows = self.media_files.placeholders()
        except Exception:  # noqa: BLE001 - a hint on the list, never a reason to fail it
            log.exception('Could not read which files are still named TBA')
            return out
        for row in rows:
            parts = str(row.get('rel_path') or '').split('/')
            if len(parts) != 3:
                continue    # nested or loose: Repair comes first, as in Browse media
            season = row.get('season')
            if season is None:
                season = season_of_folder(parts[1])
            key = (row.get('media_type') or '', parts[0], season)
            out[key] = out.get(key, 0) + 1
        return out

    def _series_rows(self, entry, adapter, busy, live, folders, now,
                     named: Optional[Dict[Tuple[str, str, Optional[int]], int]] = None
                     ) -> List[Dict[str, Any]]:
        rows = []
        seasons = entry.get('seasons') or []
        folder = entry.get('service_path') or ''
        for season in seasons:
            files = season.get('episode_file_count') or 0
            if not files:
                continue
            number = season['season_number']
            motion = ''
            if busy.get((entry.get('service_item_id'), number)):
                motion = 'Sonarr is downloading or importing an episode of it right now.'
            elif self._sync_here(live, folder, number):
                motion = 'A sync for this season is waiting or running now.'
            judged = checks.verdict(
                busy=motion,
                here=checks.season_here(entry, season),
                ended=checks.airing(season, seasons, entry.get('service_status') or '', now))
            row = self._row(SOURCE_SONARR, entry, adapter, number, files,
                            season.get('size_on_disk') or 0, judged, folders,
                            bool(season.get('monitored')))
            row['tba'] = (named or {}).get(
                (entry.get('media_type') or '', entry.get('local_folder') or '', number), 0)
            rows.append(row)
        return rows

    def _film_row(self, entry, adapter, busy, live, folders) -> Optional[Dict[str, Any]]:
        size = entry.get('service_file_size') or entry.get('service_size_on_disk') or 0
        if not size:
            return None
        motion = ''
        if busy.get((entry.get('service_item_id'), None)):
            motion = 'Radarr is downloading or importing it right now.'
        elif self._sync_here(live, entry.get('service_path') or '', None):
            motion = 'A sync for this film is waiting or running now.'
        judged = checks.verdict(busy=motion, here=checks.film_here(entry))
        return self._row(SOURCE_RADARR, entry, adapter, None, 1, size, judged, folders,
                         bool(entry.get('monitored')))

    # ------------------------------------------------ the seeding read (SSH)

    def refresh_links(self) -> Dict[str, Any]:
        """Walk the remote library folders once and store what a download still holds."""
        stamp = time.monotonic()
        if self._walk_at and stamp - self._walk_at < WALK_SPACING_SECONDS:
            wait = int(WALK_SPACING_SECONDS - (stamp - self._walk_at)) + 1
            raise Refused(f"The remote server was read a moment ago. Try again in {wait} "
                          f"seconds.", 429)
        roots = sorted(set(self._roots().values()))
        if not roots:
            raise Refused('The remote library folders are not set in Settings.', 409)
        manager, why = self._manager()
        if manager is None:
            raise Refused(f"Could not reach the remote server. {why}", 409)
        self._walk_at = stamp
        try:
            code, out, err = manager.run_command(links.walk_command(roots), timeout=240,
                                                 max_bytes=64 * 1024 * 1024)
        except Exception as error:  # noqa: BLE001
            raise Refused(f"Could not read the remote server ({error}).", 409)
        if code == 124:
            raise Refused('Reading the remote library took too long and was stopped.', 409)
        folders = links.parse_walk(out)
        if not folders:
            raise Refused(f"The remote server listed no files ({err or f'exit {code}'}).", 409)
        files = sum(bucket[0] for seasons in folders.values() for bucket in seasons.values())
        held = sum(bucket[2] for seasons in folders.values() for bucket in seasons.values())
        self.store.set_links({'at': self.clock().isoformat(), 'folders': folders,
                              'files': files})
        self._list = None
        return {'files': files, 'seeding_bytes': held, 'folders': len(folders)}

    # ------------------------------------------------- one item, read fresh

    def _stopped(self, key: str, title: str, season: Optional[int], stop: str) -> Dict[str, Any]:
        label = title or key
        return {'key': key, 'title': title, 'what': checks.season_label(season),
                'label': f"{label} · {checks.season_label(season)}", 'season_number': season,
                'files': 0, 'bytes': 0, 'seeding_bytes': None, 'frees_bytes': 0,
                'state': checks.BUSY, 'why': stop, 'warnings': [], 'stop': stop, 'gone': False,
                'titles': None, 'seen': '', 'downloads': [],
                'does': '', '_paths': [], '_file_ids': [], '_local': [], '_rename': []}

    def _inspect(self, key: str, now: datetime, live: List[Dict[str, Any]],
                 reads: Dict[Tuple[str, str], Dict[str, Any]]) -> Dict[str, Any]:
        """Everything about one season or film, asked now. Never raises."""
        source, external_id, season = parse_key(key)
        name = source.title()
        try:
            return self._inspect_one(source, external_id, season, key, now, live, reads)
        except Refused:
            raise
        except Exception as error:  # noqa: BLE001 - a check that breaks must stop, not pass
            log.exception('Could not check %s', key)
            return self._stopped(key, '', season,
                                 f"{name} could not be checked ({error}).")

    def _safe_reads(self, pair: Tuple[str, str],
                    reads: Dict[Tuple[str, str], Dict[str, Any]]) -> None:
        try:
            self._title_reads(pair[0], pair[1], reads)
        except Exception as error:  # noqa: BLE001 - reported per item by `_inspect`
            log.exception('Could not read %s:%s', *pair)
            reads[pair] = {'error': f"{pair[0].title()} could not be checked ({error}).",
                           'title': ''}

    def _title_reads(self, source: str, external_id: str,
                     reads: Dict[Tuple[str, str], Dict[str, Any]]) -> Dict[str, Any]:
        """The service's rows for one title, read once per review or run step."""
        cached = reads.get((source, external_id))
        if cached is not None:
            return cached
        name = source.title()
        out: Dict[str, Any] = {'error': '', 'title': ''}
        reads[(source, external_id)] = out
        adapter = self._adapter(source)
        if adapter is None:
            out['error'] = f"{name} is not connected."
            return out
        out['adapter'] = adapter
        item = self.index.store.get(source, external_id) or {
            'source': source, 'external_id': external_id, 'service_item_id': None}
        out['title'] = item.get('title') or ''
        service_id = self.index.service_item_id(item)
        if not service_id:
            out['error'] = f"{name} does not list this title."
            return out
        ok, row = adapter.item(service_id)
        if not ok or not row:
            out['error'] = f"{name} did not answer."
            return out
        if str(row.get(adapter.external_id_field) or '') != external_id:
            # The id DragonCP remembered now belongs to another title.
            if item.get('id'):
                self.index.store.forget_service_item_id(item['id'])
            out['error'] = (f"{name} no longer lists this title under the id DragonCP has "
                            f"for it. Refresh the list and try again.")
            return out
        out.update(row=row, service_id=service_id, title=row.get('title') or out['title'])

        folder, out['in_doubt'] = self.index.folder_here(source, item, row)
        out['folder'] = folder
        local = self.index.local.files_of(folder) if (folder and self.index.local) else None
        out['local'] = local

        if source == SOURCE_SONARR:
            # Files first. An import landing between the two answers then
            # shows as an episode naming a file the list does not hold, which
            # `checks.files_matched` refuses. Read the other way round, the
            # new file would be in the list to delete and compared by nobody.
            ok_files, files = adapter.episode_files(service_id)
            ok_episodes, episodes = adapter.episodes(service_id)
            if not (ok_episodes and ok_files):
                out['error'] = f"{name} did not answer."
                return out
            out.update(episodes=episodes, files=files,
                       compared=cmp.compare_series(episodes, files, local, row.get('seasons'),
                                                   service=name))
        else:
            out['compared'] = cmp.compare_movie(row, local, service=name)
        return out

    def _service_reads(self, source: str,
                       reads: Dict[Tuple[str, str], Dict[str, Any]]) -> Dict[str, Any]:
        """What is asked of a service once per review, not once per title:
        whether its recycle bin is on, and what it is downloading."""
        cached = reads.get(('service', source))
        if cached is not None:
            return cached
        name = source.title()
        out: Dict[str, Any] = {'bin': '', 'busy': None}
        reads[('service', source)] = out
        adapter = self._adapter(source)
        if adapter is None:
            return out
        bin_folder = adapter.recycle_bin()
        if bin_folder is None:
            out['bin'] = f"{name}'s recycle bin setting could not be read."
        elif bin_folder:
            out['bin'] = (f"{name}'s recycle bin is on, so a delete would free nothing. "
                          f"Empty the Recycling Bin box in {name}'s settings first.")
        out['busy'] = self._busy_from_queue(adapter, source)
        return out

    def _inspect_one(self, source, external_id, season, key, now, live, reads) -> Dict[str, Any]:
        name = source.title()
        got = self._title_reads(source, external_id, reads)
        shared = self._service_reads(source, reads)
        title = got.get('title') or ''
        if got.get('error'):
            return self._stopped(key, title, season,
                                 f"{got['error']} Nothing was checked, so nothing is deleted.")
        adapter, row, folder = got['adapter'], got['row'], got.get('folder')
        remote_folder = str(row.get('path') or '').rstrip('/')
        local_files: List[Tuple[str, str]] = []

        if source == SOURCE_SONARR:
            files = [f for f in got['files'] if f.get('seasonNumber') == season]
            season_result = next((s for s in got['compared'].get('seasons') or []
                                  if s['season_number'] == season), None)
            here = checks.season_exact(season_result, len(files))
            if here[0]:
                matched = checks.files_matched(files, got['episodes'], season_result)
                here = here if matched[0] else matched
            seasons_meta = []
            for meta in row.get('seasons') or []:
                stats = meta.get('statistics') or {}
                seasons_meta.append({
                    'season_number': meta.get('seasonNumber'),
                    'next_airing': stats.get('nextAiring'),
                    'previous_airing': stats.get('previousAiring'),
                    'episode_file_count': stats.get('episodeFileCount') or 0})
            this = next((m for m in seasons_meta if m['season_number'] == season),
                        {'season_number': season})
            aired = checks.episodes_to_come(got['episodes'], season, now)
            # The episodes' own dates, where the season's summary has none.
            this = dict(this,
                        next_airing=aired['next_airing'] or this.get('next_airing'),
                        previous_airing=aired['previous_airing'] or this.get('previous_airing'))
            ended = checks.airing(this, seasons_meta, row.get('status') or '', now,
                                  to_come=aired['to_come'], finale=aired['finale'])
            holding = None if shared['busy'] is None else shared['busy'].get(
                (got['service_id'], season), 0)
            paths = [str(f.get('path') or '') for f in files if f.get('path')]
            file_ids = [f.get('id') for f in files if f.get('id') is not None]
            size = sum(int(f.get('size') or 0) for f in files)
            count = len(files)
            if len(file_ids) != count:
                return self._stopped(key, title, season, _no_id(name, count - len(file_ids)))
            if folder and season_result:
                for episode in season_result.get('episodes') or []:
                    ours = episode.get('local_file') or {}
                    if episode.get('state') == cmp.IN_SYNC and ours.get('relative_path'):
                        ours = (folder.get('media_type') or '',
                                f"{folder['folder']}/{ours['relative_path']}")
                        # One file can hold two episodes; it is still one file.
                        if ours not in local_files:
                            local_files.append(ours)
            unit = f"{count} episode file{'s' if count != 1 else ''}"
            does = (f"{checks.season_label(season)} unmonitored in Sonarr; the series stays "
                    f"monitored. Then {unit} deleted.")
            titles = self._titles(got, folder, season, files) if count else None
        else:
            titles = None
            movie_file = row.get('movieFile') if isinstance(row.get('movieFile'), dict) else {}
            has_file = bool(row.get('hasFile')) and bool(movie_file)
            if has_file and movie_file.get('id') in (None, ''):
                return self._stopped(key, title, season, _no_id(name, 1))
            here = checks.film_exact(got['compared'])
            ended = (True, '')
            holding = None if shared['busy'] is None else shared['busy'].get(
                (got['service_id'], None), 0)
            paths = [str(movie_file.get('path'))] if has_file and movie_file.get('path') else []
            file_ids = [movie_file.get('id')] if has_file else []
            size = int(movie_file.get('size') or 0) if has_file else 0
            count = 1 if has_file else 0
            ours = (got['compared'].get('movie') or {}).get('local_file') or {}
            if folder and ours.get('relative_path') and \
                    (got['compared'].get('movie') or {}).get('state') == cmp.IN_SYNC:
                local_files.append((folder.get('media_type') or '',
                                    f"{folder['folder']}/{ours['relative_path']}"))
            does = 'Film unmonitored in Radarr, then its file is deleted.'

        if got['in_doubt']:
            here = (False, got['in_doubt'])
        motion = ''
        if holding is None:
            motion = f"{name} could not say what it is downloading right now."
        elif holding:
            motion = (f"{name} is downloading or importing "
                      f"{'it' if season is None else 'an episode of it'} right now.")
        elif self._sync_here(live, remote_folder, season):
            motion = (f"A sync for this {'film' if season is None else 'season'} is waiting "
                      f"or running now.")
        judged = checks.verdict(
            busy=motion, here=here, ended=ended,
            titles=(not (titles and titles['hold']), (titles or {}).get('text') or ''))
        label = f"{title} · {checks.season_label(season)}"
        return self._with_seen({
            'key': key, 'title': title, 'what': checks.season_label(season), 'label': label,
            'season_number': season, 'source': source, 'service': name,
            'files': count, 'bytes': size, 'seeding_bytes': None, 'frees_bytes': size,
            'state': judged['state'], 'why': judged['why'], 'warnings': judged['warnings'],
            'stop': motion or shared['bin'] or '',
            'gone': count == 0,
            'does': does,
            'titles': _public(titles) if titles else None,
            'downloads': [],
            '_rename': (titles or {}).get('_rename') or [],
            '_paths': paths, '_file_ids': file_ids, '_local': local_files,
            '_service_id': got['service_id'], '_adapter': adapter,
        })

    @staticmethod
    def _with_seen(plan: Dict[str, Any]) -> Dict[str, Any]:
        plan['seen'] = _seen(plan)
        return plan

    def _titles(self, got: Dict[str, Any], folder: Optional[Dict[str, Any]],
                season: Optional[int], files: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Episodes of one season still named TBA, and whether Sonarr has their titles.

        None when no name on either side carries a placeholder, which is
        nearly always, so Sonarr is asked nothing more. Otherwise the same
        plan Browse media's Rename shows, for this season only. `hold` is set
        when the admin should look before deleting: a title is ready, or the
        question could not be asked.
        """
        local = got.get('local')
        if not folder or not local:
            return None     # nothing of it here to rename
        ours = [f for f in local.get('files') or []
                if f.get('folder_season') == season and not f.get('nested')]
        named = [f for f in ours if is_placeholder(f.get('name') or '')]
        theirs = [f for f in files if is_placeholder(
            str(f.get('relativePath') or f.get('path') or '').replace('\\', '/')
            .rsplit('/', 1)[-1])]
        if not named and not theirs:
            return None
        season_folders = sorted({str(f['folder']) for f in (named or ours) if f.get('folder')})
        out: Dict[str, Any] = {'named': len(named), 'ready': 0, 'waiting': 0, 'renames': [],
                               'hold': False, 'text': '', '_rename': []}
        if not season_folders:
            return None
        media_type, name = folder.get('media_type') or '', folder.get('folder') or ''
        unasked = '' if self.renames is not None else 'renames are not available'
        for season_folder in season_folders if not unasked else []:
            try:
                plan = self.renames.plan(media_type, name, season_folder)
            except Exception as error:  # noqa: BLE001 - said in the review, never passed over
                unasked = str(error)
                break
            if (plan.get('sonarr') or {}).get('state') != 'found':
                unasked = (plan.get('sonarr') or {}).get('message') or 'Sonarr did not answer'
                break
            picks = []
            for item in plan.get('items') or []:
                if item.get('state') == 'ready' and item.get('source') == 'sonarr':
                    picks.append({'path': item['path'], 'new_name': item['new_name']})
                    out['renames'].append({'old_name': item['old_name'],
                                           'new_name': item['new_name']})
                elif item.get('state') == 'waiting':
                    out['waiting'] += 1
            if picks:
                out['_rename'].append((media_type, name, season_folder, picks))
        out['ready'] = len(out['renames'])
        out['renames'] = out['renames'][:RENAMES_SHOWN]

        def episodes(count: int) -> str:
            return f"{count} episode{'s' if count != 1 else ''}"

        if unasked:
            if not named:
                return None
            out.update(hold=True, text=(
                f"{episodes(len(named))} here {'is' if len(named) == 1 else 'are'} still named "
                f"TBA, and Sonarr could not be asked for the real "
                f"title{'s' if len(named) != 1 else ''} ({unasked})."))
        elif out['ready']:
            out.update(hold=True, text=(
                f"Sonarr has the real title{'s' if out['ready'] != 1 else ''} for "
                f"{episodes(out['ready'])} here. Rename "
                f"{'it' if out['ready'] == 1 else 'them'} before the remote copy goes."))
        elif out['waiting']:
            out['text'] = (
                f"{episodes(out['waiting'])} here {'is' if out['waiting'] == 1 else 'are'} still "
                f"named TBA and Sonarr has no title yet. Browse media can rename "
                f"{'it' if out['waiting'] == 1 else 'them'} later, after this delete too.")
        else:
            return None
        return out

    def rename_titles(self, key: str) -> Dict[str, Any]:
        """Give one season's TBA episodes the titles Sonarr has, before a delete.

        The rename Browse media runs, for exactly the names the review showed:
        the files here, their subtitles and info files, and Sonarr's own
        copies. Recorded under Webhooks, Renames, with Undo. In test mode it
        is a rehearsal like everything else.
        """
        source, _, season = parse_key(key)
        if source != SOURCE_SONARR or season is None:
            raise Refused('Only a season has episode titles to rename.', 400)
        if self.renames is None:
            raise Refused('Renames are not available.', 503)
        actor = current_actor()
        renamed = failed = 0
        dry_run = False
        commands = []
        with self._lock:    # a delete run cannot start half way through
            if self.store.running_job() is not None:
                raise Refused('A remote cleanup is running. Wait for it to finish.', 409)
            plan = self._inspect(key, self.clock(), self.store.live_syncs(), {})
            if plan['stop']:
                raise Refused(f"{plan['stop']} Nothing was renamed.", 409)
            if not plan['_rename']:
                raise Refused('Nothing here has a title waiting in Sonarr any more.', 409)
            for media_type, folder, season_folder, picks in plan['_rename']:
                try:
                    result = self.renames.apply(media_type, folder, season_folder,
                                                picks=picks, actor=actor.name)
                except Exception as error:  # noqa: BLE001 - RenamesError carries the sentence
                    status = getattr(error, 'status', 500)
                    raise Refused(str(error),
                                  status if isinstance(status, int) else 500) from error
                renamed += result.get('success_count') or 0
                failed += result.get('failed_count') or 0
                dry_run = dry_run or bool(result.get('dry_run'))
                command = (result.get('sonarr') or {}).get('command_id')
                if command:
                    commands.append(command)
        self._wait_for_sonarr(plan['_adapter'], commands)
        self._list = None
        record('explore.rename',
               f"{'Rehearsed renaming' if dry_run else 'Renamed'} {renamed} "
               f"episode{'s' if renamed != 1 else ''} of {plan['label']} before a remote delete",
               target_type='remote_space', target_id=key, target_label=plan['label'],
               detail={'renamed': renamed, 'failed': failed, 'rehearsal': dry_run})

        count = f"{renamed} episode{'s' if renamed != 1 else ''}"
        if dry_run:
            message = (f"Test mode: {count} would be renamed, here and in Sonarr. "
                       f"Nothing was changed.")
        elif failed:
            message = (f"Renamed {count}; {failed} could not be. See Webhooks, Renames "
                       f"for the reason.")
        else:
            message = f"Renamed {count}, here and in Sonarr."
        return {'renamed': renamed, 'failed': failed, 'rehearsal': dry_run, 'message': message}

    def _wait_for_sonarr(self, adapter, commands: List[Any]) -> None:
        """Give Sonarr a moment to finish renaming its copies. Bounded."""
        waited = 0.0
        pending = list(commands)
        while pending and waited < RENAME_WAIT_SECONDS:
            self._sleep(RENAME_POLL_SECONDS)
            waited += RENAME_POLL_SECONDS
            pending = [c for c in pending
                       if adapter.command_status(c) in ('queued', 'started')]

    def _add_job_ids(self, plans: List[Dict[str, Any]]) -> None:
        """Note on each plan the downloads Sonarr or Radarr recorded for it.

        Usenet files are moved into the library, so no file on the disk ties a
        SABnzbd job to its season: the service's own history does. One read
        per series or film, and only when SABnzbd is connected.
        """
        connected = getattr(self.downloads, 'usenet_connected', None)
        if connected is None or not connected():
            return
        asked: Dict[Tuple[str, Any], List[Dict[str, Any]]] = {}
        for plan in plans:
            adapter = plan.get('_adapter')
            if adapter is None or plan.get('stop') or plan.get('gone') \
                    or not hasattr(adapter, 'title_history'):
                continue
            where = (plan.get('service') or '', plan.get('_service_id'))
            if where not in asked:
                try:
                    ok, rows = adapter.title_history(plan.get('_service_id'))
                except Exception:  # noqa: BLE001 - the review opens without them
                    log.exception('Could not read the history of %s', plan.get('label'))
                    ok, rows = False, []
                asked[where] = rows if ok else []
            season = plan.get('season_number')
            plan['_job_ids'] = sorted({
                str(row.get('downloadId')).lower() for row in asked[where]
                if row.get('downloadId') and (
                    season is None
                    or (row.get('episode') or {}).get('seasonNumber') == season)})

    def _note_seeding(self, plans: List[Dict[str, Any]]) -> None:
        """Name the torrents that seed from a plan's very files, not from a link to them.

        Deleting the library file takes it from such a torrent. So a private
        one stops the item, and so does not being able to ask: a public one is
        a warning like the others.
        """
        asked = [plan for plan in plans if plan['_paths'] and not plan['gone']]
        if self.downloads is None or not asked:
            return
        try:
            found, unread = self.downloads.seeding_in_place(
                [path for plan in asked for path in plan['_paths']])
        except Exception as error:  # noqa: BLE001 - a check that breaks must stop, not pass
            log.exception('Could not ask which torrents seed from library files')
            found, unread = [], f"qBittorrent could not be asked ({error})"
        for plan in asked:
            here = [one for one in found if one['paths'].intersection(plan['_paths'])]
            kept = [one for one in here if one['private']]
            stop = ''
            if unread:
                stop = (f"{unread}, so DragonCP cannot tell whether a torrent seeds from these "
                        f"very files.")
            elif kept:
                stop = (f"{_names(kept)} seed{'s' if len(kept) == 1 else ''} from these very "
                        f"files, and {'is' if len(kept) == 1 else 'are'} private or could not "
                        f"be confirmed as public. Deleting them would end that.")
            elif here:
                text = (f"{_names(here)} seed{'s' if len(here) == 1 else ''} from these very "
                        f"files. Deleting them ends that, and leaves "
                        f"{'it' if len(here) == 1 else 'them'} in qBittorrent with files "
                        f"missing.")
                plan['warnings'] = plan['warnings'] + [{'kind': checks.SEEDING, 'text': text}]
                if plan['state'] == checks.CLEAR:
                    plan.update(state=checks.SEEDING, why=text)
                self._with_seen(plan)
            plan['stop'] = plan['stop'] or stop

    def _add_links(self, plans: List[Dict[str, Any]],
                   note: Optional[Dict[str, Any]] = None) -> str:
        """Fill in what a download still holds of each plan's files. Returns why not.

        With `note` (a review, or the start of a run), also which downloads
        those are, and writes into it whether that could be said.
        """
        paths = [p for plan in plans for p in plan['_paths']]
        found, ids, why = self._stat_ids(paths)
        if note is not None:
            note.update(known=False, why='')
            if self.downloads is None:
                note['why'] = 'No download client is connected.'
            elif found is None:
                note['why'] = 'The remote server could not be read.'
            else:
                try:
                    self._add_job_ids(plans)
                    note.update(self.downloads.holders(plans, ids))
                except Exception as error:  # noqa: BLE001 - the review must still open
                    log.exception('Could not read which downloads hold these files')
                    note['why'] = f"The download clients could not be read ({error})."
                    for plan in plans:
                        plan['downloads'] = []
        if found is None:
            return why
        for plan in plans:
            if not plan['_paths']:
                continue
            held = sum(size for path in plan['_paths']
                       for nlink, size in [found.get(path, (0, 0))] if nlink > 1)
            plan['seeding_bytes'] = min(held, plan['bytes'])
            plan['frees_bytes'] = plan['bytes'] - plan['seeding_bytes']
            plan['_missing_remote'] = sum(1 for path in plan['_paths'] if path not in found)
        return ''

    def _plans(self, keys: List[str], note: Optional[Dict[str, Any]] = None
               ) -> Tuple[List[Dict[str, Any]], str]:
        wanted: List[str] = []
        for key in keys or []:
            if isinstance(key, str) and key not in wanted:
                wanted.append(key)
        if not wanted:
            raise Refused('Nothing was picked.', 400)
        if len(wanted) > MAX_ITEMS:
            raise Refused(f"Pick at most {MAX_ITEMS} at a time.", 400)
        for key in wanted:
            parse_key(key)
        now = self.clock()
        live = self.store.live_syncs()
        reads: Dict[Tuple[str, str], Dict[str, Any]] = {}
        # Each title is three reads of its service. A few at a time keeps a
        # long list quick without leaning on Sonarr or Radarr.
        titles = sorted({parse_key(key)[:2] for key in wanted})
        for source in sorted({source for source, _ in titles}):
            self._service_reads(source, reads)
        if len(titles) > 1:
            with ThreadPoolExecutor(max_workers=READ_WORKERS) as pool:
                list(pool.map(carry(lambda pair: self._safe_reads(pair, reads)), titles))
        plans = [self._inspect(key, now, live, reads) for key in wanted]
        self._note_seeding(plans)
        return plans, self._add_links(plans, note)

    def review(self, keys: List[str]) -> Dict[str, Any]:
        note: Dict[str, Any] = {}
        plans, unread = self._plans(keys, note)
        can = [p for p in plans if not p['stop'] and not p['gone']]
        # One download can hold files of several seasons: counted once.
        removable = {d['key']: d['bytes'] for p in can for d in p.get('downloads') or []
                     if d['action'] == 'remove'}
        return {
            'kind': 'library',
            'downloads': {'known': bool(note.get('known')), 'why': note.get('why') or '',
                          'count': len(removable), 'bytes': sum(removable.values())},
            'items': [_public(p) for p in plans],
            'totals': {
                'count': len(can),
                'bytes': sum(p['bytes'] for p in can),
                'frees_bytes': sum(p['frees_bytes'] for p in can),
                'seeding_bytes': sum(p['seeding_bytes'] or 0 for p in can),
                'seeding_known': not unread,
            },
            'seeding_unread': unread,
            'needs_title': sum(1 for p in can if p['state'] != checks.CLEAR),
            'rehearsal': self.rehearsing,
        }

    # ---------------------------------------------------------------- the run

    def job(self, job_id: str) -> Optional[Dict[str, Any]]:
        return self.store.get_job(job_id)

    def start(self, keys: List[str], typed: Optional[Dict[str, Any]] = None,
              seen: Optional[Dict[str, Any]] = None,
              downloads: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Begin a delete run for what an admin reviewed. Returns the run.

        `seen` is each item's `seen` value from the review. An item that has
        gained a warning or changed its files since is refused, so the title an
        admin typed confirms what they read and nothing else.

        `downloads` is, per item, the downloads the review offered to remove
        and the admin ticked. Only those are removed, and only the
        ones that are still offered now.
        """
        typed = typed if isinstance(typed, dict) else {}
        seen = seen if isinstance(seen, dict) else {}
        downloads = downloads if isinstance(downloads, dict) else {}
        with self._lock:
            if self.store.running_job() is not None:
                raise Refused('A remote cleanup is already running. Wait for it to finish.',
                              409)
            plans, _ = self._plans(keys, {} if downloads else None)
            can = [p for p in plans if not p['stop'] and not p['gone']]
            if not can:
                raise Refused('Nothing here can be deleted right now. '
                              + (plans[0]['stop'] or plans[0]['why']), 409)
            for plan in can:
                changed = _changed_since(seen.get(plan['key']), plan)
                if changed:
                    raise Refused(f"“{plan['label']}” is not as it was reviewed: {changed} "
                                  f"Review it again. Nothing was deleted.", 409,
                                  code='REVIEW_CHANGED')
            confirmed = []
            for plan in can:
                if plan['state'] == checks.CLEAR:
                    continue
                if not _same_title(typed.get(plan['key']), plan['title']):
                    raise Refused(f"Type the title of “{plan['label']}” to confirm it: "
                                  f"{plan['why']}", 400, code='TITLE_NEEDED')
                confirmed.append(plan['key'])
            actor = current_actor()
            job = {
                'job_id': uuid.uuid4().hex,
                'status': RUNNING,
                'rehearsal': self.rehearsing,
                'actor_name': actor.name,
                'actor_account_id': actor.account_id,
                'created_at': self.clock().isoformat(),
                'finished_at': None,
                'freed_bytes': 0,
                'message': '',
                'items': [dict(_public(plan), status='waiting', step=None, message='',
                               confirmed=plan['key'] in confirmed) for plan in plans],
            }
            # What each item may still be when its turn comes: the warnings
            # accepted here and no file beyond these.
            held = {plan['key']: {'typed': plan['key'] in confirmed, 'kinds': _kinds(plan),
                                  'ids': frozenset(plan['_file_ids']), 'holders': []}
                    for plan in can}
            for plan, item in zip(plans, job['items']):
                accepted = downloads.get(plan['key'])
                accepted = set(accepted) if isinstance(accepted, list) else set()
                for row in item.get('downloads') or []:
                    if plan['key'] in held and row['action'] == 'remove' \
                            and row['key'] in accepted:
                        held[plan['key']]['holders'].append(row['key'])
                        row['status'] = 'waiting'
                    else:
                        if row['action'] == 'remove':
                            row.update(action='keep', why='Left on the remote server.')
                        row['status'] = 'kept'
            self._holders_done = {}
            self._holders_pending = []
            self.store.create_job(job)
            self._thread = threading.Thread(
                target=carry(self._run, job=job['job_id']),
                args=(job, actor, held),
                name='remote-cleanup', daemon=True)
            self._thread.start()
        return job

    def _save(self, job: Dict[str, Any]) -> None:
        try:
            self.store.save_job(job)
        except Exception:  # noqa: BLE001
            log.exception('Could not save the remote cleanup run')
        self._emit('remote_space_job', job)

    def _run(self, job: Dict[str, Any], actor, held: Dict[str, Dict[str, Any]]) -> None:
        try:
            with acting_as(actor):
                for item in job['items']:
                    try:
                        self._run_item(job, item, held.get(item['key']))
                    except Exception as error:  # noqa: BLE001 - one item never stops the run
                        log.exception('Remote cleanup failed on %s', item.get('key'))
                        item.update(status='failed', step=None, message=(
                            f"Stopped by an error ({error}). Check this one by hand: it may "
                            f"be partly done."))
                        record_failure('storage.remote_delete',
                                       f"Could not delete {item['label']} from the remote "
                                       f"server", target_type='remote_space',
                                       target_id=item['key'], target_label=item['label'],
                                       detail={'error': str(error)})
                    self._save(job)
                    job_step(log, 'remote_space.item', f"Remote clean-up: {item['label']}", item['status'],
                             item.get('message') or '', rehearsal=job['rehearsal'],
                             key=item['key'], files=item.get('files'), bytes=item.get('bytes'),
                             # Unknown is not 0: the disk could not be read afterwards.
                             freed_bytes=None if item.get('freed_known') is False
                             else item.get('freed_bytes'),
                             freed_known=item.get('freed_known'))
                self._finish(job)
                self._say_finished(job)
        finally:
            if job['status'] == RUNNING:
                job.update(status=DONE, finished_at=self.clock().isoformat())
                self._save(job)

    @staticmethod
    def _say_finished(job: Dict[str, Any]) -> None:
        count = [item['status'] for item in job['items']].count
        job_ended(log, 'remote_space.finished', 'Remote clean-up finished',
                  done=count('deleted') + count('rehearsed'), failed=count('failed'),
                  skipped=count('skipped'), why=job['message'], rehearsal=job['rehearsal'],
                  freed_bytes=job['freed_bytes'])

    def _skip(self, item: Dict[str, Any], message: str) -> None:
        item.update(status='skipped', step=None, message=message)
        record_refusal('storage.remote_delete',
                       f"Skipped {item['label']} in a remote cleanup",
                       target_type='remote_space', target_id=item['key'],
                       target_label=item['label'], detail={'reason': message})

    def _run_item(self, job: Dict[str, Any], item: Dict[str, Any],
                  held: Optional[Dict[str, Any]]) -> None:
        item.update(status='running', step=0, message='')
        self._save(job)

        plan = self._inspect(item['key'], self.clock(), self.store.live_syncs(), {})
        self._note_seeding([plan])
        unread = self._add_links([plan])
        for field in ('files', 'bytes', 'seeding_bytes', 'frees_bytes', 'state', 'why',
                      'warnings'):
            item[field] = plan[field]
        if plan['gone']:
            return self._skip(item, 'It is already gone from the remote server.')
        if plan['stop']:
            return self._skip(item, f"{plan['stop']} Nothing was deleted or unmonitored.")
        if held is None:
            return self._skip(item, 'It could not be deleted when this run started. Review it '
                                    'again. Nothing was deleted or unmonitored.')
        extra = len(set(plan['_file_ids']) - held['ids'])
        if extra:
            return self._skip(item, f"{extra} file{'s' if extra != 1 else ''} appeared on the "
                                    f"remote server after it was reviewed. Review it again. "
                                    f"Nothing was deleted or unmonitored.")
        fresh = next((w for w in plan['warnings'] if w['kind'] not in held['kinds']), None)
        if fresh or (plan['state'] != checks.CLEAR and not held['typed']):
            return self._skip(item, f"It is no longer clear to delete: "
                                    f"{fresh['text'] if fresh else plan['why']} "
                                    f"Nothing was deleted or unmonitored.")
        if not plan['_file_ids']:
            return self._skip(item, 'It has no file that can be deleted. Nothing was deleted '
                                    'or unmonitored.')

        adapter, service, season = plan['_adapter'], plan['service'], plan['season_number']
        size_words = format_size(plan['frees_bytes'])
        held_words = (f" {format_size(plan['seeding_bytes'])} more is still seeding."
                      if plan['seeding_bytes'] else '')
        detail = {'files': plan['files'], 'bytes': plan['bytes'],
                  'frees_bytes': plan['frees_bytes'], 'seeding_bytes': plan['seeding_bytes'],
                  'state': plan['state'], 'confirmed_by_title': held['typed']}

        if job['rehearsal']:
            also = ''
            if held['holders']:
                count = len(held['holders'])
                also = (f" Would then remove {count} download{'s' if count != 1 else ''} "
                        f"that hold{'s' if count == 1 else ''} it.")
                for row in item.get('downloads') or []:
                    if row['key'] in held['holders']:
                        row['status'] = 'rehearsed'
            item.update(status='rehearsed', step=None, message=(
                f"Test mode: would unmonitor it in {service} and delete "
                f"{plan['files']} file{'s' if plan['files'] != 1 else ''} "
                f"({size_words} freed).{held_words}{also} Nothing was changed."))
            record('storage.remote_delete_rehearsal',
                   f"Rehearsed deleting {item['label']} from the remote server",
                   target_type='remote_space', target_id=item['key'],
                   target_label=item['label'], detail=detail)
            return None

        item['step'] = 1
        self._save(job)
        if season is None:
            done, words = adapter.unmonitor_movie(plan['_service_id'])
        else:
            done, words = adapter.unmonitor_season(plan['_service_id'], season)
        if not done:
            item.update(status='failed', step=None, message=(
                f"Could not unmonitor it in {service} ({words}). Nothing was deleted."))
            record_failure('storage.remote_delete',
                           f"Could not delete {item['label']} from the remote server",
                           target_type='remote_space', target_id=item['key'],
                           target_label=item['label'], detail=dict(detail, error=words))
            return None

        item['step'] = 2
        self._save(job)
        if season is None:
            done, words = adapter.delete_movie_file(plan['_file_ids'][0])
        else:
            done, words = adapter.delete_episode_files(plan['_file_ids'])
        if not done:
            item.update(status='failed', step=None, message=(
                f"{service} did not delete it ({words}). It is unmonitored in {service}; "
                f"its files are still on the remote server."))
            record_failure('storage.remote_delete',
                           f"Could not delete {item['label']} from the remote server",
                           target_type='remote_space', target_id=item['key'],
                           target_label=item['label'], detail=dict(detail, error=words))
            return None

        item['step'] = 3
        self._save(job)
        left, checked, answered = self._confirm_gone(plan)
        if not left and not (checked or answered):
            item.update(status='failed', step=None, message=(
                f"{service} accepted the delete, but neither {service} nor the remote server "
                f"could be read afterwards, so it is not confirmed. It is unmonitored in "
                f"{service}. Check it by hand."))
            record_failure('storage.remote_delete',
                           f"Could not confirm deleting {item['label']} from the remote server",
                           target_type='remote_space', target_id=item['key'],
                           target_label=item['label'], detail=dict(detail, unconfirmed=True))
            return None
        if left:
            item.update(status='failed', step=None, message=(
                f"{service} accepted the delete, but {left} file{'s' if left != 1 else ''} "
                f"{'is' if left == 1 else 'are'} still on the remote server. Check "
                f"{service}."))
            record_failure('storage.remote_delete',
                           f"Deleted only part of {item['label']} from the remote server",
                           target_type='remote_space', target_id=item['key'],
                           target_label=item['label'], detail=dict(detail, files_left=left))
            return None

        # With the remote server unread, what a download still holds is not
        # known, so neither is what this freed. Count nothing and say so.
        freed = plan['frees_bytes'] if not unread else 0
        job['freed_bytes'] += freed
        item.update(status='deleted', step=None, freed_bytes=freed, freed_known=not unread,
                    message=(
            (f"Freed {size_words}.{held_words}" if not unread
             else 'Deleted. How much it freed could not be read.')
            + ('' if checked else f" Confirmed by {service} only: the remote server could "
                                  f"not be read.")
            + ('' if answered else f" Confirmed on the remote server only: {service} did not "
                                   f"answer.")))
        self._history(plan, item['label'])
        record('storage.remote_delete',
               f"Deleted {item['label']} from the remote server",
               target_type='remote_space', target_id=item['key'], target_label=item['label'],
               detail=dict(detail, freed_bytes=freed, freed_known=not unread))
        if held['holders']:
            item.update(status='running', step=4)
            self._save(job)
            try:
                self._remove_holders(job, item, held['holders'])
            finally:
                item.update(status='deleted', step=None)
        return None

    # ------------------------------------- the downloads that held it (2.4.1)

    def _remove_holders(self, job: Dict[str, Any], item: Dict[str, Any],
                        keys: List[str]) -> None:
        """Remove the downloads an admin accepted, now that the library files are gone.

        A download something else still uses is left for the end of the run:
        the other season it holds may be next in line.
        """
        rows = {row['key']: row for row in item.get('downloads') or []}
        for key in keys:
            row = rows.get(key)
            if row is None:
                continue
            result = self._holders_done.get(key)
            if result is None:
                try:
                    result = self.downloads.remove_holder(key, False)
                except Exception as error:  # noqa: BLE001 - the season is already deleted
                    log.exception('Could not remove the download %s', key)
                    result = {'status': 'failed', 'freed': 0,
                              'words': f"Stopped by an error ({error})."}
                if result['status'] == 'pending':
                    row.update(status='pending', why=result.get('words') or '')
                    self._holders_pending.append((item, row))
                    continue
                self._holders_done[key] = result
                self._holder_result(job, item, row, result, counted=True)
            else:
                self._holder_result(job, item, row, result, counted=False)
        self._holder_words(item)

    @staticmethod
    def _holder_result(job, item, row, result, counted: bool) -> None:
        row.update(status=result['status'], why=result.get('words') or '')
        if result['status'] == 'removed' and not row.get('only_history'):
            # False when the torrent went and its files stayed for another one.
            # A usenet job with only a history line never had files to go.
            row['files_gone'] = int(result.get('freed') or 0) > 0
        if result['status'] == 'removed' and counted:
            freed = int(result.get('freed') or 0)
            row['freed_bytes'] = freed
            job['freed_bytes'] += freed
            item['freed_bytes'] = int(item.get('freed_bytes') or 0) + freed
            item['downloads_freed'] = int(item.get('downloads_freed') or 0) + freed

    @staticmethod
    def _holder_words(item: Dict[str, Any]) -> None:
        """Say on the item what became of its downloads. Replaces an earlier say."""
        rows = [row for row in item.get('downloads') or [] if row.get('status')
                in ('removed', 'failed', 'pending')]
        removed = [row for row in rows if row['status'] == 'removed']
        failed = [row for row in rows if row['status'] == 'failed']
        waiting = [row for row in rows if row['status'] == 'pending']
        parts = []
        if removed:
            freed = int(item.get('downloads_freed') or 0)
            parts.append(f"Removed {len(removed)} download{'s' if len(removed) != 1 else ''}"
                         + (f", freeing {format_size(freed)} more." if freed else '.'))
        if failed:
            parts.append(f"{len(failed)} download{'s' if len(failed) != 1 else ''} could not "
                         f"be removed: {failed[0].get('why') or 'no reason given'}")
        if waiting:
            parts.append(f"{len(waiting)} download{'s' if len(waiting) != 1 else ''} "
                         f"left for the end of the run.")
        base = item.get('_message') or item.get('message') or ''
        item['_message'] = base
        item['message'] = ' '.join([base] + parts).strip()

    def _settle_holders(self, job: Dict[str, Any]) -> None:
        """Ask once more about the downloads something else used earlier in the run."""
        pending, self._holders_pending = self._holders_pending, []
        touched = []
        for item, row in pending:
            result = self._holders_done.get(row['key'])
            counted = result is None
            if result is None:
                try:
                    result = self.downloads.remove_holder(row['key'], False)
                except Exception as error:  # noqa: BLE001
                    log.exception('Could not remove the download %s', row['key'])
                    result = {'status': 'failed', 'freed': 0,
                              'words': f"Stopped by an error ({error})."}
                if result['status'] == 'pending':
                    result = {'status': 'kept', 'freed': 0,
                              'words': 'Something outside this cleanup still uses it.'}
                self._holders_done[row['key']] = result
            self._holder_result(job, item, row, result, counted=counted)
            if item not in touched:
                touched.append(item)
        for item in touched:
            self._holder_words(item)
        for item in job['items']:
            item.pop('_message', None)

    def _confirm_gone(self, plan: Dict[str, Any]) -> Tuple[int, bool, bool]:
        """(files still there, the remote disk was read, the service answered).

        Nothing left only counts when at least one side said so. With both
        unreadable there is nothing to go on, so it keeps asking and, if that
        never changes, the caller reports the delete as unconfirmed.
        """
        adapter, season = plan['_adapter'], plan['season_number']
        left, checked, answered = 0, False, False
        for attempt in range(CONFIRM_TRIES):
            if season is None:
                ok, row = adapter.item(plan['_service_id'])
                answered = bool(ok and row)
                listed = 1 if (answered and row.get('hasFile')) else 0
            else:
                ok, files = adapter.episode_files(plan['_service_id'])
                answered = bool(ok)
                ids = set(plan['_file_ids'])
                listed = sum(1 for f in files if f.get('id') in ids) if answered else 0
            found, _ = self._stat(plan['_paths'])
            checked = found is not None and bool(plan['_paths'])
            on_disk = len(found) if found else 0
            left = max(listed, on_disk)
            if not left and (checked or answered):
                break
            if attempt + 1 < CONFIRM_TRIES:
                self._sleep(CONFIRM_WAIT_SECONDS)
        return left, checked, answered

    def _history(self, plan: Dict[str, Any], label: str) -> None:
        """One line on each matching file here: its remote copy is gone."""
        if self.media_files is None:
            return
        actor = current_actor()
        for media_type, rel_path in plan['_local']:
            try:
                row = self.media_files.get_by_path(media_type, rel_path)
                if not row or row.get('state') == STATE_REMOVED:
                    continue
                self.media_files.record(KIND_REMOTE_REMOVED, media_type, rel_path, actor=actor,
                                        summary='Deleted from the remote server. '
                                                'This copy is untouched.')
            except Exception:  # noqa: BLE001 - history must never break a run
                log.exception('Could not add file history for %s', label)

    def _finish(self, job: Dict[str, Any]) -> None:
        items = job['items']
        deleted = [i for i in items if i['status'] == 'deleted']
        skipped = [i for i in items if i['status'] == 'skipped']
        failed = [i for i in items if i['status'] == 'failed']
        if self.downloads is not None:
            try:
                self._settle_holders(job)
            except Exception:  # noqa: BLE001 - the run must still close
                log.exception('Could not settle the downloads of a remote cleanup')
        job['status'] = DONE
        job['finished_at'] = self.clock().isoformat()
        self._list = None

        percent = None
        if deleted and self.monitor is not None:
            # Read the quota again, so the page and any open alert are current.
            try:
                self.monitor.check()
                latest = self.monitor.store.latest('remote', ok_only=True) or {}
                used, free = latest.get('used_bytes'), latest.get('free_bytes')
                if used is not None and free is not None and (used + free):
                    percent = round(100.0 * used / (used + free), 1)
            except Exception:  # noqa: BLE001
                log.exception('Could not re-read the remote disk after a cleanup')
        job['remote_percent'] = percent

        if job['rehearsal']:
            job['message'] = 'Test mode: nothing was deleted or unmonitored.'
        elif deleted:
            job['message'] = self._freed(job, deleted)[0]
        else:
            job['message'] = 'Nothing was deleted.'
        self._save(job)
        self._emit('storage_changed', {})
        if deleted and not job['rehearsal']:
            if self.downloads is not None:
                try:
                    self.downloads.after_run()
                except Exception:  # noqa: BLE001
                    log.exception('Could not tell the downloads list about a cleanup')
            self._announce(job, deleted, skipped, failed, percent)

    @staticmethod
    def _freed(job: Dict[str, Any], deleted: List[Dict[str, Any]]) -> Tuple[str, str, str]:
        """What a run freed as (sentence, message title, headline words).

        An item deleted while the remote server could not be read has no known
        size, so "Freed 0" would be wrong: the run says what it does know.
        """
        size = format_size(job['freed_bytes'])
        unknown = sum(1 for item in deleted if item.get('freed_known') is False)
        if not unknown:
            return f"Freed {size}.", f"Freed {size} on the remote server", f"FREED {size}"
        if unknown == len(deleted):
            return (f"Deleted {unknown}. How much that freed could not be read: the remote "
                    f"server did not answer.",
                    f"Deleted {unknown} from the remote server", f"DELETED {unknown}")
        return (f"Freed at least {size}. {unknown} more deleted, how much "
                f"{'it' if unknown == 1 else 'they'} freed could not be read.",
                f"Freed at least {size} on the remote server", f"FREED AT LEAST {size}")

    def _announce(self, job, deleted, skipped, failed, percent) -> None:
        try:
            from services.connectors.events import SUCCESS, Event, Field, headline
            notify = self._notify
            if notify is None:
                from services.connectors import notify as default_notify
                notify = default_notify
            names = [i['label'] for i in deleted]
            shown = '\n'.join(names[:12]) + (f"\n… and {len(names) - 12} more"
                                             if len(names) > 12 else '')
            seeding = sum(_still_seeding(i) for i in deleted)
            fields = [('Deleted', shown), ('By', job.get('actor_name') or '')]
            # One download can be on several seasons' rows. What it freed is
            # written on one of them only, so take the figure, not the last row.
            gone: Dict[str, int] = {}
            for i in deleted:
                for row in i.get('downloads') or []:
                    if row.get('status') == 'removed':
                        gone[row['key']] = max(gone.get(row['key'], 0),
                                               int(row.get('freed_bytes') or 0))
            if gone:
                fields.append(('Downloads removed', (
                    f"{len(gone)}, freeing {format_size(sum(gone.values()))}")))
            if seeding:
                fields.append(('Still seeding', f"{format_size(seeding)} frees when its "
                                                f"torrents are removed"))
            if skipped or failed:
                fields.append(('Not deleted', f"{len(skipped)} skipped, {len(failed)} failed"))
            if percent is not None:
                fields.append(('Remote server', f"{percent:g}% full now"))
            _, title, words = self._freed(job, deleted)
            notify(Event(
                key='storage.cleanup', severity=SUCCESS,
                title=title,
                summary=(f"{len(deleted)} season{'s' if len(deleted) != 1 else ''} or films "
                         f"deleted from the remote server. The media server's copies are "
                         f"untouched."),
                fields=tuple(Field(n, v, inline=len(v) <= 40) for n, v in fields if v),
                author=headline('REMOTE CLEANUP', words)))
        except Exception:  # noqa: BLE001 - a message must never break a run
            log.exception('Could not announce the remote cleanup')
