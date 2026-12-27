#!/usr/bin/env python3
"""
The one reader of `dragoncp_env.env`.

    KEY=value            a comment after a space: KEY=value  # like this
    KEY="a value # 1"    inside quotes everything counts
    export KEY=value     the same as KEY=value

A file that is there and cannot be read raises. An app that starts without its
settings would run with its limits missing.
"""

import re
from pathlib import Path
from typing import Dict

ENV_FILE = Path(__file__).resolve().parent / 'dragoncp_env.env'

_LINE = re.compile(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$')
_QUOTED = re.compile(r'''^\s*(["'])(.*)\1\s*(?:#.*)?$''')
_COMMENT = re.compile(r'\s#.*$')


def parse(text: str) -> Dict[str, str]:
    """The keys and values in the text of an env file."""
    found: Dict[str, str] = {}
    for line in text.splitlines():
        match = _LINE.match(line)
        if not match:
            continue
        key, raw = match.groups()
        quoted = _QUOTED.match(raw)
        found[key] = quoted.group(2) if quoted else _COMMENT.sub('', raw).strip()
    return found


def read(path: Path = ENV_FILE) -> Dict[str, str]:
    """Everything in the env file, or nothing when there is no such file."""
    try:
        text = Path(path).read_text(encoding='utf-8-sig')
    except FileNotFoundError:
        return {}
    return parse(text)
