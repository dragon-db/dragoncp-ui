#!/usr/bin/env python3
"""
File manager: which files may be uploaded, and the check of what is in them.

The list is the file types Jellyfin reads from a library folder: video, the
subtitles and audio tracks that sit beside a video, artwork, `.nfo` details
and `.strm` stream links. The endings come from Jellyfin's own lists
(`VideoFileExtensions`, `SubtitleFileExtensions`, `AudioFileExtensions` and
the image endings it reads as artwork).

A file has to pass twice: its ending is on the list, and its first bytes are
what that ending says they are. A program renamed to `.mkv` or `.srt` fails
the second check. Text types are text all the way through; a `.strm` holds
web addresses and nothing else, so it can never point Jellyfin at a file on
the media server.

Left off on purpose, though Jellyfin knows them:

* disc images and raw dumps (`.iso .img .bin .nrg .001 .ifo`): nothing in them
  can be checked from the first bytes;
* `.svg`: a picture that can carry scripts;
* `.xml .txt .edl .bif .lrc`: not needed for a video library here.

Nothing in this module touches the disk.
"""

import codecs
import os
import re
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

#: How much of a file's start the browser sends for the review, and how much
#: of an upload is read before any of it is kept.
HEAD_BYTES = 8192

MIB = 1024 * 1024

#: kind -> (label, the most one file may hold, or None for "what the disk has").
KINDS: Dict[str, Tuple[str, Optional[int]]] = {
    'video': ('Video', None),
    'audio': ('Audio track', None),
    'subtitle': ('Subtitles', 512 * MIB),
    'image': ('Artwork', 64 * MIB),
    'info': ('Details (.nfo)', 4 * MIB),
    'stream': ('Stream link (.strm)', HEAD_BYTES),
}

_KIND_ORDER = ('video', 'subtitle', 'audio', 'image', 'info', 'stream')

#: Subtitles kept as text. Larger than this is not a subtitle file.
_TEXT_SUBTITLE_MAX = 64 * MIB

#: The only places a `.strm` may point: a web or stream address, never a path.
STREAM_SCHEMES = ('http', 'https', 'rtsp', 'rtmp', 'rtmps')


# ------------------------------------------------------------ what bytes are

def _starts(*marks: bytes) -> Callable[[bytes], bool]:
    return lambda head: head.startswith(marks)


def _matroska(head: bytes) -> bool:
    return head.startswith(b'\x1a\x45\xdf\xa3')


_MP4_BOXES = (b'ftyp', b'moov', b'mdat', b'free', b'skip', b'wide', b'pnot')


def _mp4(head: bytes) -> bool:
    return len(head) >= 8 and head[4:8] in _MP4_BOXES


def _riff(kind: bytes) -> Callable[[bytes], bool]:
    return lambda head: head[:4] in (b'RIFF', b'RF64') and head[8:12] == kind


def _transport(head: bytes) -> bool:
    """MPEG transport stream: a 0x47 every 188 bytes, or every 192 with a 4-byte lead."""
    for lead, step in ((0, 188), (4, 192), (0, 204)):
        marks = [lead + step * index for index in range(3)]
        if marks[-1] < len(head) and all(head[at] == 0x47 for at in marks):
            return True
    return False


def _program(head: bytes) -> bool:
    """MPEG program stream or a bare MPEG video stream."""
    return head.startswith((b'\x00\x00\x01\xba', b'\x00\x00\x01\xb3'))


def _mpeg(head: bytes) -> bool:
    return _program(head) or _transport(head)


_ASF = bytes.fromhex('3026b2758e66cf11a6d900aa0062ce6c')
_ID3 = b'ID3'


def _mp3(head: bytes) -> bool:
    return head.startswith(_ID3) or (len(head) > 1 and head[0] == 0xff
                                     and head[1] & 0xe0 == 0xe0)


def _aac(head: bytes) -> bool:
    return head.startswith((_ID3, b'ADIF')) or (len(head) > 1 and head[0] == 0xff
                                                and head[1] & 0xf6 == 0xf0)


_DTS = (b'\x7f\xfe\x80\x01', b'\xfe\x7f\x01\x80', b'\x1f\xff\xe8\x00', b'\xff\x1f\x00\xe8',
        b'\x64\x58\x20\x25')


def _jpeg(head: bytes) -> bool:
    return head.startswith(b'\xff\xd8\xff')


def _png(head: bytes) -> bool:
    return head.startswith(b'\x89PNG\r\n\x1a\n')


# ------------------------------------------------------------------- text

#: Bytes no text file holds, in any 8-bit or UTF-8 encoding.
_NOT_TEXT = bytes(set(range(0x20)) - {0x09, 0x0a, 0x0c, 0x0d})


def has_binary(block: bytes) -> bool:
    """Whether `block` holds a byte that plain text never does."""
    return len(block.translate(None, _NOT_TEXT)) != len(block)


def wide_text(head: bytes) -> bool:
    """Text saved two bytes a letter (UTF-16): zero bytes are normal in it."""
    return head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))


def read_text(head: bytes) -> Optional[str]:
    """The start of a file as text, or None when it is not text."""
    if wide_text(head):
        body = head[:len(head) - len(head) % 2]
        try:
            return body.decode('utf-16', errors='strict')
        except UnicodeDecodeError:
            # A cut in the middle of a pair at the end of the head.
            return body[:-2].decode('utf-16', errors='replace') if len(body) > 4 else None
    if has_binary(head):
        return None
    if head.startswith(codecs.BOM_UTF8):
        head = head[len(codecs.BOM_UTF8):]
    try:
        return codecs.getincrementaldecoder('utf-8')('strict').decode(head, final=False)
    except UnicodeDecodeError:
        # An older 8-bit encoding: still text, and Jellyfin reads those too.
        return head.decode('latin-1')


def _text_with(*needles: str, first: bool = False) -> Callable[[bytes], bool]:
    """Text holding one of `needles` (at its very start when `first`)."""
    wanted = tuple(needle.casefold() for needle in needles)

    def check(head: bytes) -> bool:
        text = read_text(head)
        if text is None:
            return False
        text = text.lstrip('\ufeff \t\r\n').casefold()
        return text.startswith(wanted) if first else any(needle in text for needle in wanted)
    return check


def _old_sub(head: bytes) -> bool:
    """`.sub`: the picture half of a VobSub pair, or one of the text formats."""
    if _program(head):
        return True
    text = read_text(head)
    return text is not None and bool(text.strip())


def _details(head: bytes) -> bool:
    """`.nfo` as Jellyfin reads it: XML details, or a line with a web address."""
    text = read_text(head)
    if text is None:
        return False
    text = text.lstrip('\ufeff \t\r\n')
    return text.startswith('<') or bool(re.search(r'https?://', text, re.IGNORECASE))


def stream_problem(text: str) -> str:
    """Why a `.strm` cannot be kept, or '' when every line is a web address."""
    lines = [line.strip() for line in text.replace('\ufeff', '').splitlines() if line.strip()]
    if not lines:
        return 'This .strm file is empty. It needs the web address to play.'
    for line in lines:
        try:
            link = urlsplit(line)
            host = link.hostname
        except ValueError:
            host, link = None, None
        if link is None or link.scheme.lower() not in STREAM_SCHEMES or not host \
                or any(char.isspace() for char in line):
            return ('A .strm file may only hold web addresses (http, https, rtsp or rtmp). '
                    'A path to a file on the media server is not allowed.')
    return ''


def _stream(head: bytes) -> bool:
    text = read_text(head)
    return text is not None and not stream_problem(text)


# -------------------------------------------------------------- the list

def _rule(kind: str, check: Callable[[bytes], bool], what: str, *endings: str,
          text: bool = False) -> List[Tuple[str, Dict[str, Any]]]:
    return [(ending, {'kind': kind, 'check': check, 'what': what, 'text': text})
            for ending in endings]


_RULES: Dict[str, Dict[str, Any]] = dict(
    # video
    _rule('video', _matroska, 'a Matroska or WebM video', '.mkv', '.mk3d', '.webm')
    + _rule('video', _mp4, 'an MP4 or QuickTime video',
            '.mp4', '.m4v', '.mov', '.qt', '.3gp', '.3g2', '.f4v')
    + _rule('video', _riff(b'AVI '), 'an AVI video', '.avi', '.divx', '.xvid')
    + _rule('video', _transport, 'an MPEG transport stream',
            '.ts', '.m2ts', '.mts', '.m2t', '.tp')
    + _rule('video', _mpeg, 'an MPEG video', '.mpg', '.mpeg', '.mpe', '.m2v', '.vob')
    + _rule('video', _starts(_ASF), 'a Windows Media video', '.wmv', '.asf')
    + _rule('video', _starts(b'FLV\x01'), 'a Flash video', '.flv')
    + _rule('video', _starts(b'OggS'), 'an Ogg video', '.ogv', '.ogm')
    + _rule('video', _starts(b'.RMF'), 'a RealMedia video', '.rm', '.rmvb')
    # audio tracks beside a video
    + _rule('audio', _matroska, 'a Matroska audio file', '.mka')
    + _rule('audio', _mp4, 'an MP4 audio file', '.m4a')
    + _rule('audio', _mp3, 'an MP3 audio file', '.mp3')
    + _rule('audio', _aac, 'an AAC audio file', '.aac')
    + _rule('audio', _starts(b'\x0b\x77'), 'a Dolby Digital audio file',
            '.ac3', '.eac3', '.ec3')
    + _rule('audio', _starts(*_DTS), 'a DTS audio file', '.dts')
    + _rule('audio', _starts(b'fLaC', _ID3), 'a FLAC audio file', '.flac')
    + _rule('audio', _starts(b'OggS'), 'an Ogg audio file', '.ogg', '.oga', '.opus')
    + _rule('audio', _riff(b'WAVE'), 'a WAV audio file', '.wav')
    # subtitles
    + _rule('subtitle', _text_with('-->'), 'SubRip subtitles', '.srt', text=True)
    + _rule('subtitle', _text_with('webvtt', first=True), 'WebVTT subtitles', '.vtt',
            text=True)
    + _rule('subtitle', _text_with('[script info]', '[v4'), 'ASS or SSA subtitles',
            '.ass', '.ssa', text=True)
    + _rule('subtitle', _text_with('<sami'), 'SAMI subtitles', '.smi', '.sami', text=True)
    + _rule('subtitle', _text_with('vobsub index file'), 'a VobSub index', '.idx', text=True)
    + _rule('subtitle', _old_sub, 'a .sub subtitle file', '.sub')
    + _rule('subtitle', _starts(b'PG'), 'Blu-ray (PGS) subtitles', '.sup')
    + _rule('subtitle', _matroska, 'Matroska subtitles', '.mks')
    # artwork
    + _rule('image', _jpeg, 'a JPEG picture', '.jpg', '.jpeg')
    + _rule('image', _png, 'a PNG picture', '.png')
    + _rule('image', _riff(b'WEBP'), 'a WebP picture', '.webp')
    + _rule('image', _starts(b'GIF87a', b'GIF89a'), 'a GIF picture', '.gif')
    + _rule('image', lambda head: _jpeg(head) or _png(head), 'a JPEG or PNG picture', '.tbn')
    # details and stream links
    + _rule('info', _details, 'an .nfo details file', '.nfo', text=True)
    + _rule('stream', _stream, 'a stream link', '.strm', text=True)
)


def ending(name: str) -> str:
    return os.path.splitext(name or '')[1].lower()


def rule_for(name: str) -> Optional[Dict[str, Any]]:
    """The rule a file name falls under, or None when it may not be uploaded."""
    return _RULES.get(ending(name))


def kind_of(name: str) -> Optional[str]:
    rule = rule_for(name)
    return rule['kind'] if rule else None


def allowed() -> List[Dict[str, Any]]:
    """The whole list, grouped, for the page to show."""
    return [{'id': kind, 'label': KINDS[kind][0],
             'endings': sorted(end for end, rule in _RULES.items() if rule['kind'] == kind)}
            for kind in _KIND_ORDER]


def _size_words(count: int) -> str:
    return f'{count // MIB} MiB' if count >= MIB else f'{max(1, count // 1024)} KiB'


def most_bytes(name: str) -> Optional[int]:
    """The most a file of this name may hold, or None when only the disk limits it."""
    rule = rule_for(name)
    if rule is None:
        return None
    limit = KINDS[rule['kind']][1]
    if rule['kind'] == 'subtitle' and rule['text']:
        limit = _TEXT_SUBTITLE_MAX
    return limit


def name_problem(name: str) -> str:
    """Why a file of this name may not be uploaded, or ''."""
    end = ending(name)
    if not end:
        return ('This name has no file ending, so there is no telling what it is. Only '
                'video, subtitles, audio tracks, artwork, .nfo and .strm files go in.')
    if end not in _RULES:
        return (f'{end} files are not uploaded here. Only what Jellyfin reads from a '
                f'library goes in: video, subtitles, audio tracks, artwork, .nfo and .strm.')
    return ''


def size_problem(name: str, size: int) -> str:
    if size <= 0:
        return 'This file is empty.'
    limit = most_bytes(name)
    if limit is not None and size > limit:
        rule = rule_for(name)
        return (f"Too big for {rule['what']}: the most is {_size_words(limit)}.")
    return ''


def content_problem(name: str, head: bytes) -> str:
    """Why the first bytes of a file do not fit its name, or ''."""
    rule = rule_for(name)
    if rule is None:
        return name_problem(name)
    if not head:
        return 'This file is empty.'
    if rule['kind'] == 'stream':
        text = read_text(head)
        if text is None:
            return 'This is not a text file, so it is not a stream link.'
        return stream_problem(text)
    if rule['check'](head):
        return ''
    return (f"This is not {rule['what']}: what is inside does not match the "
            f"{ending(name)} ending. It was not taken.")


def keeps_text(name: str, head: bytes) -> bool:
    """Whether every later block of this upload must also be plain text."""
    rule = rule_for(name)
    return bool(rule and rule['text'] and not wide_text(head))


__all__ = [
    'HEAD_BYTES', 'KINDS', 'STREAM_SCHEMES', 'allowed', 'content_problem', 'ending',
    'has_binary', 'keeps_text', 'kind_of', 'most_bytes', 'name_problem', 'rule_for',
    'size_problem', 'stream_problem',
]
