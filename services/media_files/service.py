#!/usr/bin/env python3
"""
Keeps the master media table true to the disk.

Two ways in:

  * **Write points.** Every DragonCP feature that changes a video file tells
    this service right after it did: the sync (one hook when a folder sync
    finishes), Edit tracks and Undo, renames, Explore's removes and
    downloads, and Restore from Backups. Each one becomes a row change plus a
    history line (models/media_file.py). A write point never fails the
    feature that called it: an error is logged and the file is left for the
    next index check.
  * **Index files.** The first fill, run from the Media index page in the
    background: one walk of each library, a stat and a 2 MiB read per file
    (the quick fingerprint and the MKV segment id), about 0.1 s a file on a
    spinning disk. After a library's first fill the same button runs a
    check instead: stat only, and nothing is changed.
  * **Approved fixes.** What a check lists (files moved, new, gone or
    changed outside DragonCP) is recorded only when an admin asks, one kind
    in one library at a time, as a `fixed` history line naming that admin.
    The job checks again first and records nothing if the list is no longer
    the one the admin saw.

Two rules keep the history honest:

  * **The disk has to show it.** A sync is blamed for a file only when the
    file is on disk, rsync's log names it (when there is a log), and it
    changed on disk after the run began. A removal needs the file gone and
    rsync naming the delete or Backups holding the copy. A rename needs the
    file at its new name and gone from the old one. Anything without that
    proof is left for the next index check.
  * **Test mode records no change.** A rehearsal writes nothing to the
    media, so no write point records anything. Index files, its check and
    What's inside's cache only read the disks and keep working.

Nothing here talks to the remote server. Everything is read from the media
server's own disks.
"""

import hashlib
import json
import logging
import os
import threading
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from actor import Actor
from env_flags import test_mode_enabled
from services import edited_ledger
from models.media_file import (
    KIND_ARRIVED, KIND_EDITED, KIND_FIXED, KIND_REMOVED, KIND_RENAMED, KIND_REPLACED,
    KIND_RESTORED, KIND_UNDONE, KIND_UPGRADED, STATE_ARRIVED, STATE_EDITED, STATE_REMOVED,
    MediaFileStore, now,
)
from models.media_title import MediaTitleStore
from services.backups.identity import identify, library_for_media_type
from services.explore.identity import parse_absolute_number
from services.local_library import VIDEO_EXTENSIONS, LocalLibrary, year_of
from services.media_files.fingerprint import read_file, stamp_of
from services.media_titles import without_year
from telemetry import carry, job_ended
import timeutil

log = logging.getLogger('dragoncp.media_files')

#: The scheduler table row that remembers the index's last run and which
#: libraries have had their first fill.
JOB_NAME = 'media_file_index'

#: Files written to the table per transaction during the first fill.
_BATCH = 100

#: How many of each kind of difference a check lists by name.
_CHECK_LIST_LIMIT = 50

#: What a check finds, in the order the page lists them. Each can be
#: recorded on an admin's say-so (`start_fix`).
FINDINGS = ('moved', 'new', 'missing', 'changed')

#: The history line an approved fix writes, per finding.
_FIX_SUMMARY = {
    'moved': 'Moved outside DragonCP. Recorded from Check files.',
    'new': 'Put here outside DragonCP. Recorded from Check files.',
    'missing': 'Gone from disk outside DragonCP. Recorded from Check files.',
    'changed': 'Changed on disk outside DragonCP. Recorded from Check files.',
}


def findings_token(finding: str, items: List[Any], files: Dict[str, Dict[str, int]]) -> str:
    """
    A fingerprint of one kind of check finding, in full: every path, where a
    moved file went, and the size and time of each file that is on disk. The
    check hands it out and an approval hands it back, so what is recorded is
    what was listed. A count alone would pass one file swapped for another.
    """
    digest = hashlib.sha256()
    for item in items:
        if finding == 'moved':
            stamp = files.get(item['to']) or {}
            line = [item['from'], item['to'], stamp.get('size'), stamp.get('mtime')]
        elif finding == 'missing':
            line = [item]
        else:
            stamp = files.get(item) or {}
            line = [item, stamp.get('size'), stamp.get('mtime')]
        digest.update(json.dumps(line, ensure_ascii=False).encode('utf-8', 'surrogatepass'))
        digest.update(b'\n')
    return digest.hexdigest()


class FixRefused(ValueError):
    """An approved fix that can't start; the message is shown to the admin."""

SYNC_ACTOR = Actor(kind='automated', name='sync')

#: How long before a transfer's recorded start a file may have changed and
#: still count as written by it (clock rounding, a start stamped late).
_START_SLACK_SECONDS = 5


def written_by_rsync(logs: Optional[List[Any]]) -> Tuple[List[str], List[str]]:
    """
    The video files a transfer's rsync log says it wrote and removed, as
    paths inside the transfer's destination folder.
    """
    from services.notification_service import copied_files
    return copied_files(logs or [], keep_folders=True)


def _same_file_key(item: Dict[str, Any]) -> Tuple[Any, ...]:
    """What a moved file keeps: its inode on the same disk, its size and time."""
    return (item.get('device'), item.get('inode'), item.get('size'), item.get('mtime'))


def _still_holds(row: Dict[str, Any], path: str) -> bool:
    """Whether the file a row describes is still at `path` (same inode, else same stamp)."""
    stamp = stamp_of(path)
    if stamp is None:
        return False
    if row.get('inode'):
        return (stamp['device'], stamp['inode']) == (row.get('device'), row.get('inode'))
    return (stamp['size'], stamp['mtime']) == (row.get('size'), row.get('mtime'))


def _changed_at(path: str) -> Optional[float]:
    """When the file was last written or put in place (its inode change time)."""
    try:
        return os.stat(path).st_ctime
    except OSError:
        return None


def _epoch(text: Any) -> Optional[float]:
    """A stored time as epoch seconds, or None."""
    return timeutil.epoch(text)


def is_video(name: str) -> bool:
    return os.path.splitext(name or '')[1].lower() in VIDEO_EXTENSIONS


class MediaFilesService:
    """The master media table's writer, and its index job."""

    def __init__(self, db_manager, config, *, should_pause: Optional[Callable[[], bool]] = None,
                 test_mode: Callable[[], bool] = test_mode_enabled):
        self.db = db_manager
        #: Read live: test mode records no change to a file (module docstring).
        self._test_mode = test_mode
        self.store = MediaFileStore(db_manager)
        self.titles = MediaTitleStore(db_manager)
        self.library = LocalLibrary(config)
        #: True while a sync is copying; the index waits so it doesn't slow it.
        self._should_pause = should_pause
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._status: Dict[str, Any] = {'running': False}

    # -- where a file is -----------------------------------------------------------

    def roots(self) -> List[Dict[str, str]]:
        return self.library.roots()

    def locate(self, path: str) -> Optional[Tuple[str, str]]:
        """(media type, path inside that library) for an absolute path, or None."""
        if not path:
            return None
        full = os.path.normpath(os.path.abspath(path))
        for root in self.roots():
            base = os.path.normpath(os.path.abspath(root['path']))
            if full.startswith(base + os.sep):
                rel = os.path.relpath(full, base).replace(os.sep, '/')
                if rel and not rel.startswith('..'):
                    return root['media_type'], rel
        return None

    def absolute(self, media_type: str, rel_path: str) -> Optional[str]:
        for root in self.roots():
            if root['media_type'] == media_type:
                return os.path.join(root['path'], *rel_path.split('/'))
        return None

    def _title_id(self, media_type: str, folder: str) -> Optional[int]:
        """
        The title a folder belongs to; a local-only title is made for one
        nobody lists. Asked of the table every time (the folder is indexed):
        a local-only title is merged into Sonarr's or Radarr's when they start
        listing it, and an answer kept from before would name a row that is gone.
        """
        row = self.titles.get_by_folder(folder, media_type)
        title_id = row['id'] if row and row.get('media_type') in (None, media_type) else None
        if title_id is None:
            title_id = self.titles.add_local(media_type, folder, title=without_year(folder),
                                             year=year_of(folder))
        return title_id

    def identity(self, media_type: str, rel_path: str) -> Dict[str, Any]:
        """Which title and episode a path is, read from the path alone."""
        parts = rel_path.split('/')
        out: Dict[str, Any] = {'slot_key': None, 'season': None, 'episode': None,
                               'episode_last': None, 'absolute_episode': None,
                               'media_title_id': None}
        if len(parts) >= 2:
            out['media_title_id'] = self._title_id(media_type, parts[0])
        library = library_for_media_type(media_type)
        slot = identify(library, rel_path) if library else None
        if slot is not None:
            out['slot_key'] = slot.slot_key
            if slot.keys:
                out['season'] = slot.season
                out['episode'] = slot.episode
                if len(slot.keys) > 1:
                    out['episode_last'] = slot.keys[-1].episode
        if media_type == 'anime':
            out['absolute_episode'] = parse_absolute_number(parts[-1])
        return out

    def facts(self, media_type: str, rel_path: str, *, read: bool = True) -> Optional[Dict[str, Any]]:
        """Identity plus the file's stamp (and fingerprints when `read`). None if it's gone."""
        path = self.absolute(media_type, rel_path)
        if path is None:
            return None
        reading = read_file(path) if read else stamp_of(path)
        if reading is None:
            return None
        out = self.identity(media_type, rel_path)
        out.update(reading)
        return out

    # -- write points ----------------------------------------------------------------
    #
    # Each takes absolute paths, works out the rest, and never raises.

    def _safe(self, what: str, fn: Callable[[], Optional[int]]) -> Optional[int]:
        if self._test_mode():
            log.info('Test mode: %s is not recorded in the master media table', what)
            return None
        try:
            return fn()
        except Exception:  # noqa: BLE001 - a record must never fail the feature
            log.exception('Could not record %s in the master media table', what)
            return None

    def arrived(self, path: str, *, actor: Actor = SYNC_ACTOR, via: str = 'sync',
                links: Optional[Dict[str, Any]] = None, summary: Optional[str] = None,
                quality: Optional[str] = None, service_file_id: Optional[int] = None) -> Optional[int]:
        """A new file at `path` (copied by a sync, or fetched in Explore)."""
        def run():
            where = self.locate(path)
            if where is None or not is_video(path):
                return None
            media_type, rel = where
            facts = self.facts(media_type, rel)
            if facts is None:
                return None
            existing = self.store.get_by_path(media_type, rel)
            kind = KIND_ARRIVED
            detail = None
            if existing is not None and existing['state'] != STATE_REMOVED:
                if (existing['size'], existing['mtime'], existing.get('quick_hash')) == \
                        (facts['size'], facts['mtime'], facts['quick_hash']):
                    return existing['id']
                kind = KIND_REPLACED
                if existing['state'] == STATE_EDITED:
                    detail = {'edit_replaced': True}
            stamp = now()
            facts.update(arrived_at=stamp, arrived_via=via, remote_size=facts['size'],
                         remote_mtime=facts['mtime'])
            if via in ('sync', 'explore'):
                facts.update(last_synced_at=stamp,
                             last_transfer_id=(links or {}).get('transfer_id'))
            if quality:
                facts['quality'] = quality
            if service_file_id:
                facts['service_file_id'] = service_file_id
            return self.store.record(kind, media_type, rel, facts, actor=actor, summary=summary,
                                     links=links, detail=detail)
        return self._safe('an arrival', run)

    def removed(self, path: str, *, actor: Actor, links: Optional[Dict[str, Any]] = None,
                summary: Optional[str] = None) -> Optional[int]:
        """The file at `path` is gone (deleted, or moved into Backups)."""
        def run():
            where = self.locate(path)
            if where is None or not is_video(path):
                return None
            media_type, rel = where
            row = self.store.get_by_path(media_type, rel)
            if row is None or row['state'] == STATE_REMOVED:
                return None
            if _still_holds(row, path):
                log.warning('Not recorded as removed: %s is still on disk', path)
                return None
            return self.store.record(KIND_REMOVED, media_type, rel, {}, actor=actor,
                                     summary=summary, links=links)
        return self._safe('a removal', run)

    def renamed(self, old_path: str, new_path: str, *, actor: Actor,
                links: Optional[Dict[str, Any]] = None, summary: Optional[str] = None,
                detail: Optional[Dict[str, Any]] = None) -> Optional[int]:
        """The file moved from `old_path` to `new_path`; same bytes."""
        def run():
            old, new = self.locate(old_path), self.locate(new_path)
            if new is None or not is_video(new_path):
                if old is not None and is_video(old_path):
                    # Moved out of the libraries: from here, it's gone.
                    return self.removed(old_path, actor=actor, links=links, summary=summary)
                return None
            media_type, rel = new
            facts = self.facts(media_type, rel, read=False)
            if facts is None:
                return None
            # A move to another library takes the row along: one file, one history.
            before = old[1] if old is not None else None
            type_before = old[0] if old is not None and old[0] != media_type else None
            if before is not None and (before != rel or type_before):
                row = self.store.get_by_path(old[0], before)
                if row is not None and row['state'] != STATE_REMOVED and \
                        _still_holds(row, old_path):
                    log.warning('Not recorded as renamed: %s is still on disk', old_path)
                    return None
                if row is not None and row.get('quick_hash') and \
                        (row['size'], row['mtime']) == (facts['size'], facts['mtime']):
                    facts['quick_hash'] = row['quick_hash']
                else:
                    facts = self.facts(media_type, rel) or facts
            file_id = self.store.record(KIND_RENAMED, media_type, rel, facts, actor=actor,
                                        summary=summary, path_before=before, links=links,
                                        detail=detail, type_before=type_before)
            # An edit of this file is found where the file is now.
            current = edited_ledger.ledger()
            if current is not None:
                current.forget()
            return file_id
        return self._safe('a rename', run)

    def edited(self, path: str, *, actor: Actor, edit_job_id: Optional[str] = None,
               recipe: Any = None, undone: bool = False, undo_of: Optional[str] = None,
               summary: Optional[str] = None) -> Optional[int]:
        """
        Edit tracks changed the file in place, or Undo put its tracks back.

        After an Undo the file is in the state it was in before the edit
        being undone: still edited if an earlier edit remains, as it arrived
        otherwise. That earlier state is on the undone edit's history line.
        """
        def run():
            where = self.locate(path)
            if where is None:
                return None
            media_type, rel = where
            facts = self.facts(media_type, rel)
            if facts is None:
                return None
            state = STATE_EDITED
            if undone:
                state = STATE_ARRIVED
                row = self.store.get_by_path(media_type, rel)
                undone_line = self.store.event_for_edit(row['id'], undo_of) if row and undo_of \
                    else None
                before = ((undone_line or {}).get('detail') or {}).get('before') or {}
                if before.get('state') == STATE_EDITED:
                    state = STATE_EDITED
                    if before.get('last_recipe'):
                        facts['last_recipe'] = before['last_recipe']
            elif recipe is not None:
                facts['last_recipe'] = recipe if isinstance(recipe, str) else json.dumps(recipe)
            kind = KIND_UNDONE if undone else KIND_EDITED
            return self.store.record(kind, media_type, rel, facts, actor=actor, summary=summary,
                                     state=state, links={'edit_job_id': edit_job_id},
                                     detail={'undo_of': undo_of} if undone and undo_of else None)
        return self._safe('an edit', run)

    def restored(self, path: str, *, actor: Actor, backup_capture_id: Optional[str] = None,
                 replaced: Optional[str] = None, displaced_to: Optional[str] = None,
                 summary: Optional[str] = None) -> Optional[int]:
        """
        A copy from Backups was put back at `path`. `replaced` is the file it
        took the place of when that one had another name: the same row moves,
        so the episode keeps one history. `displaced_to` is the Backups copy
        now holding what was there before.
        """
        def run():
            where = self.locate(path)
            if where is None or not is_video(path):
                return None
            media_type, rel = where
            facts = self.facts(media_type, rel)
            if facts is None:
                return None
            before = None
            if replaced and replaced != path:
                old = self.locate(replaced)
                if old is not None and old[0] == media_type:
                    before = old[1]
            facts.update(arrived_at=now(), arrived_via='restore')
            return self.store.record(KIND_RESTORED, media_type, rel, facts, actor=actor,
                                     summary=summary, path_before=before,
                                     links={'backup_capture_id': backup_capture_id},
                                     detail={'displaced_to': displaced_to} if displaced_to else None)
        return self._safe('a restore', run)

    # -- the sync hook -------------------------------------------------------------

    def transfer_finished(self, transfer: Optional[Dict[str, Any]],
                          actor: Optional[Actor] = None) -> Dict[str, int]:
        """
        The sync engine's hook: a transfer ended. Called once per transfer,
        after Backups has filed what it displaced, so each history line can
        point at the copy kept there. Only a completed, real transfer counts.
        """
        if not transfer or transfer.get('status') != 'completed' or transfer.get('is_simulation'):
            return {}
        if self._test_mode():
            # rsync ran as a dry run: its log names what it would have written.
            log.info('Test mode: transfer %s is not recorded in the master media table',
                     transfer.get('transfer_id'))
            return {}
        transfer_id = transfer.get('transfer_id')
        folder = transfer.get('dest_path')
        if not transfer_id or not folder:
            return {}
        try:
            if actor is None:
                actor = Actor(kind=transfer.get('started_by_kind') or SYNC_ACTOR.kind,
                              name=transfer.get('started_by_name') or SYNC_ACTOR.name,
                              account_id=transfer.get('started_by_account_id'))
            via = 'explore' if str(transfer_id).startswith('explore_') else 'sync'
            copied = deleted = None
            if transfer.get('logs'):
                copied, deleted = written_by_rsync(transfer['logs'])
                if via == 'explore':
                    # The Backup Engine moves the files Explore replaces, so
                    # rsync never names them; Backups does.
                    deleted = None
            if transfer.get('operation_type') == 'explore_prune':
                copied = []  # moved files aside, downloaded nothing
            return self.folder_synced(folder, actor=actor, transfer_id=transfer_id, via=via,
                                      copied=copied, deleted=deleted,
                                      captures=self._captures_of(transfer_id),
                                      since=_epoch(transfer.get('start_time')))
        except Exception:  # noqa: BLE001 - the transfer has already finished
            log.exception('Recording transfer %s in the master media table failed', transfer_id)
            return {}

    def edits_replaced_by(self, transfer_id: Optional[str]) -> List[Dict[str, Any]]:
        """The edited files one transfer replaced: what a person is told about (2.4.5).

        Edit tracks changes a file here, and the remote server still has the
        file as it was. When a newer file for that episode or film arrives,
        the sync replaces the edited copy like any other and keeps it in
        Backups; the edit is not carried over. Each dict names the file as it
        is now (`name`, `rel_path`, `folder`: the title's folder and the file's
        folder inside the library), the edited one (`old_name`), whether
        Backups holds it, and the edit that was lost (`edited_at`,
        `edited_by`, `edit_summary`, `edit_job_id`). Reads the history only.
        Never raises.
        """
        try:
            rows = self.store.edits_replaced(transfer_id or '')
        except Exception:  # noqa: BLE001 - a warning must never fail a sync
            log.exception('Could not read which edited files transfer %s replaced', transfer_id)
            return []
        out = []
        for row in rows:
            rel = row['rel_path'] or ''
            edit = row.get('edit') or {}
            out.append({
                'media_type': row['media_type'], 'rel_path': rel,
                'name': os.path.basename(rel),
                'old_name': os.path.basename(row.get('path_before') or rel),
                'title_folder': rel.split('/', 1)[0] if '/' in rel else '',
                'folder': os.path.dirname(rel),
                'in_backups': bool(row.get('backup_capture_id')),
                'edited_at': edit.get('at'), 'edited_by': edit.get('actor_name'),
                'edit_summary': edit.get('summary'), 'edit_job_id': edit.get('edit_job_id'),
            })
        return out

    def _captures_of(self, transfer_id: str) -> Dict[str, str]:
        """Where each file a transfer displaced was, -> the Backups copy holding it."""
        try:
            with self.db.get_connection() as conn:
                rows = conn.execute(
                    'SELECT c.capture_id, f.original_path FROM backup_capture c '
                    '  JOIN backup_capture_file f ON f.capture_id = c.capture_id '
                    ' WHERE c.source_transfer_id = ? AND f.is_media = 1',
                    (transfer_id,)).fetchall()
        except Exception:  # noqa: BLE001 - no link is better than no record
            return {}
        return {os.path.normpath(r['original_path']): r['capture_id'] for r in rows}

    def folder_synced(self, folder: str, *, actor: Actor = SYNC_ACTOR,
                      transfer_id: Optional[str] = None,
                      links: Optional[Dict[str, Any]] = None,
                      copied: Optional[Iterable[str]] = None,
                      deleted: Optional[Iterable[str]] = None, via: str = 'sync',
                      captures: Optional[Dict[str, str]] = None,
                      since: Optional[float] = None) -> Dict[str, int]:
        """
        A sync finished copying into `folder` (a season, a show, or a film).

        Compares the folder on disk with its rows and records what the sync
        did: a new file is `arrived`; a file at a known path with a new stamp
        is `replaced`; a file gone while a new one for the same episode came
        is `upgraded` (the same row moves to the new name); a file gone with
        nothing in its place is `removed`. Every file still there gets the
        sync's time. Local reads only; never raises.

        Only what the disk shows is blamed on the sync. A file counts as
        written by it when it is on disk, named in `copied` (what rsync wrote,
        when the sync knows it) and, with `since` (when the run began, epoch
        seconds), changed on disk after that. A file counts as removed by it
        when it is gone and named in `deleted` or kept by Backups from this
        run (`captures`). A change without that proof is left for the index
        check rather than blamed on the sync.
        """
        counts = {'arrived': 0, 'replaced': 0, 'upgraded': 0, 'removed': 0, 'renamed': 0,
                  'confirmed': 0}
        if self._test_mode():
            log.info('Test mode: the sync of %s is not recorded in the master media table',
                     folder)
            return counts
        try:
            self._folder_synced(folder, actor, transfer_id, dict(links or {}), copied, deleted,
                                counts, via, captures or {}, since)
        except Exception:  # noqa: BLE001 - the sync has already succeeded
            log.exception('Recording a finished sync in the master media table failed')
        return counts

    def _folder_synced(self, folder, actor, transfer_id, links, copied, deleted, counts, via,
                       captures, since) -> None:
        where = self.locate(folder) if folder else None
        if where is None:
            return
        media_type, prefix = where
        base = os.path.normpath(folder)
        if not os.path.isdir(base):
            # A sync that finished into a folder that isn't there: an
            # unmounted disk or a wrong path. Nothing on it can be proved.
            log.warning('Not recorded: the synced folder %s is not on disk', base)
            return
        links.setdefault('transfer_id', transfer_id)

        def inside(items):
            if items is None:
                return None
            found = set()
            for item in items:
                item = str(item)
                spot = self.locate(item) if os.path.isabs(item) else (
                    media_type, f"{prefix}/{item.lstrip('/')}")
                if spot is not None and spot[0] == media_type:
                    found.add(spot[1])
            return found

        wrote, removed = inside(copied), inside(deleted)

        on_disk: Dict[str, Dict[str, int]] = {}
        changed_at: Dict[str, Optional[float]] = {}
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if not d.startswith('.')]
            for name in filenames:
                if not is_video(name) or name.startswith('.'):
                    continue
                full = os.path.join(dirpath, name)
                stamp = stamp_of(full)
                if stamp is None:
                    continue
                rel = f"{prefix}/{os.path.relpath(full, base).replace(os.sep, '/')}"
                on_disk[rel] = stamp
                changed_at[rel] = _changed_at(full)
        rows = {r['rel_path']: r for r in self.store.rows_under(media_type, prefix)}
        live = {p: r for p, r in rows.items() if r['state'] != STATE_REMOVED}
        where = 'in Explore' if via == 'explore' else 'by a sync'

        def capture_of(rel: str) -> Optional[str]:
            return captures.get(os.path.normpath(self.absolute(media_type, rel) or ''))

        def linked(old_rel: str) -> Dict[str, Any]:
            """The run's links, plus the Backups copy of the file that was at `old_rel`."""
            capture = capture_of(old_rel)
            return dict(links, backup_capture_id=capture) if capture else links

        def written(rel: str) -> bool:
            """The sync wrote this file: rsync names it, and it changed since the run began."""
            if wrote is not None and rel not in wrote:
                return False
            if since is not None:
                at = changed_at.get(rel)
                if at is None or at < since - _START_SLACK_SECONDS:
                    return False
            return True

        def proven_gone(rel: str) -> bool:
            """Gone because of the sync: rsync names the delete, or Backups kept the file."""
            return (removed is not None and rel in removed) or capture_of(rel) is not None

        new = sorted(p for p in on_disk if p not in live)
        gone = sorted(p for p in live if p not in on_disk and proven_gone(p))
        changed = sorted(p for p in on_disk if p in live and (
            on_disk[p]['size'], on_disk[p]['mtime']) != (live[p]['size'], live[p]['mtime']))

        # A file gone and one new with the same inode, size and time: moved,
        # same bytes. (A freed inode number can be given to a new file, so
        # the inode alone is not enough.)
        by_inode = {_same_file_key(on_disk[p]): p for p in new}
        for old in list(gone):
            row = live[old]
            moved = by_inode.get(_same_file_key(row))
            if moved and moved in new and row.get('inode'):
                if self.renamed(self.absolute(media_type, old), self.absolute(media_type, moved),
                                actor=actor, links=links, summary=f'Renamed {where}'):
                    counts['renamed'] += 1
                new.remove(moved)
                gone.remove(old)

        # A file gone and one new for the same episode: an upgrade, same row.
        for path in list(new):
            if not written(path):
                continue
            slot = self.identity(media_type, path).get('slot_key')
            partner = next((g for g in gone if slot and live[g].get('slot_key') == slot), None)
            if partner is None:
                continue
            facts = self.facts(media_type, path)
            if facts is None:
                continue
            row = live[partner]
            stamp = now()
            facts.update(arrived_at=stamp, arrived_via=via, remote_size=facts['size'],
                         remote_mtime=facts['mtime'], last_synced_at=stamp,
                         last_transfer_id=transfer_id)
            detail = {'edit_replaced': True} if row['state'] == STATE_EDITED else None
            if self.store.record(KIND_UPGRADED, media_type, path, facts, actor=actor,
                                 path_before=partner, links=linked(partner), detail=detail,
                                 summary=f'Replaced {where} by a new file for the same episode'):
                counts['upgraded'] += 1
            new.remove(path)
            gone.remove(partner)

        for path in new:
            if not written(path):
                continue
            if self.arrived(self.absolute(media_type, path), actor=actor, via=via, links=links,
                            summary=f'Arrived {where}'):
                counts['arrived'] += 1
        for path in changed:
            if not written(path):
                continue
            if self.arrived(self.absolute(media_type, path), actor=actor, via=via,
                            links=linked(path),
                            summary=f'Replaced {where} by a new copy with the same name'):
                counts['replaced'] += 1
        for path in gone:
            if self.store.record(KIND_REMOVED, media_type, path, {}, actor=actor,
                                 links=linked(path), summary=f'Removed {where}'):
                counts['removed'] += 1
        counts['confirmed'] = self.store.mark_synced(media_type, prefix, transfer_id)

    # -- what's inside --------------------------------------------------------------

    def cached_metadata(self, path: str, tool: str) -> Optional[Dict[str, Any]]:
        """What `tool` last read from the file, if the file is unchanged since."""
        try:
            where = self.locate(path)
            if where is None:
                return None
            row = self.store.get_by_path(*where)
            if row is None or row['state'] == STATE_REMOVED:
                return None
            stamp = stamp_of(path)
            if stamp is None or (stamp['size'], stamp['mtime']) != (row['size'], row['mtime']):
                return None
            return self.store.metadata(row['id'], tool)
        except Exception:  # noqa: BLE001 - a cache miss is fine
            log.exception('Reading cached metadata failed')
            return None

    def save_metadata(self, path: str, tool: str, *, summary: Any = None, raw: Any = None,
                      tool_version: Optional[str] = None) -> bool:
        """Keep what `tool` read. Only for a file the table knows, unchanged since."""
        try:
            where = self.locate(path)
            if where is None:
                return False
            row = self.store.get_by_path(*where)
            stamp = stamp_of(path)
            if row is None or row['state'] == STATE_REMOVED or stamp is None:
                return False
            if (stamp['size'], stamp['mtime']) != (row['size'], row['mtime']):
                return False
            return self.store.save_metadata(row['id'], tool, size=stamp['size'],
                                            mtime=stamp['mtime'], summary=summary, raw=raw,
                                            tool_version=tool_version)
        except Exception:  # noqa: BLE001
            log.exception('Saving metadata failed')
            return False

    # -- still named TBA --------------------------------------------------------------

    def named_tba(self, media_type: str) -> Optional[Dict[str, Dict[str, Any]]]:
        """
        Episodes still named TBA per series folder of one library, read from
        the table: `{series folder: {'count': n, 'seasons': {season folder: n}}}`.

        None until Index files has filled that library, so a caller can tell
        "none are named TBA" from "not known yet" and read the disk instead.
        A file renamed outside DragonCP keeps its old answer until Check
        files records the move.
        """
        try:
            if media_type not in self._last_run().get('filled', {}):
                return None
            return self.store.placeholder_counts(media_type)
        except Exception:  # noqa: BLE001 - the caller reads the disk instead
            log.exception('Could not read which files are still named TBA')
            return None

    # -- the index job ----------------------------------------------------------------

    def overview(self) -> Dict[str, Any]:
        with self._lock:
            status = dict(self._status)
        last = self._last_run()
        return {'summary': self.store.summary(), 'index': status,
                'filled': last.get('filled', {}), 'last_run': last.get('last_run'),
                'libraries': [r['media_type'] for r in self.roots()],
                'test_mode': bool(self._test_mode())}

    def start_index(self, actor: Actor) -> Tuple[bool, Dict[str, Any]]:
        """Fill (or, once filled, check) every library in the background."""
        with self._lock:
            if self._status.get('running'):
                return False, dict(self._status)
            self._stop.clear()
            self._status = {'running': True, 'phase': 'listing', 'started_at': now(),
                            'started_by': actor.name, 'done': 0, 'total': 0}
            self._thread = threading.Thread(target=carry(self._run_index), args=(actor,),
                                            name='media-file-index', daemon=True)
            self._thread.start()
            return True, dict(self._status)

    def start_fix(self, actor: Actor, media_type: str, finding: str,
                  expect: Any, token: Any) -> Tuple[bool, Dict[str, Any]]:
        """
        Record one kind of check finding in one library, in the background.

        `expect` is how many the admin saw listed and `token` is the check's
        fingerprint of them (`tokens` in its result). The job lists the disk
        and compares again first; if either differs, nothing is recorded and
        the fresh list is shown instead. Raises FixRefused for a request that
        can't run at all.
        """
        if finding not in FINDINGS:
            raise FixRefused('Unknown kind of finding')
        if media_type not in {r['media_type'] for r in self.roots()}:
            raise FixRefused('That library folder is not set or cannot be read')
        try:
            expect = int(expect)
        except (TypeError, ValueError):
            raise FixRefused('Say how many were listed') from None
        if expect < 1:
            raise FixRefused('Nothing to record')
        if media_type not in self._last_run().get('filled', {}):
            raise FixRefused('Index files has not filled that library yet')
        if not isinstance(token, str) or not token.strip():
            raise FixRefused('Run Check files again, then record what it lists')
        job = {'library': media_type, 'finding': finding, 'expect': expect}
        with self._lock:
            if self._status.get('running'):
                return False, dict(self._status)
            self._stop.clear()
            self._status = {'running': True, 'phase': 'listing', 'started_at': now(),
                            'started_by': actor.name, 'done': 0, 'total': 0, 'fix': job}
            self._thread = threading.Thread(target=carry(self._run_fix),
                                            args=(actor, job, token.strip()),
                                            name='media-file-fix', daemon=True)
            self._thread.start()
            return True, dict(self._status)

    def stop_index(self) -> bool:
        with self._lock:
            running = bool(self._status.get('running'))
        if running:
            self._stop.set()
        return running

    def _set(self, **fields) -> None:
        with self._lock:
            self._status.update(fields)

    def _run_index(self, actor: Actor) -> None:
        last = self._last_run()
        filled = dict(last.get('filled', {}))
        result: Dict[str, Any] = {'libraries': {}}
        ok = True
        try:
            listing = self._list_libraries()
            to_fill = {t: files for t, files in listing.items() if t not in filled}
            to_check = {t: files for t, files in listing.items() if t in filled}
            for media_type, files in to_check.items():
                result['libraries'][media_type] = self.check_library(media_type, files)
            if to_fill:
                self._set(phase='reading')
                for media_type, outcome in self._fill(to_fill, actor).items():
                    result['libraries'][media_type] = outcome
                    if outcome.get('complete'):
                        filled[media_type] = now()
            for media_type in self._unread_libraries():
                result['libraries'][media_type] = {'skipped': 'The folder could not be read'}
            if self._stop.is_set():
                result['stopped'] = True
            self._set(running=False, phase='done', finished_at=now(), result=result, error=None)
        except Exception as exc:  # noqa: BLE001 - shown on the screen, never raised
            ok = False
            log.exception('Media file index failed')
            self._set(running=False, phase='failed', finished_at=now(), result=result,
                      error=str(exc))
        self._save_run(filled, result, ok)
        self._say_ended('history.indexed', 'Every video file was listed', result, ok)

    def _say_ended(self, name: str, message: str, result: Dict[str, Any], ok: bool) -> None:
        status = self._status
        why = str(status.get('error') or (result.get('fixed') or {}).get('refused') or
                  ('Stopped by a person' if result.get('stopped') else ''))
        job_ended(log, name, message, done=int(ok and not why), failed=int(not ok), why=why,
                  started_at=status.get('started_at'), listed=status.get('listed'),
                  # Numbers only: the lists hold every title.
                  libraries={library: {key: len(value) if isinstance(value, (list, dict))
                                       else value for key, value in outcome.items()}
                             for library, outcome in result['libraries'].items()},
                  fixed=result.get('fixed'))

    def _run_fix(self, actor: Actor, job: Dict[str, Any], token: str) -> None:
        """Check every library, record the approved finding, then check again."""
        filled = dict(self._last_run().get('filled', {}))
        media_type, finding = job['library'], job['finding']
        outcome: Dict[str, Any] = {**job, 'found': 0, 'done': 0, 'skipped': 0, 'refused': None}
        result: Dict[str, Any] = {'libraries': {}, 'fixed': outcome}
        ok = True
        try:
            listing = self._list_libraries()
            files = listing.get(media_type)
            if files is None:
                outcome['refused'] = 'The library folder reads as empty, so nothing was recorded'
            else:
                found = self._findings(media_type, files)[finding]
                outcome['found'] = len(found)
                if len(found) != job['expect'] or \
                        findings_token(finding, found, files) != token:
                    outcome['refused'] = ('The disk changed since the check, so nothing was '
                                          'recorded. The list below is new.')
                else:
                    self._set(phase='fixing', total=len(found), done=0)
                    for done, item in enumerate(found):
                        if self._stop.is_set():
                            break
                        while self._should_pause and self._should_pause() \
                                and not self._stop.is_set():
                            self._set(paused='A sync is copying')
                            self._stop.wait(5)
                        self._set(paused=None)
                        if self._stop.is_set():
                            break
                        if self._fix_one(media_type, finding, item, actor):
                            outcome['done'] += 1
                        else:
                            outcome['skipped'] += 1
                        if done % 10 == 0:
                            self._set(done=done)
                    self._set(done=outcome['done'] + outcome['skipped'])
            for library, library_files in listing.items():
                if library in filled:
                    result['libraries'][library] = self.check_library(library, library_files)
            for library in self._unread_libraries():
                result['libraries'][library] = {'skipped': 'The folder could not be read'}
            if self._stop.is_set():
                result['stopped'] = True
            self._set(running=False, phase='done', finished_at=now(), result=result, error=None)
        except Exception as exc:  # noqa: BLE001 - shown on the screen, never raised
            ok = False
            log.exception('Recording a check finding failed')
            self._set(running=False, phase='failed', finished_at=now(), result=result,
                      error=str(exc))
        self._save_run(filled, result, ok)
        self._say_ended('history.fixed', 'A finding of the file check was recorded', result, ok)

    def _fix_one(self, media_type: str, finding: str, item: Any, actor: Actor) -> bool:
        """
        Record one finding, after looking at the disk once more: a file that
        is no longer as the check saw it is skipped and listed by the next
        check instead.
        """
        summary = _FIX_SUMMARY[finding]
        detail = {'finding': finding}
        if finding == 'moved':
            old, new = item['from'], item['to']
            row = self.store.get_by_path(media_type, old)
            if row is None or row['state'] == STATE_REMOVED or not row.get('inode'):
                return False
            if stamp_of(self.absolute(media_type, old)) is not None:
                return False
            facts = self.facts(media_type, new, read=False)
            if facts is None or _same_file_key(facts) != _same_file_key(row):
                return False
            facts['last_checked_at'] = now()
            return bool(self.store.record(KIND_FIXED, media_type, new, facts, actor=actor,
                                          path_before=old, summary=summary, detail=detail))
        row = self.store.get_by_path(media_type, item)
        if finding == 'missing':
            if row is None or row['state'] == STATE_REMOVED:
                return False
            if stamp_of(self.absolute(media_type, item)) is not None:
                return False
            return bool(self.store.record(KIND_FIXED, media_type, item,
                                          {'last_checked_at': now()}, actor=actor,
                                          state=STATE_REMOVED, summary=summary, detail=detail))
        live = row is not None and row['state'] != STATE_REMOVED
        if (finding == 'new') == live:
            return False
        facts = self.facts(media_type, item)
        if facts is None:
            return False
        facts['last_checked_at'] = now()
        if finding == 'new':
            facts['arrived_via'] = 'check'
            return bool(self.store.record(KIND_FIXED, media_type, item, facts, actor=actor,
                                          state=STATE_ARRIVED, summary=summary,
                                          detail=detail))
        if (facts['size'], facts['mtime']) == (row['size'], row['mtime']):
            return False
        return bool(self.store.record(KIND_FIXED, media_type, item, facts, actor=actor,
                                      summary=summary, detail=detail))

    def _unread_libraries(self) -> List[str]:
        present = {r['media_type'] for r in self.roots()}
        return [t for t in ('movies', 'tvshows', 'anime') if t not in present]

    def _list_libraries(self) -> Dict[str, Dict[str, Dict[str, int]]]:
        """Every video file per library: path inside it -> stamp. Stat only."""
        out: Dict[str, Dict[str, Dict[str, int]]] = {}
        for root in self.roots():
            files: Dict[str, Dict[str, int]] = {}
            base = root['path']
            for dirpath, dirnames, filenames in os.walk(base):
                if self._stop.is_set():
                    break
                dirnames[:] = [d for d in dirnames if not d.startswith('.')]
                for name in filenames:
                    if name.startswith('.') or not is_video(name):
                        continue
                    full = os.path.join(dirpath, name)
                    rel = os.path.relpath(full, base).replace(os.sep, '/')
                    if '/' not in rel:
                        continue
                    stamp = stamp_of(full)
                    if stamp is not None:
                        files[rel] = stamp
            # An empty library is more likely an unmounted disk: not trusted.
            if files:
                out[root['media_type']] = files
            self._set(listed=sum(len(f) for f in out.values()))
        return out

    def _fill(self, libraries: Dict[str, Dict[str, Dict[str, int]]], actor: Actor) -> Dict[str, Any]:
        todo: List[Tuple[str, str]] = []
        outcome: Dict[str, Any] = {}
        for media_type, files in libraries.items():
            known = self.store.known_paths(media_type)
            waiting = [p for p in sorted(files) if p not in known]
            outcome[media_type] = {'found': len(files), 'already': len(files) - len(waiting),
                                   'added': 0, 'unreadable': 0}
            todo.extend((media_type, p) for p in waiting)
        self._set(total=len(todo), done=0)
        batch: List[Dict[str, Any]] = []
        stopped = False
        for done, (media_type, rel) in enumerate(todo):
            if self._stop.is_set():
                stopped = True
                break
            while self._should_pause and self._should_pause() and not self._stop.is_set():
                self._set(paused='A sync is copying')
                self._stop.wait(5)
            self._set(paused=None)
            if batch and (len(batch) >= _BATCH or batch[-1]['media_type'] != media_type):
                self._flush(batch, outcome, actor)
            facts = self.facts(media_type, rel)
            if facts is None:
                outcome[media_type]['unreadable'] += 1
            else:
                facts.update(media_type=media_type, rel_path=rel)
                batch.append(facts)
            if done % 20 == 0:
                self._set(done=done)
        self._flush(batch, outcome, actor)
        self._set(done=len(todo) if not stopped else self._status.get('done', 0))
        for media_type in outcome:
            outcome[media_type]['complete'] = not stopped
        return outcome

    def _flush(self, batch, outcome, actor) -> None:
        """Save one batch; every row in it is from the same library."""
        if not batch:
            return
        outcome[batch[0]['media_type']]['added'] += self.store.add_indexed(batch, actor=actor)
        batch.clear()

    def _findings(self, media_type: str,
                  files: Dict[str, Dict[str, int]]) -> Dict[str, List[Any]]:
        """
        Every difference between one library's files and its rows, in full:
        files here with no row (`new`), rows whose file is gone (`missing`),
        files that changed since they were recorded (`changed`), and pairs of
        those that are the same file moved (`moved`: same inode, size and
        time). Stat only; reads the table, changes nothing.
        """
        with self.db.get_connection() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT id, rel_path, size, mtime, inode, device FROM media_file "
                " WHERE media_type = ? AND state != 'removed'", (media_type,)).fetchall()]
        live = {r['rel_path']: r for r in rows}
        new = [p for p in files if p not in live]
        missing = [p for p in live if p not in files]
        changed = [p for p in files if p in live and (files[p]['size'], files[p]['mtime'])
                   != (live[p]['size'], live[p]['mtime'])]
        new_by_inode = {_same_file_key(files[p]): p for p in new}
        moved = []
        taken = set()
        for path in sorted(missing):
            row = live[path]
            target = new_by_inode.get(_same_file_key(row))
            if row.get('inode') and target and target not in taken:
                taken.add(target)
                moved.append({'from': path, 'to': target})
        moved_from = {m['from'] for m in moved}
        moved_to = {m['to'] for m in moved}
        return {
            'moved': moved,
            'new': sorted(p for p in new if p not in moved_to),
            'missing': sorted(p for p in missing if p not in moved_from),
            'changed': sorted(changed),
        }

    def check_library(self, media_type: str, files: Dict[str, Dict[str, int]]) -> Dict[str, Any]:
        """Compare one library's files with its rows (`_findings`), counted and listed."""
        found = self._findings(media_type, files)
        with self.db.get_connection() as conn:
            conn.execute(
                "UPDATE media_file SET last_checked_at = ? WHERE media_type = ? "
                "AND state != 'removed'", (now(), media_type))
            conn.commit()
        return {
            'checked': len(files),
            **{kind: len(found[kind]) for kind in FINDINGS},
            'examples': {kind: found[kind][:_CHECK_LIST_LIMIT] for kind in FINDINGS},
            # What an approval must hand back (`start_fix`): the whole list,
            # not only the examples.
            'tokens': {kind: findings_token(kind, found[kind], files) for kind in FINDINGS},
        }

    # -- the last run, kept over a restart --------------------------------------------

    def _last_run(self) -> Dict[str, Any]:
        try:
            with self.db.get_connection() as conn:
                row = conn.execute('SELECT * FROM scheduled_job WHERE name = ?',
                                   (JOB_NAME,)).fetchone()
            if not row:
                return {}
            data = json.loads(row['last_result'] or '{}')
            return {'filled': data.get('filled', {}),
                    'last_run': {'finished_at': row['last_finished_at'], 'ok': bool(row['last_ok']),
                                 'result': data.get('result')}}
        except Exception:  # noqa: BLE001 - as if it never ran
            return {}

    def _save_run(self, filled: Dict[str, str], result: Dict[str, Any], ok: bool) -> None:
        stamp = datetime.now().isoformat(timespec='seconds')
        try:
            with self.db.get_connection() as conn:
                conn.execute(
                    "INSERT INTO scheduled_job (name, last_run_at, last_finished_at, last_ok, "
                    "last_result, consecutive_failures, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(name) DO UPDATE SET last_run_at = excluded.last_run_at, "
                    "last_finished_at = excluded.last_finished_at, last_ok = excluded.last_ok, "
                    "last_result = excluded.last_result, "
                    "consecutive_failures = CASE WHEN excluded.last_ok = 1 THEN 0 "
                    "     ELSE scheduled_job.consecutive_failures + 1 END, "
                    "updated_at = excluded.updated_at",
                    (JOB_NAME, self._status.get('started_at') or stamp, stamp, int(ok),
                     json.dumps({'filled': filled, 'result': result}, default=str),
                     0 if ok else 1, stamp))
                conn.commit()
        except Exception:  # noqa: BLE001
            log.exception('Could not save the media file index result')
