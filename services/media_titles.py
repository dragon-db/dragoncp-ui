#!/usr/bin/env python3
"""
Every title folder on the media server, in the title table, with a TMDB id.

Four passes, run together from one button and never twice at once:

  0. **Catalogues.** Sonarr's and Radarr's title lists, one request each when
     they are connected (the same read as the Library tab's Refresh). Every
     Sonarr series comes with its TMDB id, so most shows need no TMDB call.
  1. **Folders.** One directory listing per library (Movies, TV, Anime) —
     a few hundred entries, no file is opened. A Sonarr or Radarr title
     learns its folder (by stored folder, then by name and year); a folder
     no service lists becomes a local-only title; a title whose folder is
     gone forgets it.
  2. **TMDB.** Titles with a folder and no TMDB id are looked up: a Sonarr
     title by its TVDB id (exact), anything else by a search on the folder
     name. A search result is taken only when it is the one result with the
     same name and the same year; anything else waits for a person to pick.
     Each title is searched once; "Search again" clears that.
  3. **Posters.** Every match above saves the poster path TMDB sent with it.
     A title with a folder here matched another way (a Sonarr or Radarr id,
     or before posters were kept) gets one read of its TMDB entry, once.
     Titles only in Sonarr's or Radarr's list get none: the Media index does
     not show them. The browser loads the
     picture itself from TMDB's image host, a row at a time as it scrolls in.

Nothing here touches the remote server. TMDB is asked at the client's own
pace (four requests a second), so a first pass over a few hundred folders
takes a minute or two.
"""

import logging
import os
import re
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from models.media_title import (
    MATCH_ADMIN, MATCH_AUTO, MEDIA_TYPES_FOR, SOURCE_LOCAL, SOURCE_SONARR,
    SOURCES, TMDB_MOVIE, TMDB_TAKEN, TMDB_TV, MediaTitleStore, tmdb_kind_for,
)
from services.local_library import LocalLibrary, Titles, normalise, year_of
from services.renames.tmdb import SLOW_DOWN, TmdbClient
from telemetry import carry, job_ended

log = logging.getLogger('dragoncp.media_titles')

_YEAR_SUFFIX = re.compile(r'\s*\((\d{4})\)\s*$')

#: Unanswered TMDB reads in a row (each already tried three times, see
#: renames/tmdb.py) after which the TMDB and poster passes stop: TMDB is down
#: or out of reach, and every further read would only wait out its tries.
GIVE_UP_AFTER = 3

#: Seconds the poster pass waits before it goes back once over the posters it
#: missed, so a short network blip has passed.
POSTER_AGAIN_WAIT = 30.0


class MediaTitlesError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def without_year(folder: str) -> str:
    """A folder name with its "(2024)" taken off."""
    return _YEAR_SUFFIX.sub('', folder or '').strip() or (folder or '')


def clear_match(results: List[Dict[str, Any]], name: str,
                year: Optional[int]) -> Optional[Dict[str, Any]]:
    """
    The one search result that is plainly this title, or None.

    Same name (letters and digits only, either TMDB's name or the original
    one) and, when the folder has a year, the same year. Two such results —
    a remake, two shows of one name — is not clear, and neither is none.
    """
    wanted = normalise(name)
    if not wanted:
        return None
    hits = []
    for row in results:
        names = {normalise(row.get('name') or ''), normalise(row.get('original_name') or '')}
        if wanted not in names:
            continue
        if year is not None and row.get('year') != year:
            continue
        hits.append(row)
    return hits[0] if len(hits) == 1 else None


def poster_of(found: Optional[Dict[str, Any]]) -> str:
    """The poster path in a TMDB answer, or '' when it has none."""
    path = (found or {}).get('poster_path')
    return path if isinstance(path, str) and path.startswith('/') else ''


def _now() -> str:
    return datetime.now().isoformat(timespec='seconds')


class MediaTitlesService:
    """Fills the title table from the disk and from TMDB."""

    def __init__(self, db_manager, config, *, media_index=None,
                 connectors: Optional[Callable[[], Any]] = None,
                 tmdb_factory: Optional[Callable[[], Optional[TmdbClient]]] = None):
        self.store = MediaTitleStore(db_manager)
        #: Reads the Sonarr/Radarr catalogues (services/media_index.py).
        self.media_index = media_index
        self.local = LocalLibrary(config)
        self._connectors = connectors
        self._tmdb_factory = tmdb_factory
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._status: Dict[str, Any] = {'running': False}

    # -- plumbing --------------------------------------------------------------

    def tmdb(self) -> Optional[TmdbClient]:
        """The TMDB client, from the key on Sonarr's Connection tab. None without one."""
        if self._tmdb_factory is not None:
            return self._tmdb_factory()
        try:
            service = self._connectors() if self._connectors else None
            if service is None:
                from services.connectors import get_service
                service = get_service()
            row = service.store.get_connector('sonarr') if service else None
            if not row or not row.get('enabled'):
                return None
            adapter = service.adapter('sonarr')
            token = adapter.tmdb_token() if hasattr(adapter, 'tmdb_token') else ''
            return TmdbClient(token) if token else None
        except Exception:  # noqa: BLE001 - no key reads as "not set"
            return None

    # -- reading ---------------------------------------------------------------

    def overview(self) -> Dict[str, Any]:
        with self._lock:
            status = dict(self._status)
        return {
            'summary': self.store.summary(),
            # Shows in more than one folder here, named, for the card to say so.
            'splits': self.store.splits(),
            'scan': status,
            'tmdb_key': self.tmdb() is not None,
        }

    def list_titles(self, *, q: Optional[str] = None, media_type: Optional[str] = None,
                    state: Optional[str] = None, sort: Optional[str] = None, limit: int = 50,
                    offset: int = 0) -> Dict[str, Any]:
        """One page of titles, each with its file count here, and the filter counts."""
        page = self.store.search(q=q, media_type=media_type, state=state, sort=sort,
                                 limit=limit, offset=offset)
        # Each folder of a show in two folders, with the other folder(s).
        others: Dict[int, List[Dict[str, Any]]] = {}
        for group in self.store.splits():
            for title in group['titles']:
                others[title['id']] = [{'id': t['id'], 'folder': t['folder']}
                                       for t in group['titles'] if t['id'] != title['id']]
        titles = []
        for row in page['rows']:
            item = _public(row)
            item['files'] = {'count': int(row.get('file_count') or 0),
                             'bytes': int(row.get('file_bytes') or 0)}
            item['split_with'] = others.get(row['id'], [])
            titles.append(item)
        return {'titles': titles, 'total': page['total'], 'counts': page['counts'],
                'limit': page['limit'], 'offset': page['offset']}

    # -- the scan ----------------------------------------------------------------

    def start_scan(self, actor: Optional[str] = None) -> Tuple[bool, Dict[str, Any]]:
        """Start the four passes in the background. False while one is running."""
        with self._lock:
            if self._status.get('running'):
                return False, dict(self._status)
            self._status = {'running': True, 'phase': 'catalogues', 'started_at': _now(),
                            'started_by': actor, 'done': 0, 'total': 0}
            self._thread = threading.Thread(target=carry(self._run), name='media-titles-scan',
                                            daemon=True)
            self._thread.start()
            return True, dict(self._status)

    def _set(self, **fields) -> None:
        with self._lock:
            self._status.update(fields)

    def _run(self) -> None:
        result: Dict[str, Any] = {}
        try:
            result['catalogues'] = self.read_catalogues()
            self._set(phase='folders')
            result['folders'] = self.scan_folders()
            client = self.tmdb()
            if client is None:
                result['tmdb'] = {'skipped': 'No TMDB key is set'}
            else:
                self._set(phase='tmdb')
                result['tmdb'] = self.match_tmdb(
                    client, progress=lambda done, total: self._set(done=done, total=total))
                if not result['tmdb'].get('stopped'):
                    self._set(phase='posters', done=0, total=0)
                    result['posters'] = self.fill_posters(
                        client, progress=lambda done, total: self._set(done=done, total=total),
                        again=lambda count: self._set(phase='posters-again', done=0,
                                                      total=count))
            self._set(running=False, phase='done', finished_at=_now(), result=result,
                      error=None)
        except Exception as exc:  # noqa: BLE001 - a scan failure is shown, never raised
            log.exception('Title scan failed')
            self._set(running=False, phase='failed', finished_at=_now(), result=result,
                      error=str(exc))
        said = self._status
        job_ended(log, 'titles.scanned', 'The title folders were matched',
                  done=int(said['phase'] == 'done'), failed=int(said['phase'] == 'failed'),
                  why=said.get('error') or '', result=result, started_at=said.get('started_at'))

    def read_catalogues(self) -> Dict[str, Any]:
        """Pass 0: what Sonarr and Radarr list, TMDB ids included. Skipped when not connected."""
        out: Dict[str, Any] = {}
        if self.media_index is None:
            return out
        for source in SOURCES:
            try:
                if not self.media_index.available(source):
                    out[source] = 'not connected'
                    continue
                ok, count = self.media_index.refresh_library(source)
                out[source] = count if ok else 'did not answer'
            except Exception:  # noqa: BLE001 - a service that fails is skipped
                log.exception('Reading the %s catalogue failed', source)
                out[source] = 'failed'
        return out

    def scan_folders(self) -> Dict[str, Any]:
        """Pass 1: every title folder on the disk has a row, and every row knows its folder."""
        roots = self.local.roots()
        on_disk: Dict[str, List[str]] = {}
        for root in roots:
            try:
                names = [e.name for e in os.scandir(root['path'])
                         if e.is_dir() and not e.name.startswith('.')]
            except OSError as exc:
                log.warning('Could not list %s: %s', root['media_type'], exc)
                continue
            on_disk[root['media_type']] = names
        if not on_disk:
            return {'ok': False, 'reason': 'No library folder could be read'}

        rows = self.store.list_items()
        claimed = {(r['media_type'], r['local_folder']) for r in rows
                   if r.get('media_type') and r.get('local_folder')}
        counts = {'learned': 0, 'added': 0, 'forgotten': 0, 'typed': 0}

        # Rows that know their folder but not which library it is in.
        for row in rows:
            folder = row.get('local_folder')
            if not folder or row.get('media_type'):
                continue
            types = MEDIA_TYPES_FOR.get(row['source'], tuple(on_disk))
            places = [t for t in types if folder in on_disk.get(t, ())
                      and (t, folder) not in claimed]
            if len(places) == 1 and self.store.set_folder(row['id'], places[0], folder):
                claimed.add((places[0], folder))
                row['media_type'] = places[0]
                counts['typed'] += 1

        # Service titles with no folder yet: by name, then year, and none when
        # it could be another title's too. A folder a local-only row holds is
        # still free for this: it is the same title, and the local row is
        # merged in.
        by_service = {(r['media_type'], r['local_folder']) for r in rows
                      if r['source'] in SOURCES and r.get('media_type') and r.get('local_folder')}
        free: Dict[str, Dict[str, List[str]]] = {}
        for media_type, names in on_disk.items():
            for name in names:
                if (media_type, name) not in by_service:
                    free.setdefault(media_type, {}).setdefault(normalise(name), []).append(name)
        local_rows = [row for row in rows if row['source'] == SOURCE_LOCAL]
        titles = {source: Titles([row for row in rows if row['source'] == source], local_rows)
                  for source in SOURCES}
        places = {(media_type, name) for media_type, names in on_disk.items() for name in names}
        places |= {('', name) for _media_type, name in places}
        for row in rows:
            if row['source'] not in SOURCES or row.get('local_folder'):
                continue
            wanted = normalise(row.get('title') or '')
            if not wanted:
                continue
            found, in_doubt = titles[row['source']].match(
                row['title'], row.get('year'),
                [{'media_type': media_type, 'folder': name, 'year': year_of(name)}
                 for media_type in MEDIA_TYPES_FOR[row['source']]
                 for name in free.get(media_type, {}).get(wanted, [])], row, places)
            if in_doubt or len(found) != 1:
                continue
            media_type, name = found[0]['media_type'], found[0]['folder']
            if self.store.set_folder(row['id'], media_type, name):
                claimed.add((media_type, name))
                free[media_type][wanted].remove(name)
                row['local_folder'], row['media_type'] = name, media_type
                titles[row['source']].learned(row)
                counts['learned'] += 1

        # Folders nobody lists: local-only titles.
        for media_type, names in on_disk.items():
            for name in names:
                if (media_type, name) in claimed:
                    continue
                if self.store.add_local(media_type, name, title=without_year(name),
                                        year=year_of(name)):
                    claimed.add((media_type, name))
                    counts['added'] += 1

        # Rows whose folder has gone. A library that reads as empty is more
        # likely an unmounted disk than a deleted library: leave it alone.
        for row in self.store.list_items():
            media_type, folder = row.get('media_type'), row.get('local_folder')
            if not folder or media_type not in on_disk or not on_disk[media_type]:
                continue
            if folder not in on_disk[media_type]:
                self.store.forget_folder(row['id'])
                counts['forgotten'] += 1

        counts['ok'] = True
        counts['folders'] = sum(len(v) for v in on_disk.values())
        return counts

    def match_tmdb(self, client: TmdbClient, progress: Optional[Callable[[int, int], None]] = None,
                   should_stop: Callable[[], bool] = lambda: False) -> Dict[str, Any]:
        """Pass 2: a TMDB id for every title that has a folder and none yet."""
        todo = [r for r in self.store.unmatched() if not r.get('tmdb_searched_at')]
        counts = {'matched': 0, 'needs_pick': 0, 'split': 0, 'failed': 0, 'total': len(todo)}
        misses = 0
        for done, row in enumerate(todo):
            if should_stop():
                break
            if progress:
                progress(done, len(todo))
            kind = tmdb_kind_for(row.get('media_type'))
            if kind is None:
                continue
            try:
                outcome = self._match_one(client, row, kind)
            except Exception:  # noqa: BLE001 - one bad answer must not stop the pass
                log.exception('TMDB match failed for title %s', row.get('id'))
                outcome = 'failed'
            if outcome in ('stop', 'slow'):
                counts['stopped'] = 'TMDB rejected the key' if outcome == 'stop' else SLOW_DOWN
                break
            counts[outcome] = counts.get(outcome, 0) + 1
            # A failed search is not marked searched: the next scan asks again.
            misses = misses + 1 if outcome == 'failed' else 0
            if misses >= GIVE_UP_AFTER:
                counts['stopped'] = 'TMDB did not answer'
                break
        if progress:
            progress(len(todo), len(todo))
        return counts

    def _match_one(self, client: TmdbClient, row: Dict[str, Any], kind: str) -> str:
        if row['source'] == SOURCE_SONARR and row.get('external_id'):
            show = client.find_by_tvdb(row['external_id'])
            if show and show.get('tmdb_id'):
                done, why = self.store.set_tmdb(row['id'], TMDB_TV, show['tmdb_id'],
                                                SOURCE_SONARR, name=show.get('name'),
                                                year=show.get('year'), poster=poster_of(show))
                if done:
                    return 'matched'
                if why == TMDB_TAKEN:
                    # Sonarr says it is a show another folder here holds. Not
                    # searched by name: it would only find the same show.
                    return 'split'
        folder = row.get('local_folder') or row.get('title') or ''
        name, year = without_year(folder), year_of(folder)
        if kind == TMDB_MOVIE:
            ok, results, words = client.search_movies(name, year)
        else:
            ok, results, words = client.search(name, year)
        if not ok:
            if words == 'TMDB rejected the key':
                return 'stop'
            if words == SLOW_DOWN:
                return 'slow'
            return 'failed'
        hit = clear_match(results, name, year)
        if hit is not None:
            done, why = self.store.set_tmdb(row['id'], kind, hit['tmdb_id'], MATCH_AUTO,
                                            name=hit.get('name'), year=hit.get('year'),
                                            poster=poster_of(hit))
            if done:
                return 'matched'
            if why == TMDB_TAKEN:
                return 'split'
        self.store.note_tmdb_searched(row['id'])
        return 'needs_pick'

    def fill_posters(self, client: TmdbClient,
                     progress: Optional[Callable[[int, int], None]] = None,
                     should_stop: Callable[[], bool] = lambda: False,
                     again: Optional[Callable[[int], None]] = None) -> Dict[str, Any]:
        """
        Pass 3: the poster of every matched title that has none recorded yet.

        Each read is tried up to three times by the client. The posters still
        missed get one more round after POSTER_AGAIN_WAIT (`again` is told how
        many); what is missed after that stays "not looked up" for the next
        scan. A refused key, TMDB asking us to slow down, or GIVE_UP_AFTER
        unanswered reads in a row stops the pass.
        """
        todo = self.store.needs_poster()
        counts: Dict[str, Any] = {'found': 0, 'none': 0, 'failed': 0, 'total': len(todo)}
        missed, _ = self._poster_round(client, todo, counts, progress, should_stop)
        if missed and 'stopped' not in counts and not should_stop():
            first = missed
            counts['again'] = len(first)
            if again:
                again(len(first))
            time.sleep(POSTER_AGAIN_WAIT)
            missed, reached = self._poster_round(client, first, counts, progress, should_stop)
            missed += first[reached:]
        counts['failed'] = len(missed)
        return counts

    def _poster_round(self, client: TmdbClient, todo: List[Dict[str, Any]],
                      counts: Dict[str, Any],
                      progress: Optional[Callable[[int, int], None]],
                      should_stop: Callable[[], bool]) -> Tuple[List[Dict[str, Any]], int]:
        """One pass over `todo`: the rows TMDB did not answer for, and how many were asked."""
        missed: List[Dict[str, Any]] = []
        streak = 0
        reached = 0
        for done, row in enumerate(todo):
            if should_stop():
                break
            if progress:
                progress(done, len(todo))
            reached += 1
            try:
                answered, path, words = client.poster(row['tmdb_kind'], row['tmdb_id'])
            except Exception:  # noqa: BLE001 - one bad answer must not stop the pass
                log.exception('TMDB poster read failed for title %s', row.get('id'))
                answered, path, words = False, '', ''
            if not answered:
                missed.append(row)
                if words in ('TMDB rejected the key', SLOW_DOWN):
                    counts['stopped'] = words
                    break
                streak += 1
                if streak >= GIVE_UP_AFTER:
                    counts['stopped'] = 'TMDB did not answer'
                    break
                continue
            streak = 0
            if self.store.set_poster(row['id'], row['tmdb_kind'], row['tmdb_id'], path):
                counts['found' if path else 'none'] += 1
        if progress:
            progress(len(todo), len(todo))
        return missed, reached

    # -- a person's pick -----------------------------------------------------------

    def _title(self, title_id: Any) -> Dict[str, Any]:
        try:
            row = self.store.get_by_id(int(title_id))
        except (TypeError, ValueError):
            row = None
        if row is None:
            raise MediaTitlesError('No such title', 404)
        return row

    def _client(self) -> TmdbClient:
        client = self.tmdb()
        if client is None:
            raise MediaTitlesError('No TMDB key is set. Add one on Sonarr’s Connection tab.', 409)
        return client

    def candidates(self, title_id: Any, query: Optional[str] = None,
                   year: Optional[int] = None) -> Dict[str, Any]:
        """What TMDB has for a title, for the pick list. The folder name by default."""
        row = self._title(title_id)
        client = self._client()
        kind = tmdb_kind_for(row.get('media_type')) or TMDB_TV
        folder = row.get('local_folder') or row.get('title') or ''
        wanted = (query or '').strip() or without_year(folder)
        if year is None and not (query or '').strip():
            year = year_of(folder)
        search = client.search_movies if kind == TMDB_MOVIE else client.search
        ok, results, words = search(wanted, year)
        if ok and not results and year is not None:
            ok, results, words = search(wanted, None)
        if not ok:
            raise MediaTitlesError(words or 'TMDB did not answer', 502)
        # A result another folder here already has: the window says so.
        held = self.store.holders(kind, [r.get('tmdb_id') for r in results], row['id'])
        results = [dict(r, held_by=held.get(r.get('tmdb_id'))) for r in results]
        return {'title': _public(row), 'query': wanted, 'kind': kind, 'results': results}

    def pick(self, title_id: Any, tmdb_id: Any, actor: Optional[str] = None) -> Dict[str, Any]:
        """
        A person's pick. Returns `{title, took_from}`: `took_from` names the
        folder here that held this TMDB entry and lost it to the pick (the two
        then read as one show in two folders), or is None.
        """
        row = self._title(title_id)
        client = self._client()
        try:
            tmdb_id = int(tmdb_id)
        except (TypeError, ValueError):
            raise MediaTitlesError('Pick a result from the list', 400)
        kind = tmdb_kind_for(row.get('media_type')) or TMDB_TV
        found = client.movie(tmdb_id) if kind == TMDB_MOVIE else client.show(tmdb_id)
        if not found:
            raise MediaTitlesError('TMDB has no such entry', 404)
        holder = self.store.holders(kind, [tmdb_id], row['id']).get(tmdb_id)
        done, why = self.store.set_tmdb(row['id'], kind, tmdb_id, MATCH_ADMIN,
                                        name=found.get('name'), year=found.get('year'),
                                        by=actor, poster=poster_of(found))
        if not done:
            if why == TMDB_TAKEN and holder:
                why = (f"“{holder['folder']}” already has this TMDB entry, picked by hand. "
                       'If both folders are this show, move the files into one folder; '
                       'if not, change the pick on that folder first.')
            raise MediaTitlesError(why or 'Could not save the pick', 409)
        title = self.store.get_by_id(row['id'])
        took = holder if holder and title and title.get('local_folder') else None
        if took:
            after = self.store.get_by_id(took['id'])
            took = {'id': took['id'], 'folder': took['folder']} \
                if after and after.get('tmdb_id') is None else None
        return {'title': _public(title), 'took_from': took}

    def no_match(self, title_id: Any, actor: Optional[str] = None) -> Dict[str, Any]:
        """A person says TMDB has nothing for this title; stop asking."""
        row = self._title(title_id)
        self.store.clear_tmdb(row['id'], by=actor, keep_off=True)
        return _public(self.store.get_by_id(row['id']))

    def search_again(self, title_id: Any) -> Dict[str, Any]:
        """Forget the pick or the "no match", so the next scan searches again."""
        row = self._title(title_id)
        self.store.clear_tmdb(row['id'])
        return _public(self.store.get_by_id(row['id']))


def _public(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """What the screen needs to know about one title."""
    if row is None:
        return None
    return {
        'id': row['id'],
        'source': row.get('source'),
        'media_type': row.get('media_type'),
        'folder': row.get('local_folder'),
        'title': row.get('title'),
        'year': row.get('year'),
        'in_service': row.get('source') != SOURCE_LOCAL and bool(row.get('present_in_service')),
        'tmdb': ({
            'kind': row.get('tmdb_kind'), 'id': row.get('tmdb_id'),
            'name': row.get('tmdb_name'), 'year': row.get('tmdb_year'),
            'matched_by': row.get('tmdb_matched_by'), 'matched_at': row.get('tmdb_matched_at'),
            'picked_by': row.get('tmdb_picked_by'),
            # TMDB's path ("/abc.jpg"); the screen adds the image host and size.
            'poster': row.get('tmdb_poster') or None,
        } if row.get('tmdb_id') is not None else None),
        'tmdb_none': row.get('tmdb_id') is None and row.get('tmdb_matched_by') == MATCH_ADMIN,
        'searched_at': row.get('tmdb_searched_at'),
    }
