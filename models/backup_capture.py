#!/usr/bin/env python3
"""
The backup index.

Three tables, and none of them is the source of truth. The tree under
BACKUP_PATH is; this is a queryable view over it that can be thrown away and
rebuilt by walking the disk. That is deliberate — the previous shape treated
the database as authoritative over a disk it had largely lost track of, and
what it lost track of was unrecoverable.

    backup_capture        one displaced copy, at one moment
    backup_capture_file   the files inside it
    backup_capture_key    which slots it belongs to (>1 for a double episode)
"""

import json
import re
from typing import Any, Dict, List, Optional, Tuple

#: The episode half of a slot key: "shows|example_show|S01E02".
_SLOT_CODE_RE = re.compile(r'\|S(\d{2,4})E(\d{2,4})$')


def _swap_text(value: Any) -> Optional[str]:
    """The swap details as stored: JSON text, or nothing."""
    if value in (None, '', {}):
        return None
    return value if isinstance(value, str) else json.dumps(value, default=str)


#: Keeps only the movies and episodes that hold at least one pinned version.
_PINNED_ONLY = 'HAVING MAX(c.pinned) = 1'


def _with_swap(row: Optional[Dict]) -> Optional[Dict]:
    """A capture row with its swap details read back into a dict."""
    if row is None:
        return None
    raw = row.get('swap')
    if isinstance(raw, str) and raw:
        try:
            row['swap'] = json.loads(raw)
        except ValueError:
            row['swap'] = None
    elif not raw:
        row['swap'] = None
    return row


def _episode_from_slot_key(slot_key: Optional[str]) -> Tuple[Optional[int], Optional[int]]:
    """
    Season and episode as the SLOT states them, or (None, None) for a movie.

    The slot key is the authority on which episode a summary row is about. The
    capture's own columns are not: a double episode lives under S01E01 and is
    registered against both slots, so reading them made the S01E02 row claim to
    be S01E01.
    """
    match = _SLOT_CODE_RE.search(slot_key or '')
    if not match:
        return None, None
    return int(match.group(1)), int(match.group(2))


class BackupCapture:
    """Reads and writes the backup index."""

    def __init__(self, db_manager):
        self.db = db_manager

    # ---- writing ----------------------------------------------------------

    def upsert(self, record: Dict, files: List[Dict], slot_keys: List[str]) -> str:
        """
        Write one capture and everything under it, replacing any previous rows.

        Replace rather than append, so a rebuild is idempotent: running it twice
        leaves the same index rather than duplicating every capture.
        """
        capture_id = record['capture_id']
        with self.db.get_connection() as conn:
            conn.execute('DELETE FROM backup_capture_file WHERE capture_id = ?', (capture_id,))
            conn.execute('DELETE FROM backup_capture_key WHERE capture_id = ?', (capture_id,))
            conn.execute('DELETE FROM backup_capture WHERE capture_id = ?', (capture_id,))
            conn.execute('''
                INSERT INTO backup_capture (
                    capture_id, library, title, season_number, episode_number,
                    release_year, slot_key, capture_path, captured_at,
                    source_transfer_id, source_ref, reason, kind,
                    file_count, total_size, pinned, status, restored_at,
                    restored_by_kind, restored_by_name, restored_by_account_id,
                    media_title_id, run_id, origin, swap, checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          ?, ?, ?, ?, ?)
            ''', (
                capture_id,
                record.get('library'),
                record.get('title'),
                record.get('season_number'),
                record.get('episode_number'),
                record.get('release_year'),
                record.get('slot_key'),
                record.get('capture_path'),
                record.get('captured_at'),
                record.get('source_transfer_id'),
                record.get('source_ref'),
                record.get('reason'),
                record.get('kind', 'slot'),
                record.get('file_count', 0),
                record.get('total_size', 0),
                1 if record.get('pinned') else 0,
                record.get('status', 'present'),
                record.get('restored_at'),
                # Carried across the delete-and-reinsert, or a rebuild of the
                # index would quietly erase who put a version back — the one
                # question the restore attribution exists to answer.
                record.get('restored_by_kind'),
                record.get('restored_by_name'),
                record.get('restored_by_account_id'),
                # Which title it is, by the title table's own id. Carried
                # across the delete-and-reinsert like the rest: this used to be
                # dropped here, so every re-index forgot the title and a
                # renamed folder could no longer be followed.
                record.get('media_title_id'),
                record.get('run_id'),
                record.get('origin'),
                _swap_text(record.get('swap')),
                record.get('checked_at'),
            ))

            if files:
                conn.executemany('''
                    INSERT INTO backup_capture_file (
                        capture_id, relative_path, original_path, file_size,
                        modified_time, is_media, library_path, role,
                        season_number, episode_number, media_file_id,
                        path_source, quick_hash
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', [
                    (
                        capture_id,
                        f['relative_path'],
                        f.get('original_path') or '',
                        f.get('file_size', 0),
                        f.get('modified_time', 0),
                        1 if f.get('is_media') else 0,
                        f.get('library_path') or None,
                        f.get('role'),
                        f.get('season_number'),
                        f.get('episode_number'),
                        f.get('media_file_id'),
                        f.get('path_source'),
                        f.get('quick_hash'),
                    )
                    for f in files
                ])

            if slot_keys:
                conn.executemany(
                    'INSERT OR IGNORE INTO backup_capture_key (capture_id, slot_key) VALUES (?, ?)',
                    [(capture_id, key) for key in dict.fromkeys(slot_keys)],
                )
            conn.commit()
        return capture_id

    #: Columns `update()` will write. The SET clause is built by interpolating
    #: key names into SQL, which parameter binding cannot protect, so the names
    #: are checked against this rather than trusted. Every caller today passes
    #: literals; the allowlist is what keeps that true when one does not.
    UPDATABLE_COLUMNS = frozenset({
        'pinned', 'status', 'restored_at', 'reason',
        'restored_by_kind', 'restored_by_name', 'restored_by_account_id',
        'media_title_id', 'run_id', 'origin', 'swap', 'checked_at',
    })

    def update(self, capture_id: str, updates: Dict) -> bool:
        allowed = {k: v for k, v in (updates or {}).items() if k in self.UPDATABLE_COLUMNS}
        if 'swap' in allowed:
            allowed['swap'] = _swap_text(allowed['swap'])
        rejected = set(updates or {}) - set(allowed)
        if rejected:
            print(f"⚠️  Ignoring unknown backup_capture column(s): {', '.join(sorted(rejected))}")
        if not allowed:
            return False
        clause = ', '.join(f"{k} = ?" for k in allowed)
        values = list(allowed.values()) + [capture_id]
        with self.db.get_connection() as conn:
            cursor = conn.execute(
                f'UPDATE backup_capture SET {clause} WHERE capture_id = ?', values
            )
            conn.commit()
            return cursor.rowcount > 0

    def delete(self, capture_id: str) -> bool:
        with self.db.get_connection() as conn:
            conn.execute('DELETE FROM backup_capture_file WHERE capture_id = ?', (capture_id,))
            conn.execute('DELETE FROM backup_capture_key WHERE capture_id = ?', (capture_id,))
            cursor = conn.execute('DELETE FROM backup_capture WHERE capture_id = ?', (capture_id,))
            conn.commit()
            return cursor.rowcount > 0

    def clear(self) -> None:
        """Drop the whole index. Only a rebuild does this, immediately before
        repopulating it from the tree."""
        with self.db.get_connection() as conn:
            conn.execute('DELETE FROM backup_capture_file')
            conn.execute('DELETE FROM backup_capture_key')
            conn.execute('DELETE FROM backup_capture')
            conn.commit()

    # ---- reading ----------------------------------------------------------

    def get(self, capture_id: str) -> Optional[Dict]:
        with self.db.get_connection() as conn:
            row = conn.execute(
                'SELECT * FROM backup_capture WHERE capture_id = ?', (capture_id,)
            ).fetchone()
            return _with_swap(dict(row)) if row else None

    def files(self, capture_id: str) -> List[Dict]:
        with self.db.get_connection() as conn:
            rows = conn.execute(
                'SELECT relative_path, original_path, file_size, modified_time, is_media, '
                'library_path, role, season_number, episode_number, media_file_id, '
                'path_source, quick_hash '
                'FROM backup_capture_file WHERE capture_id = ? ORDER BY is_media DESC, relative_path',
                (capture_id,)
            ).fetchall()
            return [dict(r) for r in rows]

    def files_for(self, capture_ids: List[str]) -> Dict[str, List[Dict]]:
        """The files of several versions in one read, keyed by version."""
        out: Dict[str, List[Dict]] = {capture_id: [] for capture_id in capture_ids}
        ids = list(out)
        with self.db.get_connection() as conn:
            for start in range(0, len(ids), 400):
                batch = ids[start:start + 400]
                for row in conn.execute(
                        'SELECT capture_id, relative_path, original_path, file_size, '
                        'modified_time, is_media, library_path, role, season_number, '
                        'episode_number, media_file_id, path_source, quick_hash '
                        'FROM backup_capture_file '
                        f"WHERE capture_id IN ({','.join('?' * len(batch))}) "
                        'ORDER BY is_media DESC, relative_path', batch).fetchall():
                    data = dict(row)
                    out[data.pop('capture_id')].append(data)
        return out

    def captures_for_slot(self, slot_key: str) -> List[Dict]:
        """
        Every version of one slot, newest first.

        Joined through backup_capture_key rather than filtered on the capture's
        own slot_key, so a double episode's capture is returned for both of the
        episodes it holds.
        """
        with self.db.get_connection() as conn:
            rows = conn.execute('''
                SELECT c.* FROM backup_capture c
                JOIN backup_capture_key k ON k.capture_id = c.capture_id
                WHERE k.slot_key = ?
                ORDER BY c.captured_at DESC, c.capture_id DESC
            ''', (slot_key,)).fetchall()
            return [_with_swap(dict(r)) for r in rows]

    def slots(self, library: Optional[str] = None, title: Optional[str] = None,
              season: Optional[int] = None, search: Optional[str] = None,
              limit: int = 500, offset: int = 0, sort: str = 'recent',
              pinned: bool = False) -> List[Dict]:
        """
        One row per slot that has captures, with its version count and size.

        This is the list the Backups page renders. Grouping happens in SQL
        because the answer is a summary — pulling every capture back to count
        them in Python is the shape that made the old page slow.
        """
        where = ["c.kind = 'slot'"]
        params: List = []
        if library:
            where.append('c.library = ?')
            params.append(library)
        if title:
            where.append('c.title = ?')
            params.append(title)
        if season is not None:
            where.append('c.season_number = ?')
            params.append(season)
        if search:
            where.append('LOWER(c.title) LIKE ?')
            params.append(f"%{search.lower()}%")

        # Reclaiming space means finding what is big, not what is recent, so
        # the list can be ordered either way.
        #
        # Both carry a tie-break on the newest capture id, which is stamped to
        # the millisecond. Without one, two versions written in the same
        # millisecond — an ordinary season sync — sort arbitrarily, so the same
        # page reloaded twice can list them in a different order. The id sorts
        # lexicographically in timestamp order, so it also breaks the tie the
        # right way round rather than merely consistently.
        newest = 'MAX(c.capture_id) DESC'
        order = (f'total_size DESC, {newest}' if sort == 'size'
                 else f'latest_captured_at DESC, {newest}')

        query = f'''
            SELECT
                k.slot_key                     AS slot_key,
                MIN(c.library)                 AS library,
                MIN(c.title)                   AS title,
                MIN(c.season_number)           AS season_number,
                MIN(c.episode_number)          AS episode_number,
                MIN(c.release_year)            AS release_year,
                COUNT(DISTINCT c.capture_id)   AS version_count,
                SUM(c.total_size)              AS total_size,
                MAX(c.captured_at)             AS latest_captured_at,
                MAX(c.pinned)                  AS has_pinned
            FROM backup_capture c
            JOIN backup_capture_key k ON k.capture_id = c.capture_id
            WHERE {' AND '.join(where)}
            GROUP BY k.slot_key
            {_PINNED_ONLY if pinned else ''}
            ORDER BY {order}
            LIMIT ? OFFSET ?
        '''
        params.extend([limit, offset])
        with self.db.get_connection() as conn:
            rows = [dict(r) for r in conn.execute(query, params).fetchall()]

        # Season and episode come from the slot key, not from the capture's own
        # columns. A double episode is filed under S01E01 and registered against
        # both slots, so `MIN(c.episode_number)` answered 1 for the S01E02 group
        # as well — and the page listed the same episode twice.
        for row in rows:
            season, episode = _episode_from_slot_key(row.get('slot_key'))
            if season is not None:
                row['season_number'] = season
                row['episode_number'] = episode
        return rows

    def count_slots(self, library: Optional[str] = None, title: Optional[str] = None,
                    season: Optional[int] = None, search: Optional[str] = None,
                    pinned: bool = False) -> int:
        where = ["c.kind = 'slot'"]
        params: List = []
        if library:
            where.append('c.library = ?')
            params.append(library)
        if title:
            where.append('c.title = ?')
            params.append(title)
        if season is not None:
            where.append('c.season_number = ?')
            params.append(season)
        if search:
            where.append('LOWER(c.title) LIKE ?')
            params.append(f"%{search.lower()}%")
        query = f'''
            SELECT COUNT(*) FROM (
                SELECT k.slot_key FROM backup_capture c
                JOIN backup_capture_key k ON k.capture_id = c.capture_id
                WHERE {' AND '.join(where)}
                GROUP BY k.slot_key
                {_PINNED_ONLY if pinned else ''}
            )
        '''
        with self.db.get_connection() as conn:
            return conn.execute(query, params).fetchone()[0]

    def titles(self, library: Optional[str] = None, pinned: bool = False) -> List[Dict]:
        """
        The tree's second level: every title holding captures.

        With `pinned`, only the titles that hold a pinned version. The counts
        still cover every version of the title, as they do in the slot list.
        """
        where = ["kind = 'slot'"]
        params: List = []
        if library:
            where.append('library = ?')
            params.append(library)
        query = f'''
            SELECT library, title,
                   COUNT(*) AS capture_count,
                   SUM(total_size) AS total_size,
                   MAX(captured_at) AS latest_captured_at
            FROM backup_capture
            WHERE {' AND '.join(where)}
            GROUP BY library, title
            {'HAVING MAX(pinned) = 1' if pinned else ''}
            ORDER BY library, title
        '''
        with self.db.get_connection() as conn:
            return [dict(r) for r in conn.execute(query, params).fetchall()]

    def seasons(self, library: str, title: str) -> List[Dict]:
        with self.db.get_connection() as conn:
            rows = conn.execute('''
                SELECT season_number,
                       COUNT(DISTINCT slot_key) AS slot_count,
                       COUNT(*) AS capture_count,
                       SUM(total_size) AS total_size
                FROM backup_capture
                WHERE kind = 'slot' AND library = ? AND title = ?
                GROUP BY season_number
                ORDER BY season_number
            ''', (library, title)).fetchall()
            return [dict(r) for r in rows]

    def recent(self, limit: int = 50) -> List[Dict]:
        with self.db.get_connection() as conn:
            rows = conn.execute(
                'SELECT * FROM backup_capture ORDER BY captured_at DESC, capture_id DESC LIMIT ?', (limit,)
            ).fetchall()
            return [_with_swap(dict(r)) for r in rows]

    def by_kind(self, kind: str, limit: int = 500) -> List[Dict]:
        with self.db.get_connection() as conn:
            rows = conn.execute(
                'SELECT * FROM backup_capture WHERE kind = ? ORDER BY captured_at DESC, capture_id DESC LIMIT ?',
                (kind, limit)
            ).fetchall()
            return [_with_swap(dict(r)) for r in rows]

    def totals(self) -> Dict:
        with self.db.get_connection() as conn:
            row = conn.execute('''
                SELECT
                    COUNT(*)                                          AS capture_count,
                    COALESCE(SUM(total_size), 0)                      AS total_size,
                    COALESCE(SUM(file_count), 0)                      AS file_count,
                    COALESCE(SUM(CASE WHEN pinned = 1 THEN 1 END), 0) AS pinned_count,
                    COALESCE(SUM(CASE WHEN kind = 'unsorted' THEN 1 END), 0) AS unsorted_count
                FROM backup_capture
            ''').fetchone()
            totals = dict(row)
            slots = conn.execute(
                "SELECT COUNT(*) FROM (SELECT slot_key FROM backup_capture_key GROUP BY slot_key)"
            ).fetchone()[0]
            totals['slot_count'] = slots
            return totals

    def _slot_keys_for(self, capture_id: str) -> List[str]:
        with self.db.get_connection() as conn:
            rows = conn.execute(
                'SELECT slot_key FROM backup_capture_key WHERE capture_id = ?', (capture_id,)
            ).fetchall()
            return [r['slot_key'] for r in rows]

    def slot_keys_for(self, capture_id: str) -> List[str]:
        return self._slot_keys_for(capture_id)

    def all_slot_keys(self) -> Dict[str, List[str]]:
        """Every version's slots, in one read: version id -> its slot keys."""
        out: Dict[str, List[str]] = {}
        with self.db.get_connection() as conn:
            for row in conn.execute(
                    'SELECT capture_id, slot_key FROM backup_capture_key').fetchall():
                out.setdefault(row['capture_id'], []).append(row['slot_key'])
        return out

    def files_without_path(self) -> List[Dict]:
        """Files of versions kept before 2.4.6, which only know an absolute path."""
        with self.db.get_connection() as conn:
            rows = conn.execute(
                "SELECT capture_id, relative_path, original_path FROM backup_capture_file "
                "WHERE library_path IS NULL AND COALESCE(original_path, '') != ''").fetchall()
            return [dict(r) for r in rows]

    def files_missing_library_path(self) -> List[Dict]:
        """
        Files of identified versions that do not know their place in the
        library yet, each with what its version knows about itself.
        """
        with self.db.get_connection() as conn:
            rows = conn.execute(
                "SELECT f.capture_id, f.relative_path, c.kind, c.library, c.title, "
                "c.media_title_id, c.season_number, c.episode_number "
                "FROM backup_capture_file f JOIN backup_capture c "
                "ON c.capture_id = f.capture_id "
                "WHERE f.library_path IS NULL AND c.kind IN ('slot', 'extras') "
                "AND COALESCE(c.library, '') != '' AND COALESCE(c.title, '') != ''").fetchall()
            return [dict(r) for r in rows]

    def set_file_facts(self, capture_id: str, relative_path: str, library_path: Optional[str],
                       role: Optional[str], season: Optional[int],
                       episode: Optional[int], path_source: Optional[str] = None) -> None:
        """
        Write what a kept file is. `path_source` says where its library path
        came from: 'recorded' (written down when it was kept) or 'derived'
        (worked out later from the folder the version sits in).
        """
        with self.db.get_connection() as conn:
            conn.execute(
                'UPDATE backup_capture_file SET library_path = COALESCE(?, library_path), '
                'role = ?, season_number = COALESCE(?, season_number), '
                'episode_number = COALESCE(?, episode_number), '
                'path_source = COALESCE(?, path_source) '
                'WHERE capture_id = ? AND relative_path = ?',
                (library_path, role, season, episode,
                 path_source if library_path else None, capture_id, relative_path))
            conn.commit()

    def set_file_links(self, links: List[Tuple[str, str, Optional[int], Optional[str]]]) -> None:
        """
        Link kept files to the media file index and store their fingerprint.

        Each entry is (version id, file name, media_file id, quick hash); a
        None leaves that column as it is.
        """
        if not links:
            return
        with self.db.get_connection() as conn:
            conn.executemany(
                'UPDATE backup_capture_file SET '
                'media_file_id = COALESCE(?, media_file_id), '
                'quick_hash = COALESCE(?, quick_hash) '
                'WHERE capture_id = ? AND relative_path = ?',
                [(media_file_id, quick_hash, capture_id, relative_path)
                 for capture_id, relative_path, media_file_id, quick_hash in links])
            conn.commit()

    def settle_path_sources(self) -> None:
        """
        Say where each library path came from, for files that do not say yet.

        A version the engine made (it has a run) had its paths written down as
        it was kept. A version from before the engine had its paths worked out
        afterwards.
        """
        with self.db.get_connection() as conn:
            conn.execute(
                "UPDATE backup_capture_file SET path_source = CASE WHEN capture_id IN "
                "(SELECT capture_id FROM backup_capture WHERE COALESCE(run_id, '') != '') "
                "THEN 'recorded' ELSE 'derived' END "
                "WHERE path_source IS NULL AND library_path IS NOT NULL")
            conn.commit()

    def mark_checked(self, when: str) -> None:
        """Every version in the index was compared with its folder at `when`."""
        with self.db.get_connection() as conn:
            conn.execute('UPDATE backup_capture SET checked_at = ?', (when,))
            conn.commit()

    def all_files(self) -> Dict[str, List[Dict]]:
        """Every kept file in the index, in one read, keyed by version."""
        out: Dict[str, List[Dict]] = {}
        with self.db.get_connection() as conn:
            for row in conn.execute(
                    'SELECT capture_id, relative_path, file_size, modified_time, is_media, '
                    'library_path, role, season_number, episode_number, media_file_id, '
                    'path_source, quick_hash FROM backup_capture_file '
                    'ORDER BY is_media DESC, relative_path').fetchall():
                data = dict(row)
                out.setdefault(data.pop('capture_id'), []).append(data)
        return out

    def library_file_for(self, media_title_id: Optional[int], season: Optional[int],
                         episode: Optional[int]) -> Optional[Dict]:
        """
        The row of the media file index that holds this movie or episode now.

        A double-episode file answers for both of its episodes. None when the
        title is not linked, the library holds no such file, or this database
        has no media file index yet.
        """
        if media_title_id is None:
            return None
        sql = ("SELECT id, rel_path, size, mtime, quick_hash FROM media_file "
               "WHERE media_title_id = ? AND state != 'removed' AND placeholder = 0 ")
        params: List = [media_title_id]
        if episode is None:
            sql += 'AND season IS NULL '
        else:
            sql += ('AND season = ? AND episode <= ? '
                    'AND COALESCE(episode_last, episode) >= ? ')
            params.extend([season, episode, episode])
        try:
            with self.db.get_connection() as conn:
                row = conn.execute(sql + 'ORDER BY size DESC LIMIT 1', params).fetchone()
        except Exception:  # noqa: BLE001 - no such table on a database not carried yet
            return None
        return dict(row) if row else None

    def without_title(self) -> List[Dict]:
        """Versions that name a title folder but are not linked to the title table."""
        with self.db.get_connection() as conn:
            rows = conn.execute(
                "SELECT capture_id, library, title FROM backup_capture "
                "WHERE media_title_id IS NULL AND COALESCE(title, '') != '' "
                "AND COALESCE(library, '') != ''").fetchall()
            return [dict(r) for r in rows]

    def breakdown(self) -> Dict:
        """
        Where the space in Backups goes: by library, by why it was kept, by kind.

        Counted in SQL from the index, so the page never has to load every
        version to draw its totals.
        """
        def rows(sql: str) -> List[Dict]:
            return [dict(r) for r in conn.execute(sql).fetchall()]

        with self.db.get_connection() as conn:
            return {
                'by_library': rows(
                    "SELECT COALESCE(NULLIF(library, ''), 'none') AS library, "
                    "COUNT(*) AS versions, COALESCE(SUM(total_size), 0) AS size, "
                    "COUNT(DISTINCT title) AS titles "
                    "FROM backup_capture GROUP BY 1 ORDER BY size DESC"),
                'by_reason': rows(
                    "SELECT COALESCE(NULLIF(reason, ''), 'unknown') AS reason, "
                    "COUNT(*) AS versions, COALESCE(SUM(total_size), 0) AS size "
                    "FROM backup_capture GROUP BY 1 ORDER BY size DESC"),
                'by_kind': rows(
                    "SELECT kind, COUNT(*) AS versions, "
                    "COALESCE(SUM(total_size), 0) AS size, "
                    "COALESCE(SUM(CASE WHEN pinned = 1 THEN 1 END), 0) AS pinned "
                    "FROM backup_capture GROUP BY kind ORDER BY size DESC"),
                'largest_titles': rows(
                    "SELECT library, title, COUNT(*) AS versions, "
                    "COALESCE(SUM(total_size), 0) AS size FROM backup_capture "
                    "WHERE COALESCE(title, '') != '' GROUP BY library, title "
                    "ORDER BY size DESC LIMIT 10"),
            }

    def for_title(self, library: str, title: str, media_title_id: Optional[int] = None,
                  season: Optional[int] = None) -> List[Dict]:
        """
        Every version kept for one title, newest first.

        Matched on the title table's id when the version has one, so a title
        whose folder was renamed keeps its history; on the folder name
        otherwise. `season` narrows it to that season's episodes.
        """
        conditions = ['library = ?']
        params: List = [library]
        if media_title_id is not None:
            conditions.append('(media_title_id = ? OR (media_title_id IS NULL AND title = ?))')
            params.extend([media_title_id, title])
        else:
            conditions.append('title = ?')
            params.append(title)
        if season is not None:
            conditions.append('season_number = ?')
            params.append(season)
        with self.db.get_connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM backup_capture WHERE {' AND '.join(conditions)} "
                "ORDER BY captured_at DESC, capture_id DESC", params).fetchall()
            return [_with_swap(dict(r)) for r in rows]

    def captures_for_slots(self, slot_keys: List[str]) -> List[Dict]:
        """Every capture belonging to any of these slots."""
        if not slot_keys:
            return []
        placeholders = ','.join('?' * len(slot_keys))
        with self.db.get_connection() as conn:
            rows = conn.execute(f'''
                SELECT DISTINCT c.* FROM backup_capture c
                JOIN backup_capture_key k ON k.capture_id = c.capture_id
                WHERE k.slot_key IN ({placeholders})
                ORDER BY c.captured_at DESC, c.capture_id DESC
            ''', slot_keys).fetchall()
            return [_with_swap(dict(r)) for r in rows]

    def get_many(self, capture_ids: List[str]) -> List[Dict]:
        if not capture_ids:
            return []
        placeholders = ','.join('?' * len(capture_ids))
        with self.db.get_connection() as conn:
            rows = conn.execute(
                f'SELECT * FROM backup_capture WHERE capture_id IN ({placeholders})',
                capture_ids,
            ).fetchall()
            return [_with_swap(dict(r)) for r in rows]
