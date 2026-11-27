#!/usr/bin/env python3
"""
Each reader's answer about a file, turned into one shape.

mkvmerge, ffprobe and MediaInfo describe the same file in three vocabularies:
a track is a "track", a "stream" or a "track" with an `@type`; a default flag
is `true`, `disposition.default: 1` or `"Yes"`; a duration is nanoseconds, a
string of seconds, or a string of seconds again. Everything above this module
reads only the shape below, so a page or a later check never has to know which
tool answered.

    {
      'container': 'Matroska', 'title': ..., 'duration_seconds': 1420.5,
      'tracks': [{'index', 'type', 'codec', 'format', 'language',
                  'language_ietf', 'name', 'default', 'forced',
                  'hearing_impaired', 'visual_impaired', 'commentary',
                  'original', 'channels', 'width', 'height', 'frame_rate',
                  'hdr', 'bitrate'}],
      'counts': {'video': 1, 'audio': 2, 'subtitles': 4},
      'attachments': 3, 'fonts': 2, 'chapters': 6,
      'errors': [], 'warnings': [],
    }

`type` is video | audio | subtitles | other. A value a tool does not report is
None, never a guess: MediaInfo does not count attachments or set the
hearing-impaired flag, so those are None, not 0 or False. Languages stay as the
file states them (`eng`, `en`, `und`); mapping them is the standards checks'
job, not a reader's.

`codec` is the tool's own name for the format. `format` is the short name a
person knows it by (`HEVC`, `DD+`, `SRT`), the same whichever tool answered.
`hdr` is `HDR10`, `HDR10+`, `HLG`, `Dolby Vision` or None. mkvmerge reports
only the colour information, so a Dolby Vision file with an HDR10 base reads
`HDR10` there; ffprobe and MediaInfo see the Dolby Vision record.
"""

import json
from typing import Any, Dict, List, Optional, Tuple

TRACK_TYPES = ('video', 'audio', 'subtitles')


def command(tool_name: str, path: str) -> List[str]:
    """The arguments that make a reader print its JSON answer for one file."""
    if tool_name == 'mkvmerge':
        return ['-J', path]
    if tool_name == 'ffprobe':
        return ['-v', 'error', '-hide_banner', '-print_format', 'json',
                '-show_format', '-show_streams', '-show_chapters', path]
    if tool_name == 'mediainfo':
        return ['--Output=JSON', path]
    raise ValueError(f'{tool_name} is not a reader')


def parse(tool_name: str, code: int, out: str, err: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """The summary, or None and a sentence saying why the answer was unusable."""
    text = (out or '').strip()
    if not text:
        reason = (err or '').strip().splitlines()
        return None, (reason[-1][:300] if reason else f'{tool_name} printed nothing (exit {code})')
    try:
        data = json.loads(text)
    except ValueError:
        return None, f'{tool_name} did not answer in JSON (exit {code})'
    if not isinstance(data, dict):
        return None, f'{tool_name} answered with something other than an object'
    summarise = {'mkvmerge': summarise_mkvmerge, 'ffprobe': summarise_ffprobe,
                 'mediainfo': summarise_mediainfo}[tool_name]
    try:
        summary = summarise(data)
    except Exception as error:  # noqa: BLE001 - a surprise answer is a failed read
        return None, f'Could not read the answer from {tool_name}: {error}'
    if summary is None:
        return None, f'{tool_name} did not recognise the file'
    if tool_name == 'ffprobe' and code != 0 and err:
        summary['errors'].append(err.strip().splitlines()[-1][:300])
    return summary, ''


# ---------------------------------------------------------------- helpers

def _int(value: Any) -> Optional[int]:
    try:
        return int(str(value).strip().split()[0])
    except (TypeError, ValueError, IndexError):
        return None


def _float(value: Any) -> Optional[float]:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _yes(value: Any) -> Optional[bool]:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ('yes', 'true', '1'):
        return True
    if text in ('no', 'false', '0'):
        return False
    return None


def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _finish(container: Optional[str], title: Optional[str], duration: Optional[float],
            tracks: List[Dict[str, Any]], attachments: Optional[int], chapters: Optional[int],
            errors: List[str], warnings: List[str],
            fonts: Optional[int] = None) -> Dict[str, Any]:
    counts = {kind: 0 for kind in TRACK_TYPES}
    for track in tracks:
        if track['type'] in counts:
            counts[track['type']] += 1
    return {
        'container': container,
        'title': title,
        'duration_seconds': round(duration, 3) if duration is not None else None,
        'tracks': tracks,
        'counts': counts,
        'attachments': attachments,
        'fonts': fonts,
        'chapters': chapters,
        'errors': [str(e)[:300] for e in errors][:20],
        'warnings': [str(w)[:300] for w in warnings][:20],
    }


def _track(index, kind, codec, language, name, default, forced, *,
           channels=None, width=None, height=None, language_ietf=None,
           hearing_impaired=None, visual_impaired=None, commentary=None, original=None,
           frame_rate=None, hdr=None, bitrate=None, profile=None) -> Dict[str, Any]:
    codec = _text(codec)
    return {
        'index': index, 'type': kind, 'codec': codec,
        'format': short_format(kind, ' '.join(filter(None, [codec, _text(profile)]))),
        'language': _text(language), 'language_ietf': _text(language_ietf),
        'name': _text(name),
        'default': _yes(default), 'forced': _yes(forced),
        'hearing_impaired': _yes(hearing_impaired), 'visual_impaired': _yes(visual_impaired),
        'commentary': _yes(commentary), 'original': _yes(original),
        'channels': _int(channels), 'width': _int(width), 'height': _int(height),
        'frame_rate': frame_rate if kind == 'video' else None,
        'hdr': hdr if kind == 'video' else None,
        'bitrate': _int(bitrate),
    }


# What a format is called, first match wins: "e-ac-3" before "ac-3", and the
# HD flavours of DTS before plain DTS.
_FORMATS = {
    'video': (
        (('hevc', 'h.265', 'h265'), 'HEVC'),
        (('avc', 'h.264', 'h264'), 'H.264'),
        (('av1',), 'AV1'),
        (('vp9',), 'VP9'),
        (('vp8',), 'VP8'),
        (('vc-1', 'vc1', 'wvc1'), 'VC-1'),
        (('mpeg-2', 'mpeg2'), 'MPEG-2'),
        (('mpeg-4p2', 'mpeg4', 'xvid', 'divx', 'mpeg-4 visual'), 'MPEG-4'),
    ),
    'audio': (
        (('truehd', 'mlp fba'), 'TrueHD'),
        (('dts-hd master', 'dts-hd ma', 'dts xll', 'dts-ma'), 'DTS-HD MA'),
        (('dts-hd', 'dts:x', 'dts-x'), 'DTS-HD'),
        (('dts',), 'DTS'),
        (('e-ac-3', 'eac3', 'e-ac3', 'ec-3'), 'DD+'),
        (('ac-3', 'ac3'), 'DD'),
        (('aac',), 'AAC'),
        (('opus',), 'Opus'),
        (('flac',), 'FLAC'),
        (('vorbis',), 'Vorbis'),
        (('mp3', 'mpeg audio', 'layer 3'), 'MP3'),
        (('pcm', 'lpcm'), 'PCM'),
    ),
    'subtitles': (
        (('substationalpha', 'ass', 'ssa'), 'ASS'),
        (('pgs', 'hdmv'), 'PGS'),
        (('vobsub', 'dvd_subtitle', 'dvd subtitle'), 'VobSub'),
        (('webvtt', 'vtt'), 'WebVTT'),
        (('mov_text', 'tx3g', 'timed text'), 'MP4 text'),
        (('subrip', 'srt', 'utf-8', 'utf8', 's_text'), 'SRT'),
    ),
}


def short_format(kind: str, codec: Optional[str]) -> Optional[str]:
    """`HEVC/H.265/MPEG-H` -> `HEVC`, `E-AC-3` -> `DD+`, `SubRip/SRT` -> `SRT`."""
    if not codec:
        return None
    text = codec.lower()
    for needles, label in _FORMATS.get(kind, ()):
        if any(needle in text for needle in needles):
            if kind == 'audio' and 'atmos' in text:
                return f'{label} Atmos'
            return label
    return codec.split('/')[0].strip()[:24] or None


def _fps(value: Any) -> Optional[float]:
    """`24000/1001`, `23.976` or a frame length in nanoseconds, as frames a second."""
    if value is None:
        return None
    text = str(value).strip()
    if '/' in text:
        num, _, den = text.partition('/')
        n, d = _float(num), _float(den)
        return round(n / d, 3) if n and d else None
    number = _float(text)
    return round(number, 3) if number and number > 0 else None


# ISO/IEC 23091-2 transfer characteristics: 16 is PQ (SMPTE ST 2084), 18 is HLG.
_TRANSFER = {16: 'HDR10', 18: 'HLG'}


# ---------------------------------------------------------------- mkvmerge -J

def summarise_mkvmerge(data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    container = data.get('container') or {}
    if not container.get('recognized', False):
        return None
    props = container.get('properties') or {}
    duration_ns = _int(props.get('duration'))
    tracks = []
    for track in data.get('tracks') or []:
        p = track.get('properties') or {}
        kind = track.get('type')
        width = height = None
        dims = str(p.get('pixel_dimensions') or '')
        if 'x' in dims:
            width, height = dims.split('x', 1)
        frame_ns = _int(p.get('default_duration'))
        tracks.append(_track(
            track.get('id'), kind if kind in TRACK_TYPES else 'other', track.get('codec'),
            p.get('language'), p.get('track_name'), p.get('default_track'),
            p.get('forced_track'), channels=p.get('audio_channels'), width=width,
            height=height, language_ietf=p.get('language_ietf'),
            hearing_impaired=p.get('flag_hearing_impaired'),
            visual_impaired=p.get('flag_visual_impaired'),
            commentary=p.get('flag_commentary'), original=p.get('flag_original'),
            frame_rate=round(1e9 / frame_ns, 3) if frame_ns else None,
            hdr=_TRANSFER.get(_int(p.get('color_transfer_characteristics'))),
            bitrate=p.get('tag_bps')))
    chapters = sum(_int(c.get('num_entries')) or 0 for c in data.get('chapters') or [])
    attachments = data.get('attachments') or []
    return _finish(container.get('type'), _text(props.get('title')),
                   duration_ns / 1e9 if duration_ns is not None else None,
                   tracks, len(attachments), chapters,
                   list(data.get('errors') or []), list(data.get('warnings') or []),
                   fonts=sum(1 for a in attachments if _is_font(a.get('content_type'),
                                                                a.get('file_name'))))


def _is_font(mime: Any, name: Any) -> bool:
    mime, name = str(mime or '').lower(), str(name or '').lower()
    return 'font' in mime or name.endswith(('.ttf', '.otf', '.ttc', '.woff', '.woff2'))


# ---------------------------------------------------------------- ffprobe

_FF_TYPES = {'video': 'video', 'audio': 'audio', 'subtitle': 'subtitles'}


def summarise_ffprobe(data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    fmt = data.get('format')
    if not isinstance(fmt, dict):
        return None
    tracks, attachments, fonts = [], 0, 0
    for stream in data.get('streams') or []:
        kind = stream.get('codec_type')
        tags = stream.get('tags') or {}
        if kind == 'attachment':
            attachments += 1
            if _is_font(tags.get('mimetype'), tags.get('filename')) or \
                    stream.get('codec_name') in ('ttf', 'otf'):
                fonts += 1
            continue
        disposition = stream.get('disposition') or {}
        # Cover art arrives as a one-frame "video" stream; it is not a track to show.
        if kind == 'video' and disposition.get('attached_pic'):
            attachments += 1
            continue
        tracks.append(_track(
            stream.get('index'), _FF_TYPES.get(kind, 'other'), stream.get('codec_name'),
            tags.get('language'), tags.get('title'), disposition.get('default'),
            disposition.get('forced'), channels=stream.get('channels'),
            width=stream.get('width'), height=stream.get('height'),
            hearing_impaired=disposition.get('hearing_impaired'),
            visual_impaired=disposition.get('visual_impaired'),
            commentary=disposition.get('comment'), original=disposition.get('original'),
            frame_rate=_fps(stream.get('avg_frame_rate') or stream.get('r_frame_rate')),
            hdr=_ffprobe_hdr(stream) if kind == 'video' else None,
            bitrate=stream.get('bit_rate') or tags.get('BPS') or tags.get('BPS-eng'),
            profile=stream.get('profile') if kind == 'audio' else None))
    tags = fmt.get('tags') or {}
    return _finish(fmt.get('format_long_name') or fmt.get('format_name'),
                   _text(tags.get('title')), _float(fmt.get('duration')),
                   tracks, attachments, len(data.get('chapters') or []), [], [], fonts=fonts)


def _ffprobe_hdr(stream: Dict[str, Any]) -> Optional[str]:
    for side in stream.get('side_data_list') or []:
        if 'dovi' in str(side.get('side_data_type', '')).lower():
            return 'Dolby Vision'
    return {'smpte2084': 'HDR10', 'arib-std-b67': 'HLG'}.get(
        str(stream.get('color_transfer') or '').lower())


# ---------------------------------------------------------------- MediaInfo

_MI_TYPES = {'Video': 'video', 'Audio': 'audio', 'Text': 'subtitles'}


def summarise_mediainfo(data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    media = data.get('media')
    if not isinstance(media, dict):
        return None
    general: Dict[str, Any] = {}
    tracks, chapters = [], None
    for position, track in enumerate(media.get('track') or []):
        kind = track.get('@type')
        if kind == 'General':
            general = track
            continue
        if kind == 'Menu':
            extra = track.get('extra')
            chapters = (chapters or 0) + (len(extra) if isinstance(extra, dict) else 0)
            continue
        index = _int(track.get('StreamOrder'))
        kind = _MI_TYPES.get(kind, 'other')
        tracks.append(_track(
            index if index is not None else position, kind,
            track.get('Format'), track.get('Language'), track.get('Title'),
            track.get('Default'), track.get('Forced'), channels=track.get('Channels'),
            width=track.get('Width'), height=track.get('Height'),
            frame_rate=_fps(track.get('FrameRate')),
            hdr=_mediainfo_hdr(track) if kind == 'video' else None,
            bitrate=track.get('BitRate'),
            profile=' '.join(filter(None, [_text(track.get('Format_Commercial_IfAny')),
                                           _text(track.get('Format_AdditionalFeatures'))]))
            if kind == 'audio' else None))
    if not general:
        return None
    return _finish(_text(general.get('Format')), _text(general.get('Title') or general.get('Movie')),
                   _float(general.get('Duration')), tracks, None, chapters, [], [])


def _mediainfo_hdr(track: Dict[str, Any]) -> Optional[str]:
    hdr = str(track.get('HDR_Format') or '') + ' ' + str(track.get('HDR_Format_Compatibility') or '')
    text = hdr.lower()
    if 'dolby vision' in text:
        return 'Dolby Vision'
    if 'hdr10+' in text or '2094' in text:
        return 'HDR10+'
    if 'hdr10' in text or '2086' in text:
        return 'HDR10'
    transfer = str(track.get('transfer_characteristics') or '').lower()
    if 'pq' in transfer or '2084' in transfer:
        return 'HDR10'
    if 'hlg' in transfer:
        return 'HLG'
    return None
