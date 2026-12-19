#!/usr/bin/env python3
"""
File manager: reading the paths and names a browser sends.

Every path arrives as a library and a path inside it, never as an absolute
path. This module turns that text into folder names, and refuses anything that
could step outside the library. `security.validate_path_component` is not
used here because it refuses every name containing "..", and real titles end
in "..." often enough.
"""

import os
import unicodedata
from typing import List

#: A file or folder name longer than this cannot be written on the disk.
MAX_NAME_BYTES = 255

#: The name DragonCP gives a copy while it is still arriving on another disk.
MOVING_SUFFIX = '.dragoncp-move'


class BadPath(ValueError):
    """A path or name that cannot be used, with the sentence to show."""


def split(text) -> List[str]:
    """The folder names in a path inside a library. '' is the library itself."""
    if text is None:
        return []
    if not isinstance(text, str):
        raise BadPath('That path could not be read.')
    text = text.strip('/')
    if not text:
        return []
    parts = text.split('/')
    for part in parts:
        if part in ('', '.', '..') or '\x00' in part:
            raise BadPath('That path could not be read.')
    return parts


def join(parts) -> str:
    return '/'.join(parts)


def clean_name(text) -> str:
    """A name an admin typed for a file or folder, or BadPath saying why not."""
    if not isinstance(text, str):
        raise BadPath('Type a name.')
    name = unicodedata.normalize('NFC', text)
    if not name.strip():
        raise BadPath('Type a name.')
    if name != name.strip():
        raise BadPath('A name cannot start or end with a space.')
    if '/' in name or '\\' in name:
        raise BadPath('A name cannot contain a slash.')
    if any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise BadPath('A name cannot contain line breaks or control characters.')
    if name.startswith('.'):
        raise BadPath('A name cannot start with a dot: the media server would hide it.')
    if len(name.encode('utf-8')) > MAX_NAME_BYTES:
        raise BadPath('That name is too long for the disk.')
    return name


def inside(path: str, folder: str) -> bool:
    """Whether `path` is `folder` or somewhere in it. Both already normalised."""
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def overlaps(path_a: str, path_b: str) -> bool:
    """The same folder, or one inside the other."""
    return inside(path_a, path_b) or inside(path_b, path_a)
