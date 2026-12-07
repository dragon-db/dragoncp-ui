#!/usr/bin/env python3
"""
What the title check found, which TMDB show a folder is, and which episodes
were named from TMDB. Tables are created in `models/database.py`; a folder's
TMDB show lives on its title (`media_title`).
"""

import json
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple


def _now() -> str:
    return datetime.now().isoformat(timespec='seconds')


class TitleStore:
    def __init__(self, db_manager):
        self.db = db_manager

    # -- title checks --------------------------------------------------------

    def save_check(self, media_type: str, folder: str, summary: Dict[str, Any],
                   detail: Dict[str, Any]) -> None:
        with self.db.get_connection() as conn:
            conn.execute('''
                INSERT INTO title_check (media_type, folder, state, placeholders, ready,
                    waiting, skipped, sonarr_series_id, message, detail, checked_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(media_type, folder) DO UPDATE SET
                    state = excluded.state, placeholders = excluded.placeholders,
                    ready = excluded.ready, waiting = excluded.waiting,
                    skipped = excluded.skipped, sonarr_series_id = excluded.sonarr_series_id,
                    message = excluded.message, detail = excluded.detail,
                    checked_at = excluded.checked_at,
                    notified_ready = MIN(title_check.notified_ready, excluded.ready)
            ''', (
                media_type, folder, summary.get('state') or 'unknown',
                int(summary.get('placeholders') or 0), int(summary.get('ready') or 0),
                int(summary.get('waiting') or 0), int(summary.get('skipped') or 0),
                summary.get('sonarr_series_id'), summary.get('message') or '',
                json.dumps(detail, ensure_ascii=False), _now(),
            ))
            conn.commit()

    def checks(self, media_type: Optional[str] = None) -> List[Dict[str, Any]]:
        sql, params = 'SELECT * FROM title_check', []
        if media_type:
            sql += ' WHERE media_type = ?'
            params.append(media_type)
        with self.db.get_connection() as conn:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        for row in rows:
            row['detail'] = _json(row.get('detail'), {})
        return rows

    def check(self, media_type: str, folder: str) -> Optional[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            row = conn.execute('SELECT * FROM title_check WHERE media_type = ? AND folder = ?',
                               (media_type, folder)).fetchone()
        if not row:
            return None
        out = dict(row)
        out['detail'] = _json(out.get('detail'), {})
        return out

    def forget_checks_except(self, media_type: str, folders: Iterable[str]) -> int:
        """Drop the checks of folders that no longer hold anything to rename."""
        keep = list(folders)
        with self.db.get_connection() as conn:
            if keep:
                marks = ', '.join('?' for _ in keep)
                cursor = conn.execute(
                    f'DELETE FROM title_check WHERE media_type = ? AND folder NOT IN ({marks})',
                    [media_type, *keep])
            else:
                cursor = conn.execute('DELETE FROM title_check WHERE media_type = ?',
                                      (media_type,))
            conn.commit()
            return cursor.rowcount

    def forget_check(self, media_type: str, folder: str) -> None:
        with self.db.get_connection() as conn:
            conn.execute('DELETE FROM title_check WHERE media_type = ? AND folder = ?',
                         (media_type, folder))
            conn.commit()

    def mark_notified(self, media_type: str, folder: str, ready: int) -> None:
        with self.db.get_connection() as conn:
            conn.execute('UPDATE title_check SET notified_ready = ? '
                         'WHERE media_type = ? AND folder = ?', (ready, media_type, folder))
            conn.commit()

    # -- TMDB links ------------------------------------------------------------
    # A series folder's TMDB show is the title's own TMDB id now
    # (models/media_title.py). These keep the shape the renames screen reads.

    def _titles(self):
        from models.media_title import MediaTitleStore
        return MediaTitleStore(self.db)

    def link(self, media_type: str, folder: str) -> Optional[Dict[str, Any]]:
        row = self._titles().get_by_folder(folder, media_type)
        if not row or row.get('tmdb_id') is None:
            return None
        by = row.get('tmdb_matched_by') or ''
        return {
            'media_type': media_type, 'folder': folder,
            'tmdb_id': row['tmdb_id'],
            'tmdb_name': row.get('tmdb_name') or row.get('title') or '',
            'tmdb_year': row.get('tmdb_year') or row.get('year'),
            'source': 'manual' if by == 'admin' else by,
            'linked_by': row.get('tmdb_picked_by'),
            'linked_at': row.get('tmdb_matched_at'),
        }

    def save_link(self, media_type: str, folder: str, tmdb_id: int, name: str,
                  year: Optional[int], source: str = 'manual',
                  linked_by: Optional[str] = None) -> Tuple[bool, str]:
        """Give the folder's title this TMDB show. Returns (done, why not)."""
        from models.media_title import MATCH_ADMIN, tmdb_kind_for
        from services.local_library import year_of
        titles = self._titles()
        row = titles.get_by_folder(folder, media_type)
        if row is None:
            title_id = titles.add_local(media_type, folder,
                                        title=_without_year(folder), year=year_of(folder))
        else:
            title_id = row['id']
        if not title_id:
            return False, 'Could not record the title'
        matched_by = MATCH_ADMIN if source == 'manual' else source
        return titles.set_tmdb(title_id, tmdb_kind_for(media_type) or 'tv', tmdb_id,
                               matched_by, name=name, year=year, by=linked_by)

    def remove_link(self, media_type: str, folder: str) -> bool:
        """Back to being matched automatically (Sonarr's ids, or a search)."""
        row = self._titles().get_by_folder(folder, media_type)
        if not row:
            return False
        return self._titles().clear_tmdb(row['id'])

    # -- titles taken from TMDB ------------------------------------------------

    def episode_titles(self, media_type: str, folder: str) -> Dict[tuple, Dict[str, Any]]:
        """{(season, episode): row} for one series folder."""
        with self.db.get_connection() as conn:
            rows = conn.execute('SELECT * FROM episode_title WHERE media_type = ? AND folder = ?',
                                (media_type, folder)).fetchall()
        return {(r['season'], r['episode']): dict(r) for r in rows}

    def tmdb_titled_folders(self, media_type: str) -> List[str]:
        with self.db.get_connection() as conn:
            rows = conn.execute("SELECT DISTINCT folder FROM episode_title "
                                "WHERE media_type = ? AND source = 'tmdb'",
                                (media_type,)).fetchall()
        return [r['folder'] for r in rows]

    def record_title(self, media_type: str, folder: str, season: int, episode: int,
                     title: str, source: str, file_name: str) -> None:
        with self.db.get_connection() as conn:
            conn.execute('''
                INSERT INTO episode_title (media_type, folder, season, episode, title,
                    source, file_name, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(media_type, folder, season, episode) DO UPDATE SET
                    title = excluded.title, source = excluded.source,
                    file_name = excluded.file_name, updated_at = excluded.updated_at
            ''', (media_type, folder, season, episode, title, source, file_name, _now()))
            conn.commit()

    def forget_title(self, media_type: str, folder: str, season: int, episode: int) -> None:
        with self.db.get_connection() as conn:
            conn.execute('DELETE FROM episode_title WHERE media_type = ? AND folder = ? '
                         'AND season = ? AND episode = ?', (media_type, folder, season, episode))
            conn.commit()


def _without_year(folder: str) -> str:
    return re.sub(r'\s*\(\d{4}\)\s*$', '', folder or '') or folder


def _json(raw: Any, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default
