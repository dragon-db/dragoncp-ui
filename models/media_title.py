#!/usr/bin/env python3
"""
One row per title (a show or a film), and the only place that says which
folder it lives in.

Every link between tables in this application used to be a title string, and
title strings do not survive the trip. Measured on the production database
before this table existed:

    sonarr_webhook.series_title -> transfers.folder_name       2 of 59
    sonarr_webhook.series_title -> transfers.parsed_title     45 of 59
    transfers.folder_name       -> backup_capture.title       39 of 117

The cause is not sloppiness. A library folder is derived from a title by
stripping the characters a filesystem cannot hold and appending a year, and
that transformation cannot be reversed:

    Example Show: The Sequel   ->   Example Show - The Sequel (2024)

So a mapping already existed here. It was simply never written down — it was
re-guessed by string munging at every call site, and the guesses disagreed
between tables. `local_folder` is that mapping, stored once.

Every title, not only the services'
-----------------------------------
Sonarr and Radarr do not know every folder here (about half the folders on
the machine this was written for), and they know titles with no folder here.
Both get a row. `source` says who knows the title: `sonarr`, `radarr`, or
`local` for a folder only this media server holds, found by the folder scan
and carrying no service id. When Sonarr or Radarr later lists a local-only
title, that same row is taken over — matched by TMDB id, or by its folder —
so whatever hangs off it stays attached.

`presence` (a column SQLite works out from the folder) says which rows are
here: `local`, `arr_only` (only in Sonarr's or Radarr's list) or `gone` (a
local-only title whose folder was deleted, kept for its file history). The
Media index lists `local` only; `arr_only` rows are for the Library tab, the
sync's webhook path and Seerr's arrivals.

What anchors a service title
----------------------------
`external_id` is the service's *external* identifier — `tvdbId` for Sonarr,
`tmdbId` for Radarr. Both survive the three things that break every other
candidate:

  * a title changing upstream. `tvdb_id` 900001 was recorded under two
    different spellings a week apart; the id never moved.
  * a title being removed and re-added. The service's own row id is *not*
    reused — Radarr's 90 films span ids 117 to 576, leaving 486 permanent
    holes — so a re-added film comes back with a new one.
  * the service being rebuilt from scratch.

`service_item_id` — Sonarr's `seriesId`, Radarr's `movieId` — is kept because
the queue endpoints need it, but it is a **cache**. Nothing joins on it, and
anything that reads it must be able to re-resolve it from `external_id` when
the service answers 404.

TMDB: the one id every title can have
-------------------------------------
`tmdb_id` (with `tmdb_kind` movie | tv, because a film and a show can share a
number) comes from Radarr's own id, from Sonarr's catalogue, from a person's
pick, or from a TMDB search on the folder name that found exactly one result
with the same name and year. `tmdb_matched_by` says which, so a wrong
automatic match can be seen and fixed. Nothing automatic overwrites a
person's pick; `admin` with no id means a person said this title has no TMDB
entry, and the automatic search leaves it alone.

What is deliberately not here
-----------------------------
A sync status column. Status is derived at read time from the facts recorded
elsewhere, because a stored status is wrong the moment anything happens
outside this application — a manual sync, a file removed on disk. Caches that
do exist carry `refreshed_at` so a reader can see how old the answer is.
"""

import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

SOURCE_SONARR = 'sonarr'
SOURCE_RADARR = 'radarr'
SOURCE_LOCAL = 'local'
#: The services a title can come from. `local` is not one: it has no service
#: to ask, so the Library, Queue and History views never list it.
SOURCES = (SOURCE_SONARR, SOURCE_RADARR)

#: The `presence` column (models/database.py works it out from the folder).
#: The Media index shows and counts `local` titles only; `arr_only` ones are
#: kept for the Library tab, the sync and Seerr.
PRESENCE_LOCAL = 'local'
PRESENCE_ARR_ONLY = 'arr_only'
PRESENCE_GONE = 'gone'

#: Why a TMDB id was not given: another title holds it, and its claim is as
#: strong. Both titles may be one show in two folders.
TMDB_TAKEN = 'Another title already has this TMDB id'

#: Over `media_title t`: a title with a folder here and no TMDB id whose TMDB
#: entry (tmdb_clash_*) another title with a folder here holds. One show,
#: two folders; or a wrong match on the other folder.
SPLIT_LOSER = (
    "t.tmdb_id IS NULL AND t.local_folder IS NOT NULL AND t.tmdb_clash_id IS NOT NULL "
    "AND EXISTS (SELECT 1 FROM media_title o WHERE o.tmdb_kind = t.tmdb_clash_kind "
    "AND o.tmdb_id = t.tmdb_clash_id AND o.id != t.id AND o.local_folder IS NOT NULL)"
)
#: The other side: the title holding the entry a SPLIT_LOSER wants.
SPLIT_HOLDER = (
    "t.tmdb_id IS NOT NULL AND t.local_folder IS NOT NULL "
    "AND EXISTS (SELECT 1 FROM media_title o WHERE o.tmdb_clash_kind = t.tmdb_kind "
    "AND o.tmdb_clash_id = t.tmdb_id AND o.id != t.id AND o.tmdb_id IS NULL "
    "AND o.local_folder IS NOT NULL)"
)

#: Which external identifier each source is keyed by. Written down rather than
#: inferred so a third source cannot quietly pick a weaker one.
EXTERNAL_ID_FIELD = {
    SOURCE_SONARR: 'tvdbId',
    SOURCE_RADARR: 'tmdbId',
}

#: Which library folders each service's titles can live in.
MEDIA_TYPES_FOR = {
    SOURCE_SONARR: ('tvshows', 'anime'),
    SOURCE_RADARR: ('movies',),
}

TMDB_MOVIE = 'movie'
TMDB_TV = 'tv'

#: How strongly a TMDB id is known. Something weaker never replaces something
#: stronger; a person's pick is the strongest.
MATCH_AUTO = 'auto'
MATCH_ADMIN = 'admin'
_MATCH_RANK = {MATCH_AUTO: 1, SOURCE_SONARR: 2, SOURCE_RADARR: 2, MATCH_ADMIN: 3}

#: Rows that point at a title. A merge of two rows moves them all; a table
#: that does not exist yet is skipped.
CHILD_LINKS = (
    ('transfers', 'media_title_id'),
    ('backup_capture', 'media_title_id'),
    ('backup_run', 'media_title_id'),
    ('media_title_season', 'media_title_id'),
    ('media_file', 'media_title_id'),
)

_SERVICE_FIELDS = (
    'media_type', 'service_item_id', 'service_item_id_seen_at',
    'title', 'year', 'title_slug', 'imdb_id', 'local_folder',
    'present_in_service', 'last_seen_in_service_at',
)


def tmdb_kind_for(media_type: Optional[str]) -> Optional[str]:
    """TMDB's side for a library: films are `movie`; TV and anime are `tv`."""
    if media_type == 'movies':
        return TMDB_MOVIE
    if media_type in ('tvshows', 'anime'):
        return TMDB_TV
    return None


def _escape_like(term: str) -> str:
    """A person's search text with LIKE's wildcards made literal."""
    return term.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def _title_state_sql() -> Dict[str, str]:
    """SQL for each TMDB state a title can be in, over `media_title t`. Same rules as summary()."""
    no_id_here = ("t.tmdb_id IS NULL AND t.local_folder IS NOT NULL "
                  f"AND (t.tmdb_matched_by IS NULL OR t.tmdb_matched_by != '{MATCH_ADMIN}') "
                  f"AND NOT ({SPLIT_LOSER})")
    return {
        'matched': 't.tmdb_id IS NOT NULL',
        # Both folders of a show in two folders, the matched one included.
        'split': f'(({SPLIT_LOSER}) OR ({SPLIT_HOLDER}))',
        'pick': f'({no_id_here} AND t.tmdb_searched_at IS NOT NULL)',
        'waiting': f'({no_id_here} AND t.tmdb_searched_at IS NULL)',
        'none': f"(t.tmdb_id IS NULL AND t.tmdb_matched_by = '{MATCH_ADMIN}')",
    }


def match_rank(matched_by: Optional[str]) -> int:
    return _MATCH_RANK.get(matched_by or '', 0)


def _now() -> str:
    return datetime.now().isoformat(timespec='seconds')


def _int(value: Any) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


class MediaTitleStore:
    """Reads and writes the title table. Never raises on a missing row."""

    def __init__(self, db_manager):
        self.db = db_manager

    # -- reading -------------------------------------------------------------

    def get(self, source: str, external_id: Any) -> Optional[Dict[str, Any]]:
        """One service title by its durable identity."""
        if not source or external_id in (None, ''):
            return None
        with self.db.get_connection() as conn:
            row = conn.execute(
                'SELECT * FROM media_title WHERE source = ? AND external_id = ?',
                (source, str(external_id)),
            ).fetchone()
        return dict(row) if row else None

    def get_by_id(self, media_title_id: int) -> Optional[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            row = conn.execute(
                'SELECT * FROM media_title WHERE id = ?', (media_title_id,)
            ).fetchone()
        return dict(row) if row else None

    def get_by_folder(self, local_folder: str,
                      media_type: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """
        A title by the folder it occupies.

        With a media type, a row of that type wins over one whose type is not
        known yet; a row of another type is never returned, because the same
        folder name in Movies and in TV is two different titles.
        """
        if not local_folder:
            return None
        with self.db.get_connection() as conn:
            if media_type:
                row = conn.execute(
                    'SELECT * FROM media_title WHERE local_folder = ? '
                    '   AND (media_type = ? OR media_type IS NULL) '
                    ' ORDER BY media_type IS NULL, updated_at DESC LIMIT 1',
                    (local_folder, media_type),
                ).fetchone()
            else:
                row = conn.execute(
                    'SELECT * FROM media_title WHERE local_folder = ? '
                    'ORDER BY updated_at DESC LIMIT 1',
                    (local_folder,),
                ).fetchone()
        return dict(row) if row else None

    def get_by_tmdb(self, kind: str, tmdb_id: Any) -> Optional[Dict[str, Any]]:
        tmdb_id = _int(tmdb_id)
        if not kind or tmdb_id is None:
            return None
        with self.db.get_connection() as conn:
            row = conn.execute(
                'SELECT * FROM media_title WHERE tmdb_kind = ? AND tmdb_id = ?',
                (kind, tmdb_id),
            ).fetchone()
        return dict(row) if row else None

    def list_items(self, source: Optional[str] = None,
                   media_type: Optional[str] = None) -> List[Dict[str, Any]]:
        sql = 'SELECT * FROM media_title'
        params: List[Any] = []
        where = []
        if source:
            where.append('source = ?')
            params.append(source)
        if media_type:
            where.append('media_type = ?')
            params.append(media_type)
        if where:
            sql += ' WHERE ' + ' AND '.join(where)
        sql += ' ORDER BY title COLLATE NOCASE'
        with self.db.get_connection() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def count(self) -> int:
        with self.db.get_connection() as conn:
            return conn.execute('SELECT COUNT(*) FROM media_title').fetchone()[0]

    def summary(self) -> Dict[str, Any]:
        """How many local titles each source holds, and how many have a TMDB id."""
        out: Dict[str, Any] = {'total': 0, 'by_source': {}, 'by_type': {},
                               'tmdb': {'matched': 0, 'by': {}, 'needs_pick': 0,
                                        'waiting': 0, 'none': 0, 'split': 0}}
        with self.db.get_connection() as conn:
            for row in conn.execute(
                    'SELECT source, COALESCE(media_type, \'\') AS media_type, '
                    '       tmdb_matched_by, tmdb_id IS NOT NULL AS has_id, '
                    '       local_folder IS NOT NULL AS on_disk, '
                    '       tmdb_searched_at IS NOT NULL AS searched, '
                    f'      ({SPLIT_LOSER}) AS split, COUNT(*) AS n '
                    '  FROM media_title t WHERE presence = ? GROUP BY 1, 2, 3, 4, 5, 6, 7',
                    (PRESENCE_LOCAL,)):
                n = row['n']
                out['total'] += n
                out['by_source'][row['source']] = out['by_source'].get(row['source'], 0) + n
                if row['media_type']:
                    out['by_type'][row['media_type']] = out['by_type'].get(row['media_type'], 0) + n
                if row['has_id']:
                    out['tmdb']['matched'] += n
                    by = row['tmdb_matched_by'] or ''
                    out['tmdb']['by'][by] = out['tmdb']['by'].get(by, 0) + n
                elif row['tmdb_matched_by'] == MATCH_ADMIN:
                    out['tmdb']['none'] += n
                elif row['split']:
                    # Another folder here holds its TMDB entry: one show in
                    # two folders (splits() names them).
                    out['tmdb']['split'] += n
                elif row['on_disk']:
                    # Searched and no single clear match: a person picks.
                    # Not searched yet: the next scan looks it up.
                    out['tmdb']['needs_pick' if row['searched'] else 'waiting'] += n
        return out

    def search(self, *, q: Optional[str] = None, media_type: Optional[str] = None,
               state: Optional[str] = None, sort: Optional[str] = None, limit: int = 50,
               offset: int = 0) -> Dict[str, Any]:
        """
        One page of local titles (a folder on the media server) for the Media
        index list, with how many files each has here, and how many titles
        each TMDB state holds under the same search (for the filter counts).

        `state`: `matched` (a TMDB id), `pick` (looked up, no single clear
        match), `waiting` (not looked up yet), `none` (a person said TMDB has
        nothing). Anything else is every title. `q` matches the folder, the
        title, the TMDB name, or a TMDB id. `sort`: `size` and `files` put the
        biggest first, `year` the newest; anything else is by name.
        """
        where: List[str] = ['t.presence = ?']
        params: List[Any] = [PRESENCE_LOCAL]
        if media_type:
            where.append('t.media_type = ?')
            params.append(media_type)
        text = (q or '').strip()
        if text:
            like = f"%{_escape_like(text)}%"
            clause = ("(t.local_folder LIKE ? ESCAPE '\\' OR t.title LIKE ? ESCAPE '\\' "
                      "OR t.tmdb_name LIKE ? ESCAPE '\\'")
            params.extend([like, like, like])
            if text.isdigit():
                clause += ' OR t.tmdb_id = ?'
                params.append(int(text))
            where.append(clause + ')')
        base = ' WHERE ' + ' AND '.join(where)
        conditions = _title_state_sql()
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        # Ties (and every title in `name`) fall back to the name, so a page never reshuffles.
        order = {'size': 'file_bytes DESC, ', 'files': 'file_count DESC, ',
                 'year': 'COALESCE(t.tmdb_year, t.year) IS NULL, '
                         'COALESCE(t.tmdb_year, t.year) DESC, '}.get(sort or '', '')
        with self.db.get_connection() as conn:
            counts_row = conn.execute(
                'SELECT COUNT(*) AS all_, '
                + ', '.join(f'SUM(CASE WHEN {sql} THEN 1 ELSE 0 END) AS {name}'
                            for name, sql in conditions.items())
                + f' FROM media_title t{base}', params).fetchone()
            filtered = base
            if state in conditions:
                filtered = base + ' AND ' + conditions[state]
            total = conn.execute(f'SELECT COUNT(*) FROM media_title t{filtered}',
                                 params).fetchone()[0]
            rows = conn.execute(
                'SELECT t.*, COALESCE(f.files, 0) AS file_count, '
                '       COALESCE(f.bytes, 0) AS file_bytes '
                '  FROM media_title t '
                '  LEFT JOIN (SELECT media_title_id, COUNT(*) AS files, SUM(size) AS bytes '
                "               FROM media_file WHERE state != 'removed' "
                '              GROUP BY media_title_id) f ON f.media_title_id = t.id'
                f'{filtered} ORDER BY {order}COALESCE(t.local_folder, t.title) COLLATE NOCASE, '
                't.id LIMIT ? OFFSET ?', [*params, limit, offset]).fetchall()
        counts = {'all': int(counts_row['all_'] or 0)}
        counts.update({name: int(counts_row[name] or 0) for name in conditions})
        return {'rows': [dict(r) for r in rows], 'total': int(total), 'counts': counts,
                'limit': limit, 'offset': offset}

    def splits(self) -> List[Dict[str, Any]]:
        """
        Shows in more than one folder here: for each TMDB entry, the title
        that holds it, then the titles that were refused it or lost it.
        """
        brief = lambda r: {'id': r['id'], 'folder': r['local_folder'],  # noqa: E731
                           'media_type': r['media_type'], 'source': r['source']}
        groups: Dict[Tuple[str, int], Dict[str, Any]] = {}
        with self.db.get_connection() as conn:
            for row in conn.execute(
                    'SELECT t.id, t.local_folder, t.media_type, t.source, '
                    '       t.tmdb_clash_kind, t.tmdb_clash_id FROM media_title t '
                    f' WHERE t.presence = ? AND {SPLIT_LOSER} '
                    ' ORDER BY t.local_folder COLLATE NOCASE', (PRESENCE_LOCAL,)):
                key = (row['tmdb_clash_kind'], row['tmdb_clash_id'])
                group = groups.get(key)
                if group is None:
                    holder = conn.execute(
                        'SELECT id, local_folder, media_type, source, tmdb_name, tmdb_year, '
                        '       tmdb_poster '
                        '  FROM media_title WHERE tmdb_kind = ? AND tmdb_id = ?', key).fetchone()
                    if holder is None:
                        continue
                    group = groups[key] = {
                        'tmdb': {'kind': key[0], 'id': key[1], 'name': holder['tmdb_name'],
                                 'year': holder['tmdb_year'], 'poster': holder['tmdb_poster']},
                        'titles': [brief(holder)]}
                group['titles'].append(brief(row))
        return list(groups.values())

    def holders(self, kind: str, tmdb_ids: List[Any],
                except_id: Optional[int] = None) -> Dict[int, Dict[str, Any]]:
        """Which title with a folder here holds each of these TMDB ids."""
        ids = [i for i in (_int(t) for t in tmdb_ids) if i is not None]
        if not ids:
            return {}
        marks = ', '.join('?' for _ in ids)
        with self.db.get_connection() as conn:
            rows = conn.execute(
                'SELECT id, tmdb_id, local_folder, source FROM media_title '
                f' WHERE tmdb_kind = ? AND tmdb_id IN ({marks}) AND local_folder IS NOT NULL '
                '   AND id != ?', (kind, *ids, except_id or 0)).fetchall()
        return {r['tmdb_id']: {'id': r['id'], 'folder': r['local_folder'],
                               'source': r['source']} for r in rows}

    def unmatched(self) -> List[Dict[str, Any]]:
        """Titles with a folder here and no TMDB id that nobody has ruled out."""
        with self.db.get_connection() as conn:
            return [dict(r) for r in conn.execute(
                'SELECT * FROM media_title '
                ' WHERE tmdb_id IS NULL AND local_folder IS NOT NULL '
                '   AND (tmdb_matched_by IS NULL OR tmdb_matched_by != ?) '
                ' ORDER BY media_type, local_folder COLLATE NOCASE',
                (MATCH_ADMIN,),
            ).fetchall()]

    # -- writing: service titles --------------------------------------------

    def upsert(self, source: str, external_id: Any, **fields) -> Optional[int]:
        """
        Record what we now know about a service title, and return its row id.

        Keyed on `(source, external_id)`, so a title that was removed from the
        service and later re-added lands on the row it already had — with its
        sync history intact — rather than becoming a second entry.

        A local-only row for the same title (same TMDB id, or the folder this
        write names) is taken over rather than duplicated: the service has
        started listing a folder that used to be only ours.

        Only non-empty values overwrite. A webhook that carries a title but no
        folder must not blank the folder a transfer established. `tmdb_id` is
        accepted for Sonarr (its catalogue carries one); Radarr's external id
        is its TMDB id already.
        """
        if source not in SOURCES or external_id in (None, ''):
            return None
        external_id = str(external_id)
        values = {k: v for k, v in fields.items()
                  if k in _SERVICE_FIELDS and v not in (None, '')}
        if source == SOURCE_RADARR:
            values.setdefault('media_type', 'movies')
            tmdb = (TMDB_MOVIE, _int(external_id))
        else:
            tmdb = (TMDB_TV, _int(fields.get('tmdb_id')))
        if tmdb[1] is None:
            tmdb = None

        try:
            with self.db.get_connection() as conn:
                row = conn.execute(
                    'SELECT * FROM media_title WHERE source = ? AND external_id = ?',
                    (source, external_id),
                ).fetchone()
                row_id = row['id'] if row else None
                twin = self._local_twin(conn, source, tmdb,
                                        values.get('local_folder'),
                                        values.get('media_type') or (row['media_type'] if row else None))

                if row_id is None and twin is not None:
                    conn.execute(
                        'UPDATE media_title SET source = ?, external_id = ?, '
                        'present_in_service = 1, updated_at = CURRENT_TIMESTAMP '
                        'WHERE id = ?', (source, external_id, twin['id']))
                    row_id = twin['id']
                elif row_id is not None and twin is not None and twin['id'] != row_id:
                    self._absorb(conn, keep_id=row_id, drop_id=twin['id'])

                if row_id is None:
                    conn.execute(
                        'INSERT INTO media_title (source, external_id) VALUES (?, ?)',
                        (source, external_id))
                    row_id = conn.execute(
                        'SELECT id FROM media_title WHERE source = ? AND external_id = ?',
                        (source, external_id)).fetchone()[0]

                values = self._without_conflicts(conn, row_id, values)
                if values:
                    sets = ', '.join(f'{k} = ?' for k in values)
                    conn.execute(
                        f'UPDATE media_title SET {sets}, updated_at = CURRENT_TIMESTAMP '
                        f'WHERE id = ?', (*values.values(), row_id))
                if tmdb is not None:
                    self._set_tmdb(conn, row_id, tmdb[0], tmdb[1], source)
                conn.commit()
                return row_id
        except sqlite3.Error as exc:
            print(f"⚠️  media_title upsert failed for {source}:{external_id}: {exc}")
            return None

    def forget_service_item_id(self, media_title_id: int) -> None:
        """
        Drop the cached service id after the service says it does not exist.

        Called when a query 404s. The next read resolves it again from the
        external id, which is the point of keeping the two apart.
        """
        try:
            with self.db.get_connection() as conn:
                conn.execute(
                    'UPDATE media_title SET service_item_id = NULL, '
                    'updated_at = CURRENT_TIMESTAMP WHERE id = ?',
                    (media_title_id,),
                )
                conn.commit()
        except sqlite3.Error:
            pass

    def mark_absent_from_service(self, source: str, seen_external_ids) -> int:
        """
        Flag titles the service no longer lists.

        Kept as its own fact rather than deleting the row: files synced from a
        title that has since been removed upstream are still on the disk, and a
        library view that only walks the service's side cannot show them.
        """
        seen = {str(x) for x in seen_external_ids if x not in (None, '')}
        if not seen:
            return 0
        try:
            with self.db.get_connection() as conn:
                placeholders = ', '.join('?' * len(seen))
                cur = conn.execute(
                    f'UPDATE media_title SET present_in_service = 0, '
                    f'updated_at = CURRENT_TIMESTAMP '
                    f'WHERE source = ? AND present_in_service = 1 '
                    f'AND external_id NOT IN ({placeholders})',
                    (source, *seen),
                )
                conn.commit()
                return cur.rowcount or 0
        except sqlite3.Error:
            return 0

    # -- writing: folders ----------------------------------------------------

    def add_local(self, media_type: str, folder: str, title: Optional[str] = None,
                  year: Optional[int] = None) -> Optional[int]:
        """A row for a folder no service lists. Returns the row that holds it."""
        if not media_type or not folder:
            return None
        try:
            with self.db.get_connection() as conn:
                row = conn.execute(
                    'SELECT id FROM media_title WHERE media_type = ? AND local_folder = ?',
                    (media_type, folder)).fetchone()
                if row:
                    return row[0]
                conn.execute(
                    'INSERT INTO media_title (source, media_type, local_folder, title, '
                    'year, present_in_service) VALUES (?, ?, ?, ?, ?, 0)',
                    (SOURCE_LOCAL, media_type, folder, title or folder, year))
                new_id = conn.execute('SELECT last_insert_rowid()').fetchone()[0]
                conn.commit()
                return new_id
        except sqlite3.Error as exc:
            print(f"⚠️  media_title local row failed for {media_type}: {exc}")
            return None

    def set_folder(self, media_title_id: int, media_type: str, folder: str) -> bool:
        """Record where a title lives. A local-only row already there is merged in."""
        if not media_title_id or not media_type or not folder:
            return False
        try:
            with self.db.get_connection() as conn:
                row = conn.execute('SELECT * FROM media_title WHERE id = ?',
                                   (media_title_id,)).fetchone()
                if row is None:
                    return False
                holder = conn.execute(
                    'SELECT * FROM media_title WHERE media_type = ? AND local_folder = ? '
                    'AND id != ?', (media_type, folder, media_title_id)).fetchone()
                if holder is not None:
                    if holder['source'] != SOURCE_LOCAL or row['source'] == SOURCE_LOCAL:
                        print(f"⚠️  media_title {media_title_id}: folder already "
                              f"belongs to title {holder['id']}")
                        return False
                    self._absorb(conn, keep_id=media_title_id, drop_id=holder['id'])
                conn.execute(
                    'UPDATE media_title SET media_type = ?, local_folder = ?, '
                    'updated_at = CURRENT_TIMESTAMP WHERE id = ?',
                    (media_type, folder, media_title_id))
                conn.commit()
                return True
        except sqlite3.Error as exc:
            print(f"⚠️  media_title folder update failed: {exc}")
            return False

    def forget_folder(self, media_title_id: int) -> None:
        """The folder is gone from the disk. A local-only row with nothing
        attached goes with it; any other row keeps its identity."""
        try:
            with self.db.get_connection() as conn:
                row = conn.execute('SELECT source FROM media_title WHERE id = ?',
                                   (media_title_id,)).fetchone()
                if row is None:
                    return
                if row['source'] == SOURCE_LOCAL and not self._has_children(conn, media_title_id):
                    conn.execute('DELETE FROM media_title WHERE id = ?', (media_title_id,))
                else:
                    conn.execute('UPDATE media_title SET local_folder = NULL, '
                                 'updated_at = CURRENT_TIMESTAMP WHERE id = ?',
                                 (media_title_id,))
                conn.commit()
        except sqlite3.Error as exc:
            print(f"⚠️  media_title folder removal failed: {exc}")

    # -- writing: TMDB -------------------------------------------------------

    def set_tmdb(self, media_title_id: int, kind: str, tmdb_id: Any, matched_by: str,
                 name: Optional[str] = None, year: Optional[int] = None,
                 by: Optional[str] = None,
                 poster: Optional[str] = None) -> Tuple[bool, str]:
        """
        Give a title its TMDB id. Returns (done, why not).

        `poster` is the entry's poster path as TMDB gave it with the answer
        ('' when it has none). Left out, a new id starts with no poster known,
        and the next Scan folders asks TMDB for it.
        """
        try:
            with self.db.get_connection() as conn:
                result = self._set_tmdb(conn, media_title_id, kind, _int(tmdb_id),
                                        matched_by, name=name, year=year, by=by,
                                        poster=poster)
                conn.commit()
                return result
        except sqlite3.Error as exc:
            return False, f'Could not save the TMDB id: {exc}'

    def clear_tmdb(self, media_title_id: int, by: Optional[str] = None,
                   keep_off: bool = False) -> bool:
        """
        Remove a title's TMDB id. With `keep_off`, a person has said the title
        has no TMDB entry, and the automatic search will not try again;
        without it the title goes back to being matched automatically.
        """
        try:
            with self.db.get_connection() as conn:
                row = conn.execute('SELECT tmdb_id FROM media_title WHERE id = ?',
                                   (media_title_id,)).fetchone()
                if row is None:
                    return False
                conn.execute(
                    'UPDATE media_title SET tmdb_kind = NULL, tmdb_id = NULL, '
                    'tmdb_name = NULL, tmdb_year = NULL, tmdb_matched_by = ?, '
                    'tmdb_matched_at = ?, tmdb_picked_by = ?, tmdb_searched_at = NULL, '
                    'tmdb_poster = NULL, tmdb_clash_kind = NULL, tmdb_clash_id = NULL, '
                    'updated_at = CURRENT_TIMESTAMP WHERE id = ?',
                    (MATCH_ADMIN if keep_off else None, _now() if keep_off else None,
                     by if keep_off else None, media_title_id))
                conn.commit()
                return row['tmdb_id'] is not None
        except sqlite3.Error:
            return False

    def needs_poster(self) -> List[Dict[str, Any]]:
        """Local titles with a TMDB id whose poster has not been looked up yet."""
        with self.db.get_connection() as conn:
            return [dict(r) for r in conn.execute(
                'SELECT * FROM media_title WHERE tmdb_id IS NOT NULL AND tmdb_poster IS NULL '
                '   AND presence = ? ORDER BY media_type, local_folder COLLATE NOCASE',
                (PRESENCE_LOCAL,),
            ).fetchall()]

    def set_poster(self, media_title_id: int, kind: str, tmdb_id: Any, path: str) -> bool:
        """
        Record the poster TMDB has for this title's entry ('' for none).

        Written only while the title still has that entry: a pick made while
        TMDB was being asked must not get the old entry's picture.
        """
        tmdb_id = _int(tmdb_id)
        if tmdb_id is None:
            return False
        try:
            with self.db.get_connection() as conn:
                done = conn.execute(
                    'UPDATE media_title SET tmdb_poster = ? '
                    ' WHERE id = ? AND tmdb_kind = ? AND tmdb_id = ?',
                    (path or '', media_title_id, kind, tmdb_id)).rowcount
                conn.commit()
                return done > 0
        except sqlite3.Error:
            return False

    def note_tmdb_searched(self, media_title_id: int) -> None:
        """An automatic search found no single clear match; a person picks."""
        try:
            with self.db.get_connection() as conn:
                conn.execute('UPDATE media_title SET tmdb_searched_at = ? WHERE id = ?',
                             (_now(), media_title_id))
                conn.commit()
        except sqlite3.Error:
            pass

    # -- seasons -------------------------------------------------------------

    def upsert_season(self, media_title_id: int, season_number: int,
                      **fields) -> None:
        """A season's counts, stamped with when they were true."""
        if not media_title_id or season_number is None:
            return
        allowed = ('episodes_total', 'episodes_with_file', 'episodes_monitored',
                   'refreshed_at', 'last_synced_transfer_id', 'last_synced_at')
        values = {k: v for k, v in fields.items()
                  if k in allowed and v is not None}
        try:
            with self.db.get_connection() as conn:
                row = conn.execute(
                    'SELECT id FROM media_title_season '
                    'WHERE media_title_id = ? AND season_number = ?',
                    (media_title_id, season_number),
                ).fetchone()
                if row:
                    if values:
                        sets = ', '.join(f'{k} = ?' for k in values)
                        conn.execute(
                            f'UPDATE media_title_season SET {sets}, '
                            f'updated_at = CURRENT_TIMESTAMP WHERE id = ?',
                            (*values.values(), row[0]),
                        )
                else:
                    cols = ['media_title_id', 'season_number', *values.keys()]
                    conn.execute(
                        f"INSERT INTO media_title_season ({', '.join(cols)}) "
                        f"VALUES ({', '.join('?' * len(cols))})",
                        (media_title_id, season_number, *values.values()),
                    )
                conn.commit()
        except sqlite3.Error as exc:
            print(f"⚠️  media_title_season upsert failed: {exc}")

    def seasons(self, media_title_id: int) -> List[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            return [dict(r) for r in conn.execute(
                'SELECT * FROM media_title_season WHERE media_title_id = ? '
                'ORDER BY season_number',
                (media_title_id,),
            ).fetchall()]

    # -- linking existing rows ----------------------------------------------

    def attach_transfer(self, transfer_id: str, media_title_id: int) -> None:
        if not transfer_id or not media_title_id:
            return
        try:
            with self.db.get_connection() as conn:
                conn.execute(
                    'UPDATE transfers SET media_title_id = ? WHERE transfer_id = ?',
                    (media_title_id, transfer_id),
                )
                conn.commit()
        except sqlite3.Error:
            pass

    # -- inside one connection ------------------------------------------------

    @staticmethod
    def _local_twin(conn, source: str, tmdb: Optional[Tuple[str, int]],
                    folder: Optional[str], media_type: Optional[str]):
        """A local-only row that is really this service title."""
        if tmdb is not None:
            row = conn.execute(
                'SELECT * FROM media_title WHERE source = ? AND tmdb_kind = ? AND tmdb_id = ?',
                (SOURCE_LOCAL, tmdb[0], tmdb[1])).fetchone()
            if row is not None:
                return row
        if folder:
            types = (media_type,) if media_type else MEDIA_TYPES_FOR.get(source, ())
            if not types:
                return None
            marks = ', '.join('?' * len(types))
            return conn.execute(
                f'SELECT * FROM media_title WHERE source = ? AND local_folder = ? '
                f'AND media_type IN ({marks}) ORDER BY id LIMIT 1',
                (SOURCE_LOCAL, folder, *types)).fetchone()
        return None

    @staticmethod
    def _without_conflicts(conn, row_id: int, values: Dict[str, Any]) -> Dict[str, Any]:
        """Drop a folder or type another title already holds; say so."""
        if 'local_folder' not in values and 'media_type' not in values:
            return values
        row = conn.execute('SELECT media_type, local_folder FROM media_title WHERE id = ?',
                           (row_id,)).fetchone()
        media_type = values.get('media_type') or row['media_type']
        folder = values.get('local_folder') or row['local_folder']
        if not media_type or not folder:
            return values
        holder = conn.execute(
            'SELECT id FROM media_title WHERE media_type = ? AND local_folder = ? AND id != ?',
            (media_type, folder, row_id)).fetchone()
        if holder is None:
            return values
        print(f"⚠️  media_title {row_id}: that folder already belongs to title {holder[0]}")
        kept = dict(values)
        if 'local_folder' in kept:
            kept.pop('local_folder')
        else:
            kept.pop('media_type', None)
        return kept

    def _set_tmdb(self, conn, row_id: int, kind: Optional[str], tmdb_id: Optional[int],
                  matched_by: str, name: Optional[str] = None,
                  year: Optional[int] = None, by: Optional[str] = None,
                  poster: Optional[str] = None) -> Tuple[bool, str]:
        if kind not in (TMDB_MOVIE, TMDB_TV) or tmdb_id is None:
            return False, 'Not a TMDB id'
        row = conn.execute('SELECT * FROM media_title WHERE id = ?', (row_id,)).fetchone()
        if row is None:
            return False, 'No such title'
        same = row['tmdb_kind'] == kind and row['tmdb_id'] == tmdb_id
        if same and row['tmdb_matched_by'] == matched_by \
                and (not name or name == row['tmdb_name']) \
                and (not year or year == row['tmdb_year']) \
                and (poster is None or poster == row['tmdb_poster']):
            return True, ''
        if match_rank(row['tmdb_matched_by']) > match_rank(matched_by):
            # A stronger answer is already here. Nothing automatic changes it.
            return same, '' if same else 'A stronger match is already recorded'

        holder = conn.execute(
            'SELECT * FROM media_title WHERE tmdb_kind = ? AND tmdb_id = ? AND id != ?',
            (kind, tmdb_id, row_id)).fetchone()
        if holder is not None:
            folders_agree = (holder['local_folder'] is None or row['local_folder'] is None
                             or holder['local_folder'] == row['local_folder'])
            if (holder['source'] == SOURCE_LOCAL and row['source'] != SOURCE_LOCAL
                    and folders_agree):
                # A local-only row of the same title: this is where it belongs.
                self._absorb(conn, keep_id=row_id, drop_id=holder['id'])
                row = conn.execute('SELECT * FROM media_title WHERE id = ?',
                                   (row_id,)).fetchone()
            elif (row['source'] == SOURCE_LOCAL and holder['source'] != SOURCE_LOCAL
                    and holder['local_folder'] is None
                    and row['media_type'] in MEDIA_TYPES_FOR.get(holder['source'], ())):
                # This folder is a Sonarr/Radarr title that had not found its
                # folder yet. The service row takes it over.
                self._absorb(conn, keep_id=holder['id'], drop_id=row_id)
                return True, ''
            elif match_rank(matched_by) > match_rank(holder['tmdb_matched_by']):
                # The weaker claim gives the id up and goes back to unmatched,
                # remembering which entry it lost: with a folder each, the two
                # read as one show in two folders until a person sorts it out.
                conn.execute(
                    'UPDATE media_title SET tmdb_kind = NULL, tmdb_id = NULL, '
                    'tmdb_name = NULL, tmdb_year = NULL, tmdb_matched_by = NULL, '
                    'tmdb_matched_at = NULL, tmdb_picked_by = NULL, tmdb_poster = NULL, '
                    'tmdb_clash_kind = ?, tmdb_clash_id = ?, '
                    'updated_at = CURRENT_TIMESTAMP WHERE id = ?',
                    (kind, tmdb_id, holder['id']))
            else:
                conn.execute('UPDATE media_title SET tmdb_clash_kind = ?, tmdb_clash_id = ? '
                             ' WHERE id = ?', (kind, tmdb_id, row_id))
                return False, TMDB_TAKEN

        conn.execute(
            'UPDATE media_title SET tmdb_kind = ?, tmdb_id = ?, tmdb_name = ?, '
            'tmdb_year = ?, tmdb_matched_by = ?, tmdb_matched_at = ?, '
            'tmdb_picked_by = ?, tmdb_poster = ?, tmdb_clash_kind = NULL, '
            'tmdb_clash_id = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?',
            (kind, tmdb_id,
             name if name else (row['tmdb_name'] if same else None),
             year if year else (row['tmdb_year'] if same else None),
             matched_by,
             row['tmdb_matched_at'] if same and row['tmdb_matched_by'] == matched_by else _now(),
             by if matched_by == MATCH_ADMIN else None,
             poster if poster is not None else (row['tmdb_poster'] if same else None),
             row_id))
        return True, ''

    @staticmethod
    def _tables(conn) -> set:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def _has_children(self, conn, media_title_id: int) -> bool:
        present = self._tables(conn)
        for table, column in CHILD_LINKS:
            if table in present and conn.execute(
                    f'SELECT 1 FROM {table} WHERE {column} = ? LIMIT 1',
                    (media_title_id,)).fetchone():
                return True
        return False

    def _absorb(self, conn, keep_id: int, drop_id: int) -> None:
        """Fold one row into another: everything pointing at it moves over,
        and whatever the kept row lacks (folder, TMDB id) is taken from it."""
        keep = conn.execute('SELECT * FROM media_title WHERE id = ?', (keep_id,)).fetchone()
        drop = conn.execute('SELECT * FROM media_title WHERE id = ?', (drop_id,)).fetchone()
        if keep is None or drop is None or keep_id == drop_id:
            return
        present = self._tables(conn)
        for table, column in CHILD_LINKS:
            if table not in present:
                continue
            if table == 'media_title_season':
                conn.execute(
                    'UPDATE OR IGNORE media_title_season SET media_title_id = ? '
                    'WHERE media_title_id = ?', (keep_id, drop_id))
                conn.execute('DELETE FROM media_title_season WHERE media_title_id = ?',
                             (drop_id,))
            else:
                conn.execute(f'UPDATE {table} SET {column} = ? WHERE {column} = ?',
                             (keep_id, drop_id))

        take: Dict[str, Any] = {}
        if not keep['local_folder'] and drop['local_folder']:
            take['local_folder'] = drop['local_folder']
            if drop['media_type']:
                take['media_type'] = drop['media_type']
        elif not keep['media_type'] and drop['media_type'] \
                and keep['local_folder'] == drop['local_folder']:
            take['media_type'] = drop['media_type']
        if drop['tmdb_id'] is not None and (
                keep['tmdb_id'] is None
                or match_rank(drop['tmdb_matched_by']) > match_rank(keep['tmdb_matched_by'])):
            for col in ('tmdb_kind', 'tmdb_id', 'tmdb_name', 'tmdb_year',
                        'tmdb_matched_by', 'tmdb_matched_at', 'tmdb_picked_by',
                        'tmdb_poster'):
                take[col] = drop[col]
        elif drop['tmdb_matched_by'] == MATCH_ADMIN and keep['tmdb_matched_by'] is None:
            take['tmdb_matched_by'] = MATCH_ADMIN
        if drop['first_seen_at'] and (not keep['first_seen_at']
                                      or drop['first_seen_at'] < keep['first_seen_at']):
            take['first_seen_at'] = drop['first_seen_at']

        conn.execute('DELETE FROM media_title WHERE id = ?', (drop_id,))
        if take:
            sets = ', '.join(f'{k} = ?' for k in take)
            conn.execute(f'UPDATE media_title SET {sets}, updated_at = CURRENT_TIMESTAMP '
                         f'WHERE id = ?', (*take.values(), keep_id))
