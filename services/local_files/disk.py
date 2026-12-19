#!/usr/bin/env python3
"""
File manager: the few things it does to the disk.

Kept apart from the planning so the rules are in one short file:

* Nothing is ever written over. A rename uses the kernel's "fail if the name
  is taken" form, so a file that appeared after the review is still safe.
* A move to another disk is a copy, a check of the copy, and only then the
  removal of the original. The copy arrives under a hidden temporary name and
  takes its real name at the end, so a half-made copy is never mistaken for
  the real thing.
* Links are never followed.
"""

import ctypes
import errno
import hashlib
import os
import shutil
from typing import Callable, Dict, Iterator, List, Optional, Tuple

from services.local_files.paths import MOVING_SUFFIX

_AT_FDCWD = -100
_RENAME_NOREPLACE = 1
_CHUNK = 4 * 1024 * 1024

try:
    _libc = ctypes.CDLL(None, use_errno=True)
    _renameat2 = _libc.renameat2
    _renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
                           ctypes.c_uint]
    _renameat2.restype = ctypes.c_int
except (OSError, AttributeError):  # not Linux, or a C library without it
    _renameat2 = None

#: What a file system says when it cannot do the "fail if taken" rename.
_NO_SUCH_RENAME = (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP)


class Stopped(Exception):
    """An admin pressed Stop while a copy was running."""


def rename_noreplace(src: str, dst: str) -> None:
    """Rename `src` to `dst`, failing with FileExistsError when `dst` exists.

    Raises OSError(EXDEV) when the two are on different disks.
    """
    if _renameat2 is not None:
        result = _renameat2(_AT_FDCWD, os.fsencode(src), _AT_FDCWD, os.fsencode(dst),
                            _RENAME_NOREPLACE)
        if result == 0:
            return
        code = ctypes.get_errno()
        if code == errno.EEXIST and same_entry(src, dst):
            # One file under two spellings, on a disk that ignores upper and
            # lower case: the name being "taken" is the file itself.
            os.rename(src, dst)
            return
        if code == errno.EEXIST:
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst)
        if code not in _NO_SUCH_RENAME:
            raise OSError(code, os.strerror(code), src)
    # A file system that cannot promise it (some network and pooled mounts):
    # look first, then rename. The folder is held against syncs meanwhile.
    if os.path.lexists(dst) and not same_entry(src, dst):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst)
    os.rename(src, dst)


def same_entry(path_a: str, path_b: str) -> bool:
    """Two names for one file: a disk that ignores upper and lower case."""
    try:
        return os.path.samestat(os.lstat(path_a), os.lstat(path_b))
    except OSError:
        return False


def walk(path: str) -> Iterator[Tuple[str, List[str], List[str]]]:
    """`os.walk` that never follows a link and stops on the first error."""
    def fail(error):
        raise error
    return os.walk(path, topdown=True, onerror=fail, followlinks=False)


def measure(path: str) -> Dict[str, int]:
    """How many files, bytes, links and attached disks are at `path`.

    Follows no link. `mounts` counts folders inside that are another disk's
    attachment point: removing or copying "this folder" would reach into that
    disk, so the caller leaves such a folder alone.
    """
    info = os.lstat(path)
    if os.path.islink(path):
        return {'files': 1, 'bytes': 0, 'links': 1, 'folders': 0, 'mounts': 0}
    if not os.path.isdir(path):
        return {'files': 1, 'bytes': info.st_size, 'links': 0, 'folders': 0, 'mounts': 0}
    here = device(path)
    files = size = links = folders = mounts = 0
    for folder, names, file_names in walk(path):
        for name in list(names):
            full = os.path.join(folder, name)
            if os.path.islink(full):
                # A link to a folder: counted as one entry, never entered.
                names.remove(name)
                links += 1
                files += 1
            elif device(full) != here:
                names.remove(name)
                mounts += 1
            else:
                folders += 1
        for name in file_names:
            full = os.path.join(folder, name)
            files += 1
            if os.path.islink(full):
                links += 1
            else:
                size += os.lstat(full).st_size
    return {'files': files, 'bytes': size, 'links': links, 'folders': folders,
            'mounts': mounts}


def files_under(path: str) -> List[str]:
    """Every file at `path`, as a path inside it ('' for a file itself)."""
    if os.path.islink(path) or not os.path.isdir(path):
        return ['']
    found = []
    for folder, names, file_names in walk(path):
        for name in list(names):
            if os.path.islink(os.path.join(folder, name)):
                names.remove(name)
                file_names.append(name)
        base = os.path.relpath(folder, path)
        for name in file_names:
            found.append(name if base == '.' else os.path.join(base, name))
    return sorted(found)


def device(path: str) -> int:
    return os.lstat(path).st_dev


def moving_name(dst: str) -> str:
    return os.path.join(os.path.dirname(dst), f'.{os.path.basename(dst)}{MOVING_SUFFIX}')


def _copy_file(src: str, tmp: str, progress: Callable[[int], None],
               stopped: Callable[[], bool]) -> None:
    """Copy one file and read the copy back. Raises if the two differ."""
    if os.path.islink(src):
        os.symlink(os.readlink(src), tmp)
        return
    wrote = hashlib.blake2b(digest_size=16)
    with open(src, 'rb') as source, open(tmp, 'xb') as target:
        while True:
            if stopped():
                raise Stopped()
            block = source.read(_CHUNK)
            if not block:
                break
            target.write(block)
            wrote.update(block)
            progress(len(block))
        target.flush()
        os.fsync(target.fileno())
    read = hashlib.blake2b(digest_size=16)
    with open(tmp, 'rb') as copy:
        while True:
            if stopped():
                raise Stopped()
            block = copy.read(_CHUNK)
            if not block:
                break
            read.update(block)
    if read.digest() != wrote.digest() or os.lstat(tmp).st_size != os.lstat(src).st_size:
        raise OSError(errno.EIO, 'The copy does not match the original', src)
    shutil.copystat(src, tmp, follow_symlinks=False)


def copy_to(src: str, dst: str, progress: Callable[[int], None],
            stopped: Callable[[], bool]) -> None:
    """Make a checked copy of `src` at `dst`. The original is not touched.

    The copy arrives under a hidden temporary name, every file of it is read
    back and matched, and only then does it take its real name. On any error
    the half-made copy is cleared away. Never writes over anything.
    """
    tmp = moving_name(dst)
    if os.path.lexists(tmp):
        raise FileExistsError(
            errno.EEXIST, 'A leftover from an earlier move is in the way. Delete it first',
            tmp)
    if os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst)
    try:
        if os.path.isdir(src) and not os.path.islink(src):
            os.mkdir(tmp)
            for folder, names, file_names in walk(src):
                base = os.path.relpath(folder, src)
                here = tmp if base == '.' else os.path.join(tmp, base)
                for name in list(names):
                    if os.path.islink(os.path.join(folder, name)):
                        names.remove(name)
                        file_names.append(name)
                    else:
                        os.mkdir(os.path.join(here, name))
                for name in file_names:
                    _copy_file(os.path.join(folder, name), os.path.join(here, name),
                               progress, stopped)
            for folder, names, _ in os.walk(src, topdown=False, followlinks=False):
                base = os.path.relpath(folder, src)
                shutil.copystat(folder, tmp if base == '.' else os.path.join(tmp, base),
                                follow_symlinks=False)
        else:
            _copy_file(src, tmp, progress, stopped)
        _take_name(tmp, dst)
    except BaseException:
        _clear(tmp)
        raise


def _take_name(tmp: str, dst: str) -> None:
    """Give a finished copy its real name. Fails when the name is taken."""
    try:
        rename_noreplace(tmp, dst)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        # A pooled mount that reports "another disk" for two names in one
        # folder: look, then rename.
        if os.path.lexists(dst):
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst)
        os.rename(tmp, dst)


def copy_across(src: str, dst: str, progress: Callable[[int], None],
                stopped: Callable[[], bool]) -> None:
    """Move `src` to `dst` on another disk: copy, check, rename in, remove.

    The original is removed only after every file of the copy has been read
    back and matched, and the copy has taken its real name. On any error the
    half-made copy is cleared away and the original is as it was.
    """
    copy_to(src, dst, progress, stopped)
    remove(src)


def _clear(path: str) -> None:
    """Remove a half-made copy this module created."""
    try:
        remove(path)
    except OSError:
        pass


def remove(path: str) -> None:
    """Delete a file, a link, or a folder with everything in it."""
    if os.path.islink(path) or not os.path.isdir(path):
        os.unlink(path)
    else:
        shutil.rmtree(path)


def move(src: str, dst: str, progress: Optional[Callable[[int], None]] = None,
         stopped: Optional[Callable[[], bool]] = None) -> str:
    """Move `src` to `dst` without writing over anything. 'renamed' or 'copied'."""
    try:
        rename_noreplace(src, dst)
        return 'renamed'
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
    copy_across(src, dst, progress or (lambda count: None), stopped or (lambda: False))
    return 'copied'


def prune_empty(path: str) -> bool:
    """Remove `path` and the folders in it when no file is left. True if gone."""
    if os.path.islink(path) or not os.path.isdir(path):
        return False
    for folder, _, _ in os.walk(path, topdown=False, followlinks=False):
        try:
            os.rmdir(folder)
        except OSError:
            pass
    return not os.path.lexists(path)
