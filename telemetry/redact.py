#!/usr/bin/env python3
"""
What never reaches a log, a record or a report: passwords, keys and tokens.

Text is cleaned by pattern (`clean_text`), data by the name of each field
(`clean_facts`) and then its text by pattern too.
"""

import base64
import re
from typing import Any

HIDDEN = '<redacted>'

_SECRET_NAME = r'(?:SECRET|PASS(?:WORD|WD|PHRASE|KEY)|TOKEN|API[_-]?KEY|AUTHORIZATION|COOKIE)'
# A name that holds one of these words, and its value: what stands in quotes, or
# else the rest of the line, because a password can hold spaces. Every repeat below that
# can start again inside a long word is bounded: this runs on each line, in the thread
# that spoke.
_SECRET_PATTERN = re.compile(
    r"""(?i)(""" + _SECRET_NAME + r"""[A-Z0-9_]{0,40}["']?\s*[:=]\s*)"""
    r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|.+)""")
# The end of a Discord webhook address is its password.
_WEBHOOK_URL_PATTERN = re.compile(r"(?i)(/api/webhooks/\d+/)[A-Za-z0-9_\-]+")
_BEARER_TOKEN_PATTERN = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=\-]+")
# "Basic" is also a word: `_hide_pair` looks at what follows.
_BASIC_PATTERN = re.compile(r"(?i)(\bbasic\s+)([A-Za-z0-9+/]{4,}={0,2})")
# Up to the last @, because a password can hold one.
_ADDRESS_PASSWORD_PATTERN = re.compile(r"(?i)(\b[a-z][a-z0-9+.\-]{0,15}://[^\s/:@]*:)[^\s/]+(?=@)")

#: Field names whose value is hidden whole.
_SECRET_FIELD = re.compile(r'(?i)(' + _SECRET_NAME + r'|CREDENTIAL)')
#: Deeper than any fact is. It stops a structure that holds itself.
_DEEPEST = 6


def _hide_pair(found: 're.Match[str]') -> str:
    word = found.group(2)
    secret = bool(re.search(r'[A-Z0-9+/=]', word))
    if not secret:
        try:
            secret = b':' in base64.b64decode(word)
        except ValueError:
            pass
    return found.group(1) + HIDDEN if secret else found.group(0)


def clean_text(text: str) -> str:
    text = _SECRET_PATTERN.sub(r"\1" + HIDDEN, text)
    text = _WEBHOOK_URL_PATTERN.sub(r"\1" + HIDDEN, text)
    text = _ADDRESS_PASSWORD_PATTERN.sub(r"\1" + HIDDEN, text)
    text = _BASIC_PATTERN.sub(_hide_pair, text)
    return _BEARER_TOKEN_PATTERN.sub(r"\1" + HIDDEN, text)


def printable(text: str) -> str:
    """
    The same text, with what is not valid UTF-8 replaced. A file name on disk is bytes,
    and the database, a socket and a log file all refuse one that is no text.
    """
    try:
        text.encode('utf-8')
        return text
    except UnicodeEncodeError:
        return text.encode('utf-8', 'replace').decode('utf-8')


def clean_facts(value: Any, _depth: int = 0) -> Any:
    """The same data with every secret hidden, and only types JSON can hold."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if _depth >= _DEEPEST:
        return '…'
    if isinstance(value, dict):
        return {str(key): HIDDEN if _SECRET_FIELD.search(str(key)) and item not in (None, '')
                and not isinstance(item, bool)
                else clean_facts(item, _depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [clean_facts(item, _depth + 1) for item in value]
    return clean_text(str(value))
