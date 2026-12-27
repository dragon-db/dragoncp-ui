#!/usr/bin/env python3
"""
How a video file on the media server is recognised, cheaply.

Three readings, from cheapest to dearest:

  * **Stamp:** size, modified time, inode, device. One `stat`, no read.
    Unchanged stamp means unchanged file for every purpose here; nothing on
    this media server edits a file in place without going through DragonCP.
  * **Quick fingerprint:** SHA-256 of the size and the first and last 1 MiB
    (the whole file when it is under 2 MiB). About 70 ms on a spinning disk,
    so the whole library is read in minutes. Changes with any Edit tracks
    change, by design: it stamps a version of the file, it does not name it.
  * **Segment UID:** the 16-byte id an MKV file carries in its header. Taken
    from the same first 1 MiB, so it costs nothing extra. It names the
    release and survives a rename; a remux makes a new one.

The full SHA-256 of the whole file is not here: it takes seconds per file.
Filling it later was planned and never built, so `full_hash` is always empty.
"""

import hashlib
import os
from typing import Any, Dict, Optional

CHUNK = 1024 * 1024

# Matroska element ids (the marker bits included, as the format writes them).
_EBML = 0x1A45DFA3
_SEGMENT = 0x18538067
_INFO = 0x1549A966
_SEGMENT_UID = 0x73A4
_CLUSTER = 0x1F43B675


def stamp_of(path: str) -> Optional[Dict[str, int]]:
    """Size, modified time (whole seconds), inode and device, or None."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return {
        'size': int(st.st_size),
        'mtime': int(st.st_mtime),
        'inode': int(st.st_ino),
        'device': int(st.st_dev),
    }


def read_file(path: str) -> Optional[Dict[str, Any]]:
    """
    Stamp, quick fingerprint and segment UID of one file. None if unreadable.

    The stamp is taken before the read and again after; if the two differ the
    file was still being written, and None is returned so the caller tries
    again later instead of saving a fingerprint of half a file.
    """
    before = stamp_of(path)
    if before is None:
        return None
    try:
        with open(path, 'rb') as handle:
            head = handle.read(CHUNK)
            size = before['size']
            if size > 2 * CHUNK:
                handle.seek(size - CHUNK)
                tail = handle.read(CHUNK)
            else:
                tail = handle.read()
    except OSError:
        return None
    if stamp_of(path) != before:
        return None
    digest = hashlib.sha256()
    digest.update(str(before['size']).encode('ascii'))
    digest.update(b'\0')
    digest.update(head)
    digest.update(tail)
    out: Dict[str, Any] = dict(before)
    out['quick_hash'] = digest.hexdigest()
    out['segment_uid'] = segment_uid(head) if path.lower().endswith(('.mkv', '.mka', '.webm')) else None
    return out


def _vint(buf: bytes, pos: int, keep_marker: bool):
    """One EBML variable-length integer: (value, next position), or None."""
    if pos >= len(buf):
        return None
    first = buf[pos]
    if first == 0:
        return None
    length = 1
    mask = 0x80
    while not first & mask:
        mask >>= 1
        length += 1
    if pos + length > len(buf):
        return None
    value = first if keep_marker else first & (mask - 1)
    for byte in buf[pos + 1:pos + length]:
        value = (value << 8) | byte
    unknown = not keep_marker and value == (1 << (7 * length)) - 1
    return (None if unknown else value), pos + length


def _element(buf: bytes, pos: int):
    """(id, size or None when unknown, start of data), or None past the buffer."""
    read = _vint(buf, pos, keep_marker=True)
    if read is None:
        return None
    element_id, pos = read
    read = _vint(buf, pos, keep_marker=False)
    if read is None:
        return None
    size, pos = read
    return element_id, size, pos


def segment_uid(head: bytes) -> Optional[str]:
    """
    The MKV segment UID as hex, read from the start of the file, or None.

    Walks EBML header -> Segment -> Info -> SegmentUID. Gives up (None) on
    anything unexpected, or when Info is not in the bytes given: the UID is
    useful, never required.
    """
    found = _element(head, 0)
    if found is None or found[0] != _EBML or found[1] is None:
        return None
    pos = found[2] + found[1]
    found = _element(head, pos)
    if found is None or found[0] != _SEGMENT:
        return None
    pos = found[2]
    while True:
        found = _element(head, pos)
        if found is None:
            return None
        element_id, size, start = found
        if element_id == _CLUSTER or size is None:
            return None
        if element_id == _INFO:
            end = min(start + size, len(head))
            inner = start
            while inner < end:
                child = _element(head, inner)
                if child is None or child[1] is None:
                    return None
                child_id, child_size, child_start = child
                if child_id == _SEGMENT_UID:
                    value = head[child_start:child_start + child_size]
                    return value.hex() if len(value) == child_size == 16 else None
                inner = child_start + child_size
            return None
        pos = start + size
