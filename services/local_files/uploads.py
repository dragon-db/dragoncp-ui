#!/usr/bin/env python3
"""
File manager: taking a file from the admin's phone or computer into a folder
of a library on the media server.

The same shape as every other action, cut down to what an upload needs:

    review   name, size and the first bytes of each file are checked; nothing
             is sent or written yet
    take     one file per request, read straight off the connection into a
             hidden temporary name, checked again from the bytes that really
             arrived, and only then given its real name

The rules:

* Only the file types `upload_rules` lists, and only when what is inside
  matches the ending.
* Only into a folder inside a title, never loose in a library folder.
* Nothing is written over. A name that is taken is refused.
* A title a sync is waiting on or copying into is left alone, and syncs are
  kept out of the title while a file arrives.
* One upload at a time, and never while a file manager run is going.
* An upload never gets permission to run as a program, whatever it is.
* In test mode every check runs, the file is read to its end, and nothing is
  written.
"""

import base64
import binascii
import logging
import os
import shutil
import stat
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from actor import current_actor
from activity_log import record, record_refusal
from services.local_files import disk, upload_rules as rules
from services.local_files.paths import BadPath, clean_name, join

log = logging.getLogger('dragoncp.local_files.uploads')

#: The most files one review takes.
MAX_FILES = 100
_BLOCK = 1024 * 1024

READY = 'ready'
BLOCKED = 'blocked'

_CUT = 'The upload was cut off before the whole file arrived. Nothing was kept.'


def _service():
    """The file manager's own module. It builds `Uploads`, so it loads first."""
    from services.local_files import service
    return service


class Uploads:
    def __init__(self, files):
        #: The file manager: its paths, its sync checks, its one-at-a-time lock.
        self.files = files
        self._active = False

    @property
    def active(self) -> bool:
        """A file is arriving right now."""
        return self._active

    # ------------------------------------------------------------ the rules

    def types(self) -> Dict[str, Any]:
        return {'kinds': rules.allowed(), 'head_bytes': rules.HEAD_BYTES,
                'max_files': MAX_FILES, 'stream_schemes': list(rules.STREAM_SCHEMES),
                'rehearsal': self.files.rehearsing}

    @staticmethod
    def _refused(*args, **kwargs):
        return _service().Refused(*args, **kwargs)

    def _folder(self, library: Any, path: Any) -> Tuple[List[str], str, str]:
        """(names inside the library, full path, why nothing can go there)."""
        _, parts, folder = self.files._place(library, path)
        if not parts:
            return parts, folder, ('Open a title first. Files are not uploaded loose into '
                                   'the library folder.')
        if os.path.islink(folder) or not os.path.isdir(folder):
            return parts, folder, 'That folder is not there any more.'
        if self.files.store.running_job() is not None:
            return parts, folder, ('A file manager run is in progress. Upload when it has '
                                   'finished.')
        try:
            busy = self.files._busy_reader()(library, parts[0])
        except Exception as error:  # noqa: BLE001 - cannot tell, so refuse
            log.exception('Could not read which titles a sync is using')
            return parts, folder, (f'Could not check whether a sync is running ({error}). '
                                   f'Files only go into a title that is known to be idle.')
        if busy:
            return parts, folder, (f'A sync is waiting on or copying into “{parts[0]}” right '
                                   f'now. Upload when it has finished.')
        return parts, folder, ''

    @staticmethod
    def _videos(folder: str) -> List[str]:
        """The names of the video files in a folder, without their endings."""
        found = []
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if rules.kind_of(entry.name) == 'video' and \
                            entry.is_file(follow_symlinks=False):
                        found.append(os.path.splitext(entry.name)[0])
        except OSError:
            pass
        return found

    def _name_problem(self, library: str, parts: List[str], folder: str, name: str) -> str:
        """Why a file cannot take this name in this folder, or ''."""
        problem = rules.name_problem(name)
        if problem:
            return problem
        full = os.path.join(folder, name)
        if os.path.lexists(full):
            return f'“{name}” is already in this folder. Nothing is written over.'
        if os.path.lexists(disk.moving_name(full)):
            return ('A leftover from an earlier upload of this name is in the way. Delete '
                    'the leftover first.')
        return ''

    # ------------------------------------------------------------ the review

    def review(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """What would happen to each file. Reads the folder; writes nothing."""
        library = body.get('library')
        parts, folder, stop = self._folder(library, body.get('path') or '')
        items = body.get('files')
        if not isinstance(items, list) or not items:
            raise self._refused('Choose at least one file.', 400)
        if len(items) > MAX_FILES:
            raise self._refused(f'That is more than {MAX_FILES} files. Upload them in '
                                f'smaller groups.', 400)

        videos = [] if stop else self._videos(folder)
        seen: set = set()
        files: List[Dict[str, Any]] = []
        for item in items:
            item = item if isinstance(item, dict) else {}
            row = self._review_one(library, parts, folder, item, seen, videos, bool(stop))
            files.append(row)

        free = None
        if not stop:
            try:
                free = shutil.disk_usage(folder).free
            except OSError:
                free = None
            ready = [row for row in files if row['state'] == READY]
            need = sum(row['size'] for row in ready)
            if free is not None and need > free:
                size_text = _service().size_text
                for row in ready:
                    row.update(state=BLOCKED,
                               why=f'Not enough room on that disk: this needs '
                                   f'{size_text(need)} and {size_text(free)} is free.')

        ready = [row for row in files if row['state'] == READY]
        return {
            'rehearsal': self.files.rehearsing,
            'library': library,
            'path': join(parts),
            'where': self.files._where(library, parts),
            'stop': stop,
            'files': files,
            'free_bytes': free,
            'totals': {'ready': 0 if stop else len(ready),
                       'blocked': len(files) - len(ready),
                       'bytes': sum(row['size'] for row in ready)},
        }

    def _review_one(self, library: str, parts: List[str], folder: str, item: Dict[str, Any],
                    seen: set, videos: List[str], stopped: bool) -> Dict[str, Any]:
        raw = item.get('name')
        size = item.get('size')
        size = size if isinstance(size, int) and not isinstance(size, bool) else -1
        row: Dict[str, Any] = {
            'key': str(item.get('key') or ''),
            'name': raw if isinstance(raw, str) else '',
            'kind': None, 'kind_label': '', 'size': max(0, size),
            'state': READY, 'why': '', 'notes': [],
        }

        def block(why: str) -> Dict[str, Any]:
            row.update(state=BLOCKED, why=why)
            return row

        try:
            name = clean_name(raw)
        except BadPath as bad:
            return block(str(bad))
        row['name'] = name
        kind = rules.kind_of(name)
        if kind:
            row.update(kind=kind, kind_label=rules.KINDS[kind][0])
        problem = rules.name_problem(name)
        if problem:
            return block(problem)
        if name.casefold() in seen:
            return block('Two of the files chosen would get this name.')
        seen.add(name.casefold())
        problem = rules.size_problem(name, size)
        if problem:
            return block(problem)
        head = item.get('head')
        if not isinstance(head, str) or not head:
            return block('This file could not be read on your device.')
        try:
            start = base64.b64decode(head, validate=True)[:rules.HEAD_BYTES]
        except (binascii.Error, ValueError):
            return block('This file could not be read on your device.')
        problem = rules.content_problem(name, start)
        if problem:
            return block(problem)
        if stopped:
            return row
        problem = self._name_problem(library, parts, folder, name)
        if problem:
            return block(problem)
        if kind in ('subtitle', 'audio') and not self._goes_with(name, videos):
            row['notes'].append(
                'No video in this folder has a name this one starts with. Jellyfin only '
                'attaches subtitles and audio tracks named after the video.')
        return row

    @staticmethod
    def _goes_with(name: str, videos: List[str]) -> bool:
        """Whether Jellyfin would attach this file to a video in the folder."""
        low = name.casefold()
        return any(low.startswith(video.casefold() + '.') for video in videos)

    # -------------------------------------------------------------- the take

    def take(self, library: Any, path: Any, name: Any, size: Any,
             read: Callable[[int], bytes]) -> Dict[str, Any]:
        """Receive one file. `read(count)` hands over the next bytes of the request.

        Returns what was done. Raises Refused, having kept nothing, when the
        file may not go there or does not arrive whole.
        """
        with self.files._lock:
            if self._active:
                raise self._refused('Another upload is in progress. Wait for it to finish.',
                                    409, 'UPLOAD_BUSY')
            self._active = True
        try:
            return self._take(library, path, name, size, read)
        finally:
            self._active = False

    def _take(self, library: Any, path: Any, raw: Any, size: Any,
              read: Callable[[int], bytes]) -> Dict[str, Any]:
        size_text = _service().size_text
        parts, folder, stop = self._folder(library, path)
        if stop:
            raise self._refused(stop, 409)
        try:
            name = clean_name(raw)
        except BadPath as bad:
            raise self._refused(str(bad), 400)
        if not isinstance(size, int) or isinstance(size, bool):
            raise self._refused('The upload did not say how big the file is.', 411)
        problem = rules.name_problem(name)
        if problem:
            raise self._refused(problem, 415, 'NOT_ALLOWED')
        problem = rules.size_problem(name, size)
        if problem:
            raise self._refused(problem, 413)
        # Read again through `_place`, so a link on the way to it is refused.
        _, new_parts, full = self.files._place(library, join([*parts, name]))
        problem = self._name_problem(library, parts, folder, name)
        if problem:
            raise self._refused(problem, 409, 'NAME_TAKEN')
        try:
            free = shutil.disk_usage(folder).free
        except OSError:
            free = None
        if free is not None and size > free:
            raise self._refused(f'Not enough room on that disk: this needs {size_text(size)} '
                                f'and {size_text(free)} is free.', 409)

        upload_id = uuid.uuid4().hex
        kind = rules.kind_of(name)
        where = self.files._where(library, parts)
        rehearsal = self.files.rehearsing
        held = [] if rehearsal else self.files._hold(upload_id, 0, [(library, parts[0])])
        try:
            head = self._exactly(read, min(size, rules.HEAD_BYTES))
            problem = rules.content_problem(name, head)
            if problem:
                self._note_refusal(name, where, problem, upload_id)
                raise self._refused(problem, 415, 'NOT_ALLOWED')
            text_only = rules.keeps_text(name, head)
            if rehearsal:
                self._rest(read, size - len(head), text_only, name, None)
            else:
                self._write(folder, full, head, size, read, text_only, name)
        finally:
            self.files._release(held)

        result = {'name': name, 'path': join(new_parts), 'size': size, 'kind': kind,
                  'kind_label': rules.KINDS[kind][0], 'where': where, 'rehearsal': rehearsal,
                  # What Jellyfin was told, or '' when nobody wanted it told. In
                  # test mode this says what would be asked, and asks nothing.
                  'jellyfin': self._tell_jellyfin(full)}
        if rehearsal:
            result['message'] = 'Test mode: every check passed. Nothing was saved.'
            self._record('files.rehearsal',
                         f'Rehearsed in test mode: upload of “{name}” to {where}',
                         upload_id, name, where, size, kind)
            return result

        result['message'] = f'Saved in {where}.'
        self._record('files.upload', f'Uploaded “{name}” to {where} ({size_text(size)})',
                     upload_id, name, where, size, kind)
        self._tell_history(full)
        self.files._emit('storage_changed', {})
        return result

    def _exactly(self, read: Callable[[int], bytes], count: int) -> bytes:
        """The next `count` bytes, or Refused when the connection ends first."""
        blocks: List[bytes] = []
        got = 0
        while got < count:
            block = self._next(read, min(_BLOCK, count - got))
            blocks.append(block)
            got += len(block)
        return b''.join(blocks)

    def _next(self, read: Callable[[int], bytes], count: int) -> bytes:
        try:
            block = read(count)
        except Exception:  # noqa: BLE001 - a dropped or stalled connection, whatever it raised
            log.info('An upload stopped arriving', exc_info=True)
            block = b''
        if not block:
            raise self._refused(_CUT, 400, 'CUT_OFF')
        return block

    def _rest(self, read: Callable[[int], bytes], left: int, text_only: bool, name: str,
              target) -> None:
        """Read what is left of the file, checking it, into `target` when there is one."""
        while left > 0:
            block = self._next(read, min(_BLOCK, left))
            if text_only and rules.has_binary(block):
                raise self._refused(
                    f'“{name}” is not a text file all the way through, so it is not what '
                    f'its ending says. It was not taken.', 415, 'NOT_ALLOWED')
            if target is not None:
                target.write(block)
            left -= len(block)

    def _write(self, folder: str, full: str, head: bytes, size: int,
               read: Callable[[int], bytes], text_only: bool, name: str) -> None:
        tmp = disk.moving_name(full)
        # Readable and writable as the folder is, and never runnable.
        try:
            mode = (stat.S_IMODE(os.stat(folder).st_mode) & 0o666) | 0o600
        except OSError:
            mode = 0o644
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
        try:
            handle = os.open(tmp, flags, 0o600)
        except FileExistsError:
            raise self._refused('A leftover from an earlier upload of this name is in the '
                                'way. Delete the leftover first.', 409, 'NAME_TAKEN')
        except OSError as error:
            raise self._refused(f'The media server could not make the file '
                                f'({error.strerror or error}).', 409)
        try:
            with os.fdopen(handle, 'wb') as target:
                target.write(head)
                self._rest(read, size - len(head), text_only, name, target)
                target.flush()
                os.fsync(target.fileno())
            if os.lstat(tmp).st_size != size:
                raise self._refused(_CUT, 400, 'CUT_OFF')
            os.chmod(tmp, mode)
            try:
                disk._take_name(tmp, full)
            except FileExistsError:
                raise self._refused(f'“{name}” appeared in this folder first. Nothing was '
                                    f'written over.', 409, 'NAME_TAKEN')
        except BaseException as error:
            disk._clear(tmp)
            if isinstance(error, OSError):
                log.exception('Could not save an upload')
                raise self._refused(f'The media server could not save the file '
                                    f'({error.strerror or error}). Nothing was kept.', 409)
            raise

    # ------------------------------------------------------------- the record

    @staticmethod
    def _record(action: str, summary: str, upload_id: str, name: str, where: str,
                size: int, kind: Optional[str]) -> None:
        try:
            record(action, summary, target_type='local_files', target_id=upload_id,
                   target_label=name, detail={'to': where, 'bytes': size, 'kind': kind})
        except Exception:  # noqa: BLE001 - the file is saved whatever the log says
            log.exception('Could not write an upload to the activity log')

    @staticmethod
    def _note_refusal(name: str, where: str, why: str, upload_id: str) -> None:
        """A file whose inside is not what its name says: worth a line in Activity."""
        try:
            record_refusal('files.upload',
                           f'Refused an upload of “{name}” to {where}: what was inside did '
                           f'not pass the check',
                           target_type='local_files', target_id=upload_id, target_label=name,
                           detail={'to': where, 'why': why})
        except Exception:  # noqa: BLE001
            log.exception('Could not write a refused upload to the activity log')

    @staticmethod
    def _tell_jellyfin(full: str) -> str:
        """Have Jellyfin scan the library the file went into (2.4.5).

        A subtitle or a picture shows in Jellyfin only after a scan, like a
        video. Files uploaded one after another ask for one scan between them.
        """
        from services.jellyfin.refresh import files_arrived
        answer = files_arrived(full)
        return answer.message if answer is not None and answer.wanted else ''

    @staticmethod
    def _tell_history(full: str) -> None:
        """A video that arrived this way is a new file to the media index."""
        if not _service().is_video(full):
            return
        try:
            from services.media_files import recorder
            writer = recorder()
            if writer is not None:
                writer.arrived(full, actor=current_actor(), via='file_manager',
                               summary='Uploaded in the file manager')
        except Exception:  # noqa: BLE001 - history never fails the upload
            log.exception('Could not record an upload in file history')


__all__ = ['MAX_FILES', 'Uploads']
