#!/usr/bin/env python3
"""
Continuing a half-copied file.

When rsync is stopped part-way through a file (a pause, a cancel, a dropped
connection) it keeps what it has in the transfer's partial folder
(`--partial-dir`, `<staging>/.rsync-partial`). This module is what makes the
next attempt start from that instead of sending the file again.

rsync cannot do it alone here, for two reasons found by running it:

  * A normal copy runs with `--whole-file`, and rsync then deletes a partial
    file it finds rather than using it.
  * Without `--whole-file`, the rsync on this machine (3.2.7 with the 2025
    security fixes) cannot open a starting point through an absolute
    `--partial-dir`: the rebuilt file fails verification, is "put into
    partial-dir", and the copy ends with exit 23 and nothing in the library.

What does work is handing the half-copied file over as a basis folder
(`--copy-dest`) with `--no-whole-file`: rsync reuses every block that matches,
fetches the rest, and checks the finished file against the source's checksum
before it puts it in place. So before an attempt starts, each file in the
partial folder is moved into `<staging>/.resume/`, under the path it has in the
destination, and the attempt is given that folder.

A copy with nothing to continue gets no extra flags and runs exactly as before.

One thing rsync does with a basis folder has to be caught here. A file in it
that rsync's quick check takes for the source's (the same length under
`--size-only`; the same length and time without it) is not used as a starting
point: rsync copies it into the library as the finished file, checks nothing,
names it nowhere in its output and exits 0. No flag turns that off. A remote
file replaced between two attempts can land on that length, so:

  * every starting point is one byte shorter than what rsync wrote, which
    keeps a fully-written partial from being that file, and
  * its last `MARK_BYTES` bytes are overwritten with random ones. A file in the
    library that is exactly a starting point, mark included, can only have
    been put there unchecked (`unverified_installs`). The copy looks for one
    while it runs and when it ends, removes it with its starting point, and
    does not report a success (`TransferService._drop_unverified`).

The mark costs a resume one block: rsync fetches the last block of the
starting point again, as it does the part that never arrived.
"""

import os
import shutil
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional

#: Where rsync keeps a file it was stopped in the middle of.
PARTIAL_DIR = '.rsync-partial'
#: Where those files wait to be the starting point of the next attempt.
RESUME_DIR = '.resume'
#: Folders in a staging folder that hold pieces of files still arriving, never
#: displaced library files. Backups must not index them.
FRAGMENT_DIRS = (PARTIAL_DIR, RESUME_DIR)

#: How long the pieces of a failed or cancelled copy are kept for a retry.
KEEP_DAYS = 7

#: How many random bytes end every starting point. Enough that no real file
#: ends in them by chance.
MARK_BYTES = 32


class UnverifiedLeft(OSError):
    """A half-copied file is in the destination, unchecked, and cannot be removed."""


@dataclass
class ResumeFile:
    relative_path: str
    size: int


def partial_dir(staging: str) -> str:
    return os.path.join(staging, PARTIAL_DIR)


def resume_dir(staging: str) -> str:
    return os.path.join(staging, RESUME_DIR)


def _safe_relative(path: str) -> Optional[str]:
    """A log line as a path inside the destination, or None when it is not one."""
    path = (path or '').strip()
    if not path or path.startswith('/') or path.endswith('/'):
        return None
    parts = path.split('/')
    if any(part in ('', '.', '..') for part in parts):
        return None
    return path


def _place_from_logs(name: str, log_lines: Iterable[str]) -> str:
    """
    Where a half-copied file belongs inside the destination.

    The partial folder is flat: it holds the file under its bare name. rsync's
    own output names each file with its path as it starts on it, so the last
    line that ends in this name says where it goes. Not found means the top
    of the destination, which is right for a season folder and, for a file
    in a sub-folder, only means rsync finds no starting point and sends it
    whole. It can never put a file in the wrong place: rsync decides that.
    """
    found = name
    for line in log_lines or []:
        line = (line or '').strip()
        if line == name or line.endswith('/' + name):
            safe = _safe_relative(line)
            if safe:
                found = safe
    return found


def adopt_partials(staging: str, log_lines: Optional[Iterable[str]] = None,
                   dest_path: Optional[str] = None) -> List[ResumeFile]:
    """
    Move what the last attempt left half-copied to where the next can use it.

    Returns every file the next attempt can start from, including ones an
    earlier call already moved. Each is one byte shorter than what rsync
    wrote and ends in a fresh random mark (see the module's notes): a
    starting point rsync puts in place unchecked is then recognisable.

    Raises OSError when a starting point can be neither marked nor removed.
    The caller then runs without the resume flags: an unmarked file must not
    be in a folder rsync is given.

    With `dest_path`, two things happen first, in this order:

      * a file an earlier attempt put in place unchecked and never got to
        remove is removed now (`remove_unverified`). The watcher normally
        does that within seconds, but DragonCP can stop in between, and the
        old mark is the only thing that still tells that file apart. Marked
        again, or taken for a file that has arrived, it would stay in the
        library for good: rsync skips a file of the right length. Raises
        `UnverifiedLeft` when it cannot be removed; the copy must not start.
      * starting points of files that have since arrived are dropped
        (`drop_finished`).
    """
    if dest_path:
        try:
            removed = remove_unverified(staging, dest_path)
        except OSError as error:
            raise UnverifiedLeft(str(error)) from error
        for name in removed:
            print(f"⚠️  Removed {name}: an earlier attempt put the half-copied file "
                  f"in place unchecked. It is copied whole now.")
        drop_finished(staging, dest_path)
    source = partial_dir(staging)
    target_root = resume_dir(staging)
    lines = list(log_lines or [])

    if os.path.isdir(source):
        for name in sorted(os.listdir(source)):
            full = os.path.join(source, name)
            if os.path.islink(full) or not os.path.isfile(full):
                continue
            try:
                size = os.path.getsize(full)
                if size - 1 <= MARK_BYTES:
                    # Too little to be worth continuing, or to carry a mark.
                    os.unlink(full)
                    continue
                relative = _place_from_logs(name, lines)
                target = os.path.join(target_root, relative)
                # A newer attempt normally got further. When it did not, the
                # longer starting point is the one worth keeping.
                if os.path.isfile(target) and os.path.getsize(target) >= size - 1:
                    os.unlink(full)
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                os.replace(full, target)
                os.truncate(target, size - 1)
            except OSError as error:
                print(f"⚠️  Could not keep the half-copied {name} for a resume: {error}")

    _mark_all(staging)
    return resume_files(staging)


def _mark_all(staging: str) -> None:
    """
    End every starting point in a fresh random mark.

    All of them, every time: whatever sits in the folder rsync is about to be
    given was marked by this call, whoever put it there. One that cannot be
    marked is removed. One that can be neither raises.
    """
    root = resume_dir(staging)
    if not os.path.isdir(root):
        return
    for folder, _dirs, names in os.walk(root):
        for name in names:
            full = os.path.join(folder, name)
            try:
                if os.path.islink(full) or not os.path.isfile(full):
                    os.unlink(full)
                    continue
                size = os.path.getsize(full)
                if size <= MARK_BYTES:
                    os.unlink(full)
                    continue
                with open(full, 'r+b') as handle:
                    handle.seek(size - MARK_BYTES)
                    handle.write(os.urandom(MARK_BYTES))
            except OSError as error:
                print(f"⚠️  Could not mark the half-copied {name}; sending it whole: {error}")
                if os.path.lexists(full):
                    os.unlink(full)


def _tail(path: str, size: int) -> bytes:
    with open(path, 'rb') as handle:
        handle.seek(size - MARK_BYTES)
        return handle.read(MARK_BYTES)


def unverified_installs(staging: str, dest_path: str) -> List[str]:
    """
    Files in the destination that are a starting point, put there unchecked.

    rsync installs a basis file as it is when its quick check takes it for the
    source's file (see the module's notes). Such a file is as long as its
    starting point and ends in that starting point's random mark, which
    nothing that was received and verified, and nothing that was in the
    library before, can end in.
    """
    root = resume_dir(staging)
    found: List[str] = []
    if not dest_path or not os.path.isdir(root):
        return found
    for item in resume_files(staging):
        if item.size <= MARK_BYTES:
            continue
        basis = os.path.join(root, item.relative_path)
        arrived = os.path.join(dest_path, item.relative_path)
        try:
            if os.path.islink(arrived) or not os.path.isfile(arrived):
                continue
            if os.path.getsize(arrived) != item.size:
                continue
            if _tail(arrived, item.size) == _tail(basis, item.size):
                found.append(item.relative_path)
        except OSError:
            continue
    return found


def remove_unverified(staging: str, dest_path: str) -> List[str]:
    """
    Take every unchecked starting point back out of the destination.

    Its starting point goes too, so the next attempt sends that file whole.
    rsync only uses a basis folder for a file the destination does not have,
    so nothing that was in the library is lost by this. Returns the files
    removed; raises OSError when one could not be.
    """
    removed: List[str] = []
    root = resume_dir(staging)
    for relative in unverified_installs(staging, dest_path):
        os.unlink(os.path.join(dest_path, relative))
        try:
            os.unlink(os.path.join(root, relative))
        except OSError as error:
            print(f"⚠️  Could not remove the starting point of {relative}: {error}")
        removed.append(relative)
    return removed


def drop_finished(staging: str, dest_path: str) -> int:
    """
    Remove the starting point of every file that has arrived since.

    A transfer of several files paused more than once finishes some of them in
    between. Their starting points would otherwise sit in staging, as large as
    the files themselves, until the whole transfer ends, and be counted as
    "half-copied" when they are not.

    "Arrived since" means the file in the destination was put there after its
    starting point was set aside (inode change time: rsync renames a finished
    file into place). An older file of the same name is the version this
    transfer is replacing, and its starting point stays. A wrong guess costs
    one file being sent whole, never a wrong file.
    """
    root = resume_dir(staging)
    dropped = 0
    if not os.path.isdir(root):
        return dropped
    for folder, _dirs, names in os.walk(root):
        for name in names:
            basis = os.path.join(folder, name)
            arrived = os.path.join(dest_path, os.path.relpath(basis, root))
            try:
                if os.path.islink(basis) or os.path.islink(arrived) or not os.path.isfile(arrived):
                    continue
                if os.stat(arrived).st_ctime >= os.stat(basis).st_ctime:
                    os.unlink(basis)
                    dropped += 1
            except OSError:
                continue
    return dropped


def resume_files(staging: str) -> List[ResumeFile]:
    """The half-copied files an attempt can start from."""
    root = resume_dir(staging)
    found: List[ResumeFile] = []
    if not os.path.isdir(root):
        return found
    for folder, _dirs, names in os.walk(root):
        for name in names:
            full = os.path.join(folder, name)
            if os.path.islink(full):
                continue
            try:
                size = os.path.getsize(full)
            except OSError:
                continue
            found.append(ResumeFile(os.path.relpath(full, root).replace(os.sep, '/'), size))
    return sorted(found, key=lambda item: item.relative_path)


def resume_args(staging: str, files: List[ResumeFile]) -> List[str]:
    """The rsync flags that continue from `files`, or none when there are none."""
    if not files:
        return []
    return ['--no-whole-file', '--copy-dest', resume_dir(staging)]


def apply_resume(command: List[str], staging: str, files: List[ResumeFile]) -> List[str]:
    """`command` with the resume flags in place of `--whole-file`."""
    extra = resume_args(staging, files)
    if not extra:
        return command
    index = command.index('--whole-file') if '--whole-file' in command else None
    if index is None:
        # No source or destination has been added yet: the flags go at the end.
        return command + extra
    return command[:index] + extra + command[index + 1:]


def describe(files: List[ResumeFile]) -> str:
    """One log line saying what an attempt continues from."""
    total = sum(item.size for item in files)
    noun = 'file' if len(files) == 1 else 'files'
    return (f"Continuing {len(files)} half-copied {noun} from the earlier attempt "
            f"({_human(total)} already here). rsync reuses what matches and fetches the rest.")


def _human(size: int) -> str:
    value = float(size)
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if value < 1000 or unit == 'TB':
            return f"{value:.0f} {unit}" if unit == 'B' else f"{value:.1f} {unit}"
        value /= 1000
    return f"{size} B"


def has_fragments(staging: str) -> bool:
    """Whether a staging folder still holds pieces of a file to continue."""
    for name in FRAGMENT_DIRS:
        root = os.path.join(staging, name)
        if not os.path.isdir(root):
            continue
        for _folder, _dirs, names in os.walk(root):
            if names:
                return True
    return False


def discard_fragments(staging: str) -> None:
    """Remove the pieces: the copy finished, or nothing will continue it."""
    for name in FRAGMENT_DIRS:
        shutil.rmtree(os.path.join(staging, name), ignore_errors=True)


def sweep_stale(staging_root: str, is_active, keep_days: int = KEEP_DAYS,
                now: Optional[float] = None) -> Dict[str, int]:
    """
    Remove half-copied pieces nobody came back for.

    Only a staging folder that holds nothing but pieces is touched, only when
    its transfer is not waiting, running or paused (`is_active(transfer_id)`),
    and only when the newest piece is older than `keep_days`. A folder with a
    displaced library file in it is left for the backup sorter.
    """
    removed = {'folders': 0, 'bytes': 0}
    if not os.path.isdir(staging_root):
        return removed
    now = time.time() if now is None else now
    cutoff = now - keep_days * 86400

    for transfer_id in sorted(os.listdir(staging_root)):
        staging = os.path.join(staging_root, transfer_id)
        if os.path.islink(staging) or not os.path.isdir(staging):
            continue
        newest, size, only_fragments, any_file = 0.0, 0, True, False
        for folder, _dirs, names in os.walk(staging):
            relative = os.path.relpath(folder, staging)
            top = relative.split(os.sep)[0]
            for name in names:
                any_file = True
                if top not in FRAGMENT_DIRS:
                    only_fragments = False
                    continue
                try:
                    stat = os.lstat(os.path.join(folder, name))
                except OSError:
                    continue
                newest = max(newest, stat.st_mtime)
                size += stat.st_size
        if not any_file or not only_fragments or newest >= cutoff:
            continue
        try:
            if is_active(transfer_id):
                continue
        except Exception:  # noqa: BLE001 - unsure means keep
            continue
        shutil.rmtree(staging, ignore_errors=True)
        if not os.path.exists(staging):
            removed['folders'] += 1
            removed['bytes'] += size
    return removed
