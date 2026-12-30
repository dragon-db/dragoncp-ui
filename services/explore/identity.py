#!/usr/bin/env python3
"""
Episode identity — the anchor the whole comparison hangs off.

Two files are "the same episode" when they carry the same season and episode
number, regardless of what the rest of the filename says. That is what lets us
notice an upgrade:

    local   Show - S01E23 - Title [WEBDL-1080p][OLD-Dragon DB].mkv
    remote  Show - S01E23 - Title [Bluray-2160p][NEW-Dragon DB].mkv

Same episode, different file, different name. Matching on filename would call
that "a file we don't have" and download it alongside the old one, leaving two
copies of S01E23 in the folder. Matching on identity calls it a replacement.

The rules here were derived from the real library, not from a spec. Four things
in that library would break a naive parser:

  * the series title sometimes carries the year and sometimes does not
      A.B.C. - S02E03 - An Episode Title [WEBDL-1080p][DUS-Dragon DB].mkv
      Another Series (2024) - S01E03 - A Third Episode [WEBDL-1080p][HONE].mkv
    -> never parse the title; anchor on the SxxExx code.

  * anime adds an absolute number after the code
      Example Anime (2018) - S01E24 - 024 - Another Episode Title [...].mkv
    -> the code still leads, the absolute number is extra.

  * season folders are not consistently padded ("Season 01" vs "Season 1"),
    and "Specials" exists
    -> compare season *numbers*, never folder strings.

  * some files predate the current naming
      Example Show - S01E15 - 1080p x265.mkv
    -> the code anchor still works, which is why we anchor on it.
"""

import os
import re
from dataclasses import dataclass
from typing import Optional, Tuple

# Files that count as media, for the whole app: every other module takes this
# list, so no two parts can disagree about what is here. Artwork, subtitles and
# .nfo files outnumber the episodes and are never counted.
MEDIA_EXTENSIONS = frozenset({
    '.mkv', '.mp4', '.avi', '.m4v', '.mov', '.wmv', '.flv', '.webm', '.ts', '.m2ts',
    '.mpg', '.mpeg',
})

# Files that travel with the media but never drive a decision.
ANCILLARY_EXTENSIONS = frozenset({
    '.nfo', '.jpg', '.jpeg', '.png', '.srt', '.ass', '.sub', '.idx', '.txt', '.vtt',
})

# S01E23, s01e23, S1E23 — the primary anchor.
_CODE_RE = re.compile(r'[Ss](\d{1,4})[\s._-]?[Ee](\d{1,4})')

# A further episode of the same file. It counts only when it follows without
# doubt: a whole code again ("S01E01.S01E02"), an E and a number ("S01E01E02",
# "S01E01-E03"), or a bare number right behind a dash ("S01E01-03", also with
# a release version, "S01E01-02v2"). A number after " - " is the start of the
# episode's title, or the anime absolute number, and is never an episode.
_NEXT_RE = re.compile(
    r'(?P<gap>[\s._-]*)(?:[Ss](?P<season>\d{1,4})[\s._-]?)?[Ee](?P<coded>\d{1,4})'
    r'|-(?P<bare>\d{1,3})(?:[vV]\d)?(?![0-9A-Za-z]|-[A-DF-Za-df-z])')

# A bare number further away than this is not the end of a range.
_LONGEST_BARE_RANGE = 20

# "S01E01-E9999" names its two ends and nothing between: no file holds that many.
_LONGEST_RANGE = 100

# Absolute-numbered anime that never went through Sonarr's rename, e.g.
# "[Group] Example Anime Title!! - 07 (1080p) [5F530970].mkv"
_ABSOLUTE_RE = re.compile(r'[\s._-]-[\s._-](\d{1,4})(?:v\d)?[\s._-]*[\(\[]')

# "Season 01", "Season 1", "season 2"
_SEASON_FOLDER_RE = re.compile(r'^season[\s._-]*(\d{1,4})$', re.IGNORECASE)


@dataclass(frozen=True, order=True)
class EpisodeKey:
    """A season/episode pair. Season 0 is Specials."""
    season: int
    episode: int

    def __str__(self) -> str:
        return f"S{self.season:02d}E{self.episode:02d}"


def is_media_file(name: str) -> bool:
    """True when the filename is a media file we make decisions about."""
    return os.path.splitext(name)[1].lower() in MEDIA_EXTENSIONS


def is_ancillary_file(name: str) -> bool:
    """True for artwork/metadata/subtitles — carried along, never counted."""
    return os.path.splitext(name)[1].lower() in ANCILLARY_EXTENSIONS


def season_number_from_folder(folder_name: Optional[str]) -> Optional[int]:
    """
    Season number from a season folder name.

    "Season 01" and "Season 1" both give 1 — the library contains both spellings
    and matching the strings would leave those seasons permanently unpaired.
    "Specials" is season 0, which is how Sonarr models it.
    """
    if not folder_name:
        return None

    name = folder_name.strip()
    if name.lower() == 'specials':
        return 0

    match = _SEASON_FOLDER_RE.match(name)
    if match:
        return int(match.group(1))
    return None


def parse_episode_keys(filename: str, season_hint: Optional[int] = None) -> Tuple[EpisodeKey, ...]:
    """
    Episode identities carried by a filename.

    Returns a tuple because one file can hold several episodes; a double
    episode is "the same episode" as either of its halves, so both keys have
    to match. The first code leads. A further episode counts only when it
    touches the code: "S01E01E02", "S01E01.S01E02", and a dash right between
    two numbers, which means "up to", so "S01E01-E03" and "S01E01-03" hold
    episodes 1, 2 and 3 (how Sonarr names a range). A number after " - " never
    counts: "S01E01 - 12 Examples" holds episode 1 only. A code after " - "
    counts only when it is the very next episode ("S01E01 - S01E02"); any
    other is one the title quotes ("S01E05 - S01E12 Commentary"). Returns an empty
    tuple when nothing can be parsed, and the caller decides what to do with
    an unidentifiable file rather than this guessing.

    season_hint is the season number of the containing folder, used only by the
    absolute-numbering fallback.
    """
    if not filename:
        return ()

    stem = os.path.splitext(filename)[0]

    match = _CODE_RE.search(stem)
    if match:
        last = EpisodeKey(int(match.group(1)), int(match.group(2)))
        found = [last]
        position = match.end()
        width = len(match.group(2))
        while True:
            more = _NEXT_RE.match(stem, position)
            if not more:
                break
            if more.group('bare'):
                season, episode, up_to = last.season, int(more.group('bare')), True
                if not last.episode < episode <= last.episode + _LONGEST_BARE_RANGE:
                    break
                # "S01E01-7 Examples" is a title glued to the code: a last
                # episode is written as wide as the first ("S01E01-07").
                if len(more.group('bare')) < width:
                    break
                width = len(more.group('bare'))
            else:
                season = int(more.group('season') or last.season)
                episode, up_to = int(more.group('coded')), more.group('gap') == '-'
                # Further away than one separator, it is most likely a code
                # the title quotes ("S01E05 - S01E12 Commentary", "S01E01 -
                # E10 Things"). Only the very next episode is taken from there,
                # which is how a double is written with " - " between its codes.
                if len(more.group('gap')) > 1 and \
                        (season, episode) != (last.season, last.episode + 1):
                    break
                width = len(more.group('coded'))
            if up_to and season == last.season and episode - last.episode <= _LONGEST_RANGE:
                found.extend(EpisodeKey(season, number)
                             for number in range(last.episode + 1, episode))
            last = EpisodeKey(season, episode)
            found.append(last)
            position = more.end()

        return tuple(dict.fromkeys(found))

    # No SxxExx: fall back to absolute numbering for un-renamed anime. Only
    # usable when we know which season folder the file sits in.
    if season_hint is not None:
        absolute = _ABSOLUTE_RE.search(stem)
        if absolute:
            return (EpisodeKey(season_hint, int(absolute.group(1))),)

    return ()


def parse_absolute_number(filename: str) -> Optional[int]:
    """
    The anime absolute number, when the file carries one.

    Informational only — displayed in the UI, never used for matching, because
    absolute numbering is not present on TV files and is not always consistent
    across seasons.
    """
    stem = os.path.splitext(filename)[0]
    match = _CODE_RE.search(stem)
    if not match:
        return None
    tail = stem[match.end():]
    absolute = re.match(r'[\s._-]+(\d{1,4})[\s._-]', tail)
    return int(absolute.group(1)) if absolute else None


def split_library_path(relative_path: str) -> Tuple[str, Optional[str], str]:
    """
    Split a library-relative path into (series folder, season folder, filename).

    "Show (2024)/Season 01/ep.mkv" -> ("Show (2024)", "Season 01", "ep.mkv")
    "Movie (2024)/movie.mkv"       -> ("Movie (2024)", None, "movie.mkv")

    Anything deeper than series/season/file keeps its intermediate directories
    in the season slot so the path still round-trips.
    """
    parts = [p for p in relative_path.replace('\\', '/').split('/') if p]
    if not parts:
        return '', None, ''
    if len(parts) == 1:
        return '', None, parts[0]
    if len(parts) == 2:
        return parts[0], None, parts[1]
    return parts[0], '/'.join(parts[1:-1]), parts[-1]
