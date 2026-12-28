#!/usr/bin/env python3
"""
The one place DragonCP deletes on the remote server without a service doing
it: a finished usenet job's folder, or a folder in a download client's
folders that no client lists. Neither client has a call for these.

It is a single `rm` of one exact path, and everything around it exists to
make sure that path can only be what the admin reviewed:

  * the path is one the last measurement listed, taken whole: never built
    from parts, never a pattern;
  * it lies strictly inside one of the download folders measured, and is
    never a library folder, inside one, or above one;
  * the same command first checks that it is still there, is not a link to
    somewhere else, and that nothing in it changed in the last day;
  * `rm` stays on the one disk and never follows a link;
  * a test instance gets no command at all: it reads the real remote server.

Removing a download folder cannot remove a library file: a library file that
shares its bytes is another name for them, and keeps them.
"""

import shlex
from typing import Iterable, List

from env_flags import test_mode_enabled
from services.downloads.measure import MIN_DEPTH, clean, depth, inside

DONE = 'DONE'
GONE = 'GONE'
LINK = 'LINK'
RECENT = 'RECENT'
LEFT = 'LEFT'

#: Nothing changed more recently than this is deleted: it may still be arriving.
RECENT_MINUTES = 24 * 60


class Unsafe(Exception):
    """A path that must not be deleted, with the sentence saying why."""


def check_target(path: str, download_roots: Iterable[str],
                 library_roots: Iterable[str]) -> str:
    """`path` when it may be deleted. Raises `Unsafe` otherwise."""
    if not path or clean(path) != path:
        raise Unsafe('It is not a plain full path.')
    # `[` and `?` are ordinary in release names, and the command below quotes
    # the path whole, so neither is ever read as a pattern.
    if any(mark in path for mark in ('*', '\0', '\n', '\r')):
        raise Unsafe('Its name has a character DragonCP does not delete by.')
    for library in library_roots:
        library = clean(library)
        if library and (inside(path, library) or inside(library, path)):
            raise Unsafe('It is in, or holds, a library folder.')
    for root in download_roots:
        root = clean(root)
        if root and depth(root) >= MIN_DEPTH and path != root and inside(path, root):
            return path
    raise Unsafe('It is not inside a download folder DragonCP measured.')


def delete_command(path: str) -> str:
    """One command that deletes one checked path and says what happened.

    Raises `Unsafe` on a test instance. The callers ask first as well; this is for
    the caller somebody adds and forgets.
    """
    if test_mode_enabled():
        raise Unsafe('This is the test instance, and the remote server is the real one.')
    quoted = shlex.quote(path)
    return (
        f"P={quoted}; "
        f"if [ -L \"$P\" ]; then printf {LINK}; "
        f"elif [ ! -e \"$P\" ]; then printf {GONE}; "
        f"elif [ -n \"$(find \"$P\" -type f -mmin -{RECENT_MINUTES} -print -quit 2>/dev/null)\" ]; "
        f"then printf {RECENT}; "
        f"else rm -rf --one-file-system -- \"$P\" 2>/dev/null; "
        f"if [ -e \"$P\" ]; then printf {LEFT}; else printf {DONE}; fi; fi"
    )


def answers() -> List[str]:
    return [DONE, GONE, LINK, RECENT, LEFT]
