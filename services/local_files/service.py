#!/usr/bin/env python3
"""
File manager: rename, move, copy, merge, make and delete on the media server.

Everything here is on the media server's own disks. Nothing asks the remote
server anything, so Explore's Local view works with the SSH session down.

One shape for every action, the same as a remote cleanup:

    review   build the plan from the disk as it is now and show each step
    run      build the plan again, refuse if it is not the one reviewed,
             then carry it out step by step on a background thread

The rules that hold for every action:

* Only inside the three library folders, and never the library folder itself.
* Nothing is written over. A name that is taken blocks the step in the review.
* A title a sync is waiting on or copying into is left alone until it is done.
* A delete needs the admin's password again (checked by the route). It moves
  the files into Backups, where they can be put back. Removing for good is a
  separate choice that also needs the name typed.
* Every change to a video is told to the media index (file history and the
  title table), so the index never has to find it out from the disk.
* In test mode every check runs and nothing on the disk is touched.
* Files sent from the admin's own device are taken by `uploads.py`, under the
  same rules.
* A picture in a library can be shown (`pictures.py`). That only reads.
* A run a restart cut short is marked interrupted and never picked up again.
"""

import hashlib
import json
import logging
import os
import shutil
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

import timeutil
from actor import acting_as, current_actor
from activity_log import record, record_failure
from env_flags import test_mode_enabled
from models.local_files import DONE, RUNNING
from services.explore.identity import parse_episode_keys, season_number_from_folder
from services.explore.inventory import LocalInventory
from services.local_files import disk
from services.local_files.paths import (
    MOVING_SUFFIX, BadPath, clean_name, inside, join, overlaps, split,
)
from services.local_files.pictures import Pictures, is_picture
from services.local_library import VIDEO_EXTENSIONS
from services.renames import naming
import telemetry
from telemetry import carry, job_ended, job_step

log = logging.getLogger('dragoncp.local_files')

LIBRARIES = (
    ('movies', 'Movies', 'MOVIE_DEST_PATH'),
    ('tvshows', 'TV Shows', 'TVSHOW_DEST_PATH'),
    ('anime', 'Anime', 'ANIME_DEST_PATH'),
)
LABELS = {key: label for key, label, _ in LIBRARIES}
CONFIG_KEYS = {key: setting for key, _, setting in LIBRARIES}

ACTIONS = ('rename', 'move', 'copy', 'merge', 'mkdir', 'delete')

#: The most files or folders one run takes.
MAX_ITEMS = 500
#: How many of the files a merge leaves behind the review lists by name.
MAX_LISTED = 40

READY = 'ready'
#: How old Explore's last look at the remote server may be and still be taken
#: as proof that a title is NOT there. Older than this, "not seen" is "not known".
_REMOTE_VIEW_FRESH = 24 * 3600
BLOCKED = 'blocked'

_PAST = {'rename': 'Renamed', 'move': 'Moved', 'copy': 'Copied', 'merge': 'Merged',
         'mkdir': 'Made', 'delete': 'Deleted'}


class Refused(Exception):
    """A request that cannot go ahead, with the sentence to show and its status."""

    def __init__(self, message: str, status: int = 400, code: str = ''):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def is_video(name: str) -> bool:
    return os.path.splitext(name or '')[1].lower() in VIDEO_EXTENSIONS


def size_text(count: int) -> str:
    """A size in the units the page uses: 1.5 GiB, 320.0 MiB, 6 B."""
    value = float(max(0, int(count or 0)))
    for unit in ('B', 'KiB', 'MiB', 'GiB'):
        if value < 1024:
            return f'{int(value)} B' if unit == 'B' else f'{value:.1f} {unit}'
        value /= 1024
    return f'{value:.1f} TiB'


def _plural(count: int, word: str) -> str:
    return f'{count} {word}' if count == 1 else f'{count} {word}s'


def _public(step: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in step.items() if not key.startswith('_')}


def _same_text(typed: Any, wanted: str) -> bool:
    return bool(wanted) and str(typed or '').strip().casefold() == wanted.strip().casefold()


class LocalFiles:
    def __init__(self, config, store, *, coordinator=None, media_titles=None, socketio=None,
                 backups=None, snapshots=None,
                 test_mode: Optional[bool] = None,
                 clock: Callable[[], str] = timeutil.utc_now_iso):
        self.config = config
        self.store = store
        self.coordinator = coordinator
        self.media_titles = media_titles
        #: The Backup Engine: where a delete puts what it removes.
        self.backups = backups
        #: One keep run per file manager run that deletes: job id -> session.
        self._keeps: Dict[str, Any] = {}
        #: Explore's saved comparisons: what the remote server held when it
        #: was last read. Read only, and never a reason to log in over SSH.
        self.snapshots = snapshots
        self.socketio = socketio
        self.clock = clock
        self._test_mode = test_mode
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._emitted_at = 0.0
        from services.local_files.uploads import Uploads
        #: Files sent from the admin's own device. See `uploads.py`.
        self.uploads = Uploads(self)
        #: Showing a picture that sits in a library. See `pictures.py`.
        self.pictures = Pictures(self)

    @property
    def rehearsing(self) -> bool:
        return test_mode_enabled() if self._test_mode is None else bool(self._test_mode)

    def recover(self) -> int:
        """Close runs a restart cut short. Called once at start-up."""
        try:
            closed = self.store.interrupt_running(
                'DragonCP restarted during this run. Nothing was resumed.')
            if closed:
                telemetry.event(log, 'app.job_cut_short', 'The file manager run that a restart cut short was '
                                'closed', telemetry.FAILED, level=logging.WARNING,
                                reason='DragonCP restarted during it', facts={'runs': closed})
            return closed
        except Exception:  # noqa: BLE001 - start-up must not fail on bookkeeping
            log.exception('Could not close interrupted file manager runs')
            return 0

    # ------------------------------------------------------------ plumbing

    def _emit(self, event: str, payload: Dict[str, Any]) -> None:
        if self.socketio is None:
            return
        try:
            self.socketio.emit(event, payload)
        except Exception:  # noqa: BLE001 - a missed push is caught by the next read
            log.debug('Could not push %s', event, exc_info=True)

    def _configured(self, library: str) -> str:
        try:
            return (self.config.get(CONFIG_KEYS[library]) or '').strip()
        except Exception:  # noqa: BLE001 - unreadable reads as not set
            return ''

    def _root(self, library: Any) -> str:
        """The real folder of one library, or Refused saying why there is none."""
        if library not in CONFIG_KEYS:
            raise Refused('That library does not exist.', 404)
        configured = self._configured(library)
        if not configured:
            raise Refused(f'No folder is set for {LABELS[library]} on the media server.', 409)
        root = os.path.realpath(configured)
        if not os.path.isdir(root):
            raise Refused(f'The {LABELS[library]} folder cannot be read right now.', 409)
        return root

    def _place(self, library: Any, text: Any) -> Tuple[str, List[str], str]:
        """(library folder, names inside it, full path) for a path from the browser.

        No folder on the way down may be a link: a link could lead out of the
        library, and what looks like one folder would be another.
        """
        root = self._root(library)
        try:
            parts = split(text)
        except BadPath as bad:
            raise Refused(str(bad), 400)
        full = os.path.join(root, *parts) if parts else root
        parent = os.path.dirname(full) if parts else root
        if os.path.realpath(parent) != os.path.normpath(parent) or not inside(parent, root):
            raise Refused('That folder is reached through a link. DragonCP leaves links '
                          'alone.', 400)
        return root, parts, full

    def _where(self, library: str, parts: List[str]) -> str:
        """A place as a person reads it: 'TV Shows / Example Show / Season 01'."""
        return ' / '.join([LABELS[library], *parts])

    # ----------------------------------------------------------- the list

    def libraries(self) -> List[Dict[str, Any]]:
        out = []
        for key, label, _ in LIBRARIES:
            configured = self._configured(key)
            entry = {'id': key, 'label': label, 'configured': bool(configured),
                     'available': False, 'free_bytes': None, 'total_bytes': None}
            if configured and os.path.isdir(configured):
                entry['available'] = True
                try:
                    usage = shutil.disk_usage(configured)
                    entry['free_bytes'], entry['total_bytes'] = usage.free, usage.total
                except OSError:
                    pass
            out.append(entry)
        return out

    def listing(self, library: Any, path: Any = '') -> Dict[str, Any]:
        """What is in one folder. Reads the folder and nothing below it."""
        root, parts, full = self._place(library, path)
        if os.path.islink(full) or not os.path.isdir(full):
            raise Refused('That folder is not there any more.', 404, 'GONE')
        try:
            busy = self._busy_reader()
        except Exception:  # noqa: BLE001 - the list still shows; a review checks again
            log.exception('Could not read which titles a sync is using')
            busy = None

        entries = []
        season = season_number_from_folder(parts[-1]) if parts else None
        try:
            with os.scandir(full) as found:
                for entry in found:
                    try:
                        info = entry.stat(follow_symlinks=False)
                        link = entry.is_symlink()
                        folder = entry.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    row = {
                        'name': entry.name,
                        'path': join([*parts, entry.name]),
                        'kind': 'link' if link else 'folder' if folder else 'file',
                        'size': None if folder else info.st_size,
                        'items': None,
                        'modified': timeutil.to_wire(info.st_mtime),
                        'video': not folder and not link and is_video(entry.name),
                        'picture': not folder and not link and is_picture(entry.name),
                        'leftover': entry.name.endswith(MOVING_SUFFIX),
                        'busy': False,
                    }
                    if row['video'] and library != 'movies':
                        # Every episode the file holds, read by the one reader
                        # the rest of the app uses, so the screen does not
                        # read the name a second way ("S01E01-E03" is three).
                        row['episodes'] = [str(key) for key in
                                           parse_episode_keys(entry.name, season)]
                    if folder and not link:
                        try:
                            row['items'] = len(os.listdir(entry.path))
                        except OSError:
                            row['items'] = None
                        if not parts and busy is not None:
                            row['busy'] = busy(library, entry.name)
                    entries.append(row)
        except OSError as error:
            raise Refused(f'That folder could not be read ({error.strerror or error}).', 409)
        entries.sort(key=lambda row: (row['kind'] != 'folder', row['name'].casefold()))

        return {
            'rehearsal': self.rehearsing,
            'libraries': self.libraries(),
            'library': library,
            'path': join(parts),
            'crumbs': [{'name': name, 'path': join(parts[:index + 1])}
                       for index, name in enumerate(parts)],
            'entries': entries,
            'busy': bool(parts and busy is not None and busy(library, parts[0])),
            'job': self.latest_job(),
        }

    def facts(self, library: Any) -> Dict[str, Any]:
        """What the Local view can say about each title beside its name.

        Whether the remote server has it comes from Explore's saved comparison,
        never from an SSH login: yes, no, or not known. Files in a nested folder
        are counted from the disk as it is now, by the same rule Repair uses,
        and so are episodes still named TBA (the file records are what the page
        counts those from; this is what it falls back on before a library has
        been indexed).
        """
        root = self._root(library)
        seen = self._remote_view(library)

        def there(title: str) -> Optional[bool]:
            if seen is None:
                return None
            if title in seen['titles']:
                return True
            # Not seen there. Only a recent look is trusted to mean "not there".
            return False if seen['fresh'] else None

        nested: Dict[str, Dict[str, int]] = {}
        unnamed: Dict[str, Dict[str, int]] = {}
        local = LocalInventory().read(library, root)
        for entry in (local.files if local.exists else ()):
            if not entry.series or not entry.is_media:
                continue
            if entry.misplaced:
                found = nested
            elif naming.is_placeholder(entry.name):
                found = unnamed
            else:
                continue
            seasons = found.setdefault(entry.series, {})
            folder = entry.season_folder or ''
            seasons[folder] = seasons.get(folder, 0) + 1

        titles: Dict[str, Dict[str, Any]] = {}
        try:
            with os.scandir(root) as found:
                for entry in found:
                    try:
                        if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    seasons = nested.get(entry.name, {})
                    waiting = unnamed.get(entry.name, {})
                    titles[entry.name] = {'remote': there(entry.name),
                                          'nested': sum(seasons.values()),
                                          'seasons': seasons,
                                          'tba': sum(waiting.values()),
                                          'tba_seasons': waiting}
        except OSError as error:
            raise Refused(f'That folder could not be read ({error.strerror or error}).', 409)

        return {
            'library': library,
            'read_at': timeutil.to_wire(time.time()),
            'remote': {'known': seen is not None,
                       'fresh': bool(seen and seen['fresh']),
                       'when': seen['when'] if seen else None},
            'titles': titles,
        }

    # ------------------------------------------------- is a sync using it

    def _title_paths(self, library: str, title: str) -> List[str]:
        """A title folder as the queue may know it: as configured, and resolved."""
        configured = os.path.normpath(self._configured(library))
        paths = [os.path.join(configured, title)]
        resolved = os.path.join(os.path.realpath(configured), title)
        if resolved not in paths:
            paths.append(resolved)
        return paths

    def _busy_reader(self) -> Callable[[str, str], bool]:
        """A check of whether a sync is waiting on or copying into a title.

        Raises when it cannot tell. This guards changes to the media library,
        so "could not check" has to mean wait.
        """
        queue = getattr(self.coordinator, 'queue_manager', None)
        live = self.store.live_destinations()

        def busy(library: str, title: str) -> bool:
            paths = self._title_paths(library, title)
            if queue is not None:
                for path in paths:
                    taken, _ = queue.check_duplicate_destination(path, None)
                    if taken:
                        return True
            for row in live:
                dest = row.get('dest_path') or ''
                if dest:
                    dest = os.path.normpath(dest)
                    resolved = os.path.realpath(dest)
                    if any(overlaps(path, dest) or overlaps(path, resolved) for path in paths):
                        return True
                elif row.get('media_type') == library and \
                        (row.get('folder_name') or '').casefold() == title.casefold():
                    return True
            return False
        return busy

    def _hold(self, job_id: str, index: int,
              titles: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
        """Keep syncs out of the titles one step touches. Returns what to release."""
        queue = getattr(self.coordinator, 'queue_manager', None)
        if queue is None:
            return []
        held: List[Tuple[str, str]] = []
        for number, (library, title) in enumerate(titles):
            hold_id = f'files_{job_id}_{index}_{number}'
            path = self._title_paths(library, title)[0]
            got, _ = queue.hold_folder(hold_id, path)
            if not got:
                self._release(held)
                raise Refused(f'A sync started using {title} just now.', 409)
            held.append((hold_id, path))
        return held

    def _release(self, held: List[Tuple[str, str]]) -> None:
        queue = getattr(self.coordinator, 'queue_manager', None)
        if queue is None:
            return
        for hold_id, path in held:
            try:
                queue.unregister_transfer(hold_id, path)
            except Exception:  # noqa: BLE001 - a stuck hold is cleared at the next start
                log.exception('Could not release a folder held for the file manager')

    # ------------------------------------------------------------ the plan

    def review(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """What a run would do, step by step. Touches nothing."""
        plan = self._plan(body)
        if not plan['stop'] and self.store.running_job() is not None:
            plan['stop'] = 'Another file manager run is in progress. Wait for it to finish.'
        return {'plan': self._public_plan(plan)}

    @staticmethod
    def _public_plan(plan: Dict[str, Any]) -> Dict[str, Any]:
        public = {key: value for key, value in plan.items() if not key.startswith('_')}
        public['steps'] = [_public(step) for step in plan['steps']]
        return public

    def _plan(self, body: Dict[str, Any]) -> Dict[str, Any]:
        action = body.get('action')
        if action not in ACTIONS:
            raise Refused('That action is not one the file manager knows.', 400)
        library = body.get('library')
        self._root(library)
        plan: Dict[str, Any] = {
            'action': action, 'library': library, 'rehearsal': self.rehearsing,
            'title': '', 'steps': [], 'warnings': [], 'stop': '',
            'confirm': {'typed': None, 'password': action == 'delete'},
        }
        try:
            getattr(self, f'_plan_{action}')(plan, body)
        except BadPath as bad:
            raise Refused(str(bad), 400)
        except OSError as error:
            raise Refused(f'The disk could not be read ({error.strerror or error}). '
                          f'Nothing was changed.', 409)
        self._mark_busy(plan)
        self._title_warnings(plan)

        ready = [step for step in plan['steps'] if step['state'] == READY]
        plan['totals'] = {
            'ready': len(ready),
            'blocked': len(plan['steps']) - len(ready),
            'files': sum(step.get('files') or 0 for step in ready),
            'bytes': sum(step.get('bytes') or 0 for step in ready),
        }
        if action == 'delete' and ready and plan.get('for_good'):
            plan['confirm']['typed'] = (ready[0]['label'] if len(ready) == 1
                                        else f'delete {len(ready)} items')
        plan['seen'] = self._seen(plan)
        return plan

    @staticmethod
    def _seen(plan: Dict[str, Any]) -> str:
        """What a review showed. Sent back with the run, so a run only ever
        does what was on the screen. Not a secret."""
        shown = [plan['action'],
                 sorted(warning['kind'] for warning in plan['warnings']),
                 [[step['key'], step['mode'], step['state'], step.get('files'),
                   step.get('bytes'), step.get('to'), step.get('stay_count') or 0,
                   step.get('kept'),
                   [pair['to'] for pair in step.get('companions') or []]]
                  for step in plan['steps']]]
        text = json.dumps(shown, sort_keys=True, default=str)
        return hashlib.sha256(text.encode('utf-8')).hexdigest()[:20]

    def _items(self, body: Dict[str, Any]) -> List[str]:
        items = body.get('items')
        if not isinstance(items, list) or not items or \
                not all(isinstance(item, str) for item in items):
            raise Refused('Pick at least one file or folder.', 400)
        if len(items) > MAX_ITEMS:
            raise Refused(f'That is more than {MAX_ITEMS} at once. Pick fewer, or pick '
                          f'the folder they are in.', 400)
        unique: List[str] = []
        for item in items:
            if item not in unique:
                unique.append(item)
        return unique

    def _source(self, library: str, text: str, mode: str) -> Dict[str, Any]:
        """One step for a file or folder that is there now, blocked if it must not move."""
        root, parts, full = self._place(library, text)
        step: Dict[str, Any] = {
            'key': f'{library}:{join(parts)}',
            'label': parts[-1] if parts else LABELS[library],
            'kind': 'file', 'mode': mode,
            'from': {'library': library, 'path': join(parts),
                     'text': self._where(library, parts)},
            'to': None, 'files': 0, 'bytes': 0,
            'state': READY, 'why': '', 'notes': [],
            '_src': full, '_dst': None, '_parts': parts, '_library': library,
            '_titles': [(library, parts[0])] if parts else [],
            '_links': 0,
        }
        if not parts:
            return self._block(step, 'The library folder itself cannot be changed here.')
        if not os.path.lexists(full):
            return self._block(step, 'It is not there any more.')
        if os.path.islink(full):
            step['kind'] = 'link'
            return self._block(step, 'This is a link. DragonCP leaves links alone.')
        if os.path.isdir(full):
            step['kind'] = 'folder'
            if os.path.ismount(full):
                return self._block(step, 'This is where a disk is attached. It cannot be '
                                         'changed here.')
        counted = disk.measure(full)
        step.update(files=counted['files'], bytes=counted['bytes'], _links=counted['links'])
        if counted['mounts']:
            return self._block(step, 'Another disk is attached somewhere inside this '
                                     'folder. It cannot be changed here.')
        return step

    @staticmethod
    def _block(step: Dict[str, Any], why: str) -> Dict[str, Any]:
        if step['state'] != BLOCKED:
            step.update(state=BLOCKED, why=why)
        return step

    def _target(self, step: Dict[str, Any], library: str, parts: List[str], full: str) -> None:
        step['to'] = {'library': library, 'path': join(parts),
                      'text': self._where(library, parts)}
        step['_dst'] = full
        title = (library, parts[0])
        if title not in step['_titles']:
            step['_titles'].append(title)

    def _across_disks(self, plan: Dict[str, Any], steps: List[Dict[str, Any]],
                      folder: str) -> None:
        """Mark the steps that leave their disk, and check the copies fit."""
        try:
            there = disk.device(folder)
        except OSError:
            return
        need = 0
        crossing = []
        for step in steps:
            if step['state'] != READY:
                continue
            try:
                if disk.device(step['_src']) == there:
                    continue
            except OSError:
                continue
            if step['_links']:
                self._block(step, 'It has links in it, and it would move to another disk. '
                                  'DragonCP does not copy links.')
                continue
            step['across'] = True
            crossing.append(step)
            need += step['bytes']
        if not crossing:
            return
        try:
            free = shutil.disk_usage(folder).free
        except OSError:
            free = None
        if free is not None and need > free:
            for step in crossing:
                self._block(step, f'Not enough room on that disk: this needs '
                                  f'{size_text(need)} and {size_text(free)} is free.')
            return
        plan['warnings'].append({
            'kind': 'across_disks', 'level': 'note', 'title': 'Goes to another disk',
            'text': f'This goes to another disk ({size_text(need)}). Each file is copied, '
                    f'the copy is read back and checked, and only then is the original '
                    f'removed. It takes as long as the copy takes.'})

    # -- rename

    def _plan_rename(self, plan: Dict[str, Any], body: Dict[str, Any]) -> None:
        library = plan['library']
        item = body.get('item')
        if not isinstance(item, str) or not item:
            raise Refused('Pick one file or folder to rename.', 400)
        step = self._source(library, item, 'rename')
        plan['steps'].append(step)
        name = clean_name(body.get('new_name'))
        parts = step['_parts']
        if not parts:
            plan['title'] = 'Rename'
            return
        old = parts[-1]
        plan['title'] = f'Rename “{old}” to “{name}”'
        new_parts = [*parts[:-1], name]
        full = os.path.join(os.path.dirname(step['_src']), name)
        self._target(step, library, new_parts, full)
        step['key'] = f"{step['key']}>{name}"
        if step['state'] == BLOCKED:
            return
        if name == old:
            plan['stop'] = 'That is already its name.'
            return
        if os.path.lexists(full) and not disk.same_entry(step['_src'], full):
            self._block(step, f'“{name}” is already in this folder.')
            return
        if step['kind'] != 'file' or not is_video(old):
            if step['kind'] == 'file' and is_video(name):
                self._block(step, 'That would name something that is not a video as one.')
            return
        if os.path.splitext(old)[1].lower() != os.path.splitext(name)[1].lower():
            self._block(step, f'Keep the ending “{os.path.splitext(old)[1]}”. Changing it '
                              f'does not change what kind of file this is.')
            return
        folder = os.path.dirname(step['_src'])
        pairs = naming.sidecars(old, name, os.listdir(folder))
        companions = []
        for before, after in pairs:
            source, target = os.path.join(folder, before), os.path.join(folder, after)
            if os.path.islink(source) or os.path.isdir(source):
                continue
            if os.path.lexists(target):
                self._block(step, f'Its companion file “{before}” would become “{after}”, '
                                  f'and that is already in this folder.')
                return
            companions.append({'from': before, 'to': after, '_src': source, '_dst': target})
        if companions:
            step['companions'] = [{'from': c['from'], 'to': c['to']} for c in companions]
            step['_companions'] = [(c['_src'], c['_dst']) for c in companions]
            step['notes'].append(
                f"{_plural(len(companions), 'companion file')} (subtitles, artwork, .nfo) "
                f"{'is' if len(companions) == 1 else 'are'} renamed with it.")

    # -- new folder

    def _plan_mkdir(self, plan: Dict[str, Any], body: Dict[str, Any]) -> None:
        library = plan['library']
        root, parts, parent = self._place(library, body.get('path') or '')
        name = clean_name(body.get('new_name'))
        plan['title'] = f'New folder “{name}”'
        new_parts = [*parts, name]
        # Re-read through `_place`, so a link on the way to it is refused.
        _, _, full = self._place(library, join(new_parts))
        step: Dict[str, Any] = {
            'key': f'{library}:{join(new_parts)}', 'label': name, 'kind': 'folder',
            'mode': 'create', 'from': None, 'to': None, 'files': 0, 'bytes': 0,
            'state': READY, 'why': '', 'notes': [],
            '_src': None, '_dst': None, '_parts': new_parts, '_library': library,
            '_titles': [], '_links': 0,
        }
        self._target(step, library, new_parts, full)
        plan['steps'].append(step)
        if os.path.islink(parent) or not os.path.isdir(parent):
            self._block(step, 'The folder it would go in is not there any more.')
        elif os.path.lexists(full):
            self._block(step, f'“{name}” is already in this folder.')

    # -- move

    def _destination(self, body: Dict[str, Any]) -> Tuple[str, List[str], str]:
        library = body.get('to_library')
        _, parts, full = self._place(library, body.get('to_path') or '')
        return library, parts, full

    @staticmethod
    def _not_a_folder(full: str, use: str) -> str:
        """Why `full` cannot be a destination, or '' when it can."""
        if os.path.islink(full):
            return f'The folder to {use} is a link. DragonCP leaves links alone.'
        if not os.path.isdir(full):
            return f'The folder to {use} is not there any more.'
        return ''

    def _plan_move(self, plan: Dict[str, Any], body: Dict[str, Any]) -> None:
        self._plan_into(plan, body, copying=False)

    def _plan_copy(self, plan: Dict[str, Any], body: Dict[str, Any]) -> None:
        self._plan_into(plan, body, copying=True)

    def _plan_into(self, plan: Dict[str, Any], body: Dict[str, Any], copying: bool) -> None:
        """Move or copy the picked files and folders into one folder."""
        library = plan['library']
        items = self._items(body)
        to_library, to_parts, to_full = self._destination(body)
        there = self._where(to_library, to_parts)
        verb = 'Copy' if copying else 'Move'
        plan['title'] = f"{verb} {_plural(len(items), 'item')} to {there}"
        plan['stop'] = self._not_a_folder(to_full, 'copy into' if copying else 'move into')
        taken = set()
        for item in items:
            step = self._source(library, item, 'duplicate' if copying else 'rename')
            plan['steps'].append(step)
            if not step['_parts']:
                continue
            name = step['_parts'][-1]
            self._target(step, to_library, [*to_parts, name], os.path.join(to_full, name))
            if step['state'] == BLOCKED or plan['stop']:
                continue
            if step['kind'] == 'folder' and inside(to_full, step['_src']):
                self._block(step, f"A folder cannot be {'copied' if copying else 'moved'} "
                                  f"into itself.")
            elif os.path.dirname(step['_src']) == to_full:
                self._block(step, 'There is already one with this name in that folder.'
                            if copying else 'It is already in that folder.')
            elif os.path.lexists(step['_dst']) or name in taken:
                self._block(step, f'“{name}” is already in {there}. '
                            + ('Nothing is written over.' if copying
                               else 'To put two folders together, use Merge.'))
            elif copying and step['_links']:
                self._block(step, 'It has links in it. DragonCP does not copy links.')
            taken.add(name)
        if plan['stop']:
            return
        if copying:
            self._room_for_copies(plan, to_full)
        else:
            self._across_disks(plan, plan['steps'], to_full)

    def _room_for_copies(self, plan: Dict[str, Any], folder: str) -> None:
        """Block the copies when the disk they go to cannot hold them."""
        ready = [step for step in plan['steps'] if step['state'] == READY]
        need = sum(step['bytes'] for step in ready)
        try:
            free = shutil.disk_usage(folder).free
        except OSError:
            return
        if need > free:
            for step in ready:
                self._block(step, f'Not enough room on that disk: this needs '
                                  f'{size_text(need)} and {size_text(free)} is free.')
            return
        if ready:
            plan['warnings'].append({
                'kind': 'copy_takes_space', 'level': 'note', 'title': 'Uses more space',
                'text': f'A copy uses {size_text(need)} more on the disk. Each file is '
                        f'copied and the copy is read back and checked. The original '
                        f'stays where it is.'})

    # -- merge

    def _plan_merge(self, plan: Dict[str, Any], body: Dict[str, Any]) -> None:
        library = plan['library']
        items = self._items(body)
        to_library, to_parts, to_full = self._destination(body)
        if not to_parts:
            raise Refused('Pick the folder to merge into. A whole library cannot be the '
                          'target.', 400)
        there = self._where(to_library, to_parts)
        names = ', '.join(f'“{split(item)[-1]}”' for item in items[:3] if split(item))
        plan['title'] = f"Merge {names}{' and more' if len(items) > 3 else ''} into {there}"
        plan['stop'] = self._not_a_folder(to_full, 'merge into')
        claimed: set = set()
        for item in items:
            step = self._source(library, item, 'merge')
            plan['steps'].append(step)
            if not step['_parts']:
                continue
            self._target(step, to_library, to_parts, to_full)
            if step['state'] == BLOCKED or plan['stop']:
                continue
            if step['kind'] != 'folder':
                self._block(step, 'Only folders can be merged. To put a file in a folder, '
                                  'use Move.')
            elif step['_src'] == to_full:
                self._block(step, 'This is the folder being merged into.')
            elif inside(to_full, step['_src']):
                self._block(step, 'The folder to merge into is inside this one.')
            else:
                self._merge_files(step, to_full, claimed)
        if not plan['stop']:
            self._across_disks(plan, plan['steps'], to_full)
        if any(step.get('stay_count') for step in plan['steps']):
            plan['warnings'].append({
                'kind': 'merge_stays', 'level': 'warn',
                'title': 'Some files stay behind',
                'text': 'Some files have the same name in both folders. Those stay where '
                        'they are, and so does the folder holding them. Nothing is '
                        'written over.'})

    def _merge_files(self, step: Dict[str, Any], target: str, claimed: set) -> None:
        """Which files of one folder can move into the target, and which stay."""
        source = step['_src']
        moves: List[Tuple[str, str]] = []
        stays: List[Dict[str, Any]] = []
        moved_bytes = 0
        for rel in disk.files_under(source):
            src = os.path.join(source, rel)
            dst = os.path.join(target, rel)
            size = 0 if os.path.islink(src) else os.lstat(src).st_size
            if os.path.lexists(dst) or dst in claimed or self._way_blocked(target, rel):
                same = False
                try:
                    same = os.path.isfile(dst) and not os.path.islink(dst) and \
                        os.lstat(dst).st_size == size
                except OSError:
                    pass
                stays.append({'path': rel.replace(os.sep, '/'), 'same_size': same})
                continue
            claimed.add(dst)
            moves.append((src, dst))
            moved_bytes += size
        step['_moves'] = moves
        step.update(files=len(moves), bytes=moved_bytes, stay_count=len(stays),
                    stays=stays[:MAX_LISTED], removes_folder=not stays)
        if not moves:
            self._block(step, 'Every file in it is already in the target under the same '
                              'name. Nothing would move.')
            return
        if stays:
            step['notes'].append(
                f"{_plural(len(stays), 'file')} with a name already taken "
                f"{'stays' if len(stays) == 1 else 'stay'} here.")
        else:
            step['notes'].append('The folder is empty afterwards and is removed.')

    @staticmethod
    def _way_blocked(target: str, rel: str) -> bool:
        """Whether a file, not a folder, sits where one of the folders must go."""
        here = target
        for name in rel.split(os.sep)[:-1]:
            here = os.path.join(here, name)
            if os.path.lexists(here) and (os.path.islink(here) or not os.path.isdir(here)):
                return True
        return False

    # -- delete

    def _plan_delete(self, plan: Dict[str, Any], body: Dict[str, Any]) -> None:
        library = plan['library']
        items = self._items(body)
        for_good = body.get('for_good') is True
        chosen = []
        for item in items:
            parts = split(item)
            if any(parts[:len(other)] == other and parts != other for other in chosen):
                continue
            chosen = [other for other in chosen
                      if not (other[:len(parts)] == parts and other != parts)]
            chosen.append(parts)
        keeping = self._backups_state()
        plan['for_good'] = for_good
        plan['backups'] = {key: keeping[key] for key in ('ready', 'why', 'keep')}
        for parts in chosen:
            step = self._source(library, join(parts), 'delete')
            plan['steps'].append(step)
            # What a move to another disk left half-made is not worth keeping.
            leftover = bool(parts) and parts[-1].endswith(MOVING_SUFFIX)
            step['_leftover'] = leftover
            if for_good or leftover or step['state'] == BLOCKED:
                if leftover and not for_good:
                    step['notes'].append('A half-made copy from a move that was cut short. '
                                         'It is removed, not kept.')
                continue
            step['mode'] = 'backup'
            if not keeping['ready']:
                self._block(step, keeping['why'])
                continue
            self._plan_keep(step, library, keeping)
        first = plan['steps'][0]['label'] if plan['steps'] else ''
        plan['title'] = (f'Delete “{first}”' if len(chosen) == 1
                         else f"Delete {_plural(len(chosen), 'item')}")
        if for_good:
            plan['title'] += ' for good'
            plan['warnings'].append({
                'kind': 'delete_for_good', 'level': 'warn', 'title': 'Removed for good',
                'text': 'This removes the files from the media server for good. They do '
                        'not go to Backups and cannot be brought back from here.'})
            return
        kept = [step for step in plan['steps']
                if step['state'] == READY and step['mode'] == 'backup']
        if not kept:
            return
        plan['warnings'].append({
            'kind': 'to_backups', 'level': 'note', 'title': 'Goes to Backups',
            'text': 'The files leave the library and are kept in Backups. Videos, with '
                    'their subtitles, can be put back from the Backups page, one episode '
                    'or film at a time.'})
        aside = sum(step['kept']['aside'] for step in kept)
        if aside:
            plan['warnings'].append({
                'kind': 'backups_aside', 'level': 'note',
                'title': 'Some files are kept with the title, not with an episode',
                'text': f"{_plural(aside, 'file')} that belong to no single episode or "
                        f"film (artwork, .nfo, anything not named like an episode) "
                        f"{'is' if aside == 1 else 'are'} kept too. Put "
                        f"{'it' if aside == 1 else 'them'} back from the title's kept "
                        f"versions in Explore. A file that matches no title at all can "
                        f"only be taken from the Backups folder by hand."})
        if keeping['keep']:
            plan['warnings'].append({
                'kind': 'backups_keep', 'level': 'note', 'title': 'How long Backups keeps it',
                'text': f"Backups keeps the newest {_plural(keeping['keep'], 'version')} of "
                        f"each episode or film. This copy is removed from Backups only when "
                        f"that many newer versions of the same one have arrived."})
        if any(step.get('across') for step in kept):
            plan['warnings'].append({
                'kind': 'across_disks', 'level': 'note', 'title': 'Backups is on another disk',
                'text': 'Each file is copied to the Backups disk, the copy is read back '
                        'and checked, and only then is it removed from the library.'})

    def _backups_state(self) -> Dict[str, Any]:
        """Whether a delete can be kept in Backups, and the rule Backups keeps by."""
        state: Dict[str, Any] = {'ready': False, 'keep': 0, 'staging': '', 'why':
                                 'Backups has no folder set, so there is nowhere to keep '
                                 'this. Set a Backups folder, or choose Delete for good.'}
        backups = self.backups
        if backups is None:
            return state
        try:
            if not backups.is_configured():
                return state
            # Looked at, not made: a review changes nothing on the disk.
            folder = backups.layout.base_or_none() or ''
            if not folder:
                return state
            while folder and not os.path.isdir(folder):
                parent = os.path.dirname(folder)
                folder = '' if parent == folder else parent
            if not folder:
                return state
            if not os.access(folder, os.W_OK):
                state['why'] = ('The Backups folder cannot be written to right now, so '
                                'nothing can be kept. Fix that, or choose Delete for good.')
                return state
            state.update(ready=True, why='', staging=folder)
            rule = backups.auto_delete_rule()
            if rule.get('enabled'):
                state['keep'] = int(rule.get('keep') or 0)
        except Exception as error:  # noqa: BLE001 - cannot tell, so do not promise
            log.exception('Could not check the Backups folder')
            state['why'] = (f'The Backups folder could not be checked ({error}). Nothing '
                            f'can be kept until it can.')
        return state

    def _plan_keep(self, step: Dict[str, Any], library: str, keeping: Dict[str, Any]) -> None:
        """Count what of one step can be put back later, and check the room."""
        from services.backups.identity import identify, library_for_media_type
        shelf = library_for_media_type(library)
        src, parts = step['_src'], step['_parts']
        restorable = aside = links = 0
        for rel in disk.files_under(src):
            full = os.path.join(src, rel) if rel else src
            if os.path.islink(full):
                links += 1
                continue
            inside = join([*parts, *rel.split(os.sep)]) if rel else join(parts)
            if shelf and identify(shelf, inside) is not None:
                restorable += 1
            else:
                aside += 1
        step['kept'] = {'restorable': restorable, 'aside': aside, 'links': links}
        if restorable + aside == 0:
            # Only empty folders or links: there is nothing to keep.
            step['mode'] = 'delete'
            step['notes'].append('Nothing in it to keep. It is removed.')
            return
        if links:
            step['notes'].append(f"{_plural(links, 'link')} in it "
                                 f"{'is' if links == 1 else 'are'} removed, not kept.")
        try:
            if disk.device(keeping['staging']) == disk.device(src):
                return
            step['across'] = True
            free = shutil.disk_usage(keeping['staging']).free
        except OSError:
            return
        if step['bytes'] > free:
            self._block(step, f"Not enough room on the Backups disk: this needs "
                              f"{size_text(step['bytes'])} and {size_text(free)} is free.")

    # -- checks that apply to every action

    def _mark_busy(self, plan: Dict[str, Any]) -> None:
        if plan['stop']:
            return
        try:
            busy = self._busy_reader()
        except Exception as error:  # noqa: BLE001 - cannot tell, so refuse
            log.exception('Could not read which titles a sync is using')
            plan['stop'] = (f'Could not check whether a sync is running ({error}). The file '
                            f'manager only changes a title that is known to be idle.')
            return
        for step in plan['steps']:
            if step['state'] != READY:
                continue
            for library, title in step['_titles']:
                if busy(library, title):
                    self._block(step, f'A sync is waiting on or copying into “{title}” '
                                      f'right now. Try again when it has finished.')
                    break

    def _title_warnings(self, plan: Dict[str, Any]) -> None:
        """Say, where it can be seen, what later syncs do with what was changed.

        DragonCP allows a rename, move or delete of something the remote
        server still has. What it must not do is let that pass quietly: each
        of these is a way a later sync copies the files here a second time.
        """
        action = plan['action']
        ready = [step for step in plan['steps'] if step['state'] == READY]
        if not ready or action in ('mkdir', 'copy'):
            return
        seen = self._remote_view(plan['library'])
        warnings: Dict[str, Dict[str, str]] = {}

        def warn(kind: str, level: str, title: str, text: str) -> None:
            warnings.setdefault(kind, {'kind': kind, 'level': level, 'title': title,
                                       'text': text})

        def there(title: str) -> Optional[bool]:
            """On the remote server at the last look: yes, no, or not known."""
            if seen is None:
                return None
            if title in seen['titles']:
                return True
            # Not seen there. Only a recent look is trusted to mean "gone".
            return False if seen['fresh'] else None

        def still(title: str) -> str:
            if there(title):
                return (f"“{title}” is on the remote server "
                        f"(last looked {seen['when']}).")
            return f"“{title}” may still be on the remote server."

        for step in ready:
            title = step['_parts'][0]
            is_title = len(step['_parts']) == 1 and step['kind'] == 'folder'
            if there(title) is False:
                # The last look at the remote server did not find it there, so
                # no sync has anything to copy again.
                continue
            if action == 'delete':
                if not step['files'] or step.get('_leftover'):
                    # An empty folder, or a half-made copy: no sync brings it.
                    continue
                warn('sync_brings_back', 'warn', 'A sync can bring it back',
                     f"{still(title)} This only removes it from the media server. "
                     f"The next sync of it copies it here again.")
                continue
            to = step.get('to') or {}
            to_parts = split(to.get('path') or '')
            if not is_title:
                if step['kind'] == 'folder' and action == 'rename' and len(step['_parts']) == 2:
                    warn('season_renamed', 'note', 'Syncs find a season by its number',
                         'Automatic syncs and Explore keep using this folder as long as '
                         'its new name still has the season number in it. If it does '
                         'not, the next sync makes a second folder for the season.')
                elif step['files'] and (step['kind'] == 'folder' or is_video(step['label'])):
                    warn('sync_copies_again', 'warn', 'The next sync may copy it again',
                         f"{still(title)} A sync matches files by name and by the folder "
                         f"they are in. If the remote server still has this under the old "
                         f"name or in the old place, the next sync of that season "
                         f"downloads it again there. A renamed copy of the same episode "
                         f"is then moved to Backups.")
                continue

            row = self._title_row(step['_library'], title)
            service = (row or {}).get('source')
            service = service.capitalize() if service in ('sonarr', 'radarr') else ''
            new_name = to_parts[0] if to_parts else title
            crossing = to.get('library') not in (None, step['_library'])
            if crossing and service:
                warn('library_changed', 'warn',
                     f'{service} still files it under {LABELS[step["_library"]]}',
                     f"{service} lists “{title}” under {LABELS[step['_library']]}. Its "
                     f"next automatic sync makes a new “{title}” folder there and copies "
                     f"everything again. If the title should live in "
                     f"{LABELS[to['library']]}, change it in {service} first.")
            elif service and len(to_parts) == 1:
                warn('title_followed', 'note', 'Automatic syncs follow it',
                     f'DragonCP knows this title by its {service} id, so syncs that '
                     f'{service} starts go to the new name.')
            else:
                warn('title_unknown', 'warn', 'Syncs find this title by name only',
                     'DragonCP has no Sonarr or Radarr id for this title. A new name that '
                     'differs by more than capitals, punctuation or a year gets a new '
                     'folder and a full copy on the next sync.')
            if new_name != title or crossing or len(to_parts) != 1:
                warn('remote_name', 'warn', 'Explore still goes by the old name',
                     f"{still(title)} Explore's Remote view pairs titles by folder name "
                     f"and library, so it will show “{title}” as missing here. A sync "
                     f"started from there makes a new “{title}” folder and copies "
                     f"everything again.")
                warn('old_name_kept', 'note', 'Also still by the old name',
                     'Backups made before this restore into a folder with the old name. '
                     'Rename notices from Sonarr for this title will not find the files.')

        plan['warnings'].extend(warnings.values())

    def _remote_view(self, library: str) -> Optional[Dict[str, Any]]:
        """The titles the remote server held when Explore last read it.

        From Explore's saved comparison. Never a reason to log in over SSH: no
        saved comparison, or one that failed, is simply "not known".
        """
        if self.snapshots is None:
            return None
        try:
            saved = self.snapshots.get_snapshot(library, 'library')
            if not saved or not saved.get('remote_ok'):
                return None
            titles = set()
            for series in (saved.get('payload') or {}).get('series') or []:
                counts = series.get('counts') or {}
                if series.get('status') != 'NO_INFO' and counts.get('remote_total', 1):
                    titles.add(series.get('name'))
            looked = timeutil.epoch(saved.get('checked_at'))
            age = time.time() - looked if looked else None
            return {'titles': titles,
                    'when': timeutil.ago(saved.get('checked_at')) or 'some time ago',
                    'fresh': age is not None and age < _REMOTE_VIEW_FRESH}
        except Exception:  # noqa: BLE001 - a missing answer is "not known"
            log.exception('Could not read what Explore last saw on the remote server')
            return None

    def _title_row(self, library: str, folder: str) -> Optional[Dict[str, Any]]:
        if self.media_titles is None:
            return None
        try:
            return self.media_titles.get_by_folder(folder, library)
        except Exception:  # noqa: BLE001 - a missing answer is "not known"
            log.exception('Could not look up a title folder')
            return None

    # ---------------------------------------------------------------- the run

    def job(self, job_id: str) -> Optional[Dict[str, Any]]:
        return self.store.get_job(job_id)

    def latest_job(self) -> Optional[Dict[str, Any]]:
        return self.store.latest_job()

    def stop(self, job_id: str) -> Dict[str, Any]:
        """Ask the running run to stop after the file it is on."""
        job = self.store.get_job(job_id)
        if job is None:
            raise Refused('No such run', 404)
        if job['status'] == RUNNING:
            self._stop.set()
        return {'job': job}

    def start(self, body: Dict[str, Any], seen: Any = None, typed: Any = None) -> Dict[str, Any]:
        """Begin the run an admin reviewed. Returns the run.

        The plan is built again from the disk as it is now. `seen` is what the
        review returned; if the two differ the run is refused, so a run never
        does anything that was not on the screen.
        """
        with self._lock:
            if self.store.running_job() is not None:
                raise Refused('Another file manager run is in progress. Wait for it to '
                              'finish.', 409)
            if self.uploads.active:
                raise Refused('A file is being uploaded. Wait for it to finish.', 409)
            plan = self._plan(body)
            if plan['stop']:
                raise Refused(plan['stop'], 409)
            ready = [step for step in plan['steps'] if step['state'] == READY]
            if not ready:
                raise Refused('Nothing here can be done right now. '
                              + (plan['steps'][0]['why'] if plan['steps'] else ''), 409)
            if not isinstance(seen, str) or seen != plan['seen']:
                raise Refused('This is not as it was reviewed: something changed on the '
                              'disk or a sync started. Review it again. Nothing was '
                              'changed.', 409, code='REVIEW_CHANGED')
            wanted = plan['confirm']['typed']
            if wanted and not _same_text(typed, wanted):
                raise Refused(f'Type “{wanted}” to confirm.', 400, code='CONFIRM_NEEDED')

            actor = current_actor()
            job = {
                'job_id': uuid.uuid4().hex,
                'action': plan['action'],
                'status': RUNNING,
                'rehearsal': plan['rehearsal'],
                'actor_name': actor.name,
                'actor_account_id': actor.account_id,
                'created_at': self.clock(),
                'finished_at': None,
                'title': plan['title'],
                'message': '',
                'progress': {},
                'steps': [dict(_public(step),
                               status='waiting' if step['state'] == READY else 'skipped',
                               message='' if step['state'] == READY else step['why'])
                          for step in plan['steps']],
            }
            self._stop.clear()
            self.store.create_job(job)
            self._thread = threading.Thread(target=carry(self._run, job=job['job_id']),
                                            args=(job, plan, actor),
                                            name='file-manager', daemon=True)
            self._thread.start()
        return job

    def wait(self, timeout: float = 30.0) -> None:
        """Block until the run in progress is over. For tests and shutdown."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _save(self, job: Dict[str, Any]) -> None:
        try:
            self.store.save_job(job)
        except Exception:  # noqa: BLE001
            log.exception('Could not save the file manager run')
        self._emit('local_files_job', job)

    def _progress(self, job: Dict[str, Any], count: int) -> None:
        """Count bytes copied to another disk; push it at most once a second."""
        progress = job['progress']
        progress['copied_bytes'] = progress.get('copied_bytes', 0) + count
        now = time.monotonic()
        if now - self._emitted_at >= 1.0:
            self._emitted_at = now
            self._emit('local_files_job', job)

    def _run(self, job: Dict[str, Any], plan: Dict[str, Any], actor) -> None:
        try:
            with acting_as(actor):
                job['progress'] = {
                    'copy_bytes': sum(step['bytes'] for step in plan['steps']
                                      if step['state'] == READY and
                                      (step.get('across') or step['mode'] == 'duplicate')),
                    'copied_bytes': 0}
                for item in job['steps']:
                    if item['status'] == 'skipped':
                        # The plan left it out: a step like any other, or the sum
                        # at the end counts more steps than were written down.
                        self._say_step(job, item)
                for index, (step, item) in enumerate(zip(plan['steps'], job['steps'])):
                    if item['status'] != 'waiting':
                        continue
                    if self._stop.is_set():
                        item.update(status='skipped',
                                    message='Stopped before this was reached. Nothing was '
                                            'changed.')
                        self._say_step(job, item)
                        continue
                    item['status'] = 'running'
                    self._save(job)
                    self._run_step(job, index, step, item, actor)
                    self._save(job)
                self._finish(job, plan)
        except Exception:  # noqa: BLE001 - the run must still close
            log.exception('The file manager run stopped on an error')
        finally:
            # Every delete of this run was one Backup Engine run: close it.
            keeping = self._keeps.pop(job['job_id'], None)
            if keeping is not None:
                try:
                    keeping.close()
                except Exception:  # noqa: BLE001 - the files are kept either way
                    log.exception('Could not close the Backup Engine run of a delete')
            if job['status'] == RUNNING:
                job.update(status=DONE, finished_at=self.clock())
                self._save(job)

    def _run_step(self, job: Dict[str, Any], index: int, step: Dict[str, Any],
                  item: Dict[str, Any], actor) -> None:
        held: List[Tuple[str, str]] = []
        try:
            if job['rehearsal']:
                item.update(status='done', message='Test mode: nothing was changed.')
                return
            held = self._hold(job['job_id'], index, step['_titles'])
            done = getattr(self, f"_do_{step['mode']}")(job, step, item)
            item.update(status='done', message=done or '')
        except disk.Stopped:
            item.update(status='skipped',
                        message='Stopped. The original is where it was; the half-made '
                                'copy was cleared away.')
        except Refused as refused:
            item.update(status='skipped', message=f'{refused.message} Nothing was changed.')
        except FileExistsError as error:
            item.update(status='failed',
                        message=f"Something appeared under that name first "
                                f"({os.path.basename(str(error.filename or ''))}). Nothing "
                                f"was written over.")
        except Exception as error:  # noqa: BLE001 - one step never stops the run
            log.exception('File manager step failed: %s', item.get('key'))
            reason = getattr(error, 'strerror', None) or str(error)
            item.update(status='failed',
                        message=f'Stopped by an error ({reason}). Check this one by hand: '
                                f'it may be partly done.')
            record_failure(f"files.{job['action']}",
                           f"Could not finish a file manager step on {item['label']}",
                           target_type='local_files', target_id=item['key'],
                           target_label=item['label'], detail={'error': reason})
        finally:
            self._release(held)
            self._say_step(job, item)

    @staticmethod
    def _say_step(job: Dict[str, Any], item: Dict[str, Any]) -> None:
        job_step(log, 'files.step', f"{job['action']}: {item['label']}", item['status'],
                 item.get('message') or '', rehearsal=job['rehearsal'], action=job['action'],
                 source=(item.get('from') or {}).get('text'),
                 target=(item.get('to') or {}).get('text'), files=item.get('files'),
                 bytes=item.get('bytes'))

    # -- what each kind of step does

    def _moved(self, step: Dict[str, Any], pairs: List[Tuple[str, str]], word: str) -> None:
        """Tell file history that these video files are now somewhere else."""
        from services.media_files import recorder
        writer = recorder()
        if writer is None:
            return
        actor = current_actor()
        for old, new in pairs:
            if is_video(new) or is_video(old):
                try:
                    writer.renamed(old, new, actor=actor,
                                   summary=f'{word} in the file manager')
                except Exception:  # noqa: BLE001 - history never fails the move
                    log.exception('Could not record a file manager move in file history')

    def _relocate(self, job: Dict[str, Any], src: str, dst: str) -> List[Tuple[str, str]]:
        """Move one file or folder, and return every file's old and new path."""
        inner = disk.files_under(src)
        disk.move(src, dst, lambda count: self._progress(job, count), self._stop.is_set)
        return [(os.path.join(src, rel) if rel else src, os.path.join(dst, rel) if rel else dst)
                for rel in inner]

    def _do_rename(self, job: Dict[str, Any], step: Dict[str, Any], item: Dict[str, Any]) -> str:
        src, dst = step['_src'], step['_dst']
        word = 'Renamed' if os.path.dirname(src) == os.path.dirname(dst) else 'Moved'
        pairs = self._relocate(job, src, dst)
        for before, after in step.get('_companions') or []:
            try:
                disk.rename_noreplace(before, after)
            except OSError as error:
                item.setdefault('notes', []).append(
                    f'A companion file kept its old name '
                    f'({os.path.basename(before)}: {error.strerror or error}).')
        # The title table first when the folder is still a title folder, so each
        # file's row is filed under the title it already had. A folder that went
        # down inside another title is forgotten only once its files have left it.
        still_a_title = bool(step['to']) and len(split(step['to']['path'])) == 1
        if still_a_title:
            self._title_moved(step)
        self._moved(step, pairs, word)
        if not still_a_title:
            self._title_moved(step)
        return ''

    def _do_duplicate(self, job: Dict[str, Any], step: Dict[str, Any],
                      item: Dict[str, Any]) -> str:
        """Copy one file or folder into another folder. The original stays."""
        from services.media_files import recorder
        src, dst = step['_src'], step['_dst']
        inner = disk.files_under(src)
        disk.copy_to(src, dst, lambda count: self._progress(job, count), self._stop.is_set)
        writer = recorder()
        if writer is not None:
            actor = current_actor()
            for rel in inner:
                new = os.path.join(dst, rel) if rel else dst
                if is_video(new):
                    try:
                        writer.arrived(new, actor=actor, via='file_manager',
                                       summary='Copied in the file manager')
                    except Exception:  # noqa: BLE001 - history never fails the copy
                        log.exception('Could not record a file manager copy in file history')
        return ''

    def _do_create(self, job: Dict[str, Any], step: Dict[str, Any], item: Dict[str, Any]) -> str:
        os.mkdir(step['_dst'])
        return ''

    def _do_merge(self, job: Dict[str, Any], step: Dict[str, Any], item: Dict[str, Any]) -> str:
        moved: List[Tuple[str, str]] = []
        stayed = 0
        failed: List[str] = []
        for src, dst in step['_moves']:
            if self._stop.is_set():
                break
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                disk.move(src, dst, lambda count: self._progress(job, count),
                          self._stop.is_set)
                moved.append((src, dst))
            except FileExistsError:
                stayed += 1
            except disk.Stopped:
                break
            except OSError as error:
                failed.append(f'{os.path.basename(src)}: {error.strerror or error}')
        gone = disk.prune_empty(step['_src'])
        self._moved(step, moved, 'Merged into another folder')
        if gone:
            self._title_merged(step)
        item['files'] = len(moved)
        item['removed_folder'] = gone
        left = len(step['_moves']) - len(moved)
        if failed:
            raise OSError(f"{_plural(len(moved), 'file')} moved, {len(failed)} could not "
                          f"({failed[0]})")
        words = f"{_plural(len(moved), 'file')} moved."
        if left or step.get('stay_count'):
            words += (f" {_plural(left + (step.get('stay_count') or 0), 'file')} stayed, so "
                      f"the folder is still there.")
        elif gone:
            words += ' The empty folder was removed.'
        return words

    def _do_backup(self, job: Dict[str, Any], step: Dict[str, Any], item: Dict[str, Any]) -> str:
        """Delete by moving into Backups, where it can be put back.

        The Backup Engine does the move: each file goes straight into the kept
        version it belongs to (a rename on the same disk, a checked copy to
        another one). A file it could not keep is still where it was. All the
        deletes of one file manager run are one Backup Engine run.
        """
        from services.media_files import recorder
        engine = self.backups
        if engine is None or not engine.is_configured():
            raise Refused('Backups has no folder set any more.', 409)
        src = step['_src']
        paths: List[str] = []
        links: List[str] = []
        for rel in disk.files_under(src):
            here = os.path.join(src, rel) if rel else src
            (links if os.path.islink(here) else paths).append(here)

        keeping = self._keeps.get(job['job_id'])
        if keeping is None:
            from services.backup_engine import stages as backup_stages
            keeping = engine.keeping(
                backup_stages.FILE_DELETE, label=f"Deleted in the file manager: {step['label']}",
                source_ref=job['job_id'],
                summary=f"“{step['label']}” was deleted in Explore; the files are kept "
                        f"and restorable")
            self._keeps[job['job_id']] = keeping
        filed = keeping.keep(paths, self._stop.is_set)
        kept = filed.get('kept') or {}
        gone = [here for here in paths if os.path.normpath(here) in kept]
        stayed = [here for here in paths if os.path.normpath(here) not in kept]
        if not gone and stayed and self._stop.is_set():
            raise disk.Stopped()
        if filed.get('rehearsed'):
            raise Refused('Test mode: nothing was moved.', 409)

        if not stayed:
            for link in links:
                try:
                    os.unlink(link)
                except OSError:
                    pass
        if os.path.isdir(src):
            disk.prune_empty(src)

        writer = recorder()
        if writer is not None:
            actor = current_actor()
            for here in gone:
                if not is_video(here):
                    continue
                try:
                    writer.removed(
                        here, actor=actor, summary='Deleted in Explore, kept in Backups',
                        links={'backup_capture_id': kept.get(os.path.normpath(here))})
                except Exception:  # noqa: BLE001 - history never fails the delete
                    log.exception('Could not record a file manager delete in file history')
        if not os.path.lexists(src):
            self._title_gone(step)
        kinds = filed.get('kinds') or {}
        item['kept'] = {'restorable': kinds.get('slot', 0),
                        'aside': kinds.get('extras', 0) + kinds.get('unsorted', 0)}
        if filed.get('run_id'):
            item['backup_run_id'] = filed['run_id']
        if stayed:
            # Not a finished delete: say so, the way a move that left files does.
            why = (filed.get('failed') or {}).get(os.path.normpath(stayed[0])) or 'not kept'
            raise OSError(f"{_plural(len(gone), 'file')} kept in Backups, "
                          f"{_plural(len(stayed), 'file')} could not be kept there and "
                          f"{'is' if len(stayed) == 1 else 'are'} still where "
                          f"{'it was' if len(stayed) == 1 else 'they were'}: {why}")
        return f"{_plural(len(gone), 'file')} kept in Backups."

    def _title_gone(self, step: Dict[str, Any]) -> None:
        """A title folder is no longer on the disk: the title table lets go of it."""
        if len(step['_parts']) != 1 or step['kind'] != 'folder' or not self.media_titles:
            return
        row = self._title_row(step['_library'], step['_parts'][0])
        if row is None:
            return
        try:
            self.media_titles.forget_folder(row['id'])
        except Exception:  # noqa: BLE001
            log.exception('Could not clear the folder of a deleted title')

    def _do_delete(self, job: Dict[str, Any], step: Dict[str, Any], item: Dict[str, Any]) -> str:
        from services.media_files import recorder
        src = step['_src']
        videos = [os.path.join(src, rel) if rel else src
                  for rel in disk.files_under(src) if is_video(rel or src)]
        disk.remove(src)
        writer = recorder()
        if writer is not None:
            actor = current_actor()
            for path in videos:
                try:
                    writer.removed(path, actor=actor, summary='Deleted in the file manager')
                except Exception:  # noqa: BLE001 - history never fails the delete
                    log.exception('Could not record a file manager delete in file history')
        self._title_gone(step)
        return ''

    # -- the title table follows a title folder

    def _title_moved(self, step: Dict[str, Any]) -> None:
        """A title folder has a new name or library: point its title at it."""
        if self.media_titles is None or step['kind'] != 'folder' or len(step['_parts']) != 1:
            return
        to_parts = split(step['to']['path'])
        row = self._title_row(step['_library'], step['_parts'][0])
        if row is None:
            return
        try:
            if len(to_parts) == 1:
                self.media_titles.set_folder(row['id'], step['to']['library'], to_parts[0])
            else:
                # Moved down inside another title: it is no longer a title folder.
                self.media_titles.forget_folder(row['id'])
        except Exception:  # noqa: BLE001 - the next title scan sets it right
            log.exception('Could not update the title table after a file manager move')

    def _title_merged(self, step: Dict[str, Any]) -> None:
        """A title folder was emptied into another: its title lives there now."""
        if self.media_titles is None or len(step['_parts']) != 1:
            return
        row = self._title_row(step['_library'], step['_parts'][0])
        if row is None:
            return
        to_parts = split(step['to']['path'])
        try:
            if len(to_parts) != 1 or not self.media_titles.set_folder(
                    row['id'], step['to']['library'], to_parts[0]):
                self.media_titles.forget_folder(row['id'])
        except Exception:  # noqa: BLE001
            log.exception('Could not update the title table after a file manager merge')

    # -- closing a run

    def _finish(self, job: Dict[str, Any], plan: Dict[str, Any]) -> None:
        steps = job['steps']
        done = [step for step in steps if step['status'] == 'done']
        failed = [step for step in steps if step['status'] == 'failed']
        skipped = [step for step in steps if step['status'] == 'skipped']
        action = job['action']
        job['status'] = DONE
        job['finished_at'] = self.clock()
        job['progress'] = {}

        if job['rehearsal']:
            job['message'] = (f"Test mode: nothing was changed. "
                              f"{_plural(len(done), 'step')} would have run.")
        elif not done:
            # A step that stopped on an error may have moved some of its files.
            job['message'] = ('Nothing was changed.' if not failed else
                              f"{_plural(len(failed), 'step')} stopped on an error and "
                              f"may be partly done.")
        else:
            job['message'] = self._done_words(action, done)
            others = len(failed) + len(skipped)
            if others:
                job['message'] += f" {_plural(others, 'step')} did not run."
        self._save(job)
        job_ended(log, 'files.finished', f"File manager: {plan['title']}", done=len(done),
                  failed=len(failed), skipped=len(skipped), why=job['message'],
                  rehearsal=job['rehearsal'], action=action,
                  files=sum(step.get('files') or 0 for step in done),
                  bytes=sum(step.get('bytes') or 0 for step in done))
        if done and not job['rehearsal'] and (action in ('delete', 'copy') or
                                              any(step.get('across') for step in done)):
            self._emit('storage_changed', {})

        detail = {'steps': [{'from': (step.get('from') or {}).get('text'),
                             'to': (step.get('to') or {}).get('text'),
                             'status': step['status'], 'message': step.get('message')}
                            for step in steps[:100]],
                  'files': sum(step.get('files') or 0 for step in done),
                  'bytes': sum(step.get('bytes') or 0 for step in done)}
        label = steps[0]['label'] if len(steps) == 1 else _plural(len(steps), 'item')
        try:
            if job['rehearsal']:
                record('files.rehearsal', f"Rehearsed in test mode: {plan['title']}",
                       target_type='local_files', target_id=job['job_id'],
                       target_label=label, detail=detail)
            elif done:
                record(f'files.{action}', self._activity_words(job, done),
                       target_type='local_files', target_id=job['job_id'],
                       target_label=label, detail=detail)
        except Exception:  # noqa: BLE001 - the run is done whatever the log says
            log.exception('Could not write the file manager run to the activity log')

    @staticmethod
    def _done_words(action: str, done: List[Dict[str, Any]]) -> str:
        if action == 'delete':
            files = sum(step.get('files') or 0 for step in done)
            size = sum(step.get('bytes') or 0 for step in done)
            if any(step.get('mode') == 'backup' for step in done):
                return (f"Deleted {_plural(len(done), 'item')}: {_plural(files, 'file')}, "
                        f"{size_text(size)}, kept in Backups.")
            return (f"Deleted {_plural(len(done), 'item')}: {_plural(files, 'file')}, "
                    f"{size_text(size)} freed.")
        if action == 'merge':
            files = sum(step.get('files') or 0 for step in done)
            return f"Merged {_plural(len(done), 'folder')}: {_plural(files, 'file')} moved."
        if action == 'mkdir':
            return 'Folder made.'
        return f"{_PAST[action]} {_plural(len(done), 'item')}."

    @staticmethod
    def _activity_words(job: Dict[str, Any], done: List[Dict[str, Any]]) -> str:
        action = job['action']
        first = done[0]
        names = f"“{first['label']}”" if len(done) == 1 else _plural(len(done), 'item')
        where = (first.get('to') or {}).get('text') or ''
        # A place reads "TV Shows / Example Show / Season 01"; the last part is
        # the name and the rest is the folder it is in.
        folder, _, name = where.rpartition(' / ')
        if action == 'rename':
            return f"Renamed “{first['label']}” to “{name}” in {folder}"
        if action == 'move':
            return f"Moved {names} to {folder}"
        if action == 'copy':
            return f"Copied {names} to {folder}"
        if action == 'merge':
            return f"Merged {names} into {where}"
        if action == 'mkdir':
            return f"Made the folder {where}"
        files = sum(step.get('files') or 0 for step in done)
        size = sum(step.get('bytes') or 0 for step in done)
        kept = ', kept in Backups' if any(step.get('mode') == 'backup' for step in done) \
            else ' for good'
        return (f"Deleted {names} from the media server{kept} "
                f"({_plural(files, 'file')}, {size_text(size)})")
