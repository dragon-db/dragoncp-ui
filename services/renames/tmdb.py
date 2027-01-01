#!/usr/bin/env python3
"""
TMDB: episode titles for what Sonarr has no title for, and the TMDB id of
every title in the library (shows and films) for the title table.

Read only, through the one transport every outbound call uses. The key is the
API Read Access Token from themoviedb.org, sent in a header so it never appears
in an address that could be logged. The older short API key also works; it
travels as a query parameter, which the transport strips from every logged
address.

Answers are kept for an hour: a season's titles do not change minute to minute,
and the same season is asked about by the title check, the preview and the
rename that follows it.
"""

import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode

from services.connectors import transport

API = 'https://api.themoviedb.org/3'

#: Seconds an answer is reused.
CACHE_SECONDS = 3600

#: Seconds between two requests, one request at a time for the whole app.
#: TMDB's ceiling is about 40 a second; four keeps a scan of a whole library
#: a gentle trickle, far from anything that could get the key refused.
SPACING = 0.25

#: Seconds one try may take. TMDB answers in under a second.
TIMEOUT = 8.0

#: Tries per read. From the media server, TMDB's connection is sometimes cut
#: during the secure handshake (about one try in three, measured 2026-12-04);
#: a try a moment later usually gets through. Only a read that got no answer,
#: a 5xx or a 429 is tried again: a 404 or a refused key never is.
ATTEMPTS = 3

#: Seconds before the second and the third try.
RETRY_WAITS = (2.0, 5.0)

#: After a 429, every TMDB request in the app waits out TMDB's Retry-After
#: (this long when it names none, at most MAX_COOL_DOWN)...
COOL_DOWN = 10.0
MAX_COOL_DOWN = 300.0
#: ...but a read waits at most this long for it. Longer, and the read answers
#: SLOW_DOWN without asking, so a person's search does not hang and a scan
#: stops instead of queueing.
MAX_COOL_WAIT = 30.0
SLOW_DOWN = 'TMDB asked us to slow down'

_SHORT_KEY = re.compile(r'^[0-9a-f]{32}$', re.IGNORECASE)

_cache: Dict[Tuple[str, str], Tuple[float, Any]] = {}
_cache_lock = threading.Lock()
_pace_lock = threading.Lock()
_last_call = [0.0]
_cool_until = [0.0]


def _worth_another_try(result: Any) -> bool:
    """No answer at all, TMDB having a bad moment, or TMDB asking us to wait."""
    status = result.status_code
    return status is None or status == 429 or status >= 500


def _no_match(answer: Any) -> str:
    """A search that found nothing. Only how the call is counted."""
    found = answer.json
    if found is None:
        return 'unknown_answer'
    lists = [value for name, value in found.items()
             if name.endswith('results')] if isinstance(found, dict) else []
    return 'no_match' if lists and not any(lists) else ''


class TmdbClient:
    def __init__(self, token: str, language: str = 'en-US'):
        self.token = (token or '').strip()
        self.language = language

    # -- plumbing ----------------------------------------------------------

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None,
             cache: bool = True) -> Tuple[bool, Any, str]:
        """One read. Returns (usable, parsed, words). Never raises."""
        if not self.token:
            return False, None, 'No TMDB key is set'
        query = {k: v for k, v in (params or {}).items() if v not in (None, '')}
        headers = {'Accept': 'application/json'}
        if _SHORT_KEY.match(self.token):
            query['api_key'] = self.token
        else:
            headers['Authorization'] = f"Bearer {self.token}"
        url = f"{API}{path}"
        if query:
            url = f"{url}?{urlencode(query)}"

        key = (self.token[-8:], url.replace(self.token, ''))
        if cache:
            with _cache_lock:
                hit = _cache.get(key)
            if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
                return True, hit[1], ''

        result = None
        for attempt in range(ATTEMPTS):
            if attempt:
                time.sleep(RETRY_WAITS[min(attempt, len(RETRY_WAITS)) - 1])
            with _pace_lock:
                now = time.monotonic()
                cooling = _cool_until[0] - now
                if cooling > MAX_COOL_WAIT:
                    return False, None, SLOW_DOWN
                wait = max(SPACING - (now - _last_call[0]), cooling)
                if wait > 0:
                    time.sleep(wait)
                # The transport's own retry is immediate; these tries wait.
                result = transport.send('GET', url, service='tmdb', headers=headers, timeout=TIMEOUT,
                                        max_retries=0, judge=_no_match,
                                        operation=transport.operation('GET', path))
                _last_call[0] = time.monotonic()
                if result.status_code == 429:
                    _cool_until[0] = _last_call[0] + min(
                        result.retry_after or COOL_DOWN, MAX_COOL_DOWN)
            if result.ok or not _worth_another_try(result):
                break

        if not result.ok:
            if result.status_code in (401, 403):
                return False, None, 'TMDB rejected the key'
            if result.status_code == 404:
                return False, None, 'TMDB has no such entry'
            if result.status_code == 429:
                return False, None, SLOW_DOWN
            return False, None, result.error or 'TMDB did not answer'
        parsed = result.json
        if parsed is None:
            return False, None, 'TMDB answered with something unreadable'
        if cache:
            with _cache_lock:
                if len(_cache) > 2000:
                    _cache.clear()
                _cache[key] = (time.monotonic(), parsed)
        return True, parsed, ''

    # -- the questions -------------------------------------------------------

    def check(self) -> Tuple[bool, str]:
        ok, payload, words = self._get('/authentication', cache=False)
        if ok and isinstance(payload, dict) and payload.get('success'):
            return True, 'TMDB key works'
        return False, words or 'TMDB did not accept the key'

    def find_by_tvdb(self, tvdb_id: Any) -> Optional[Dict[str, Any]]:
        """The TMDB show for a TVDB id — how a Sonarr series is matched."""
        if tvdb_id in (None, '', 0):
            return None
        ok, payload, _ = self._get(f"/find/{quote(str(tvdb_id))}",
                                   {'external_source': 'tvdb_id'})
        if not ok or not isinstance(payload, dict):
            return None
        results = payload.get('tv_results') or []
        return _show(results[0]) if results and isinstance(results[0], dict) else None

    def search(self, query: str, year: Optional[int] = None) -> Tuple[bool, List[Dict[str, Any]], str]:
        """Shows matching a name, best first."""
        query = (query or '').strip()
        if not query:
            return False, [], 'Type a name to search for'
        ok, payload, words = self._get('/search/tv', {
            'query': query, 'first_air_date_year': year, 'language': self.language,
            'include_adult': 'false',
        })
        if not ok or not isinstance(payload, dict):
            return False, [], words
        rows = [_show(r) for r in payload.get('results') or [] if isinstance(r, dict)]
        return True, rows[:8], ''

    def search_movies(self, query: str, year: Optional[int] = None) \
            -> Tuple[bool, List[Dict[str, Any]], str]:
        """Films matching a name, best first."""
        query = (query or '').strip()
        if not query:
            return False, [], 'Type a name to search for'
        ok, payload, words = self._get('/search/movie', {
            'query': query, 'primary_release_year': year, 'language': self.language,
            'include_adult': 'false',
        })
        if not ok or not isinstance(payload, dict):
            return False, [], words
        rows = [_movie(r) for r in payload.get('results') or [] if isinstance(r, dict)]
        return True, rows[:8], ''

    def movie(self, tmdb_id: Any) -> Optional[Dict[str, Any]]:
        """One film."""
        ok, payload, _ = self._get(f"/movie/{int(tmdb_id)}", {'language': self.language})
        if not ok or not isinstance(payload, dict):
            return None
        return _movie(payload)

    def poster(self, kind: str, tmdb_id: Any) -> Tuple[bool, str, str]:
        """
        An entry's poster path. Returns (answered, path, words).

        Answered with '' when TMDB has no poster, or no such entry any more;
        not answered (and `words` says why) when TMDB could not be asked. The
        same read as `movie()` / `show()`, so their cached answer is reused.
        """
        if kind not in ('movie', 'tv'):
            return False, '', 'Not a TMDB kind'
        ok, payload, words = self._get(f"/{kind}/{int(tmdb_id)}", {'language': self.language})
        if not ok:
            if words == 'TMDB has no such entry':
                return True, '', ''
            return False, '', words
        path = payload.get('poster_path') if isinstance(payload, dict) else None
        return True, path if isinstance(path, str) and path.startswith('/') else '', ''

    def show(self, tmdb_id: Any) -> Optional[Dict[str, Any]]:
        """A show with its seasons and how many episodes each holds."""
        ok, payload, _ = self._get(f"/tv/{int(tmdb_id)}", {'language': self.language})
        if not ok or not isinstance(payload, dict):
            return None
        out = _show(payload)
        out['seasons'] = {
            int(s['season_number']): int(s.get('episode_count') or 0)
            for s in payload.get('seasons') or []
            if isinstance(s, dict) and isinstance(s.get('season_number'), int)
        }
        return out

    def season(self, tmdb_id: Any, season_number: int) -> Optional[Dict[int, Dict[str, Any]]]:
        """Every episode of one season: {number: {'title', 'air_date'}}. None when unknown."""
        ok, payload, _ = self._get(f"/tv/{int(tmdb_id)}/season/{int(season_number)}",
                                   {'language': self.language})
        if not ok or not isinstance(payload, dict):
            return None
        out: Dict[int, Dict[str, Any]] = {}
        for episode in payload.get('episodes') or []:
            if not isinstance(episode, dict) or not isinstance(episode.get('episode_number'), int):
                continue
            out[episode['episode_number']] = {
                'title': (episode.get('name') or '').strip(),
                'air_date': episode.get('air_date') or None,
            }
        return out


def _show(row: Dict[str, Any]) -> Dict[str, Any]:
    first = row.get('first_air_date') or ''
    year = int(first[:4]) if first[:4].isdigit() else None
    return {
        'tmdb_id': row.get('id'),
        'name': row.get('name') or row.get('original_name') or '',
        'original_name': row.get('original_name') or '',
        'year': year,
        'first_air_date': first or None,
        'overview': (row.get('overview') or '')[:240],
        'poster_path': row.get('poster_path'),
    }


def _movie(row: Dict[str, Any]) -> Dict[str, Any]:
    released = row.get('release_date') or ''
    year = int(released[:4]) if released[:4].isdigit() else None
    return {
        'tmdb_id': row.get('id'),
        'name': row.get('title') or row.get('original_title') or '',
        'original_name': row.get('original_title') or '',
        'year': year,
        'first_air_date': released or None,
        'overview': (row.get('overview') or '')[:240],
        'poster_path': row.get('poster_path'),
    }


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()
