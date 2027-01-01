#!/usr/bin/env python3
"""
A sentence without titles, paths, addresses and account names, so the report can be pasted.

`redact.py` hides what is secret everywhere. This hides what is private, in the report
only: the log files stay on this machine and keep it. It prefers to hide too much. What
it cannot know is a title that is in no table and stands unquoted in a sentence.
"""

import logging
import re
from typing import Any, Callable, Dict, Iterable, List, Set, Tuple

from telemetry.events import KINDS

logger = logging.getLogger(__name__)

TITLE, PLACE, FILE, ADDRESS, ACCOUNT, NAME = (
    '<title>', '<path>', '<file>', '<address>', '<account>', '<name>')

#: Where the names of titles and people are. A table that is gone costs only itself.
_TITLES: Tuple[Tuple[str, str], ...] = (
    ('media_title', 'title'), ('media_title', 'tmdb_name'), ('media_title', 'local_folder'),
    ('sync_run', 'title'), ('sync_run', 'folder_name'), ('backup_run', 'title'),
    ('transfers', 'folder_name'), ('transfers', 'parsed_title'),
    ('radarr_webhook', 'title'), ('sonarr_webhook', 'series_title'),
    ('rename_webhook', 'series_title'), ('backup_capture', 'title'), ('seerr_title', 'title'),
    ('media_edit_job', 'folder'), ('jellyfin_play', 'title'), ('jellyfin_play', 'series_name'))
_PEOPLE: Tuple[Tuple[str, str], ...] = (
    ('admin_account', 'username'), ('jellyfin_play', 'user_name'))

_EXTENSIONS = 'mkv|mp4|avi|m4v|ts|srt|ass|ssa|sub|idx|sup|nfo|jpg|png|torrent|nzb|mka|webm|iso'
_TO_A_FILE = rf'[^\'"“”\n:;]*?\.(?:{_EXTENSIONS})\b(?![^\'"“”\n:;]*/)'
_TO_THE_END = r'(?:[^\'"“”\n:;]|:(?!\s))*'
#: Looks like a host and is a name of the code.
_OF_THE_CODE = re.compile(r'\.(?:py|tsx?|js|json|jsonl|css|html|sock|db|log|service)$|(?:Error|Exception|Timeout|Warning)$')
_PATTERNS: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r'\b[a-z][a-z0-9+.-]{0,15}://[^\s\'"<>]+', re.I), ADDRESS),
    (re.compile(r'\b[\w.+-]{1,64}@[\w-]+(?:\.[\w-]+)*'), ACCOUNT),
    (re.compile(r'(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(?![\d.])'), ADDRESS),
    (re.compile(r'(?<![\w:])(?:[0-9a-f]{0,4}:){3,7}[0-9a-f]{1,4}(?![\w:])', re.I), ADDRESS),
    # To the end of a video's name, or else to the end of the part: a folder's name can
    # hold spaces. The second one is a path inside a library.
    (re.compile(rf'(?<![\w<])~?/(?=[^\s/])(?:{_TO_A_FILE}|{_TO_THE_END})', re.I), PLACE),
    (re.compile(rf'\b(?:movies|films|tv ?shows|tv|series|anime)/(?:{_TO_A_FILE}|{_TO_THE_END})',
                re.I), PLACE),
    # The words with a capital before a year: Example Film (2024).
    (re.compile(r"(?:\b[A-Z0-9][\w'’&.,!?:-]*\s+(?:(?:of|the|a|an|and|in|to|on|for|with|from|at|de|la|[-–&+])\s+)*)+"
                r'(?:\([A-Z]{2,3}\)\s+)?\((?:19|20)\d\d\)'), TITLE),
    (re.compile(rf'[^\n"\'“”|:;]*\.(?:{_EXTENSIONS})\b', re.I), FILE),
    (re.compile(r'[^\n"\'“”|:;]*\bS\d{1,3}(?:E\d{1,4})+\b[^\n"\'“”|:;]*', re.I), TITLE),
    # A release: words with dots, and a year, a size or a source among them, with the
    # words with a capital before it.
    (re.compile(r'(?:\b[A-Z0-9][\w-]*\s+)*(?<![\w.<])'
                r'(?=[^\s"\'/]*\.(?i:(?:19|20)\d\d|\d{3,4}[pi]|S\d+E?\d*|WEB|BluRay|x26[45])\b)'
                r'[\w\[(][^\s"\'/:;]*\.[^\s"\'/:;]+'), TITLE),
    # Something in quotes that is more than a word of code. Each kind of quote by
    # itself, because a title can hold an apostrophe.
    (re.compile(r'"(?=[^"\n]*(?:\s|[A-Z]))[^"\n]+"'), NAME),
    (re.compile(r'“(?=[^”\n]*(?:\s|[A-Z]))[^”\n]+”'), NAME),
    (re.compile(r"(?<!\w)['‘](?=(?:[^'’\n]|['’](?=\w))*?(?:\s|[A-Z]))"
                r"(?:[^'’\n]|['’](?=\w))+['’](?!\w)"), NAME),
    # A host: words and dots. With one dot only in small letters or all in capitals,
    # because `sqlite3.OperationalError` is none.
    (re.compile(r'(?<![\w.<])(?:[A-Za-z0-9-]+\.)+[a-z]{2,24}(?::\d+)?(?![\w.])'), ADDRESS),
    (re.compile(r'(?<![\w.<])(?:[A-Za-z0-9-]+\.){2,}[A-Za-z]{2,24}(?::\d+)?(?![\w.])'), ADDRESS),
    (re.compile(r'(?<![\w.<])(?:[A-Z0-9-]+\.)+[A-Z]{2,24}(?::\d+)?(?![\w.])'), ADDRESS),
)

#: Facts whose text is a fixed word of the code. Of every other fact only numbers pass.
WORDS = frozenset((
    'action', 'about', 'answer', 'asked_by', 'before', 'disk', 'event_type', 'how', 'job', 'kind',
    'last_stage', 'library', 'login_of', 'media_type', 'now', 'page', 'page_version', 'problem',
    'request', 'route', 'severity', 'side', 'source', 'state', 'status', 'target_type', 'tool', 'version',
    'version_before', 'waited_for', 'why'))
#: A page and a request are patterns of the code: no space in them, and no title.
_ROUTE = re.compile(r'^(?:[A-Z]+ )?/[\w$./<>{}:-]*$')
_WORD = re.compile(r'^[\w$.:/<>{}() ,+-]{1,80}$')


_REMEMBERED = 5000
#: The patterns get slow on a very long text, and a reason is a sentence.
_LONGEST = 1000
_NOT_CLOSED = re.compile(r'["“‘][^"”’\n]*$|(?<!\w)\'[^\'\n]*$')


def _longest_first(names: Iterable[str]) -> List[Tuple[str, str]]:
    """Each name with its small letters, so a longer one goes before a part of it."""
    return [(name, name.casefold()) for name in sorted(set(names), key=len, reverse=True)]


def _unless_code(found: 're.Match[str]') -> str:
    word = found.group(0)
    ours = '/' not in word and (word in KINDS or _OF_THE_CODE.search(word))
    return word if ours else ADDRESS


class Hider:
    def __init__(self, titles: Iterable[str] = (), accounts: Iterable[str] = ()):
        # One short ordinary word would be hidden all over a sentence.
        known = {title.strip() for title in titles if title and len(title.strip()) >= 3}
        self._titles = _longest_first(known)
        self._accounts = _longest_first(name for name in accounts if name)
        #: A log repeats itself, and every sentence is held against every title.
        self._hidden: Dict[str, str] = {}

    @classmethod
    def from_database(cls, rows: Callable[..., List[Dict[str, Any]]]) -> 'Hider':
        titles: Set[str] = set()
        for table, column in _TITLES:
            try:
                for row in rows(f'SELECT DISTINCT {column} AS name FROM {table} '
                                f'WHERE {column} IS NOT NULL'):
                    said = str(row['name'])
                    # Folders as "Example (2024)", and what comes after the last slash.
                    titles.update((said, said.rstrip('/').rpartition('/')[2],
                                   re.sub(r'\s*\(\d{4}\)\s*$', '', said)))
            except Exception as error:  # noqa: BLE001 - the patterns below still hide most
                logger.warning('Names could not be read from %s: %s', table, error)
        people: Set[str] = set()
        for table, column in _PEOPLE:
            try:
                people.update(str(row['name']) for row in rows(
                    f'SELECT DISTINCT {column} AS name FROM {table} WHERE {column} IS NOT NULL'))
            except Exception as error:  # noqa: BLE001 - as above
                logger.warning('Names could not be read from %s: %s', table, error)
        return cls(titles, people)

    def text(self, said: Any) -> str:
        text = str(said or '')
        if text not in self._hidden:
            if len(self._hidden) >= _REMEMBERED:
                self._hidden.clear()
            self._hidden[text] = self._hide(text)
        return self._hidden[text]

    def _hide(self, text: str) -> str:
        cut = len(text) > _LONGEST
        text = text[:_LONGEST]
        for names, instead in ((self._titles, TITLE), (self._accounts, ACCOUNT)):
            lowered = text.casefold()
            for name, low in names:
                # A single word counts only as it is written: "You" is a title, "you" is not.
                exact = instead == TITLE and ' ' not in name
                if low in lowered and (not exact or name in text):
                    text = re.sub(rf'(?<!\w){re.escape(name)}(?!\w)', instead, text,
                                  flags=0 if exact else re.I)
                    lowered = text.casefold()
        for pattern, instead in _PATTERNS:
            text = pattern.sub(_unless_code if instead == ADDRESS else instead, text)
        # The cut can take the second quote away from a name.
        return _NOT_CLOSED.sub(NAME, text) + ' …' if cut else text

    def word(self, value: str) -> str:
        """A word of the code, or a request as the code names it."""
        return value if _ROUTE.match(value) else self.text(value)

    def facts(self, facts: Any) -> Dict[str, Any]:
        """Numbers, and the words the code uses. Everything else is left out."""
        kept = {}
        for name, value in (facts or {}).items() if isinstance(facts, dict) else ():
            if value is None or isinstance(value, (bool, int, float)):
                kept[name] = value
            elif isinstance(value, list) and value and all(
                    isinstance(item, (bool, int, float)) for item in value):
                kept[name] = value
            elif name in WORDS and isinstance(value, str) and _WORD.match(value):
                route = name in ('page', 'request') and _ROUTE.match(value)
                kept[name] = value if route else self.text(value)
        return {name: value for name, value in kept.items() if value is not None}


class Open(Hider):
    """For a report that keeps the names. Secrets were hidden before anything was saved."""

    def text(self, said: Any) -> str:
        return str(said or '')

    def facts(self, facts: Any) -> Dict[str, Any]:
        return dict(facts) if isinstance(facts, dict) else {}
