#!/usr/bin/env python3
"""
Remote space: what DragonCP suggests for one season or film, and why.

Every function here is pure: rows in, a verdict out. The verdicts are advice.
What stops a delete outright is in `service.py`.

The states, in the order they outrank each other:

  busy       a sync, download or import is running for it now
  notlocal   the media server does not hold all of it
  airing     the season has not properly ended
  titles     Sonarr has real titles for episodes here still named TBA
             (only the review and the run ask this; the list cannot)
  seeding    a public torrent seeds from these very files (likewise)
  clear      on the media server, ended, nothing running
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from services import library_compare as cmp
import timeutil

CLEAR = 'clear'
AIRING = 'airing'
NOT_LOCAL = 'notlocal'
BUSY = 'busy'
#: What the list counts. `TITLES` and `SEEDING` are not among them: they take a
#: question to Sonarr and to qBittorrent that only the review and the run ask.
STATES = (CLEAR, AIRING, NOT_LOCAL, BUSY)
TITLES = 'titles'
SEEDING = 'seeding'

#: A season whose last episode aired this long ago, with none announced, is
#: taken to be over.
ENDED_AFTER = timedelta(days=30)


def parse_when(value: Any) -> Optional[datetime]:
    """Sonarr's timestamps ("2026-12-14T15:00:00Z"), as aware datetimes."""
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def ago(then: datetime, now: datetime) -> str:
    """"9 days ago", "5 months ago", "2 years ago"."""
    days = max(0, (now - then).days)
    if days < 1:
        return 'today'
    if days < 60:
        return f"{days} day{'s' if days != 1 else ''} ago"
    if days < 730:
        return f"{days // 30} months ago"
    return f"{days // 365} years ago"


def day_words(moment: datetime, now: datetime) -> str:
    """"14 Dec", with the year when it is not this one."""
    shown = timeutil.in_display_zone(moment)
    return timeutil.day(moment, year=shown.year != timeutil.in_display_zone(now).year)


def season_label(number: Optional[int]) -> str:
    if number is None:
        return 'Film'
    return 'Specials' if number == 0 else f"Season {number}"


def airing(season: Dict[str, Any], seasons: Iterable[Dict[str, Any]], status: str,
           now: datetime, *, to_come: Optional[int] = None,
           finale: bool = False) -> Tuple[bool, str]:
    """Has this season properly ended? Returns (ended, words).

    Ended needs two things: nothing still to air, and one sign it is over: a
    finale, the series ended, a later season has aired, or the last episode
    aired 30 or more days ago. With no sign either way it "may still be
    airing", which is not ended.

    `season` and `seasons` carry `next_airing` and `previous_airing` as the
    library view gives them. `to_come` and `finale` are known only when the
    season's episodes were read (the review, not the list).
    """
    number = season.get('season_number')
    if number == 0:
        # Specials have no run to end; they are added whenever one appears.
        return True, ''
    upcoming = parse_when(season.get('next_airing'))
    last = parse_when(season.get('previous_airing'))
    if upcoming is not None or (to_come or 0) > 0:
        count = (f"{to_come} episode{'s' if to_come != 1 else ''} still to come"
                 if to_come else 'More episodes still to come')
        if upcoming is not None:
            return False, f"{count}. Next one on {day_words(upcoming, now)}."
        return False, f"{count}, with no air date yet."

    when = f" {ago(last, now)}" if last else ''
    if finale:
        return True, f"Finale aired{when}."
    if str(status or '').lower() == 'ended':
        return True, 'Series ended.'
    for other in seasons:
        later = other.get('season_number')
        if later is not None and number is not None and later > number and (
                other.get('previous_airing') or other.get('episode_file_count')):
            return True, 'A later season has aired.'
    if last is not None and now - last >= ENDED_AFTER:
        return True, f"Last episode aired {ago(last, now)}."
    if last is not None:
        return False, f"May still be airing. Last episode aired {ago(last, now)}."
    return False, 'May still be airing. The review checks each episode.'


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'s' if count != 1 else ''}"


def _not_compared(entry: Dict[str, Any]) -> str:
    return entry.get('state_reason') or 'Could not be compared with the media server.'


def season_here(entry: Dict[str, Any], season: Dict[str, Any]) -> Tuple[bool, str]:
    """Is this season on the media server, going by the library list's reads.

    The list never asks about one title; it reads the catalogue, the disk and
    recent imports once. The review repeats this file by file (`season_exact`).
    """
    number = season['season_number']
    state = entry.get('sync_state')
    theirs = season.get('episode_file_count') or 0
    if state == cmp.UNKNOWN:
        return False, _not_compared(entry)
    if state in (cmp.NEVER, cmp.NO_FILES) or not entry.get('present_locally'):
        return False, 'Never synced to the media server.'
    for reason in entry.get('attention') or []:
        if reason.get('season_number') != number:
            continue
        kind = reason.get('kind')
        if kind == 'season_not_here':
            return False, 'This season is not on the media server.'
        if kind == 'short':
            return False, (f"{reason.get('count')} of {reason.get('theirs') or theirs} episodes "
                           f"are not on the media server.")
        if kind == 'not_matching':
            return False, 'The files on the media server do not match the remote ones.'
        if kind == 'new_import':
            return False, (f"{_plural(reason.get('count') or 1, 'newer episode')} on the remote "
                           f"server {'is' if (reason.get('count') or 1) == 1 else 'are'} not on "
                           f"the media server yet.")
        if kind == 'new_file':
            return False, 'A newer file on the remote server has not been synced yet.'
        if kind == 'nested':
            return False, ('Its files on the media server sit a folder too deep. '
                           'Repair them in Browse media first.')
        return False, 'The media server does not hold all of it.'
    if not season.get('counts_towards_state'):
        # Specials are left out of the list's judgement; count them here.
        here = season.get('episodes_here') or 0
        if here < theirs:
            return False, f"{theirs - here} of {theirs} specials are not on the media server."
    return True, 'On the media server.'


def film_here(entry: Dict[str, Any]) -> Tuple[bool, str]:
    state = entry.get('sync_state')
    if state == cmp.TITLE_IN_SYNC:
        return True, 'On the media server.'
    if state == cmp.OUT_OF_SYNC:
        return False, 'The media server holds a different file.'
    if state == cmp.NEEDS_REPAIR:
        return False, ('Its file on the media server sits a folder too deep. '
                       'Repair it in Browse media first.')
    if state == cmp.UNKNOWN:
        return False, _not_compared(entry)
    return False, 'Never synced to the media server.'


def season_exact(season: Optional[Dict[str, Any]], files: int) -> Tuple[bool, str]:
    """The same question, answered file by file from a fresh comparison."""
    if not season:
        return False, 'This season is not on the media server.'
    counts = season.get('counts') or {}
    missing = counts.get(cmp.MISSING_HERE, 0)
    different = counts.get(cmp.DIFFERENT, 0)
    nested = counts.get(cmp.NESTED, 0)
    total = files or (missing + different + nested + counts.get(cmp.IN_SYNC, 0))
    if missing and missing >= total:
        return False, 'Never synced to the media server.'
    if missing:
        return False, (f"{missing} of {total} episodes have no copy on the media server. "
                       f"{'It' if missing == 1 else 'Those ' + str(missing)} would be gone "
                       f"for good.")
    if different:
        return False, (f"{_plural(different, 'episode')} on the media server "
                       f"{'is' if different == 1 else 'are'} a different file from the remote "
                       f"one.")
    if nested:
        return False, ('Its files on the media server sit a folder too deep. '
                       'Repair them in Browse media first.')
    return True, 'On the media server.'


def files_matched(files: List[Dict[str, Any]], episodes: List[Dict[str, Any]],
                  season: Optional[Dict[str, Any]]) -> Tuple[bool, str]:
    """Is every remote file of the season one the comparison found here.

    `season_exact` counts episodes, and the comparison walks episodes too. So a
    file no episode names is compared by nobody, and an episode naming a file
    the list does not hold was compared with nothing: both happen when an
    import lands between Sonarr's two answers. Every file that would be
    deleted has to belong to an episode that is in sync, or this says no.
    """
    number = (season or {}).get('season_number')
    states = {row.get('episode_number'): row.get('state')
              for row in (season or {}).get('episodes') or []}
    owners: Dict[Any, List[Any]] = {}
    for episode in episodes or []:
        if isinstance(episode, dict) and episode.get('seasonNumber') == number \
                and episode.get('episodeFileId'):
            owners.setdefault(episode['episodeFileId'], []).append(episode.get('episodeNumber'))
    listed = {record.get('id') for record in files or []}
    loose = sum(1 for record in files or []
                if not owners.get(record.get('id'))
                or any(states.get(n) != cmp.IN_SYNC for n in owners[record.get('id')]))
    unlisted = sum(1 for file_id in owners if file_id not in listed)
    if not (loose or unlisted):
        return True, 'On the media server.'
    count = loose or unlisted
    return False, (f"{_plural(count, 'file')} on the remote server could not be matched to an "
                   f"episode on the media server. Sonarr may be importing: check it again.")


def film_exact(result: Dict[str, Any]) -> Tuple[bool, str]:
    state = ((result or {}).get('movie') or {}).get('state')
    if state == cmp.IN_SYNC:
        return True, 'On the media server.'
    if state == cmp.DIFFERENT:
        return False, 'The media server holds a different file from the remote one.'
    if state == cmp.NESTED:
        return False, ('Its file on the media server sits a folder too deep. '
                       'Repair it in Browse media first.')
    return False, 'This film was never synced. The remote copy is the only copy.'


def episodes_to_come(episodes: List[Dict[str, Any]], season_number: int,
                     now: datetime) -> Dict[str, Any]:
    """What one season's own episodes say about whether it is over.

    Sonarr's per-season air dates cover only monitored episodes, so a season
    someone unmonitored comes back with none. The episodes always carry theirs.
    Returns `to_come` (episodes with no file that have not aired), `finale`
    (its finale has aired), and `next_airing` / `previous_airing` as ISO text.
    """
    to_come = 0
    finale = False
    upcoming: Optional[datetime] = None
    last: Optional[datetime] = None
    for episode in episodes or []:
        if not isinstance(episode, dict) or episode.get('seasonNumber') != season_number:
            continue
        aired = parse_when(episode.get('airDateUtc'))
        if not episode.get('hasFile') and (aired is None or aired > now):
            to_come += 1
            if aired is not None and (upcoming is None or aired < upcoming):
                upcoming = aired
        if aired is not None and aired <= now and (last is None or aired > last):
            last = aired
        if episode.get('finaleType') in ('season', 'series') and (
                episode.get('hasFile') or (aired is not None and aired <= now)):
            finale = True
    return {'to_come': to_come, 'finale': finale,
            'next_airing': upcoming.isoformat() if upcoming else None,
            'previous_airing': last.isoformat() if last else None}


def same_folder(sync_path: str, item_path: str) -> bool:
    """Whether a sync reads from this title's remote folder, or from inside it."""
    a = (sync_path or '').rstrip('/')
    b = (item_path or '').rstrip('/')
    if not a or not b:
        return False
    return a == b or a.startswith(b + '/') or b.startswith(a + '/')


def verdict(*, busy: str = '', here: Tuple[bool, str] = (True, ''),
            ended: Tuple[bool, str] = (True, ''),
            titles: Tuple[bool, str] = (True, '')) -> Dict[str, Any]:
    """One state and one sentence, plus every warning that applies."""
    warnings: List[Dict[str, str]] = []
    if not here[0]:
        warnings.append({'kind': NOT_LOCAL, 'text': here[1]})
    if not ended[0]:
        warnings.append({'kind': AIRING, 'text': ended[1]})
    if not titles[0]:
        warnings.append({'kind': TITLES, 'text': titles[1]})
    if busy:
        return {'state': BUSY, 'why': busy, 'warnings': warnings}
    if warnings:
        return {'state': warnings[0]['kind'], 'why': warnings[0]['text'], 'warnings': warnings}
    why = ' '.join(part for part in (here[1], ended[1]) if part)
    return {'state': CLEAR, 'why': why, 'warnings': []}
