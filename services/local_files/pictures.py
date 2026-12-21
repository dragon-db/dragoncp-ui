#!/usr/bin/env python3
"""
File manager: showing a picture that sits in a library folder.

A poster, a backdrop or an episode thumbnail is the one kind of file the
Local view can show as it is. This reads; it never changes the disk, so it
works the same in test mode and while a sync is using the title.

The rules:

* Only the picture endings an upload may have (`upload_rules`), and only when
  the first bytes say it really is a picture. What the browser is told the
  file is comes from those bytes, never from the name: a library holds enough
  PNG posters named `.jpg` that the name alone cannot be trusted either way.
* Only a plain file inside a library. A link is never followed.
* Nothing bigger than the biggest picture an upload may be.
"""

import os
import stat
from typing import Any, BinaryIO, Dict, Tuple

from services.local_files import upload_rules as rules

#: (how the first bytes are recognised, what the browser is told it is).
_TYPES = (
    (lambda head: head.startswith(b'\xff\xd8\xff'), 'image/jpeg'),
    (lambda head: head.startswith(b'\x89PNG\r\n\x1a\n'), 'image/png'),
    (lambda head: head[:4] == b'RIFF' and head[8:12] == b'WEBP', 'image/webp'),
    (lambda head: head.startswith((b'GIF87a', b'GIF89a')), 'image/gif'),
)

_HEAD = 16


def is_picture(name: str) -> bool:
    """Whether a file of this name is one the Local view offers to show."""
    return rules.kind_of(name) == 'image'


def most_bytes() -> int:
    return rules.KINDS['image'][1]


def _service():
    """The file manager's own module. It builds `Pictures`, so it loads first."""
    from services.local_files import service
    return service


class Pictures:
    def __init__(self, files):
        #: The file manager: its libraries and its reading of paths.
        self.files = files

    def open(self, library: Any, path: Any) -> Tuple[BinaryIO, Dict[str, Any]]:
        """The picture, open for reading from its start, and what it is.

        The caller closes the file. `Refused` says why there is nothing to show.
        """
        refused = _service().Refused
        _, parts, full = self.files._place(library, path)
        if not parts:
            raise refused('Choose a picture.', 400)
        name = parts[-1]
        if not is_picture(name):
            raise refused('Only pictures can be shown here.', 415, 'NOT_A_PICTURE')
        try:
            # A link in the last place is refused by the open itself.
            handle = os.open(full, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            raise refused('That picture is not there any more.', 404, 'GONE')
        except OSError:
            raise refused('That picture could not be read.', 409)
        try:
            info = os.fstat(handle)
            if not stat.S_ISREG(info.st_mode):
                raise refused('That is not a picture file.', 415, 'NOT_A_PICTURE')
            if info.st_size > most_bytes():
                raise refused('This picture is too big to show here.', 413, 'TOO_BIG')
            head = os.read(handle, _HEAD)
            kind = next((mime for check, mime in _TYPES if check(head)), None)
            if kind is None:
                raise refused('What is inside this file is not a picture, so it is not '
                              'shown.', 415, 'NOT_A_PICTURE')
            os.lseek(handle, 0, os.SEEK_SET)
            stream = os.fdopen(handle, 'rb')
        except BaseException:
            os.close(handle)
            raise
        return stream, {'name': name, 'type': kind, 'size': info.st_size}
