#!/usr/bin/env python3
"""
Leftover downloads: what the download clients' folders on the remote server
hold, what of it nothing uses any more, and the delete an admin runs from it
(2.4.1).

It follows the Remote space run it sits beside, and the same rules:

  * Nothing is ever removed on DragonCP's own initiative. A run exists only
    because an admin ticked downloads, read the review and entered their
    password.
  * A private-tracker torrent is never removed, and a torrent whose tracker
    type is not known is treated as private.
  * A download the library still uses is not removed from here. It goes with
    its season on the Library tab, and only when nothing else uses it.
  * A torrent is removed through qBittorrent, a failed usenet job through
    SABnzbd. Only what neither client can remove (a finished usenet job's
    folder, a folder no client lists) is deleted over SSH, one checked path
    at a time.
  * A torrent's files are never deleted while another torrent seeds the same
    files. It is taken off qBittorrent and the files stay.
  * Every item is read again right before it is touched. Anything that
    changed since the review is skipped, and the rest carry on.
  * In test mode a run is a rehearsal: every check is made, nothing is sent.
  * A run cut short by a restart is closed and left for a person.

It also keeps the remote measurement the list is built from, watches the two
clients, and says what the measured space adds up to.
"""

import logging
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from actor import acting_as, current_actor
from activity_log import record, record_failure, record_refusal
from env_flags import test_mode_enabled
from models.media_title import SOURCE_RADARR, SOURCE_SONARR
from models.remote_space import DONE, KIND_DOWNLOADS, RUNNING
from services.downloads import clients as c
from services.downloads import entries as e
from services.downloads import measure as m
from services.downloads import remove
from services.downloads import trackers as t
from services.remote_space import links
from services.storage.service import format_size
from telemetry import afresh, carry, event, job_ended, job_step
import timeutil

log = logging.getLogger('dragoncp.downloads')

JOB_NAME = 'downloads_check'
CHECK_INTERVAL_SECONDS = 900.0
#: How old a measurement may get before the scheduler takes a new one.
MEASURE_EVERY = timedelta(hours=6)
#: The least time between two measurements a person asks for.
MEASURE_SPACING = timedelta(minutes=10)
#: After a measurement that failed, the scheduler waits this long to try again.
MEASURE_RETRY = timedelta(hours=1)
MEASURE_TIMEOUT_SECONDS = 600
MEASURE_MAX_BYTES = 256 * 1024 * 1024
#: How long a client must stay down, paused or in error before anyone is told.
TELL_AFTER = timedelta(minutes=30)
#: A summary older than this no longer stands in for the disk.
SUMMARY_FOR = timedelta(hours=24)

MAX_ITEMS = 100
LIST_TTL_SECONDS = 120
RUN_READ_SECONDS = 15
CONFIRM_TRIES = 6
CONFIRM_WAIT_SECONDS = 2.0
#: Torrents asked for their tracker type in one background pass.
PRIVACY_PER_PASS = 150
#: Torrents without a folder of their own whose files are listed in one build.
FILE_LISTS_PER_BUILD = 100
#: File lists one removal may ask for on the spot, for torrents the list has
#: not read yet. Past it, an unread torrent counts as sharing: files are kept.
FILE_LISTS_PER_REMOVAL = 40
#: How long Prowlarr's list of trackers is used before it is asked again, and
#: how long after a failed ask.
TRACKER_NAMES_FOR = timedelta(hours=6)
TRACKER_NAMES_RETRY = timedelta(minutes=30)
#: Torrents with no tracker on their row that are asked for it in one pass.
TRACKERS_PER_PASS = 100
PROWLARR = 'prowlarr'

_ROOT_KEYS = (('movies', 'MOVIE_PATH'), ('tvshows', 'TVSHOW_PATH'), ('anime', 'ANIME_PATH'))

GIB = 1024 ** 3


class Refused(Exception):
    """A request that cannot go ahead, with the sentence to show and its status."""

    def __init__(self, message: str, status: int = 400, code: str = ''):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def _parse(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _does(entry: Dict[str, Any]) -> str:
    if entry['kind'] == e.TORRENT:
        if entry['files'] == 0:
            return 'Taken off qBittorrent. It has no files on the remote server.'
        return 'Removed from qBittorrent together with its files.'
    if entry['kind'] == e.USENET:
        if entry['phase'] == c.FAILED and entry['files'] == 0:
            return 'Taken off SABnzbd. It has no files on the remote server.'
        if entry['phase'] == c.FAILED:
            return 'Taken off SABnzbd together with what it left behind.'
        return ('Its folder is deleted on the remote server, then the job is taken off '
                'SABnzbd\'s history.')
    return 'Deleted on the remote server. No download client lists it.'


def _label(entry: Dict[str, Any]) -> str:
    return entry['name']


def _shared_words(count: int) -> str:
    return (f"{_plural(count, 'other torrent')} still seed{'s' if count == 1 else ''} the "
            f"same files, so they stay. This one is only taken off qBittorrent.")


def _keep_files(plan: Dict[str, Any], count: int) -> None:
    """Say on a plan that removing it frees nothing: others still seed its files."""
    plan['frees_bytes'] = 0
    plan['warnings'] = [w for w in plan['warnings'] if w.get('kind') != 'shared'] + [
        {'kind': 'shared', 'text': _shared_words(count)}]


def _sibling(entry: Dict[str, Any], how: str = 'same') -> Dict[str, Any]:
    """Another download on the same files, as the pop-ups list it.

    `how` is `same` when it seeds the very same files, and `links` when it
    has hard links to them in a folder of its own.
    """
    return dict({name: entry[name] for name in (
        'key', 'kind', 'name', 'client_name', 'tracker', 'tracker_name', 'private',
        'privacy_by', 'state', 'why', 'can_pick', 'bytes', 'seeding', 'up_speed', 'ratio',
        'uploaded_bytes', 'seeding_seconds')}, how=how)


def _seen(plan: Dict[str, Any]) -> str:
    """What a review showed of one download: its verdict and what is in it."""
    return f"{plan['state']}|{plan['files']}|{plan['bytes']}"


class Downloads:
    def __init__(self, config, store, jobs, *, index=None, session=None, monitor=None,
                 alerts=None, settings=None, socketio=None,
                 clock: Optional[Callable[[], datetime]] = None, notify=None,
                 test_mode: Optional[bool] = None,
                 sleep: Callable[[float], None] = time.sleep,
                 lock: Optional[threading.Lock] = None):
        self.config = config
        self.store = store
        #: The Remote space store: runs of both kinds live in one table.
        self.jobs = jobs
        self.index = index
        self.session = session
        self.monitor = monitor
        self.alerts = alerts
        self.settings = settings
        self.socketio = socketio
        self.scheduler = None
        #: Called after a measurement is stored, so pages built from it refresh.
        self.on_measured: Optional[Callable[[], None]] = None
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._notify = notify
        self._test_mode = test_mode
        self._sleep = sleep
        #: Shared with Remote space, so a run of either kind starts alone.
        self._lock = lock or threading.Lock()
        self._measure_lock = threading.Lock()
        self._measure: Optional[m.Measure] = None
        self._measure_loaded = False
        self._measure_wanted = False
        self._measure_tried: Optional[datetime] = None
        self._measure_error = ''
        self._built: Optional[Tuple[float, Dict[str, Any]]] = None
        #: torrent hash -> its files' names inside the torrent, as qBittorrent
        #: lists them. Joined to where the torrent is saved each time they are
        #: used, so a torrent that moved is read where it is now.
        self._file_names: Dict[str, List[str]] = {}
        #: torrent hash -> its tracker's host, for torrents whose row has none
        #: (qBittorrent leaves it empty on some stopped torrents).
        self._tracker_hosts: Dict[str, str] = {}
        #: What Prowlarr knows of each tracker's domain, and when it was read.
        self._tracker_map: Optional[Dict[str, Dict[str, str]]] = None
        self._tracker_map_at: Optional[datetime] = None
        self._tracker_map_tried: Optional[datetime] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def rehearsing(self) -> bool:
        return test_mode_enabled() if self._test_mode is None else bool(self._test_mode)

    # ------------------------------------------------------------ plumbing

    def _adapter(self, connector_id: str):
        if self.index is None:
            return None
        try:
            return self.index._adapter(connector_id)
        except Exception:  # noqa: BLE001 - no adapter reads as not connected
            return None

    def _library_roots(self) -> Dict[str, str]:
        roots = {}
        for media_type, key in _ROOT_KEYS:
            try:
                value = str(self.config.get_all_config().get(key) or '').strip()
            except Exception:  # noqa: BLE001 - unreadable reads as not set
                value = ''
            if value:
                roots[media_type] = value.rstrip('/')
        return roots

    def _manager(self):
        """The shared SSH session, or (None, why) when it cannot be used now."""
        if self.session is None:
            return None, 'No SSH session to the remote server'
        try:
            return self.session.ensure(), ''
        except Exception as error:  # noqa: BLE001 - SessionUnavailable carries the sentence
            return None, getattr(error, 'message', '') or str(error)

    def _emit(self, event: str, payload: Dict[str, Any]) -> None:
        if self.socketio is None:
            return
        try:
            self.socketio.emit(event, payload)
        except Exception:  # noqa: BLE001 - a missed live update; the poll catches up
            pass

    def _alerts_on(self) -> bool:
        try:
            return bool(self.settings.get_bool('STORAGE_ALERTS_ENABLED', True))
        except Exception:  # noqa: BLE001 - unreadable keeps the alerts on
            return True

    def _now_seconds(self) -> float:
        return self.clock().timestamp()

    # ---------------------------------------------------------- the clients

    def _reads(self) -> Dict[str, c.ClientRead]:
        reads: Dict[str, c.ClientRead] = {}
        for client, reader in ((c.QBITTORRENT, c.read_qbittorrent),
                               (c.SABNZBD, c.read_sabnzbd)):
            try:
                reads[client] = reader(self._adapter(client))
            except Exception as error:  # noqa: BLE001 - one client must not hide the other
                log.exception('Could not read %s', client)
                reads[client] = c.ClientRead(client, connected=True,
                                             error=f"Could not be read ({error})")
        return reads

    def _tracked(self) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
        """What Sonarr and Radarr have in their queues, by download id."""
        tracked: Dict[str, Dict[str, Any]] = {}
        unread: List[str] = []
        for source in (SOURCE_SONARR, SOURCE_RADARR):
            adapter = self._adapter(source)
            if adapter is None:
                continue
            name = source.title()
            try:
                ok, rows = adapter.queue_all()
            except Exception:  # noqa: BLE001 - not ok: nothing is decided from it
                ok, rows = False, []
            if not ok:
                unread.append(name)
                continue
            for row in rows:
                download_id = str(row.get('downloadId') or '').strip().lower()
                if not download_id:
                    continue
                verdict = adapter.classify_row(row)
                held = tracked.get(download_id)
                if held is None or (verdict.get('holds') and not held.get('holds')):
                    tracked[download_id] = {'holds': bool(verdict.get('holds')),
                                            'service': name,
                                            'why': str(verdict.get('why') or '')}
        return tracked, unread

    def _file_paths(self, reads: Dict[str, c.ClientRead],
                    roots: List[Dict[str, Any]]) -> Dict[str, List[str]]:
        """Each file of the torrents that have no folder of their own."""
        read = reads.get(c.QBITTORRENT)
        if read is None or not read.live:
            return {}
        shared = {folder for one in reads.values() if one.live for folder in one.folders}
        shared.update(root['path'] for root in roots)
        adapter = None
        asked = 0
        out: Dict[str, List[str]] = {}
        for torrent in read.downloads:
            if torrent['content_path'] not in shared:
                continue
            ask = torrent['id'] not in self._file_names and asked < FILE_LISTS_PER_BUILD
            if ask:
                adapter = adapter or self._adapter(c.QBITTORRENT)
                asked += 1
            known = self._files_of(adapter if ask else None, torrent['id'],
                                   torrent['save_path'])
            if known is not None:
                out[torrent['id']] = known
        return out

    def _files_of(self, adapter, torrent_id: str, save_path: Any) -> Optional[List[str]]:
        """The full paths of one torrent's files. None when they are not known.

        Asked of qBittorrent once per torrent, and only when an `adapter` is
        given; after that the names are kept and joined to `save_path`.
        """
        folder = m.clean(save_path)
        if not folder:
            return None
        names = self._file_names.get(torrent_id)
        if names is None:
            if adapter is None:
                return None
            try:
                answer = adapter.files(torrent_id)
            except Exception:  # noqa: BLE001 - unread is an answer here
                return None
            if answer is None or not answer.ok:
                return None
            names = [str(row.get('name')) for row in answer.data
                     if isinstance(row, dict) and row.get('name')]
            self._file_names[torrent_id] = names
        paths = [m.clean(f"{folder}/{name}") for name in names]
        return [path for path in paths if path]

    def _forget_gone(self, read: Optional[c.ClientRead]) -> None:
        """Drop what is kept about torrents qBittorrent no longer has.

        Only on a live answer that lists torrents: an empty list from a client
        that is starting up must not throw away what was asked one by one.
        """
        if read is None or not read.live or not read.downloads:
            return
        listed = {str(torrent['id']).lower() for torrent in read.downloads}
        self.store.forget_privacy(listed)
        for kept in (self._file_names, self._tracker_hosts):
            for torrent_id in [known for known in kept if known not in listed]:
                del kept[torrent_id]

    # ---------------------------------------------------------- the trackers

    def tracker_names(self, refresh: bool = False) -> Dict[str, Dict[str, str]]:
        """What Prowlarr knows of each tracker's domain: its name, its privacy.

        One call to Prowlarr every six hours, which reads its own list and
        reaches no indexer. The last answer is kept, in the database too: when
        Prowlarr is off or silent, a tracker it called private stays private.
        """
        now = self.clock()
        if self._tracker_map is None:
            try:
                stored = self.store.trackers()
            except Exception:  # noqa: BLE001 - asked again from the client
                stored = {}
            sites = stored.get('sites')
            self._tracker_map = sites if isinstance(sites, dict) else {}
            self._tracker_map_at = _parse(stored.get('at'))
        fresh = (self._tracker_map_at is not None
                 and now - self._tracker_map_at < TRACKER_NAMES_FOR)
        tried = (self._tracker_map_tried is not None
                 and now - self._tracker_map_tried < TRACKER_NAMES_RETRY)
        if (fresh or tried) and not refresh:
            return self._tracker_map
        self._tracker_map_tried = now
        adapter = self._adapter(PROWLARR)
        if adapter is None:
            return self._tracker_map
        try:
            answer = adapter.indexers()
        except Exception:  # noqa: BLE001 - no answer keeps the last one
            return self._tracker_map
        if not answer.ok or not isinstance(answer.data, list):
            return self._tracker_map
        found = t.from_indexers(answer.data)
        if not found and self._tracker_map:
            return self._tracker_map    # an empty answer never clears what was known
        self._tracker_map, self._tracker_map_at = found, now
        try:
            self.store.set_trackers({'at': now.isoformat(), 'sites': found})
        except Exception:  # noqa: BLE001
            log.exception('Could not store the tracker names')
        return found

    def tracker_names_at(self) -> Optional[str]:
        return self._tracker_map_at.isoformat() if self._tracker_map_at else None

    def _top_up_trackers(self, read: Optional[c.ClientRead], limit: int) -> int:
        """Ask qBittorrent for the tracker of torrents whose row names none."""
        if read is None or not read.live or limit <= 0:
            return 0
        blank = [torrent for torrent in read.downloads
                 if not torrent['tracker'] and torrent['id'] not in self._tracker_hosts]
        if not blank:
            return 0
        adapter = self._adapter(c.QBITTORRENT)
        if adapter is None:
            return 0
        asked = 0
        for torrent in blank[:limit]:
            asked += 1
            try:
                answer = adapter.trackers(torrent['id'])
            except Exception:  # noqa: BLE001 - asked again at the next look
                continue
            if not answer.ok:
                continue
            hosts = [t.host(row.get('url')) for row in answer.data
                     if isinstance(row, dict)
                     and not str(row.get('url') or '').startswith('** [')]
            # Remembered even when it has none, so it is not asked every pass.
            self._tracker_hosts[torrent['id']] = next((h for h in hosts if h), '')
        return asked

    def _with_trackers(self, reads: Dict[str, c.ClientRead]) -> None:
        """Put the remembered tracker on torrents whose row names none."""
        read = reads.get(c.QBITTORRENT)
        if read is None or not self._tracker_hosts:
            return
        for torrent in read.downloads:
            if not torrent['tracker']:
                torrent['tracker'] = self._tracker_hosts.get(torrent['id'], '')

    def _top_up_privacy(self, read: Optional[c.ClientRead], limit: int) -> int:
        """Ask qBittorrent for the tracker type of torrents not asked before."""
        if read is None or not read.live or limit <= 0:
            return 0
        known = self.store.privacy()
        adapter = self._adapter(c.QBITTORRENT)
        if adapter is None:
            return 0
        asked = 0
        for torrent in read.downloads:
            if torrent['private'] is not None or torrent['id'] in known:
                continue
            if asked >= limit:
                break
            asked += 1
            try:
                answer = adapter.is_private(torrent['id'])
            except Exception:  # noqa: BLE001 - unknown: handled as private
                answer = None
            if answer is not None:
                self.store.set_privacy(torrent['id'], answer)
        if asked:
            self._built = None
        return asked

    # ---------------------------------------------------------- the measure

    def measurement(self) -> Optional[m.Measure]:
        if not self._measure_loaded:
            try:
                self._measure = m.Measure.from_dict(self.store.measure())
            except Exception:  # noqa: BLE001
                log.exception('Could not load the remote measurement')
                self._measure = None
            self._measure_loaded = True
        return self._measure

    def _measure_age(self) -> Optional[timedelta]:
        taken = _parse(self.store.measure_at())
        return (self.clock() - taken) if taken else None

    def measure(self, reads: Optional[Dict[str, c.ClientRead]] = None) -> Dict[str, Any]:
        """Read the remote folders once and keep the result. Never raises."""
        began = time.monotonic()
        result = self._measure_once(reads)
        job_step(log, 'downloads.measured', 'The remote folders were measured',
                 'done' if result['ok'] else 'skipped' if result.get('busy') else 'failed',
                 result['message'], files=result.get('files'), seconds=round(time.monotonic() - began, 1))
        return result

    def _measure_once(self, reads: Optional[Dict[str, c.ClientRead]]) -> Dict[str, Any]:
        if not self._measure_lock.acquire(blocking=False):
            return {'ok': False, 'busy': True, 'message': 'A measurement is already running.'}
        try:
            self._measure_tried = self.clock()
            reads = reads if reads is not None else self._reads()
            silent = [read.name for read in reads.values() if read.connected and not read.live]
            if silent:
                return self._measure_failed(
                    f"{' and '.join(silent)} did not answer, so the download folders are "
                    f"not known. The last measurement is kept.")
            folders = {read.client: read.folders for read in reads.values() if read.live}
            roots, skipped = m.plan_roots(self._library_roots(), folders)
            if not roots:
                return self._measure_failed('No remote library folder is set in Settings.')
            manager, why = self._manager()
            if manager is None:
                return self._measure_failed(f"Could not reach the remote server. {why}")
            try:
                code, out, err = manager.run_command(
                    m.command([root['path'] for root in roots]),
                    timeout=MEASURE_TIMEOUT_SECONDS, max_bytes=MEASURE_MAX_BYTES)
            except Exception as error:  # noqa: BLE001
                return self._measure_failed(f"Could not read the remote server ({error}).")
            files, complete, states = m.parse(out)
            if not complete:
                return self._measure_failed(
                    'Reading the remote folders did not finish '
                    f"({err or f'exit {code}'}). The last measurement is kept.")
            taken = m.Measure(at=self.clock().isoformat(), roots=roots, files=files,
                              skipped=skipped, unread=m.unread_roots(roots, states))
            self.store.set_measure(taken.as_dict())
            self._measure, self._measure_loaded = taken, True
            self._measure_error = ''
            self._built = None
            count = sum(len(rows) for rows in files.values())
            library = {root['path'] for root in taken.library_roots()}
            if not library.intersection(taken.unread):
                try:
                    self.jobs.set_links({'at': taken.at, 'folders': taken.link_folders(),
                                         'files': count})
                except Exception:  # noqa: BLE001
                    log.exception('Could not store what is still seeding')
            if self.on_measured is not None:
                try:
                    self.on_measured()
                except Exception:  # noqa: BLE001
                    log.exception('Could not pass a new measurement on')
            message = f"Measured {count} files on the remote server."
            if taken.unread:
                message += (f" Part of {', '.join(taken.unread)} could not be read, so "
                            f"nothing is offered for removal.")
            return {'ok': True, 'message': message, 'files': count}
        finally:
            self._measure_lock.release()

    def _measure_failed(self, message: str) -> Dict[str, Any]:
        self._measure_error = message
        return {'ok': False, 'message': message}

    def measure_now(self) -> Dict[str, Any]:
        """A person asked for a fresh measurement. Spaced, and in the background."""
        now = self.clock()
        times = [t for t in (self._measure_tried, _parse(self.store.measure_at())) if t]
        last = max(times) if times else None
        if last is not None and now - last < MEASURE_SPACING:
            wait = int((MEASURE_SPACING - (now - last)).total_seconds() // 60) + 1
            raise Refused(f"The remote server was measured a moment ago. Try again in "
                          f"{_plural(wait, 'minute')}.", 429)
        if self._measure_lock.locked():
            raise Refused('A measurement is already running.', 409)
        self._measure_wanted = True
        if self.scheduler is None:
            result = self.check()
            return {'started': False, 'message': result.get('summary') or ''}
        if not self.scheduler.run_now(JOB_NAME):
            return {'started': True, 'message': 'The download check is running; the '
                                                'measurement follows it.'}
        return {'started': True, 'message': 'Measuring the remote server. This can take a '
                                            'few minutes.'}

    # ------------------------------------------------------- the scheduler

    def scheduler_job(self):
        from services.scheduler import Job
        return Job(name=JOB_NAME, label='Download clients check',
                   description='Asks qBittorrent and SABnzbd whether they are well, measures '
                               'the remote folders every six hours, and works out which '
                               'downloads nothing uses.',
                   interval=lambda: CHECK_INTERVAL_SECONDS, run=self.check,
                   first_run_delay=150.0)

    def check(self) -> Dict[str, Any]:
        """One pass: the clients' health, a measurement when one is due, the totals."""
        reads = self._reads()
        connected = [read for read in reads.values() if read.connected]
        try:
            self._health(reads)
        except Exception:  # noqa: BLE001 - a message must never stop the measurement
            log.exception('Could not judge the download clients')

        parts: List[str] = []
        age = self._measure_age()
        tried = self._measure_tried
        # By itself only when a client is connected, and not straight after a
        # failure. A person asking is always answered.
        due = bool(connected) and (age is None or age >= MEASURE_EVERY) and (
            tried is None or self.clock() - tried >= MEASURE_RETRY
            or not self._measure_error)
        if due or self._measure_wanted:
            try:
                result = self.measure(reads)
            finally:
                self._measure_wanted = False
            parts.append(result['message'])
        try:
            self._forget_gone(reads.get(c.QBITTORRENT))
            self._top_up_privacy(reads.get(c.QBITTORRENT), PRIVACY_PER_PASS)
            self._top_up_trackers(reads.get(c.QBITTORRENT), TRACKERS_PER_PASS)
            built = self._build(reads=reads)
            self._built = (time.monotonic(), built)
            self._store_summary(built)
        except Exception:  # noqa: BLE001
            log.exception('Could not work out the leftover downloads')
        self._emit('downloads_changed', {})
        self._emit('storage_changed', {})

        live = sum(1 for read in connected if read.live)
        if connected:
            parts.insert(0, f"{live} of {len(connected)} download clients answered")
        else:
            parts.insert(0, 'No download client is connected')
        return {'ok': True, 'summary': ' · '.join(part for part in parts if part)}

    # --------------------------------------------------------------- health

    def _problem(self, read: c.ClientRead) -> Optional[Tuple[str, str, str]]:
        """(kind, title, sentence) for what a client says is wrong with itself."""
        health = read.health or {}
        if read.client == c.SABNZBD:
            if health.get('paused') and health.get('waiting'):
                text = (f"SABnzbd is paused with {_plural(health['waiting'], 'job')} waiting. "
                        f"It pauses itself when the disk is nearly full.")
                reason = self._sab_warning()
                if reason:
                    text += f" Its last warning: {reason}"
                return 'paused', 'SABnzbd is paused', text
            return None
        errors = int(health.get('errors') or 0)
        if errors:
            return ('errors', f"{_plural(errors, 'torrent')} in error in qBittorrent",
                    f"qBittorrent reports an error for {_plural(errors, 'torrent')}. That is "
                    f"what a full disk looks like there. The public ones are listed under "
                    f"Remote space, Leftover downloads, Stuck or failed.")
        if health.get('connection') == 'disconnected' and health.get('torrents'):
            return ('disconnected', 'qBittorrent has no connection',
                    'qBittorrent says it is disconnected: nothing is downloading or seeding.')
        return None

    def _sab_warning(self) -> str:
        adapter = self._adapter(c.SABNZBD)
        if adapter is None:
            return ''
        try:
            answer = adapter.warnings()
        except Exception:  # noqa: BLE001 - no warning to show
            return ''
        if not answer.ok or not answer.data:
            return ''
        last = answer.data[-1]
        text = str(last.get('text') if isinstance(last, dict) else last or '').strip()
        return text.splitlines()[0][:200] if text else ''

    def _health(self, reads: Dict[str, c.ClientRead]) -> None:
        now = self.clock()
        state = self.store.clients()
        speak = self._alerts_on()
        for client, read in reads.items():
            mine = dict(state.get(client) or {})
            if not read.connected:
                for key in ('down', 'problem'):
                    self._clear_alert(f"client_{key}:{client}")
                state[client] = {}
                continue

            if not read.live:
                if not mine.get('down_since'):
                    event(log, 'downloads.client_changed', f'{read.name} does not answer',
                          'failed', reason=read.error or 'No answer', service=client,
                          level=logging.WARNING, facts={'now': 'not_answering'})
                since = _parse(mine.get('down_since')) or now
                mine['down_since'] = since.isoformat()
                mine['error'] = read.error
                if speak and not mine.get('down_alerted') and now - since >= TELL_AFTER:
                    mine['down_alerted'] = True
                    title = f"{read.name} is not answering"
                    text = (f"No answer since {self._clock_text(since)}"
                            f"{': ' + read.error if read.error else ''}. What it holds on the "
                            f"remote server cannot be read until it answers.")
                    self._open_alert(f"client_down:{client}", title, text, 'warning')
                    self._send('downloads.client_down', 'warning', title, text,
                               [('Reason', read.error or 'no answer')], read.name.upper(),
                               'NOT ANSWERING')
                state[client] = mine
                continue

            was_down = bool(mine.get('down_since'))
            if mine.get('down_alerted'):
                self._clear_alert(f"client_down:{client}")
                if speak:
                    self._send('downloads.client_recovered', 'success',
                               f"{read.name} is answering again", '', [],
                               read.name.upper(), 'ANSWERING AGAIN')
            mine.update(down_since=None, down_alerted=False, error='',
                        version=read.version or mine.get('version') or '')

            problem = self._problem(read)
            if problem is None:
                if mine.get('problem') or was_down:
                    event(log, 'downloads.client_changed', f'{read.name} is well again',
                          service=client, facts={'now': 'well'})
                if mine.get('problem_alerted'):
                    self._clear_alert(f"client_problem:{client}")
                    if speak:
                        self._send('downloads.client_recovered', 'success',
                                   f"{read.name} is well again",
                                   f"Cleared: {mine.get('problem_title') or 'its problem'}.",
                                   [], read.name.upper(), 'WELL AGAIN')
                mine.update(problem=None, problem_since=None, problem_alerted=False,
                            problem_title='')
            else:
                kind, title, text = problem
                if mine.get('problem') != kind:
                    event(log, 'downloads.client_changed', title, 'failed', reason=text,
                          service=client, level=logging.WARNING, facts={'problem': kind, 'now': kind})
                    if mine.get('problem_alerted'):
                        self._clear_alert(f"client_problem:{client}")
                    mine.update(problem=kind, problem_since=now.isoformat(),
                                problem_alerted=False)
                since = _parse(mine.get('problem_since')) or now
                mine['problem_title'] = title
                mine['problem_text'] = text
                if speak and not mine.get('problem_alerted') and now - since >= TELL_AFTER:
                    mine['problem_alerted'] = True
                    self._open_alert(f"client_problem:{client}", title, text, 'warning')
                    self._send('downloads.client_problem', 'warning', title, text,
                               [('Since', self._clock_text(since))], read.name.upper(),
                               kind.upper())
            state[client] = mine
        self.store.set_clients(state)

    def _clock_text(self, moment: datetime) -> str:
        return timeutil.date_time(moment, year=False)

    def _open_alert(self, key: str, title: str, message: str, severity: str) -> None:
        if self.alerts is None:
            return
        try:
            self.alerts.storage_open(key, title, message, severity)
        except Exception:  # noqa: BLE001
            log.exception('Could not open the alert %s', key)

    def _clear_alert(self, key: str) -> None:
        if self.alerts is None:
            return
        try:
            self.alerts.storage_clear(key)
        except Exception:  # noqa: BLE001
            log.exception('Could not close the alert %s', key)

    def _send(self, key: str, severity: str, title: str, summary: str,
              fields: List[Tuple[str, str]], topic: str, detail: str) -> None:
        try:
            from services.connectors.events import ALERTS_PAGE, Event, Field, headline
            notify = self._notify
            if notify is None:
                from services.connectors import notify as default_notify
                notify = default_notify
            if self.rehearsing:
                summary = f"{summary} (Sent by the test instance.)".strip()
            notify(Event(
                key=key, severity=severity, title=title, summary=summary,
                fields=tuple(Field(name, value, inline=len(value) <= 40)
                             for name, value in fields if value),
                author=headline(topic, detail),
                # Good news closes an alert; anything else opened one.
                link_path='' if severity == 'success' else ALERTS_PAGE))
        except Exception:  # noqa: BLE001 - a message must never break a check or a run
            log.exception('Could not announce %s', key)

    # -------------------------------------------------------------- the list

    def _build(self, reads: Optional[Dict[str, c.ClientRead]] = None) -> Dict[str, Any]:
        reads = reads if reads is not None else self._reads()
        taken = self.measurement()
        tracked, unread = self._tracked()
        files = self._file_paths(reads, taken.download_roots() if taken else [])
        self._with_trackers(reads)
        try:
            names = self.tracker_names()
        except Exception:  # noqa: BLE001 - names are a help, never a reason to fail
            log.exception('Could not read the tracker names')
            names = self._tracker_map or {}
        emptied: List[Dict[str, Any]] = []
        built = e.build(taken, reads, self.store.privacy(), files, tracked, unread,
                        self._now_seconds(), trackers=names, emptied=emptied)
        return {'entries': built, 'reads': reads, 'by_key': {x['key']: x for x in built},
                # Finished usenet jobs with nothing left but a line in SABnzbd's history.
                'emptied': {x['key']: x for x in emptied},
                'at': self.clock()}

    def _current(self, refresh: bool = False, within: float = LIST_TTL_SECONDS
                 ) -> Dict[str, Any]:
        stamp = time.monotonic()
        if not refresh and self._built and stamp - self._built[0] < within:
            return self._built[1]
        built = self._build()
        self._built = (time.monotonic(), built)
        return built

    def overview(self, refresh: bool = False) -> Dict[str, Any]:
        built = self._current(refresh)
        if refresh:
            self._store_summary(built)
        reads = built['reads']
        taken = self.measurement()
        age = self._measure_age()
        running = self.jobs.running_job()
        return {
            'items': [e.public(entry) for entry in built['entries']],
            **e.summary(built['entries']),
            'clients': {client: read.public() for client, read in reads.items()},
            'health': self.health(),
            'measured_at': taken.at if taken else None,
            'measure_age_seconds': int(age.total_seconds()) if age is not None else None,
            # From the press on: the clients are asked first, which takes seconds,
            # and a page told "no" here stops looking.
            'measuring': self._measure_wanted or self._measure_lock.locked(),
            'measure_error': self._measure_error,
            'skipped_folders': list(taken.skipped) if taken else [],
            # Folders the measurement could not read whole: nothing is offered.
            'unread_folders': list(taken.unread) if taken else [],
            'rehearsal': self.rehearsing,
            'max_items': MAX_ITEMS,
            'running_job': running['job_id'] if running else None,
            'built_at': built['at'].isoformat(),
            # Whether Prowlarr's list of trackers is in use as a second check.
            'tracker_names': {'count': len(self._tracker_map or {}),
                              'at': self.tracker_names_at()},
        }

    def details(self, key: str, tracker_limit: int = 8) -> Dict[str, Any]:
        """One download, with what is only worth asking for one at a time.

        For a torrent: how it is doing this moment, how its trackers answer,
        and every other torrent that seeds the same files. Two calls to
        qBittorrent, made when a person opens the pop-up.
        """
        entry = self._current()['by_key'].get(str(key or ''))
        if entry is None:
            raise Refused('It is no longer on the list. Refresh the list.', 404)
        built = self._current()['by_key']
        out = e.public(entry)
        out['shared'] = [_sibling(built[other]) for other in sorted(entry['_sharers'])
                         if other in built]
        # Downloads with hard links to its files, in their own folders (2.4.4).
        out['linked'] = [_sibling(built[other], 'links') for other in sorted(entry['_linked'])
                         if other in built]
        out['live'] = None
        out['trackers'] = None
        if entry['kind'] != e.TORRENT:
            return out
        adapter = self._adapter(c.QBITTORRENT)
        if adapter is None:
            return out
        try:
            listed = adapter.torrents([entry['_id']])
            row = next((r for r in (listed.data if listed.ok else [])
                        if isinstance(r, dict)
                        and str(r.get('hash') or '').lower() == entry['_id']), None)
            if row is not None:
                shaped = c.torrent(row) or {}
                out['live'] = {
                    'client_state': shaped.get('client_state') or '',
                    'seeding': shaped.get('seeding'),
                    'up_speed': shaped.get('up_speed') or 0,
                    'uploaded_bytes': shaped.get('uploaded'),
                    'ratio': shaped.get('ratio'),
                    'seeding_seconds': shaped.get('seeding_seconds'),
                    'seeds': int(c._number(row.get('num_complete'), -1)),
                    'peers': int(c._number(row.get('num_incomplete'), -1)),
                    'active_at': e._iso(shaped.get('active_at')),
                }
            answer = adapter.trackers(entry['_id'])
            if answer.ok:
                out['trackers'] = t.health(answer.data, self._tracker_map, tracker_limit)
        except Exception:  # noqa: BLE001 - the pop-up still shows what the list knew
            log.exception('Could not read the details of %s', key)
        return out

    def health(self) -> List[Dict[str, Any]]:
        """What is wrong with a client right now, for the pages that show it."""
        out = []
        for client, mine in (self.store.clients() or {}).items():
            name = c.NAMES.get(client, client)
            if not isinstance(mine, dict):
                continue
            if mine.get('down_since'):
                out.append({'client': client, 'name': name, 'kind': 'down',
                            'title': f"{name} is not answering",
                            'text': mine.get('error') or 'No answer.',
                            'since': mine.get('down_since')})
            elif mine.get('problem'):
                out.append({'client': client, 'name': name, 'kind': mine['problem'],
                            'title': mine.get('problem_title') or f"{name} has a problem",
                            'text': mine.get('problem_text') or '',
                            'since': mine.get('problem_since')})
        return out

    # ------------------------------------------------------------ the totals

    def _store_summary(self, built: Dict[str, Any]) -> None:
        taken = self.measurement()
        reads = built['reads']
        connected = [read for read in reads.values() if read.connected]
        live = bool(connected) and all(read.live for read in connected)
        data: Dict[str, Any] = {
            'at': self.clock().isoformat(),
            'measured_at': taken.at if taken else None,
            'clients_connected': len(connected),
            'clients_live': live,
            **e.summary(built['entries']),
            'buckets': e.breakdown(taken, built['entries'], live) if taken else [],
        }
        try:
            self.store.set_summary(data)
        except Exception:  # noqa: BLE001
            log.exception('Could not store the download totals')

    def breakdown(self) -> Optional[Dict[str, Any]]:
        """Where the remote space is, from the stored totals. No network."""
        summary = self.store.summary()
        if not summary.get('measured_at'):
            return None
        buckets = [dict(bucket) for bucket in summary.get('buckets') or []]
        measured = sum(int(bucket.get('bytes') or 0) for bucket in buckets)
        used = None
        if self.monitor is not None:
            try:
                latest = self.monitor.store.latest('remote', ok_only=True) or {}
                used = latest.get('used_bytes')
            except Exception:  # noqa: BLE001 - the page shows a dash
                used = None
        if used is not None:
            buckets.append({
                'key': 'other', 'label': 'Everything else',
                'bytes': max(0, int(used) - measured),
                'hint': 'Apps, settings, recycle bins and anything outside the folders '
                        'measured.'})
        taken = _parse(summary.get('measured_at'))
        return {
            'measured_at': summary.get('measured_at'),
            'age_seconds': int((self.clock() - taken).total_seconds()) if taken else None,
            'used_bytes': used,
            'measured_bytes': measured,
            'buckets': buckets,
            'removable': summary.get('removable') or {'count': 0, 'bytes': 0},
            'clients_connected': summary.get('clients_connected') or 0,
            'clients_live': bool(summary.get('clients_live')),
        }

    def reminder_hint(self) -> Optional[str]:
        """One line for the storage alerts: what could be freed right now."""
        summary = self.store.summary()
        taken = _parse(summary.get('at'))
        removable = summary.get('removable') or {}
        size = int(removable.get('bytes') or 0)
        if taken is None or self.clock() - taken > SUMMARY_FOR or size < GIB:
            return None
        return (f"{format_size(size)} in {_plural(int(removable.get('count') or 0), 'leftover download')}"
                f". Remote space → Leftover downloads.")

    # --------------------------------------------------- reading it again

    def _read_paths(self, paths: List[str]
                    ) -> Tuple[Optional[Dict[str, List[m.File]]], str]:
        """The files under exact remote paths, read now. (None, why) when unreadable."""
        wanted = [path for path in dict.fromkeys(paths) if path]
        if not wanted:
            return {}, ''
        manager, why = self._manager()
        if manager is None:
            return None, why
        found: Dict[str, List[m.File]] = {}
        for start in range(0, len(wanted), 60):
            chunk = wanted[start:start + 60]
            try:
                _code, out, err = manager.run_command(m.command(chunk), timeout=120,
                                                      max_bytes=64 * 1024 * 1024)
            except Exception as error:  # noqa: BLE001
                return None, f"Could not read the remote server ({error})"
            files, complete, states = m.parse(out)
            if not complete:
                return None, f"Could not read the remote server ({err or 'no answer'})"
            partly = [path for path, state in states.items() if state == m.PARTLY]
            if partly:
                return None, f"Not all of {partly[0]} could be read"
            found.update(files)
        return found, ''

    def _plan(self, entry: Dict[str, Any], fresh: Optional[Dict[str, List[m.File]]],
              unread: str) -> Dict[str, Any]:
        """One download as the review and the run see it: read again just now."""
        plan = {
            'key': entry['key'], 'kind': entry['kind'], 'title': entry['name'],
            'label': _label(entry), 'what': entry['client_name'] or 'No download client',
            'client': entry['client'], 'path': entry['path'],
            'files': entry['files'], 'bytes': entry['bytes'],
            'frees_bytes': entry['frees_bytes'], 'seeding_bytes': None,
            'state': entry['state'], 'why': entry['why'], 'warnings': [],
            'stop': '' if entry['can_pick'] else entry['why'], 'gone': False,
            'does': _does(entry), 'shared': [], '_entry': entry,
            '_paths': list(entry['_paths']), '_sharers': sorted(entry['_sharers']),
        }
        if plan['stop']:
            return self._with_seen(plan)
        refused = self._unsafe(entry)
        if refused:
            # Said in the review, not found out halfway through a run.
            plan['stop'] = refused
            return self._with_seen(plan)
        if fresh is None:
            plan['stop'] = (f"The remote server could not be read ({unread}), so this was "
                            f"not checked.")
            return self._with_seen(plan)

        library = self.measurement().library_files() if self.measurement() else {}
        now = self._now_seconds()
        files = single = held = 0
        newest = 0.0
        counts: Dict[str, List[int]] = {}
        for path in plan['_paths']:
            for _rel, size, _disk, names, file_id, changed in fresh.get(path, []):
                files += 1
                newest = max(newest, changed)
                if names < 2:
                    single += size
                else:
                    seen = counts.setdefault(file_id, [0, size, names])
                    seen[0] += 1
        in_library = False
        for file_id, (count, size, names) in counts.items():
            if file_id in library:
                in_library = True
            if count >= names and file_id not in library:
                single += size
            else:
                held += size
        plan.update(files=files, bytes=single + held, frees_bytes=single)
        if files == 0 and entry['files'] == 0 and (
                entry['kind'] == e.TORRENT
                or (entry['kind'] == e.USENET and entry['phase'] == c.FAILED)):
            # Judged without files: its client lost them, or it never got any.
            # There is only the download itself to take away.
            plan['bytes'] = 0
        elif files == 0:
            plan['gone'] = True
        elif in_library:
            plan.update(state=e.LIBRARY, stop='The library uses it now. Nothing is removed.')
        elif newest and now - newest < e.RECENT_SECONDS:
            plan.update(state=e.BUSY,
                        stop='Something in it changed in the last 24 hours. It is left alone.')
        elif held:
            plan['warnings'] = [{
                'kind': 'held',
                'text': f"{format_size(held)} of it has another name somewhere on the "
                        f"remote server and stays until that goes too."}]
        return self._with_seen(plan)

    @staticmethod
    def _with_seen(plan: Dict[str, Any]) -> Dict[str, Any]:
        plan['seen'] = _seen(plan)
        return plan

    def _plans(self, keys: List[str], within: float = 0.0,
               together: bool = True) -> List[Dict[str, Any]]:
        """Each picked download, read again.

        `together` reads them as one run would take them, in order: a torrent
        whose files another torrent still seeds frees nothing, and only the
        last of a group that is all here frees the space.
        """
        wanted: List[str] = []
        for key in keys or []:
            if isinstance(key, str) and key not in wanted:
                wanted.append(key)
        if not wanted:
            raise Refused('Nothing was picked.', 400)
        if len(wanted) > MAX_ITEMS:
            raise Refused(f"Pick at most {MAX_ITEMS} at a time.", 400)
        built = self._current(refresh=within <= 0, within=within)
        entries = [built['by_key'].get(key) for key in wanted]
        paths = [path for entry in entries if entry and entry['can_pick']
                 for path in entry['_paths']]
        fresh, unread = self._read_paths(paths)
        plans = []
        for key, entry in zip(wanted, entries):
            if entry is None:
                plans.append(self._with_seen({
                    'key': key, 'kind': '', 'title': '', 'label': 'No longer listed',
                    'what': '', 'client': '', 'path': '', 'files': 0, 'bytes': 0,
                    'frees_bytes': 0, 'seeding_bytes': None, 'state': e.UNREAD,
                    'why': 'It is no longer on the list.', 'warnings': [], 'stop': '',
                    'gone': True, 'does': '', 'shared': [], '_entry': None, '_paths': []}))
            else:
                plans.append(self._plan(entry, fresh, unread))
        if together:
            going = [plan['key'] for plan in plans if not plan['stop'] and not plan['gone']]
            for spot, key in enumerate(going):
                plan = next(plan for plan in plans if plan['key'] == key)
                later = set(going[spot + 1:])
                left = [other for other in plan.get('_sharers') or []
                        if other in later or other not in going]
                if left:
                    _keep_files(plan, len(left))
            # Every other torrent on the same files, by name: a person can then
            # take the whole group, and sees which of them is kept (2.4.4).
            for plan in plans:
                plan['shared'] = [
                    dict(_sibling(built['by_key'][other]), in_review=other in going)
                    for other in plan.get('_sharers') or [] if other in built['by_key']]
        return plans

    @staticmethod
    def _public(plan: Dict[str, Any]) -> Dict[str, Any]:
        return {key: value for key, value in plan.items() if not key.startswith('_')}

    @staticmethod
    def _stays(can: List[Dict[str, Any]]) -> int:
        """What of the reviewed downloads is still on the disk afterwards.

        Torrents on the same files are one lot of bytes, counted once: all of
        it stays while one of them is not in the review, and only what has
        another name elsewhere stays once the last of them goes.
        """
        going = {plan['key']: plan for plan in can}
        seen: set = set()
        stays = 0
        for plan in can:
            if plan['key'] in seen:
                continue
            group = [plan] + [going[key] for key in plan.get('_sharers') or []
                              if key in going and key not in seen]
            seen.update(member['key'] for member in group)
            size = max(member['bytes'] for member in group)
            stays += max(0, size - max(member['frees_bytes'] for member in group))
        return stays

    def review(self, keys: List[str]) -> Dict[str, Any]:
        plans = self._plans(keys)
        can = [plan for plan in plans if not plan['stop'] and not plan['gone']]
        return {
            'kind': KIND_DOWNLOADS,
            'items': [self._public(plan) for plan in plans],
            'totals': {'count': len(can),
                       'bytes': sum(plan['bytes'] for plan in can),
                       'frees_bytes': sum(plan['frees_bytes'] for plan in can),
                       'stays_bytes': self._stays(can),
                       'seeding_bytes': 0, 'seeding_known': True},
            'seeding_unread': '',
            'needs_title': 0,
            'rehearsal': self.rehearsing,
        }

    # ---------------------------------------------------------------- the run

    def start(self, keys: List[str], seen: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Begin a remove run for what an admin reviewed. Returns the run."""
        seen = seen if isinstance(seen, dict) else {}
        with self._lock:
            if self.jobs.running_job() is not None:
                raise Refused('A remote cleanup is already running. Wait for it to finish.',
                              409)
            plans = self._plans(keys)
            can = [plan for plan in plans if not plan['stop'] and not plan['gone']]
            if not can:
                raise Refused('Nothing here can be removed right now. '
                              + (plans[0]['stop'] or plans[0]['why']), 409)
            for plan in can:
                if seen.get(plan['key']) != plan['seen']:
                    raise Refused(f"“{plan['label']}” is not as it was reviewed. Review it "
                                  f"again. Nothing was removed.", 409, code='REVIEW_CHANGED')
            actor = current_actor()
            job = {
                'job_id': uuid.uuid4().hex,
                'kind': KIND_DOWNLOADS,
                'status': RUNNING,
                'rehearsal': self.rehearsing,
                'actor_name': actor.name,
                'actor_account_id': actor.account_id,
                'created_at': self.clock().isoformat(),
                'finished_at': None,
                'freed_bytes': 0,
                'message': '',
                'items': [dict(self._public(plan), status='waiting', step=None, message='')
                          for plan in plans],
            }
            held = {plan['key']: plan['seen'] for plan in can}
            self.jobs.create_job(job)
            self._thread = threading.Thread(target=carry(self._run, job=job['job_id']),
                                            args=(job, actor, held),
                                            name='downloads-cleanup', daemon=True)
            self._thread.start()
        return job

    def _save(self, job: Dict[str, Any]) -> None:
        try:
            self.jobs.save_job(job)
        except Exception:  # noqa: BLE001
            log.exception('Could not save the downloads run')
        self._emit('remote_space_job', job)

    def _run(self, job: Dict[str, Any], actor, held: Dict[str, str]) -> None:
        try:
            with acting_as(actor):
                for item in job['items']:
                    try:
                        self._run_item(job, item, held.get(item['key']))
                    except Exception as error:  # noqa: BLE001 - one item never stops the run
                        log.exception('Removing a download failed on %s', item.get('key'))
                        item.update(status='failed', step=None, message=(
                            f"Stopped by an error ({error}). Check this one by hand: it may "
                            f"be partly done."))
                        record_failure('storage.download_remove',
                                       f"Could not remove the download {item['label']}",
                                       target_type='downloads', target_id=item['key'],
                                       target_label=item['label'],
                                       detail={'error': str(error)})
                    self._save(job)
                    job_step(log, 'downloads.item', f"Leftover downloads: {item['label']}", item['status'],
                             item.get('message') or '', rehearsal=job['rehearsal'],
                             key=item['key'], files=item.get('files'), bytes=item.get('bytes'),
                             freed_bytes=item.get('freed_bytes'),
                             client=str(item['key']).partition(':')[0])
                self._finish(job)
                self._say_finished(job)
        finally:
            if job['status'] == RUNNING:
                job.update(status=DONE, finished_at=self.clock().isoformat())
                self._save(job)

    @staticmethod
    def _say_finished(job: Dict[str, Any]) -> None:
        count = [item['status'] for item in job['items']].count
        job_ended(log, 'downloads.finished', 'Leftover downloads finished',
                  done=count('deleted') + count('rehearsed'), failed=count('failed'),
                  skipped=count('skipped'), why=job['message'], rehearsal=job['rehearsal'],
                  freed_bytes=job['freed_bytes'])

    def _skip(self, item: Dict[str, Any], message: str) -> None:
        item.update(status='skipped', step=None, message=message)
        record_refusal('storage.download_remove',
                       f"Skipped the download {item['label']} in a remote cleanup",
                       target_type='downloads', target_id=item['key'],
                       target_label=item['label'], detail={'reason': message})

    def _run_item(self, job: Dict[str, Any], item: Dict[str, Any],
                  held: Optional[str]) -> None:
        item.update(status='running', step=0, message='')
        self._save(job)

        plan = self._plans([item['key']], within=RUN_READ_SECONDS, together=False)[0]
        # Torrents seeding the same files that this run has not taken yet.
        taken = {other['key'] for other in job['items']
                 if other.get('status') in ('deleted', 'rehearsed')}
        sharing = [key for key in plan.get('_sharers') or [] if key not in taken]
        if sharing and not plan['stop'] and not plan['gone']:
            _keep_files(plan, len(sharing))
        for name in ('files', 'bytes', 'frees_bytes', 'state', 'why', 'warnings'):
            item[name] = plan[name]
        if plan['gone']:
            return self._skip(item, 'It is already gone from the remote server.')
        if plan['stop']:
            return self._skip(item, f"{plan['stop']} Nothing was removed.")
        if held is None:
            return self._skip(item, 'It could not be removed when this run started. Review '
                                    'it again. Nothing was removed.')
        if plan['seen'] != held:
            return self._skip(item, 'It changed after it was reviewed. Review it again. '
                                    'Nothing was removed.')

        size_words = format_size(plan['frees_bytes'])
        detail = {'kind': plan['kind'], 'client': plan['client'], 'files': plan['files'],
                  'bytes': plan['bytes'], 'frees_bytes': plan['frees_bytes'],
                  'state': plan['state']}
        if job['rehearsal']:
            item.update(status='rehearsed', step=None, message=(
                f"Test mode: would take it off qBittorrent and keep its files, because "
                f"{_plural(len(sharing), 'other torrent')} still seed"
                f"{'s' if len(sharing) == 1 else ''} them. Nothing was changed."
                if sharing else
                f"Test mode: would remove it ({size_words} freed). Nothing was changed."))
            record('storage.download_remove_rehearsal',
                   f"Rehearsed removing the download {item['label']}",
                   target_type='downloads', target_id=item['key'],
                   target_label=item['label'], detail=detail)
            return None

        item['step'] = 1
        self._save(job)
        done, words, kept = self._remove(plan['_entry'])
        if kept or plan.get('_sharers'):
            self._built = None      # the next of its group must see it gone
        if not done:
            item.update(status='failed', step=None,
                        message=f"It was not removed: {words} Nothing else was changed.")
            record_failure('storage.download_remove',
                           f"Could not remove the download {item['label']}",
                           target_type='downloads', target_id=item['key'],
                           target_label=item['label'], detail=dict(detail, error=words))
            return None

        item['step'] = 2
        self._save(job)
        left, why = self._confirm_gone(plan['_entry'], files_kept=kept)
        if left is None:
            item.update(status='failed', step=None, message=(
                f"The removal was accepted, but it could not be confirmed ({why}). "
                f"Check it by hand."))
            record_failure('storage.download_remove',
                           f"Could not confirm removing the download {item['label']}",
                           target_type='downloads', target_id=item['key'],
                           target_label=item['label'], detail=dict(detail, unconfirmed=True))
            return None
        if left:
            item.update(status='failed', step=None, message=(
                f"The removal was accepted, but {why}. Check it by hand."))
            record_failure('storage.download_remove',
                           f"Removed only part of the download {item['label']}",
                           target_type='downloads', target_id=item['key'],
                           target_label=item['label'], detail=dict(detail, left=why))
            return None

        freed = 0 if kept else plan['_entry']['_frees_all'] if sharing else plan['frees_bytes']
        job['freed_bytes'] += freed
        item.update(status='deleted', step=None, freed_bytes=freed, freed_known=True,
                    frees_bytes=freed,
                    message=(self._kept_words(plan['_entry']) if kept else
                             'Taken off qBittorrent. It had no files on the remote server.'
                             if plan['files'] == 0 else f"Freed {format_size(freed)}."))
        self._tidy(plan['_entry'])
        record('storage.download_remove', f"Removed the download {item['label']}",
               target_type='downloads', target_id=item['key'], target_label=item['label'],
               detail=dict(detail, freed_bytes=freed))
        return None

    # --------------------------------------------------- removing one entry

    def _in_use(self, entry: Dict[str, Any], reads: Dict[str, c.ClientRead]) -> str:
        """Why a path cannot be deleted over SSH, or '' when no client uses it.

        Asked of the clients as they are now, whatever the measurement said.
        """
        own = f"{entry['client']}:{entry['_id']}" if entry['client'] else ''
        for path in entry['_paths']:
            for read in reads.values():
                if not read.connected:
                    continue
                if not read.live:
                    root = entry.get('_root') or ''
                    owners = [r.get('owners') or [] for r in
                              (self.measurement().download_roots() if self.measurement()
                               else []) if r['path'] == root]
                    if not owners or read.client in owners[0]:
                        return f"{read.name} did not answer, so it may still use this."
                    continue
                for guarded in read.protected:
                    if m.inside(guarded, path) or m.inside(path, guarded):
                        return f"{read.name} is still working in it."
                for download in read.downloads:
                    if f"{read.client}:{download['id']}" == own:
                        continue
                    for other in (download.get('content_path'), download.get('work_path')):
                        if other and (m.inside(other, path) or m.inside(path, other)):
                            return f"{read.name} lists a download there: {download['name']}."
        return ''

    def _unsafe(self, entry: Dict[str, Any]) -> str:
        """Why DragonCP would refuse to delete this entry's paths itself, or ''.

        A torrent is removed by qBittorrent, so it is never asked about here.
        """
        if entry['kind'] == e.TORRENT:
            return ''
        taken = self.measurement()
        if taken is None:
            return 'The remote server has not been measured.'
        roots = [root['path'] for root in taken.download_roots()]
        library = list(self._library_roots().values())
        for path in entry['_paths']:
            try:
                remove.check_target(path, roots, library)
            except remove.Unsafe as unsafe:
                return f"DragonCP will not delete it. {unsafe}"
        return ''

    def _delete_path(self, path: str, entry: Dict[str, Any]) -> Tuple[bool, str]:
        """Delete one checked path over the shared SSH session. (done, words)."""
        taken = self.measurement()
        if taken is None:
            return False, 'The remote server has not been measured.'
        try:
            remove.check_target(path, [root['path'] for root in taken.download_roots()],
                                list(self._library_roots().values()))
            command = remove.delete_command(path)
        except remove.Unsafe as unsafe:
            return False, f"DragonCP will not delete it. {unsafe}"
        manager, why = self._manager()
        if manager is None:
            return False, f"The remote server could not be reached. {why}"
        try:
            code, out, err = manager.run_command(command, timeout=300)
        except Exception as error:  # noqa: BLE001
            return False, f"The remote server did not answer ({error})."
        answer = (out or '').strip()
        if answer in (remove.DONE, remove.GONE):
            return True, ''
        if answer == remove.LINK:
            return False, 'It is a link to somewhere else, which DragonCP never deletes.'
        if answer == remove.RECENT:
            return False, 'Something in it changed in the last 24 hours.'
        if answer == remove.LEFT:
            return False, 'The remote server could not delete all of it.'
        return False, f"The remote server did not answer as expected ({err or f'exit {code}'})."

    def _own_paths(self, entry: Dict[str, Any], raw: Optional[Dict[str, Any]],
                   adapter=None) -> List[str]:
        """Where this torrent's files are: as measured, and as qBittorrent says now.

        A torrent outside the measured folders, or added since the last
        measurement, has nothing measured: its own row still says where it is.
        Empty when neither is known, and the caller then keeps the files.
        """
        mine = [path for path in entry['_paths'] if path]
        content = m.clean((raw or {}).get('content_path'))
        if not content or any(m.inside(path, content) or m.inside(content, path)
                              for path in mine):
            return mine
        if content != m.clean((raw or {}).get('save_path')):
            return mine + [content]
        # Loose files in the folder everything is saved to: only its file list
        # says which are its own.
        return mine + (self._files_of(adapter, entry['_id'], content) or [])

    def _others_seeding(self, entry: Dict[str, Any], rows: List[Dict[str, Any]],
                        adapter=None, mine: Optional[List[str]] = None) -> int:
        """How many other torrents qBittorrent has, right now, on this one's files.

        A torrent whose files sit loose in a folder near these, and whose file
        list cannot be read, counts as one of them: the files are kept.
        """
        if mine is None:
            mine = [path for path in entry['_paths'] if path]
        sharers = {key.split(':', 1)[1] for key in entry['_sharers']
                   if key.startswith(f"{c.QBITTORRENT}:")}
        found = set()
        asked = 0
        for row in rows:
            other_id = str(row.get('hash') or '').strip().lower()
            if not other_id or other_id == entry['_id']:
                continue
            if other_id in sharers:
                found.add(other_id)
                continue
            content = m.clean(row.get('content_path'))
            if not content:
                continue
            if content == m.clean(row.get('save_path')):
                # Loose files in a folder it shares: only its file list says.
                if not any(m.inside(path, content) or m.inside(content, path)
                           for path in mine):
                    continue
                ask = other_id not in self._file_names and asked < FILE_LISTS_PER_REMOVAL
                if ask:
                    asked += 1
                theirs = self._files_of(adapter if ask else None, other_id, content)
                if theirs is None:
                    found.add(other_id)
                    continue
            else:
                theirs = [content]
            if any(m.inside(a, b) or m.inside(b, a) for a in mine for b in theirs):
                found.add(other_id)
        return len(found)

    def _prowlarr_locks(self, entry: Dict[str, Any], raw: Dict[str, Any], adapter) -> str:
        """Why Prowlarr's list stops this removal, or ''.

        Every tracker the torrent has is looked at, not only the one on its
        row: a stopped torrent's row names none, and a second tracker can be
        the private one.
        """
        try:
            names = self.tracker_names()
        except Exception:  # noqa: BLE001 - the last list still counts
            names = self._tracker_map or {}
        if not names:
            return ''
        hosts = [t.host(raw.get('tracker')), entry.get('tracker') or '']
        try:
            answer = adapter.trackers(entry['_id'])
        except Exception:  # noqa: BLE001 - what it already told us decides
            answer = None
        if answer is not None and answer.ok:
            hosts += [t.host(row.get('url')) for row in answer.data
                      if isinstance(row, dict)
                      and not str(row.get('url') or '').startswith('** [')]
        elif not any(hosts):
            return ('qBittorrent did not list its trackers, so they could not be checked '
                    'against Prowlarr\'s list.')
        for hostname in hosts:
            listed_as = t.match(hostname, names) if hostname else None
            if t.locks(listed_as):
                return f"Prowlarr lists its tracker, {listed_as['name']}, as private."
        return ''

    def _private_now(self, entry: Dict[str, Any], raw: Dict[str, Any], adapter) -> str:
        """Why this torrent counts as private at this moment, or ''."""
        if adapter.is_private(entry['_id'], raw) is not False:
            return 'Its tracker is private, or could not be confirmed as public.'
        return self._prowlarr_locks(entry, raw, adapter)

    def _in_library(self, paths: List[str]) -> bool:
        roots = list(self._library_roots().values())
        return any(m.inside(path, root) or m.inside(root, path)
                   for path in paths if path for root in roots)

    @staticmethod
    def _kept_words(entry: Dict[str, Any]) -> str:
        """Why a removed torrent's files were left, in words."""
        if entry.get('_kept_why') == 'unknown':
            return ('Taken off qBittorrent. DragonCP could not tell which files are its '
                    'own, so none were deleted.')
        if entry.get('_kept_why') == 'library':
            return 'Taken off qBittorrent. Its files stay: they are inside a library folder.'
        return 'Taken off qBittorrent. Its files stay: another torrent still seeds them.'

    def _remove(self, entry: Dict[str, Any], with_files: bool = True
                ) -> Tuple[bool, str, bool]:
        """Remove one download the way its kind is removed.

        (done, words, files kept). Files are kept when another torrent still
        seeds them: the torrent goes, the files stay for the other one. With
        `with_files` off a torrent is only taken off qBittorrent.
        """
        kind = entry['kind']
        if kind == e.TORRENT:
            adapter = self._adapter(c.QBITTORRENT)
            if adapter is None:
                return False, 'qBittorrent is not connected.', False
            # The whole list, so who else seeds these files is asked now.
            listed = adapter.torrents()
            if not listed.ok:
                return False, f"qBittorrent did not answer ({listed.error}).", False
            rows = [r for r in listed.data if isinstance(r, dict)]
            raw = next((r for r in rows
                        if str(r.get('hash') or '').lower() == entry['_id']), None)
            if raw is None:
                # Already gone from the client; its files are confirmed next.
                return True, '', False
            # Asked again here, whatever the list said a moment ago.
            # Only qBittorrent's answer of this moment counts: what was kept from
            # an earlier ask is not used to delete by.
            # Prowlarr's list is looked at again too. It can only stop a removal.
            private = self._private_now(entry, raw, adapter)
            if private:
                return False, private, False
            entry['_kept_why'] = ''
            if with_files:
                mine = self._own_paths(entry, raw, adapter)
                if not mine:
                    # Nothing says which files are its own: none are deleted.
                    entry['_kept_why'] = 'unknown'
                elif self._in_library(mine):
                    entry['_kept_why'] = 'library'
                elif self._others_seeding(entry, rows, adapter, mine) > 0:
                    entry['_kept_why'] = 'shared'
            keep = not with_files or bool(entry['_kept_why'])
            done, words = adapter.remove([entry['_id']], delete_files=not keep)
            return done, ('' if done else words), keep and done

        refused = self._unsafe(entry)
        if refused:
            # Before SABnzbd is asked for anything: nothing is half removed.
            return False, refused, False
        reads = self._current(within=RUN_READ_SECONDS)['reads']
        busy = self._in_use(entry, reads)
        if busy:
            return False, busy, False
        if kind == e.USENET and entry['phase'] == c.FAILED:
            adapter = self._adapter(c.SABNZBD)
            if adapter is None:
                return False, 'SABnzbd is not connected.', False
            done, words = adapter.forget([entry['_id']], delete_files=True)
            if not done:
                return False, words, False
            # SABnzbd removes what it still knows of; anything else of the
            # job's own is deleted below.
            self._sleep(CONFIRM_WAIT_SECONDS)
        for path in entry['_paths']:
            done, words = self._delete_path(path, entry)
            if not done:
                return False, words, False
        return True, '', False

    def _tidy(self, entry: Dict[str, Any]) -> None:
        """Take a finished usenet job off SABnzbd's history once its folder is gone."""
        if entry['kind'] != e.USENET or entry['phase'] == c.FAILED:
            return
        adapter = self._adapter(c.SABNZBD)
        if adapter is None:
            return
        try:
            adapter.forget([entry['_id']], delete_files=False)
        except Exception:  # noqa: BLE001 - the folder is gone; the history row is cosmetic
            log.exception('Could not take %s off SABnzbd', entry.get('name'))

    def _confirm_gone(self, entry: Dict[str, Any],
                      files_kept: bool = False) -> Tuple[Optional[int], str]:
        """(what is left, words). None when neither the client nor the disk could say.

        With `files_kept` only the client is asked: the files were left for
        another torrent on purpose. With no file to look for, only the client
        can say that a torrent went.
        """
        paths = [] if files_kept else [path for path in entry['_paths'] if path]
        left, why = None, ''
        for attempt in range(CONFIRM_TRIES):
            listed = None
            if entry['kind'] == e.TORRENT:
                adapter = self._adapter(c.QBITTORRENT)
                answer = adapter.torrents([entry['_id']]) if adapter is not None else None
                if answer is not None and answer.ok:
                    listed = len([row for row in answer.data if isinstance(row, dict)])
            on_disk = self._still_there(paths)
            if entry['kind'] == e.TORRENT and listed is None and not paths:
                left, why = None, 'qBittorrent did not answer'
            elif on_disk is None and listed is None:
                left, why = None, 'neither qBittorrent nor the remote server could be read'
            elif listed:
                left, why = listed, 'qBittorrent still lists it'
            elif on_disk:
                left, why = on_disk, (f"{_plural(on_disk, 'path')} of it "
                                      f"{'is' if on_disk == 1 else 'are'} still on the "
                                      f"remote server")
            elif on_disk is None:
                # The client no longer lists it, but its files were not seen
                # to go: not confirmed.
                left, why = None, 'the remote server could not be read'
            else:
                return 0, ''
            if attempt + 1 < CONFIRM_TRIES:
                self._sleep(CONFIRM_WAIT_SECONDS)
        return left, why

    def _still_there(self, paths: List[str]) -> Optional[int]:
        """How many of these exact paths exist now. None when unreadable."""
        if not paths:
            return 0
        manager, _why = self._manager()
        if manager is None:
            return None
        found = 0
        for command in links.stat_commands(paths):
            try:
                code, out, _err = manager.run_command(command, timeout=45)
            except Exception:  # noqa: BLE001 - None: "could not look", nothing is freed
                return None
            if code != 0:
                return None
            found += len(links.parse_stat(out))
        return found

    # -------------------------------------------- downloads of a library item

    def seeding_in_place(self, paths: List[str]) -> Tuple[List[Dict[str, Any]], str]:
        """The torrents whose own files are among these library files.

        Not a hard link to them: the very files, so deleting one takes it from
        the torrent. The measurement leaves library folders out of the
        downloads, so qBittorrent is asked, now. (torrents, why it could not be
        told); each torrent carries `private`, which is only False when it is
        public beyond doubt. With no qBittorrent connected there is nothing to
        ask, and the answer is none.
        """
        wanted = {m.clean(path): path for path in paths if m.clean(path)}
        adapter = self._adapter(c.QBITTORRENT)
        if adapter is None or not wanted:
            return [], ''
        listed = adapter.torrents()
        if not listed.ok:
            return [], f"qBittorrent did not answer ({listed.error or 'no reason given'})"
        found = []
        asked = 0
        for row in listed.data:
            if not isinstance(row, dict):
                continue
            torrent_id = str(row.get('hash') or '').strip().lower()
            saved = m.clean(row.get('save_path'))
            content = m.clean(row.get('content_path')) or saved
            mine = {path for path in wanted if content and m.inside(path, content)}
            if not torrent_id or not mine:
                continue
            if content not in mine:
                # A folder: only its file list says which files are its own, and
                # it is read again, since files can be renamed in qBittorrent.
                # One that cannot be read counts as holding them.
                self._file_names.pop(torrent_id, None)
                asked += 1
                theirs = self._files_of(adapter if asked <= FILE_LISTS_PER_REMOVAL else None,
                                        torrent_id, saved)
                if theirs and m.inside(content, saved):
                    mine &= set(theirs)
            if not mine:
                continue
            why = self._private_now({'_id': torrent_id,
                                     'tracker': self._tracker_hosts.get(torrent_id, '')},
                                    row, adapter)
            found.append({'name': str(row.get('name') or torrent_id),
                          'paths': {wanted[path] for path in mine}, 'private': bool(why)})
        return found, ''

    def holders(self, plans: List[Dict[str, Any]],
                file_ids: Dict[str, str]) -> Dict[str, Any]:
        """The downloads still holding the files of seasons and films in a review.

        `plans` are Remote space's own, each with the exact remote paths it
        would delete; `file_ids` maps those paths to their file ids as read a
        moment ago. Fills `plan['downloads']` and `plan['_holders']`, and
        answers with why nothing could be said, when that is the case.
        """
        for plan in plans:
            plan['downloads'] = []
            plan['_holders'] = []
        reads = {client: self._adapter(client) for client in (c.QBITTORRENT, c.SABNZBD)}
        if not any(reads.values()):
            return {'known': False, 'why': 'No download client is connected.'}
        taken = self.measurement()
        if taken is None:
            return {'known': False, 'why': 'The remote server has not been measured yet.'}
        built = self._current(refresh=True)
        index: Dict[str, List[Dict[str, Any]]] = {}
        for entry in built['entries']:
            for file_id in entry['_multi']:
                index.setdefault(file_id, []).append(entry)
        library = taken.library_files()
        # Only what this cleanup will really delete: a season it stops on keeps
        # its files, so a download that holds them is still in use.
        picked = {file_ids[path] for plan in plans
                  if not plan.get('stop') and not plan.get('gone')
                  for path in plan.get('_paths') or [] if path in file_ids}

        def stays(entry: Dict[str, Any]) -> bool:
            if entry['kind'] == e.TORRENT and entry['private'] is not False:
                return True
            return entry['state'] in (e.BUSY, e.UNREAD, e.PRIVATE, e.UNCHECKED)

        def hard_linked(entry: Dict[str, Any], file_id: str) -> List[Dict[str, Any]]:
            """The other downloads with a name of their own for this file."""
            return [other for other in index.get(file_id, [])
                    if other['key'] != entry['key']
                    and other['key'] not in entry['_sharers']]

        def counted_here(entry: Dict[str, Any], file_id: str) -> bool:
            """Whether this file's space is counted on this download.

            A file several downloads hold is freed once, when the last of
            them goes: it is counted on one of them, and on none when one of
            them is kept whatever is picked.
            """
            if file_id in entry['_dup_ids']:
                return False
            others = hard_linked(entry, file_id)
            if any(stays(other) for other in others):
                return False
            owners = [other['key'] for other in others
                      if file_id not in other['_dup_ids']] + [entry['key']]
            return entry['key'] == min(owners)

        for plan in plans:
            mine = {file_ids[path] for path in plan.get('_paths') or [] if path in file_ids}
            found: Dict[str, Dict[str, Any]] = {}
            for file_id in mine:
                for entry in index.get(file_id, []):
                    found.setdefault(entry['key'], entry)
            for entry in sorted(found.values(), key=lambda x: -x['bytes']):
                others = [library[file_id] for file_id in entry['_multi']
                          if file_id in library and file_id not in picked]
                gain = entry['frees_bytes'] + sum(
                    size for file_id, (_count, size, _names, _disk) in entry['_multi'].items()
                    if file_id in picked and counted_here(entry, file_id))
                links = [other for file_id in entry['_multi'] if file_id in picked
                         for other in hard_linked(entry, file_id)]
                action, why = 'remove', ''
                if entry['kind'] == e.TORRENT and entry['private'] is True:
                    action, why = 'keep', 'Private tracker: kept seeding.'
                elif entry['kind'] == e.TORRENT and entry['private'] is None:
                    action, why = 'keep', ('Its tracker type is not known yet, so it is '
                                           'treated as private.')
                elif entry['state'] in (e.BUSY, e.UNREAD, e.PRIVATE, e.UNCHECKED):
                    action, why = 'keep', entry['why']
                elif others:
                    title = others[0][1].rsplit('/', 1)[-1]
                    action, why = 'keep', (
                        f"Also used by {title}"
                        + (f" and {len(others) - 1} more files" if len(others) > 1 else '')
                        + ', which is not in this cleanup.')
                plan['downloads'].append({
                    'key': entry['key'], 'kind': entry['kind'],
                    'client_name': entry['client_name'] or 'No download client',
                    'name': entry['name'], 'action': action, 'why': why,
                    'bytes': gain if action == 'remove' else 0,
                    'held_bytes': sum(size for file_id, (_c, size, _n, _d)
                                      in entry['_multi'].items() if file_id in mine),
                    'private': entry['private'],
                    # What a person weighs before letting a torrent go (2.4.4).
                    'tracker': entry['tracker'], 'tracker_name': entry['tracker_name'],
                    'privacy_by': entry['privacy_by'], 'ratio': entry['ratio'],
                    'uploaded_bytes': entry['uploaded_bytes'],
                    'seeding_seconds': entry['seeding_seconds'],
                    'seeding': entry['seeding'], 'up_speed': entry['up_speed'],
                    'shared_with': entry['shared_with'],
                    # The other torrents on the same files: its files only go
                    # once every one of these is removed too.
                    'shared_keys': sorted(entry['_sharers']),
                    # The downloads with hard links to the same library files,
                    # in folders of their own, that could go too. The same
                    # rule: the space is freed when every one of them goes.
                    'linked_keys': sorted({other['key'] for other in links
                                           if not stays(other)}),
                    # And how many of them are kept whatever is picked: what
                    # they hold is not in `bytes`.
                    'linked_kept': len({other['key'] for other in links if stays(other)}),
                })
                plan['_holders'].append(entry['key'])
            self._usenet_jobs(plan, built, set(found))
        return {'known': True, 'why': ''}

    def usenet_connected(self) -> bool:
        return self._adapter(c.SABNZBD) is not None

    def _usenet_jobs(self, plan: Dict[str, Any], built: Dict[str, Any],
                     already: set) -> None:
        """Offer the SABnzbd jobs that Sonarr or Radarr recorded for this season.

        Usenet does not seed. Once a job is imported its files are the
        library's, and what stays behind is a line in SABnzbd's history and
        sometimes a folder of leftovers. `plan['_job_ids']` are the download
        ids from the season's own history; a job is offered only when SABnzbd
        still lists it and nothing is working on it.
        """
        wanted = {str(job_id).lower() for job_id in plan.get('_job_ids') or []}
        if not wanted:
            return
        prefix = f"{c.SABNZBD}:"
        listed = {key[len(prefix):].lower(): entry
                  for source in (built.get('emptied') or {}, built['by_key'])
                  for key, entry in source.items() if key.startswith(prefix)}
        for job_id in sorted(wanted):
            entry = listed.get(job_id)
            if entry is None or entry['key'] in already or entry['kind'] != e.USENET:
                continue
            empty = entry['files'] == 0
            if empty and (entry['_drop'] or entry['can_pick']):
                action, why = 'remove', ''
            elif not empty and entry['can_pick']:
                action, why = 'remove', ''
            else:
                action, why = 'keep', entry['why']
            plan['downloads'].append({
                'key': entry['key'], 'kind': entry['kind'],
                'client_name': entry['client_name'] or 'SABnzbd',
                'name': entry['name'], 'action': action, 'why': why,
                'bytes': entry['frees_bytes'] if action == 'remove' else 0,
                'held_bytes': 0, 'private': None,
                # Nothing of it is on the disk: only its line in the history.
                'only_history': empty,
            })
            plan['_holders'].append(entry['key'])

    def _forget_job(self, entry: Dict[str, Any], rehearsal: bool) -> Dict[str, Any]:
        """Take a usenet job with nothing left on the disk off SABnzbd's history."""
        name, job_id = entry['name'], entry['_id']
        tracked, unread = self._tracked()
        if unread:
            return {'status': 'kept', 'freed': 0, 'name': name,
                    'words': f"{' and '.join(unread)} did not answer, so it is left on "
                             f"SABnzbd's history."}
        if (tracked.get(str(job_id).lower()) or {}).get('holds'):
            return {'status': 'kept', 'freed': 0, 'name': name,
                    'words': 'Sonarr or Radarr is still handling it.'}
        if rehearsal:
            return {'status': 'rehearsed', 'freed': 0, 'name': name,
                    'words': "Would be taken off SABnzbd's history."}
        adapter = self._adapter(c.SABNZBD)
        if adapter is None:
            return {'status': 'failed', 'freed': 0, 'name': name,
                    'words': 'SABnzbd is not connected.'}
        done, words = adapter.forget([job_id], delete_files=False)
        self._built = None
        if not done:
            return {'status': 'failed', 'freed': 0, 'name': name, 'words': words}
        record('storage.download_remove',
               f"Took {name} off SABnzbd's history with its season",
               target_type='downloads', target_id=entry['key'], target_label=name,
               detail={'kind': entry['kind'], 'client': entry['client'], 'freed_bytes': 0,
                       'with_library': True, 'only_history': True})
        return {'status': 'removed', 'freed': 0, 'name': name,
                'words': "Taken off SABnzbd's history."}

    def remove_holder(self, key: str, rehearsal: bool) -> Dict[str, Any]:
        """Remove one download whose library files a run has just deleted.

        Answers {'status': removed|kept|pending|failed|rehearsed, 'freed', 'words'}.
        `pending` means something else still has a name for its files: another
        season in the same run, perhaps, so the run asks again at its end.
        """
        built = self._current(within=RUN_READ_SECONDS)
        entry = built['by_key'].get(key) or (built.get('emptied') or {}).get(key)
        if entry is None:
            return {'status': 'kept', 'freed': 0, 'name': '',
                    'words': 'It is no longer listed.'}
        name = entry['name']
        if entry['kind'] == e.USENET and entry['files'] == 0 and (
                entry['_drop'] or entry['can_pick']):
            return self._forget_job(entry, rehearsal)
        if entry['kind'] == e.TORRENT and entry['private'] is not False:
            return {'status': 'kept', 'freed': 0, 'name': name,
                    'words': 'Private tracker: kept seeding.'}
        if entry['state'] in (e.BUSY, e.UNREAD, e.PRIVATE, e.UNCHECKED):
            return {'status': 'kept', 'freed': 0, 'name': name, 'words': entry['why']}
        fresh, unread = self._read_paths(entry['_paths'])
        if fresh is None:
            return {'status': 'failed', 'freed': 0, 'name': name,
                    'words': f"The remote server could not be read ({unread})."}
        files = [row for path in entry['_paths'] for row in fresh.get(path, [])]
        if not files:
            return {'status': 'kept', 'freed': 0, 'name': name,
                    'words': 'Its files are already gone.'}
        counts: Dict[str, List[int]] = {}
        freed = 0
        for _rel, size, _disk, names, file_id, _changed in files:
            if names < 2:
                freed += size
            else:
                seen = counts.setdefault(file_id, [0, size, names])
                seen[0] += 1
        shared = {file_id: names - count
                  for file_id, (count, _size, names) in counts.items() if count < names}
        freed += sum(size for count, size, names in counts.values() if count >= names)
        if shared and not self._held_by_downloads(entry, built, shared):
            return {'status': 'pending', 'freed': 0, 'name': name,
                    'words': 'Something else still uses its files.'}
        if rehearsal:
            return {'status': 'rehearsed', 'freed': freed, 'name': name,
                    'words': f"Would be removed ({format_size(freed)})."}
        done, words, kept = self._remove(entry)
        self._built = None      # another torrent on the same files must see it gone
        if not done:
            return {'status': 'failed', 'freed': 0, 'name': name, 'words': words}
        left, why = self._confirm_gone(entry, files_kept=kept)
        if left is None or left:
            record_failure('storage.download_remove',
                           f"Could not confirm removing the download {name} with its season",
                           target_type='downloads', target_id=key, target_label=name,
                           detail={'kind': entry['kind'], 'client': entry['client'],
                                   'with_library': True, 'unconfirmed': left is None,
                                   'error': why})
            return {'status': 'failed', 'freed': 0, 'name': name,
                    'words': (f"The removal was accepted, but it could not be confirmed "
                              f"({why}). Check it by hand." if left is None else
                              f"The removal was accepted, but {why}.")}
        if kept:
            freed = 0
        self._tidy(entry)
        record('storage.download_remove', f"Removed the download {name} with its season",
               target_type='downloads', target_id=key, target_label=name,
               detail={'kind': entry['kind'], 'client': entry['client'],
                       'freed_bytes': freed, 'with_library': True, 'files_kept': kept})
        return {'status': 'removed', 'freed': freed, 'name': name,
                'words': self._kept_words(entry) if kept else ''}

    def _held_by_downloads(self, entry: Dict[str, Any], built: Dict[str, Any],
                           missing: Dict[str, int]) -> bool:
        """Whether every other name of these files is another download's own.

        `missing` is {file id: how many of its names are not this download's}.
        A cross-seed tool gives each torrent hard links in a folder of its
        own. Removing one never breaks another, so those names do not hold
        this download back. A name no download accounts for does: it is the
        library's, or something DragonCP does not know.
        """
        own = {path for path in entry['_paths'] if path}
        paths = [path for key in sorted(entry['_linked']) if key in built['by_key']
                 for path in built['by_key'][key]['_paths'] if path and path not in own]
        if not paths:
            return False
        theirs, _why = self._read_paths(paths)
        if theirs is None:
            return False
        found: Dict[str, set] = {}
        for path, rows in theirs.items():
            for rel, _size, _disk, _names, file_id, _changed in rows:
                if file_id in missing:
                    found.setdefault(file_id, set()).add(f"{path}/{rel}" if rel else path)
        return all(len(found.get(file_id, ())) >= count for file_id, count in missing.items())

    def after_run(self) -> None:
        """A run changed the remote server: forget the list and measure again soon."""
        self._built = None
        if not self.store.measure_at():
            return      # never measured here: nothing to bring up to date
        self._measure_wanted = True
        self._measure_tried = None
        if self.scheduler is not None:
            timer = threading.Timer(30.0, afresh(lambda: self.scheduler.run_now(JOB_NAME)))
            timer.daemon = True
            timer.start()

    # --------------------------------------------------------------- finish

    def _finish(self, job: Dict[str, Any]) -> None:
        items = job['items']
        deleted = [item for item in items if item['status'] == 'deleted']
        skipped = [item for item in items if item['status'] == 'skipped']
        failed = [item for item in items if item['status'] == 'failed']
        job['status'] = DONE
        job['finished_at'] = self.clock().isoformat()

        percent = None
        if deleted and self.monitor is not None:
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
            job['message'] = 'Test mode: nothing was removed.'
        elif deleted:
            job['message'] = f"Freed {format_size(job['freed_bytes'])}."
        else:
            job['message'] = 'Nothing was removed.'
        self._save(job)
        if deleted and not job['rehearsal']:
            self.after_run()
            self._announce(job, deleted, skipped, failed, percent)
        self._emit('storage_changed', {})
        self._emit('downloads_changed', {})

    def _announce(self, job, deleted, skipped, failed, percent) -> None:
        names = [item['label'] for item in deleted]
        shown = '\n'.join(names[:12]) + (f"\n… and {len(names) - 12} more"
                                         if len(names) > 12 else '')
        fields = [('Removed', shown), ('By', job.get('actor_name') or '')]
        if skipped or failed:
            fields.append(('Not removed', f"{len(skipped)} skipped, {len(failed)} failed"))
        if percent is not None:
            fields.append(('Remote server', f"{percent:g}% full now"))
        size = format_size(job['freed_bytes'])
        self._send('storage.cleanup', 'success', f"Freed {size} on the remote server",
                   f"{_plural(len(deleted), 'leftover download')} removed from the remote "
                   f"server. No library file used "
                   f"{'it' if len(deleted) == 1 else 'them'}.",
                   fields, 'REMOTE CLEANUP', f"FREED {size}")
