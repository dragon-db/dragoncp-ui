#!/usr/bin/env python3
"""
The media tools DragonCP knows about, and how to ask each for its version.

Three families: MKVToolNix (the MKV readers and the in-place editor), FFmpeg
(ffprobe reads any container, MP4 included), and MediaInfo (a second opinion).
Plus the helpers that keep a read polite: `nice` and `ionice` lower its
priority, `timeout` bounds it on the remote server.

The remote server is only ever read (operator, 2026-11-14): DragonCP never
edits a file there, so only the readers are looked for on it.
"""

import re
from dataclasses import dataclass
from typing import Optional, Tuple

#: Where a tool may live besides the process's own PATH. The production unit
#: sets PATH without `/snap/bin`, and a snap install is a normal way to get
#: MediaInfo on Ubuntu, so the search does not depend on what PATH says.
EXTRA_SEARCH_DIRS = ('/usr/local/bin', '/usr/bin', '/bin', '/snap/bin')


@dataclass(frozen=True)
class Tool:
    name: str
    family: str
    #: read | write | helper
    role: str
    purpose: str
    version_args: Tuple[str, ...]
    #: The first group is the version number.
    version_pattern: str
    install: str
    #: Looked for on the remote server too.
    remote: bool = False
    #: DragonCP cannot read media without it.
    required: bool = False
    #: Which line of the version output to read: 0 first, -1 last.
    version_line: int = 0


_MKV = r'v(\d+(?:\.\d+)+)'
_FF = r'version\s+n?(\d+(?:\.\d+)+)'
_GNU = r'(\d+(?:\.\d+)+)'

TOOLS: Tuple[Tool, ...] = (
    Tool('mkvmerge', 'MKVToolNix', 'read',
         "Reads an MKV file's tracks, languages, names, flags, attachments and chapters.",
         ('--version',), _MKV, 'sudo apt install mkvtoolnix', remote=True, required=True),
    Tool('mkvinfo', 'MKVToolNix', 'read',
         "Shows an MKV file's raw element tree, for diagnosing a file mkvmerge rejects.",
         ('--version',), _MKV, 'sudo apt install mkvtoolnix'),
    Tool('mkvextract', 'MKVToolNix', 'read',
         'Pulls a subtitle, font or chapter list out of an MKV file.',
         ('--version',), _MKV, 'sudo apt install mkvtoolnix'),
    Tool('mkvpropedit', 'MKVToolNix', 'write',
         'Edits track names, languages and default/forced flags in place, without a remux.',
         ('--version',), _MKV, 'sudo apt install mkvtoolnix'),
    Tool('ffprobe', 'FFmpeg', 'read',
         'Reads any container, MP4 included: HDR, bit depth, frame rate, bitrate.',
         ('-version',), _FF, 'sudo apt install ffmpeg', remote=True),
    Tool('ffmpeg', 'FFmpeg', 'read',
         'Decodes a whole file to prove it plays to the end. Never used to re-encode.',
         ('-version',), _FF, 'sudo apt install ffmpeg'),
    Tool('mediainfo', 'MediaInfo', 'read',
         'A second reading of any file, from a different library than the other two.',
         ('--Version',), _MKV, 'sudo apt install mediainfo', remote=True, version_line=-1),
)

HELPERS: Tuple[Tool, ...] = (
    Tool('nice', 'coreutils', 'helper', 'Runs a read at the lowest CPU priority.',
         ('--version',), _GNU, 'sudo apt install coreutils', remote=True),
    Tool('ionice', 'util-linux', 'helper', 'Runs a read at idle disk priority.',
         ('--version',), _GNU, 'sudo apt install util-linux', remote=True),
    Tool('timeout', 'coreutils', 'helper', 'Stops a read on the remote server that runs too long.',
         ('--version',), _GNU, 'sudo apt install coreutils', remote=True),
)

#: The readers, in the order they are tried for a file's basic information.
READERS = ('mkvmerge', 'ffprobe', 'mediainfo')

#: Extensions mkvmerge reads natively. Anything else goes to ffprobe first.
MATROSKA_EXTENSIONS = frozenset({'.mkv', '.mka', '.mks', '.mk3d', '.webm'})

_BY_NAME = {tool.name: tool for tool in TOOLS + HELPERS}


def tool(name: str) -> Tool:
    return _BY_NAME[name]


def remote_tools() -> Tuple[Tool, ...]:
    return tuple(t for t in TOOLS + HELPERS if t.remote)


def parse_version(tool_def: Tool, text: str) -> Tuple[Optional[str], str]:
    """The version number and the line it came from, out of a `--version` answer."""
    lines = [line.strip() for line in (text or '').splitlines() if line.strip()]
    if not lines:
        return None, ''
    line = lines[tool_def.version_line]
    match = re.search(tool_def.version_pattern, line)
    if match:
        return match.group(1), line[:200]
    # A git build of FFmpeg says "version N-12345-gabcdef": no number to show,
    # but the tool is there and answered.
    return None, line[:200]
