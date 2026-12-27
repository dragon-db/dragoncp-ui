#!/usr/bin/env python3
"""
Which folder here holds a title the remote server names.

The two servers can spell one title differently ("Example Show (2019)" there,
"Example Show" here). The Sync Engine settles that for a webhook
(`settle_destination`); Explore and the replay of Sonarr's renames ask here, so
all three name the same folder. This only looks: it makes, moves and renames
nothing.
"""

import os
from typing import Dict, Iterable, Optional, Tuple

from models.media_title import MediaTitleStore
from services.local_library import normalise, year_of
from services.sync_engine.units import Unit, settle_destination

#: Where a library's webhooks say which folder a title id has on the remote server.
_ARRIVALS = {
    'movies': "SELECT folder_path AS path, tmdb_id AS id FROM radarr_webhook ORDER BY id",
    'tvshows': "SELECT series_path AS path, tvdb_id AS id FROM sonarr_webhook "
               "WHERE media_type IN ('tvshows', 'series') ORDER BY id",
    'anime': "SELECT series_path AS path, tvdb_id AS id FROM sonarr_webhook "
             "WHERE media_type = 'anime' ORDER BY id",
}


class TitleFolders:
    """One library's folders, for one piece of work: what it reads, it reads once."""

    def __init__(self, db_manager, media_type: str, library_root: str):
        self.media_type = media_type
        self.root = (library_root or '').rstrip('/')
        source = 'radarr' if media_type == 'movies' else 'sonarr'
        self._titles = [row for row in MediaTitleStore(db_manager).list_items(source)
                        if row.get('media_type') in (None, '', media_type)]
        with db_manager.get_connection() as conn:
            self._ids: Dict[str, str] = {
                os.path.basename(row['path'].rstrip('/')): str(row['id'])
                for row in conn.execute(_ARRIVALS[media_type]).fetchall()
                if row['path'] and row['id'] is not None}
        self._settled: Dict[Tuple[str, Optional[str]], Unit] = {}

    def _title(self, remote_folder: str, external_id) -> Optional[Dict]:
        """The title this remote folder is: by its id, else the only one of that name."""
        external_id = external_id or self._ids.get(remote_folder)
        if external_id:
            return next((row for row in self._titles
                         if str(row['external_id']) == str(external_id)), None)
        wanted, year = normalise(remote_folder), year_of(remote_folder)
        same = [row for row in self._titles
                if wanted and normalise(row.get('title') or '') == wanted
                and not (year and row.get('year') and int(row['year']) != year)]
        return same[0] if len(same) == 1 else None

    def settle(self, remote_folder: str, season: Optional[str] = None,
               external_id=None, taken: Iterable[str] = ()) -> Unit:
        """
        The title's folder here, and its season's, as the Sync Engine picks them.

        The answer keeps the remote name when nothing here matches, so whoever
        needs the folder to exist has to look. `taken` are folders known to be
        another title's.
        """
        key = (remote_folder, season)
        if key not in self._settled:
            title = self._title(remote_folder, external_id)
            claimed = set(taken) | {
                row['local_folder'] for row in self._titles
                if row.get('local_folder') and row is not title}
            path = [self.root, remote_folder] + ([season] if season else [])
            self._settled[key] = settle_destination(
                Unit(media_type=self.media_type, source_path='',
                     dest_path=os.path.join(*path), folder_name=remote_folder,
                     season_name=season),
                self.root, known_folder=(title or {}).get('local_folder') or '',
                claimed=lambda: claimed)
        return self._settled[key]
