#!/usr/bin/env python3
"""
Backups: every movie and episode is a slot with a version history.

The library holds a slot's current file. This package holds the earlier ones,
newest first, in a folder tree that says what each one is.

This package is the SHELF: where things are, how they are named, and the index
that lists them. Every move on to it or off it is the Backup Engine's
(`services/backup_engine/`).

Rules, reasons and where to start: `docs/areas/backup-engine.md`.

Module map:

    identity.py   what a file IS: the movie or episode it belongs to
    files.py      one file's facts, the version manifest, and the one move
    layout.py     where a version lives on disk, and how to read it back
    sorter.py     a tray of set-aside files -> the identity tree
    indexer.py    rebuild the database index by walking the tree
    retention.py  the saved auto-delete settings
    reporting.py  a version described for a record or a notification
    service.py    the wiring, and every read the Backups page makes

The tree is the source of truth. Each version carries its own manifest, so the
index can always be rebuilt from disk and cannot drift from it for long.
"""

from .identity import (
    CaptureId,
    SlotIdentity,
    library_for_media_type,
    media_type_for_library,
    new_capture_id,
    parse_movie_identity,
    season_folder_name,
    slot_folder_name,
)
from .layout import BackupLayout, BackupPathNotConfigured
from .service import BackupsService

__all__ = [
    'BackupLayout',
    'BackupPathNotConfigured',
    'BackupsService',
    'CaptureId',
    'SlotIdentity',
    'library_for_media_type',
    'media_type_for_library',
    'new_capture_id',
    'parse_movie_identity',
    'season_folder_name',
    'slot_folder_name',
]
