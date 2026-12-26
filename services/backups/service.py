#!/usr/bin/env python3
"""
The Backups folder and its index: the shelf the Backup Engine works on.

Holds the wiring (layout, index, sorter, the auto-delete settings) and
everything that only READS: the lists the Backups page draws, one version's
detail, the preview of a delete.

Nothing here moves a file into Backups or out of it. Keeping a file, putting
one back and deleting a kept version are all the Backup Engine's
(`services/backup_engine/`), which uses the small file helpers at the bottom
of this class and leaves a run behind for each.
"""

import os
import shutil
from typing import Dict, List, Optional, Tuple

from env_flags import test_mode_enabled

from services import transfer_resume
from .identity import SlotIdentity, episodes_in_slots, parse_capture_id
from .indexer import BackupIndexer
from .layout import BackupLayout
from .reporting import describe_capture, describe_files
from .retention import RetentionPolicy
from .sorter import BackupSorter, SortedCapture

#: Versions a delete preview spells out file by file. The dialog lists the first
#: hundred and summarises the rest, so reading file rows past that is work
#: nobody sees — and a sweep can select thousands.
PREVIEW_FILE_DETAIL = 100


class BackupsService:
    """The Backups folder, its index, and every read of them."""

    def __init__(self, config, db_manager, capture_model, transfer_model,
                 socketio=None, coordinator=None, settings=None):
        self.config = config
        self.db = db_manager
        self.captures = capture_model
        self.transfer_model = transfer_model
        self.socketio = socketio
        self.coordinator = coordinator
        self.settings = settings

        self.layout = BackupLayout(config)
        # A Backups folder that held versions and is not there now is offline,
        # not new: the layout refuses to make it again (`BackupFolderGone`).
        self.layout.lists_versions = self._lists_versions
        self.indexer = BackupIndexer(self.layout, capture_model)
        self.sorter = BackupSorter(config, self.layout)
        self.retention = RetentionPolicy(config, self.layout, capture_model, settings)

        #: The Backup Engine, once it is built on this (`BackupEngine.__init__`).
        self.engine = None

        # Said once, loudly, at startup rather than discovered later as odd
        # Explore results. A warning rather than a refusal: the application is
        # otherwise fine, transfers and restores work, and taking the whole
        # installation down over a misconfigured directory would be worse than
        # the problem. See BackupLayout.misplaced_inside_library.
        try:
            inside = self.layout.misplaced_inside_library()
        except Exception:  # noqa: BLE001 - startup must survive this
            inside = None
        if inside:
            print(
                '⚠️  BACKUP_PATH is inside a media library directory '
                f'({inside}). Stored versions will be read as library files by '
                'Explore. Move it beside the media directories, not inside one.'
            )

    def _lists_versions(self) -> bool:
        """Whether the index lists any version that is meant to be on disk."""
        return any((row.get('status') or 'present') == 'present'
                   for row in self.captures.recent(limit=1))

    def set_coordinator(self, coordinator) -> None:
        self.coordinator = coordinator

    # ---- configuration ----------------------------------------------------

    def is_configured(self) -> bool:
        return self.layout.is_configured()

    def require_backup_path(self) -> str:
        """
        The base, or an exception naming the setting.

        Callers that write MUST go through this. Falling back to a temporary
        directory is what made backups look like they worked and be
        unrecoverable.
        """
        return self.layout.base()

    # ---- the index ----------------------------------------------------------


    def index_sorted(self, capture: SortedCapture,
                     media_title_id: Optional[int] = None) -> None:
        """Write the index row for a capture the sorter just created."""
        identity = capture.identity
        # Read the provenance back out of the id rather than splitting on the
        # separator: a disambiguated id ends in "__2", and taking the last
        # segment recorded the disambiguator as the source instead of the
        # transfer it came from.
        parsed = parse_capture_id(capture.capture_id)
        record = {
            'capture_id': capture.capture_id,
            'library': capture.library or None,
            'title': capture.title or None,
            'season_number': identity.season if identity else None,
            'episode_number': identity.episode if identity else None,
            'release_year': identity.year if identity else None,
            'slot_key': identity.slot_key if identity else None,
            'capture_path': self.layout.relative(capture.path),
            'captured_at': capture.captured_at.isoformat().replace('+00:00', 'Z'),
            'source_transfer_id': capture.source_transfer_id,
            'source_ref': parsed[1] if parsed else '',
            'reason': capture.reason,
            'kind': capture.kind,
            'file_count': len(capture.files),
            'total_size': capture.total_size,
            'pinned': 0,
            'status': 'present',
            'media_title_id': media_title_id,
            'run_id': capture.run_id,
            'origin': capture.origin,
            'swap': capture.swap,
        }
        slot_keys = list(identity.all_slot_keys) if identity else []
        # The path each file had is written down here, as it is kept. That is
        # what 'recorded' means; a path worked out later says 'derived'.
        files = [dict(kept, path_source=kept.get('path_source')
                      or ('recorded' if kept.get('library_path') else None))
                 for kept in capture.files]
        self.captures.upsert(record, files, slot_keys)


    def sweep_stale_fragments(self) -> Dict:
        """
        Remove half-copied pieces of copies that failed or were cancelled and
        were never retried, once they are older than
        `transfer_resume.KEEP_DAYS`.

        Never in test mode: this instance and production can share one Backups
        folder, and the staging folders of the other are not this one's to
        judge. A transfer that is waiting, copying or paused keeps its pieces
        however old they are.
        """
        if test_mode_enabled():
            return {'folders': 0, 'bytes': 0}
        try:
            root = self.layout.staging_root()
        except Exception:  # noqa: BLE001 - nothing configured, nothing to sweep
            return {'folders': 0, 'bytes': 0}

        active = set(getattr(self.transfer_model, 'ACTIVE_STATUSES',
                             ('running', 'pending', 'queued', 'paused')))

        def is_active(transfer_id: str) -> bool:
            row = self.transfer_model.get(transfer_id)
            # A copy this DragonCP does not know belongs to the other one that
            # shares the folder. Whether it is paused there cannot be seen
            # from here, so its pieces are never this one's to remove.
            return (not row) or row.get('status') in active

        removed = transfer_resume.sweep_stale(root, is_active)
        if removed['folders']:
            print(f"🧹 Removed the half-copied pieces of {removed['folders']} old "
                  f"transfer(s) ({removed['bytes']} bytes)")
        return removed


    # ---- browsing ---------------------------------------------------------

    def overview(self) -> Dict:
        totals = self.captures.totals()
        return {
            'configured': self.is_configured(),
            'backup_path_set': self.is_configured(),
            'totals': totals,
            'disk': self.retention.disk_usage(),
            'libraries': self._library_summary(),
        }

    def _library_summary(self) -> List[Dict]:
        rows = self.captures.titles()
        summary: Dict[str, Dict] = {}
        for row in rows:
            library = row['library'] or 'unknown'
            entry = summary.setdefault(library, {
                'library': library, 'title_count': 0,
                'capture_count': 0, 'total_size': 0,
            })
            entry['title_count'] += 1
            entry['capture_count'] += row['capture_count'] or 0
            entry['total_size'] += row['total_size'] or 0
        return sorted(summary.values(), key=lambda e: e['library'])

    def titles(self, library: Optional[str] = None, pinned: bool = False) -> List[Dict]:
        return self.captures.titles(library, pinned=pinned)

    def seasons(self, library: str, title: str) -> List[Dict]:
        return self.captures.seasons(library, title)

    def slots(self, library: Optional[str] = None, title: Optional[str] = None,
              season: Optional[int] = None, search: Optional[str] = None,
              limit: int = 200, offset: int = 0, sort: str = 'recent',
              pinned: bool = False) -> Dict:
        """With `pinned`, only the movies and episodes that hold a pinned version."""
        rows = self.captures.slots(
            library=library, title=title, season=season,
            search=search, limit=limit, offset=offset, sort=sort, pinned=pinned,
        )
        for row in rows:
            row['display'] = SlotIdentity(
                library=row.get('library') or '',
                title=row.get('title') or '',
                season=row.get('season_number'),
                episode=row.get('episode_number'),
                year=row.get('release_year'),
            ).display
        return {
            'slots': rows,
            'total': self.captures.count_slots(
                library=library, title=title, season=season, search=search, pinned=pinned,
            ),
            'limit': limit,
            'offset': offset,
            'sort': sort,
        }

    def slot(self, slot_key: str) -> Dict:
        """One slot's whole version history, newest first."""
        captures = self.captures.captures_for_slot(slot_key)
        for capture in captures:
            capture['files'] = self.captures.files(capture['capture_id'])
            capture['display'] = SlotIdentity(
                library=capture.get('library') or '',
                title=capture.get('title') or '',
                season=capture.get('season_number'),
                episode=capture.get('episode_number'),
                year=capture.get('release_year'),
            ).display
            capture['slot_keys'] = self.captures.slot_keys_for(capture['capture_id'])

        # What the library holds for this movie or episode right now. The slot
        # says which episode is asked about: a version of a double episode is
        # filed under its first one, whichever of the two is on screen.
        episode = next(iter(episodes_in_slots([slot_key])), None)
        current = (self.engine.current_file(captures[0], {episode} if episode else None)
                   if captures and self.engine is not None else None)
        display = captures[0]['display'] if captures else ''
        if captures and episode is not None:
            display = SlotIdentity(
                library=captures[0].get('library') or '',
                title=captures[0].get('title') or '',
                season=episode.season, episode=episode.episode).display
        return {
            'slot_key': slot_key,
            'captures': captures,
            'current': current,
            'display': display,
        }


    def capture(self, capture_id: str) -> Optional[Dict]:
        record = self.captures.get(capture_id)
        if not record:
            return None
        record['files'] = self.captures.files(capture_id)
        record['slot_keys'] = self.captures.slot_keys_for(capture_id)
        record['display'] = SlotIdentity(
            library=record.get('library') or '',
            title=record.get('title') or '',
            season=record.get('season_number'),
            episode=record.get('episode_number'),
            year=record.get('release_year'),
        ).display
        return record

    def unsorted(self, limit: int = 500) -> List[Dict]:
        rows = self.captures.by_kind('unsorted', limit=limit)
        for row in rows:
            row['files'] = self.captures.files(row['capture_id'])
        return rows

    # ---- file helpers the Backup Engine uses ---------------------------------


    def _remove_capture_files(self, capture_record: Dict) -> Tuple[bool, str, bool]:
        """
        Remove one capture's folder and tidy the directories it emptied.

        Returns (ok, error, freed_disk). `freed_disk` is False when the files
        were already gone: the index row still has to go, so the deletion
        succeeds, but nothing was reclaimed and callers must not count its
        recorded size as space they got back.
        """
        try:
            path = self.layout.absolute(capture_record['capture_path'])
        except Exception as error:  # noqa: BLE001
            return False, f"Refusing to delete: {error}", False
        try:
            shutil.rmtree(path)
        except FileNotFoundError:
            if not self.indexer.folder_is_gone(capture_record['capture_path']):
                # The Backups folder is missing, or it is an empty mount
                # point, or a folder above the version cannot be read:
                # offline, not deleted. The version is very likely still on
                # that disk.
                return False, 'The Backups folder cannot be read right now.', False
            # Already gone from disk; the index row still has to go, but this
            # freed nothing and saying otherwise inflates every total above it.
            return True, '', False
        except OSError as error:
            return False, f"Could not remove the files: {error}", False
        self.layout.prune_empty_dirs(path)
        return True, '', True

    # ---- reclaiming space -------------------------------------------------

    def preview_delete(self, capture_ids: Optional[List[str]] = None,
                       slot_keys: Optional[List[str]] = None,
                       keep_newest: int = 0,
                       include_pinned: bool = False) -> Dict:
        """
        What a deletion would remove, and how much space it would free.

        Reads only. Deleting backups is the one action here with no undo — the
        files are the last copy of that version — so the count and the size go
        in front of the operator before anything happens.
        """
        selected, skipped_pinned = self._select_for_delete(
            capture_ids, slot_keys, keep_newest, include_pinned,
        )

        captures = []
        # Named to avoid shadowing the imported activity recorder.
        for index, capture_record in enumerate(selected):
            entry = {
                'capture_id': capture_record['capture_id'],
                'display': self._display(capture_record),
                'captured_at': capture_record.get('captured_at'),
                'total_size': capture_record.get('total_size') or 0,
                'file_count': capture_record.get('file_count') or 0,
                'pinned': bool(capture_record.get('pinned')),
                'capture_path': capture_record.get('capture_path') or '',
                'capture_dir': None,
                'files': [],
            }
            try:
                entry['capture_dir'] = self.layout.absolute(capture_record.get('capture_path') or '')
            except Exception:  # noqa: BLE001 - a preview without it still previews
                pass

            # Which files, and where they live, for the ones the dialog will
            # actually list. Confirming a permanent deletion against a friendly
            # label alone means never being shown what leaves the disk — but
            # reading every file row for a thousand-version sweep would make the
            # preview slower than the deletion it describes.
            if index < PREVIEW_FILE_DETAIL:
                try:
                    entry['files'] = describe_files(
                        self.captures.files(capture_record['capture_id']), entry['capture_dir'],
                    )
                except Exception:  # noqa: BLE001
                    pass
            captures.append(entry)

        return {
            'captures': captures,
            'count': len(selected),
            'total_size': sum(c.get('total_size') or 0 for c in selected),
            'skipped_pinned': skipped_pinned,
            # So the dialog can say "paths shown for the first N" rather than
            # letting the rest look like versions with no files in them.
            'detailed': min(len(selected), PREVIEW_FILE_DETAIL),
        }


    def describe_capture_for_removal(self, capture_record: Dict) -> Dict:
        """
        One version, described well enough to be identified once it is gone.

        Neither the file list nor the absolute path is allowed to fail the
        deletion it is describing — the operator asked for space back, and a
        record that is thinner than intended is better than a refusal.
        """
        try:
            files = self.captures.files(capture_record['capture_id'])
        except Exception:  # noqa: BLE001
            files = []
        try:
            capture_dir = self.layout.absolute(capture_record.get('capture_path') or '')
        except Exception:  # noqa: BLE001
            capture_dir = None
        return describe_capture(
            capture_record, files=files, display=self._display(capture_record), capture_dir=capture_dir,
        )

    def _select_for_delete(self, capture_ids: Optional[List[str]],
                           slot_keys: Optional[List[str]],
                           keep_newest: int,
                           include_pinned: bool) -> Tuple[List[Dict], int]:
        """
        Resolve a selection to the captures it names.

        Pinned versions are held back unless explicitly included — the whole
        point of a pin is that a sweep does not take it. How many were held back
        is reported rather than silently absorbed.
        """
        records: Dict[str, Dict] = {}

        if capture_ids:
            for capture_record in self.captures.get_many(list(dict.fromkeys(capture_ids))):
                records[capture_record['capture_id']] = capture_record

        if slot_keys:
            for slot_key in dict.fromkeys(slot_keys):
                versions = self.captures.captures_for_slot(slot_key)
                # `captures_for_slot` is already newest first.
                for capture_record in versions[max(0, keep_newest):]:
                    records[capture_record['capture_id']] = capture_record

        selected = list(records.values())
        if include_pinned:
            return selected, 0

        kept = [r for r in selected if not r.get('pinned')]
        return kept, len(selected) - len(kept)


    @staticmethod
    def _display(capture_record: Dict) -> str:
        if capture_record.get('kind') != 'slot':
            return capture_record.get('capture_path') or capture_record.get('capture_id', '')
        return SlotIdentity(
            library=capture_record.get('library') or '',
            title=capture_record.get('title') or '',
            season=capture_record.get('season_number'),
            episode=capture_record.get('episode_number'),
            year=capture_record.get('release_year'),
        ).display

    def _notify_deleted(self, items: List[Dict], reclaimed: int) -> None:
        """
        Tell the operator that something deleted their backups while they were
        not looking.

        This is the one deletion nobody asked for, on the one page whose whole
        promise is that nothing is destroyed. Finding out days later by noticing
        an absence is the failure this exists to prevent.

        Never allowed to raise: the versions are already gone, and a webhook
        that is down must not turn a completed sync into a failed one.
        """
        if not items:
            return
        notifier = getattr(self.coordinator, 'notification_service', None)
        if notifier is None or not hasattr(notifier, 'send_backup_retention_notification'):
            return
        try:
            notifier.send_backup_retention_notification({
                'deleted_count': len(items),
                'reclaimed_bytes': reclaimed,
                'items': items,
                'keep': self.retention.keep(),
                'grace_hours': self.retention.grace_hours(),
            })
        except Exception as error:  # noqa: BLE001 - see docstring
            print(f"⚠️  Could not send the backup retention notification: {error}")
