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
destination.

A basis folder must never be given to a copy that compares by size
----------------------------------------------------------------------

A file in a basis folder that rsync's quick check takes for the source's file
is not used as a starting point. rsync copies it into the library as the
finished file, checks nothing, names it nowhere in its output and exits 0. No
flag turns that off. A folder sync compares with `--size-only`, so a remote
file replaced between two attempts that happens to be as long as the piece
kept here would be "finished" with the old bytes. (Shown with rsync 3.2.7:
a 4,096-byte piece of the old file, a new 4,096-byte remote file.)

So the half-copied files are not continued by the transfer's own command.
They get a pass of their own, first (`resume_command`):

  * only those files, by name (`--files-from`), so no other file in the
    folder is compared any differently than before;
  * with `--ignore-times` and without `--size-only`. rsync's quick check then
    never passes, for any file, whatever its length or date. Every basis is
    used as a starting point only: rebuilt, and verified against the remote
    file's checksum before it is put in place. A stale or wrong basis costs
    time and can never become a file in the library.

When that pass has ended well, the transfer's ordinary command runs, exactly
as it always has and with no basis folder (`TransferService._start_the_rest`).
The files just finished are the right length, so it passes over them.

Nothing here removes a file from the library, and nothing has to be noticed
and undone afterwards: there is no moment at which a wrong file is in place.

A copy with nothing to continue runs its ordinary command alone.
"""

import logging
import os
import shutil
import time
import hashlib
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

from services.sizes import size_words

logger = logging.getLogger(__name__)

#: Where rsync keeps a file it was stopped in the middle of.
PARTIAL_DIR = '.rsync-partial'
#: Where those files wait to be the starting point of the next attempt.
RESUME_DIR = '.resume'
#: Where the lists of files a resume pass is limited to are written.
LIST_DIR = '.resume-lists'
#: Folders in a staging folder that hold pieces of files still arriving.
PIECE_DIRS = (PARTIAL_DIR, RESUME_DIR)
#: Everything in a staging folder that belongs to a copy still arriving, never
#: displaced library files. Backups must not index them.
FRAGMENT_DIRS = PIECE_DIRS + (LIST_DIR,)

#: How long the pieces of a failed or cancelled copy are kept for a retry.
KEEP_DAYS = 7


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
    earlier call already moved. The pieces are kept exactly as rsync wrote
    them: they are only ever a starting point (see the module's notes), so
    nothing about them has to be told apart from a finished file.

    With `dest_path`, starting points of files that have since arrived are
    dropped first (`drop_finished`).
    """
    if dest_path:
        drop_finished(staging, dest_path)
    shutil.rmtree(os.path.join(staging, LIST_DIR), ignore_errors=True)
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
                if size == 0:
                    os.unlink(full)
                    continue
                relative = _place_from_logs(name, lines)
                target = os.path.join(target_root, relative)
                # A newer attempt normally got further. When it did not, the
                # longer starting point is the one worth keeping.
                if os.path.isfile(target) and os.path.getsize(target) >= size:
                    os.unlink(full)
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                os.replace(full, target)
                logger.info('Kept %s of a half-copied file, to go on from', size_words(size))
            except OSError as error:
                logger.warning(f"Could not keep the half-copied {name} for a resume: {error}")

    return resume_files(staging)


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
    if dropped:
        logger.info('%s half-copied files were removed: they have arrived since', dropped)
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


class NotVerified(ValueError):
    """A command that would hand rsync a basis folder without verifying it."""


def _listed(command: List[str]) -> Optional[int]:
    """Where `command` names its file list, or None."""
    for index, arg in enumerate(command):
        if arg == '--files-from' or arg.startswith('--files-from='):
            return index
    return None


def _wanted(entries: List[str], files: List[ResumeFile]) -> List[str]:
    """
    Those of a command's own list entries that are a half-copied file.

    An entry may carry a marker (`folder/./name`, the fast route's form):
    what follows it is the path in the destination, which is what a starting
    point is filed under.
    """
    here = {item.relative_path for item in files}
    return [entry for entry in entries if entry.split('/./')[-1] in here]


def resume_command(command: List[str], staging: str, files: List[ResumeFile],
                   listed: bool = True,
                   root: Optional[Tuple[str, str]] = None) -> Optional[List[str]]:
    """
    The command that finishes the half-copied files, and only those.

    `command` is the transfer's complete rsync command. What comes back is
    that command with:

      * `--whole-file` replaced by `--no-whole-file --copy-dest <.resume>`;
      * `--size-only` taken out and `--ignore-times` put in, so that rsync's
        quick check never passes and every basis is rebuilt and verified;
      * a file list of just the half-copied files (`listed`), so that no
        other file is touched by those two changes. A command that already
        has a list (an Explore plan) keeps only its own entries for them.
        A name the remote server no longer has is passed over.

    `listed=False` is for a command that names one file itself.

    `root` is for a folder copy on the fast route: (the address of the library
    root, the transfer's folder inside it). The transfer server fails every
    file of a list read from a folder inside the library
    (`remote_daemon.layout.split_daemon_source`), so the list is read from the
    root instead, each entry marked where the folder starts
    (`folder/./name`), and the command's source becomes the root. What lands,
    and where, is the same. A command that brings its own list is already in
    that form and is left as it is.

    Returns None when there is nothing to continue. Raises `NotVerified`
    when the result would still let a basis through unchecked; the caller
    then copies whole, with no basis folder.
    """
    if not files or not command:
        return None
    result = [arg for arg in command if arg not in ('--size-only', '--whole-file')]
    extra = ['--ignore-times', '--no-whole-file', '--copy-dest', resume_dir(staging)]

    if listed:
        index = _listed(result)
        if index is not None:
            if result[index] == '--files-from':
                path = result[index + 1]
                del result[index:index + 2]
            else:
                path = result[index].split('=', 1)[1]
                del result[index]
            with open(path, 'r', encoding='utf-8') as handle:
                names = _wanted([line.rstrip('\n') for line in handle if line.strip()], files)
        else:
            names = [item.relative_path for item in files]
            if root:
                address, within = root
                names = [f"{within}/./{name}" for name in names]
                result[-2] = address
        if not names:
            return None
        text = ''.join(f"{name}\n" for name in names)
        folder = os.path.join(staging, LIST_DIR)
        os.makedirs(folder, exist_ok=True)
        list_path = os.path.join(
            folder, hashlib.sha1(text.encode('utf-8')).hexdigest()[:16] + '.txt')
        with open(list_path, 'w', encoding='utf-8') as handle:
            handle.write(text)
        extra += ['--files-from', list_path, '--ignore-missing-args']

    result[1:1] = extra
    check_verified(result)
    return result


def check_verified(command: List[str]) -> None:
    """
    Refuse a command that gives rsync a basis folder and a quick check.

    The one rule this module exists for, checked on the command itself, so
    it holds whoever builds the command and however it changes later.
    """
    if not any(arg == '--copy-dest' or arg.startswith('--copy-dest=') for arg in command):
        return
    for flag in ('--size-only', '--checksum', '-c', '--whole-file'):
        if flag in command:
            raise NotVerified(f"a basis folder with {flag}")
    if '--ignore-times' not in command:
        raise NotVerified('a basis folder without --ignore-times')


def _option(command: List[str], name: str) -> Optional[str]:
    """The value of a long option, however it was written, or None."""
    for index, arg in enumerate(command):
        if arg == name and index + 1 < len(command):
            return command[index + 1]
        if arg.startswith(name + '='):
            return arg.split('=', 1)[1]
    return None


def _as_pattern(relative: str) -> str:
    """
    A path as an rsync filter that matches only itself.

    rsync reads a backslash as an escape only in a pattern that holds a
    wildcard character, so a name without one is passed exactly as it is.
    """
    if any(char in relative for char in '*?['):
        relative = ''.join('\\' + char if char in '\\*?[' else char for char in relative)
    return '/' + relative


#: How far apart two change times may read and still be the same moment.
_SAME_MOMENT_SECONDS = 2.0


def guard_tray(command: List[str]) -> List[str]:
    """
    The same command, made unable to touch an old file already in the tray.

    One transfer is often several rsync passes into the same `--backup-dir`:
    the half-copied files and then the rest, the fast route and then SSH, a
    run before a pause and one after it. rsync moves the file a new one takes
    the place of into that folder, over whatever has its name there. In a
    second pass that takes the same file again, the file being replaced is the
    NEW one, and it would land on top of the only copy of the original.

    So a file whose original is in the tray and whose new copy is in the
    library is done, and is left out of this pass. Called right before every
    pass starts, because only then is it known what the pass before it did.
    """
    tray, dest = _option(command, '--backup-dir'), command[-1] if command else ''
    if not tray or '--dry-run' in command or not os.path.isdir(tray):
        return command
    from services.backups.files import PART_SUFFIX, is_unfinished

    leave_out: List[str] = []
    for folder, dirs, names in os.walk(tray):
        dirs[:] = [name for name in dirs if name not in FRAGMENT_DIRS]
        for name in sorted(names):
            kept = os.path.join(folder, name)
            relative = os.path.relpath(kept, tray)
            here = os.path.join(dest, relative)
            if is_unfinished(name) or os.path.islink(kept) or os.path.islink(here) \
                    or not os.path.isfile(here):
                continue                # nothing here for rsync to move onto it
            in_tray, in_library = os.stat(kept), os.stat(here)
            if (in_tray.st_dev, in_tray.st_ino) == (in_library.st_dev, in_library.st_ino):
                continue                # stopped before the swap: both names are the original
            if in_library.st_ctime >= in_tray.st_ctime - _SAME_MOMENT_SECONDS \
                    or in_tray.st_size > in_library.st_size:    # no piece is larger than its whole
                leave_out.append(f"--exclude={_as_pattern(relative.replace(os.sep, '/'))}")
                continue
            # The library's file was there before the one in the tray, so the
            # new file never landed: this is a copy to another disk that was
            # cut off. It steps aside under a name that is never filed, rather
            # than being written over on the strength of two times.
            count = 1
            while os.path.lexists(f"{kept}.{count}{PART_SUFFIX}"):
                count += 1
            os.rename(kept, f"{kept}.{count}{PART_SUFFIX}")
    return command[:1] + leave_out + command[1:] if leave_out else command


def describe(files: List[ResumeFile]) -> str:
    """One log line saying what an attempt continues from."""
    total = sum(item.size for item in files)
    noun = 'file' if len(files) == 1 else 'files'
    return (f"Continuing {len(files)} half-copied {noun} from the earlier attempt "
            f"({size_words(total)} already here), before the rest. rsync reuses what matches, "
            f"fetches what is missing and checks each file against the remote one.")


def has_fragments(staging: str) -> bool:
    """Whether a staging folder still holds pieces of a file to continue."""
    for name in PIECE_DIRS:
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
