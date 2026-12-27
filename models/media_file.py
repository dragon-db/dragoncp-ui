#!/usr/bin/env python3
"""
The master media table: every video file on the media server, and what
happened to it.

One row per file (`media_file`), one history line per change
(`media_file_event`), and what an MKV tool read from it
(`media_file_metadata`). Rules and reasons: `docs/areas/file-history.md`.

The row is the file's identity
------------------------------
A checksum can't be: every Edit tracks change gives a new one, by design.
The path can't be either: a rename or an upgrade changes it. So the row's id
is the identity, and everything else on the row describes the file as it is
now. A rename, an upgrade to a new file for the same episode, and an edit
all update the same row, so one episode keeps one timeline. A removed file
keeps its row (`state = removed`); a file that later appears at that path
takes the row back and the history carries on.

One helper writes both
----------------------
`record()` changes the row and adds its history line in one transaction, so
the two can't disagree. Every DragonCP feature that changes a file (the sync,
Edit tracks, Undo, renames, Explore, Restore) goes through it.

Not history: filling in a checksum or metadata. The file did not change.
"""

import json
import sqlite3
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from services.renames.naming import is_placeholder

STATE_ARRIVED = 'arrived'
STATE_EDITED = 'edited'
STATE_REMOVED = 'removed'

KIND_INDEXED = 'indexed'
KIND_ARRIVED = 'arrived'
KIND_REPLACED = 'replaced'
KIND_UPGRADED = 'upgraded'
KIND_EDITED = 'edited'
KIND_UNDONE = 'undone'
KIND_RENAMED = 'renamed'
KIND_REMOVED = 'removed'
KIND_RESTORED = 'restored'
KIND_FIXED = 'fixed'
#: The remote server's copy was deleted. The file here is untouched.
KIND_REMOTE_REMOVED = 'remote_removed'

KINDS = (KIND_INDEXED, KIND_ARRIVED, KIND_REPLACED, KIND_UPGRADED, KIND_EDITED,
         KIND_UNDONE, KIND_RENAMED, KIND_REMOVED, KIND_RESTORED, KIND_FIXED,
         KIND_REMOTE_REMOVED)

#: The state a change leaves the file in. A rename or an approved fix leaves
#: it as it was.
_STATE_AFTER = {
    KIND_INDEXED: STATE_ARRIVED,
    KIND_ARRIVED: STATE_ARRIVED,
    KIND_REPLACED: STATE_ARRIVED,
    KIND_UPGRADED: STATE_ARRIVED,
    KIND_EDITED: STATE_EDITED,
    KIND_UNDONE: STATE_ARRIVED,
    KIND_REMOVED: STATE_REMOVED,
    KIND_RESTORED: STATE_ARRIVED,
}

_DEFAULT_SUMMARY = {
    KIND_INDEXED: 'Found here when the library was first indexed',
    KIND_ARRIVED: 'Arrived',
    KIND_REPLACED: 'Replaced by a new copy with the same name',
    KIND_UPGRADED: 'Replaced by a new file for the same episode',
    KIND_EDITED: 'Tracks edited',
    KIND_UNDONE: 'Edit undone',
    KIND_RENAMED: 'Renamed',
    KIND_REMOVED: 'Removed',
    KIND_RESTORED: 'Restored from Backups',
    KIND_FIXED: 'Corrected by an index check',
    KIND_REMOTE_REMOVED: 'Deleted from the remote server',
}

#: Columns a change may set on the row. Identity (`id`, `first_seen_at`) and
#: location (`media_type`, `rel_path`) are handled by `record()` itself.
FACT_COLUMNS = (
    'media_title_id', 'slot_key', 'season', 'episode', 'episode_last',
    'absolute_episode', 'size', 'mtime', 'inode', 'device', 'quick_hash',
    'segment_uid', 'arrived_at', 'arrived_via', 'remote_size', 'remote_mtime',
    'service_file_id', 'quality', 'last_synced_at', 'last_transfer_id',
    'last_recipe', 'last_checked_at',
)

#: Links from a history line to the feature that made the change.
LINK_COLUMNS = ('transfer_id', 'webhook_source', 'webhook_id', 'backup_capture_id',
                'edit_job_id')

#: The parts of the old file a history line keeps in `detail`, so an upgrade
#: still says what was replaced after the row has moved on.
_KEPT_IN_DETAIL = ('full_hash', 'quality', 'service_file_id', 'segment_uid', 'mtime',
                   'inode', 'state', 'last_recipe')


def names_placeholder(rel_path: str) -> bool:
    """Whether the file at this path still has TBA where its title goes.

    What the `placeholder` column holds. It is set wherever `rel_path` is, so
    a rename that gives the file its title clears it in the same write.
    """
    return is_placeholder((rel_path or '').replace('\\', '/').rsplit('/', 1)[-1])


def _escape_like(term: str) -> str:
    """A person's search text with LIKE's wildcards made literal."""
    return term.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def now() -> str:
    return datetime.now().isoformat(timespec='seconds')


def _changed_content(row: sqlite3.Row, facts: Dict[str, Any]) -> bool:
    """Whether the new facts describe different bytes from the row's."""
    for key in ('size', 'mtime', 'quick_hash'):
        if key in facts and facts[key] is not None and facts[key] != row[key]:
            return True
    return False


class MediaFileStore:
    """Reads and writes the master media table. Never raises to its caller."""

    def __init__(self, db_manager):
        self.db = db_manager

    # -- reading -------------------------------------------------------------

    def get(self, media_file_id: int) -> Optional[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            row = conn.execute('SELECT * FROM media_file WHERE id = ?',
                               (media_file_id,)).fetchone()
        return dict(row) if row else None

    def get_by_path(self, media_type: str, rel_path: str) -> Optional[Dict[str, Any]]:
        if not media_type or not rel_path:
            return None
        with self.db.get_connection() as conn:
            row = conn.execute('SELECT * FROM media_file WHERE media_type = ? AND rel_path = ?',
                               (media_type, rel_path)).fetchone()
        return dict(row) if row else None

    def rows_under(self, media_type: str, prefix: str) -> List[Dict[str, Any]]:
        """Every row inside one folder (any depth), removed ones included."""
        prefix = prefix.strip('/')
        if not media_type or not prefix:
            return []
        start = prefix + '/'
        with self.db.get_connection() as conn:
            rows = conn.execute(
                'SELECT * FROM media_file WHERE media_type = ? AND substr(rel_path, 1, ?) = ?',
                (media_type, len(start), start)).fetchall()
        return [dict(r) for r in rows]

    def placeholders(self, media_type: Optional[str] = None) -> List[Dict[str, Any]]:
        """Files here still named TBA: `media_type`, `rel_path`, `season`."""
        sql = ("SELECT media_type, rel_path, season FROM media_file "
               " WHERE placeholder = 1 AND state != ?")
        args: List[Any] = [STATE_REMOVED]
        if media_type:
            sql += ' AND media_type = ?'
            args.append(media_type)
        with self.db.get_connection() as conn:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]

    def placeholder_counts(self, media_type: str) -> Dict[str, Dict[str, Any]]:
        """Episodes still named TBA per series folder of one library.

        `{series folder: {'count': n, 'seasons': {season folder: n}}}`. Only a
        file sitting straight inside a season folder counts: a nested or loose
        one needs Repair first, and Browse media leaves it out the same way.
        """
        out: Dict[str, Dict[str, Any]] = {}
        for row in self.placeholders(media_type):
            parts = str(row.get('rel_path') or '').split('/')
            if len(parts) != 3:
                continue
            series = out.setdefault(parts[0], {'count': 0, 'seasons': {}})
            series['count'] += 1
            series['seasons'][parts[1]] = series['seasons'].get(parts[1], 0) + 1
        return out

    def known_paths(self, media_type: str) -> set:
        """Every path with a row in one library, removed ones included."""
        with self.db.get_connection() as conn:
            rows = conn.execute('SELECT rel_path FROM media_file WHERE media_type = ?',
                                (media_type,)).fetchall()
        return {r[0] for r in rows}

    def search(self, *, q: Optional[str] = None, media_type: Optional[str] = None,
               state: Optional[str] = None, media_title_id: Optional[int] = None,
               limit: int = 50, offset: int = 0) -> Dict[str, Any]:
        """
        One page of files for the Media index list, each with its latest
        history line, and how many files each filter holds under the same
        search.

        `state`: `here` (not removed), `changed` (here, with a history line
        other than the first fill's), `edited`, `removed`, `tba` (here, and
        still named TBA). Anything else is every file. `q` matches the path
        inside the library.
        """
        where: List[str] = []
        params: List[Any] = []
        if media_type:
            where.append('f.media_type = ?')
            params.append(media_type)
        if media_title_id is not None:
            where.append('f.media_title_id = ?')
            params.append(int(media_title_id))
        text = (q or '').strip()
        if text:
            where.append("f.rel_path LIKE ? ESCAPE '\\'")
            params.append(f"%{_escape_like(text)}%")
        base = ' WHERE ' + ' AND '.join(where) if where else ''
        conditions = {
            'here': "f.state != 'removed'",
            'changed': "(f.state != 'removed' AND EXISTS (SELECT 1 FROM media_file_event x "
                       "  WHERE x.media_file_id = f.id AND x.kind != 'indexed'))",
            'edited': "f.state = 'edited'",
            'removed': "f.state = 'removed'",
            'tba': "(f.state != 'removed' AND f.placeholder = 1)",
        }
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        with self.db.get_connection() as conn:
            counts_row = conn.execute(
                'SELECT COUNT(*) AS all_, '
                + ', '.join(f'SUM(CASE WHEN {sql} THEN 1 ELSE 0 END) AS {name}'
                            for name, sql in conditions.items())
                + f' FROM media_file f{base}', params).fetchone()
            filtered = base
            if state in conditions:
                filtered = (base + ' AND ' if base else ' WHERE ') + conditions[state]
            total = conn.execute(f'SELECT COUNT(*) FROM media_file f{filtered}',
                                 params).fetchone()[0]
            rows = conn.execute(
                'SELECT f.id, f.media_type, f.rel_path, f.media_title_id, f.season, f.episode, '
                '       f.episode_last, f.size, f.state, f.quality, f.arrived_at, f.arrived_via, '
                '       f.last_synced_at, f.first_seen_at, f.updated_at, '
                '       t.local_folder AS title_folder, t.tmdb_poster AS title_poster, '
                '       e.kind AS last_kind, e.at AS last_at, e.summary AS last_summary, '
                '       e.actor_name AS last_actor, '
                '       (SELECT COUNT(*) FROM media_file_event c WHERE c.media_file_id = f.id) '
                '         AS event_count '
                '  FROM media_file f '
                '  LEFT JOIN media_title t ON t.id = f.media_title_id '
                '  LEFT JOIN media_file_event e ON e.id = (SELECT MAX(id) FROM media_file_event '
                '                                           WHERE media_file_id = f.id)'
                f'{filtered} ORDER BY f.media_type, f.rel_path COLLATE NOCASE, f.id '
                'LIMIT ? OFFSET ?', [*params, limit, offset]).fetchall()
        counts = {'all': int(counts_row['all_'] or 0)}
        counts.update({name: int(counts_row[name] or 0) for name in conditions})
        return {'rows': [dict(r) for r in rows], 'total': int(total), 'counts': counts,
                'limit': limit, 'offset': offset}

    def events(self, media_file_id: int, limit: int = 100) -> List[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            rows = conn.execute(
                'SELECT * FROM media_file_event WHERE media_file_id = ? ORDER BY id DESC LIMIT ?',
                (media_file_id, max(1, min(int(limit), 1000)))).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            try:
                item['detail'] = json.loads(item['detail']) if item.get('detail') else None
            except (TypeError, ValueError):
                item['detail'] = None
            out.append(item)
        return out

    def event_for_edit(self, media_file_id: int, edit_job_id: str) -> Optional[Dict[str, Any]]:
        """The `edited` line an Edit tracks job wrote for this file, if any."""
        with self.db.get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM media_file_event WHERE media_file_id = ? AND edit_job_id = ? "
                "AND kind = 'edited' ORDER BY id DESC LIMIT 1",
                (media_file_id, edit_job_id)).fetchone()
        if row is None:
            return None
        item = dict(row)
        try:
            item['detail'] = json.loads(item['detail']) if item.get('detail') else None
        except (TypeError, ValueError):
            item['detail'] = None
        return item

    def edits_replaced(self, transfer_id: str) -> List[Dict[str, Any]]:
        """Each edited file a transfer replaced, with the edit it lost.

        One dict per file: where the file is now (`media_type`, `rel_path`),
        where the edited one was (`path_before`), the Backups copy holding it
        (`backup_capture_id`), and the last `edited` line before the
        replacement as `edit` (`at`, `actor_name`, `summary`, `edit_job_id`),
        or None when that line is gone.
        """
        if not transfer_id:
            return []
        with self.db.get_connection() as conn:
            rows = conn.execute(
                "SELECT e.id, e.media_file_id, e.at, e.kind, e.path_before, e.path_after, "
                "       e.backup_capture_id, e.detail, f.media_type, f.rel_path "
                "  FROM media_file_event e JOIN media_file f ON f.id = e.media_file_id "
                " WHERE e.transfer_id = ? AND e.kind IN ('replaced', 'upgraded') "
                " ORDER BY e.id", (transfer_id,)).fetchall()
            out = []
            for row in rows:
                try:
                    detail = json.loads(row['detail']) if row['detail'] else {}
                except (TypeError, ValueError):
                    detail = {}
                if not detail.get('edit_replaced'):
                    continue
                edit = conn.execute(
                    # An edit undone before the replacement was not lost with it.
                    "SELECT at, actor_name, summary, edit_job_id FROM media_file_event e "
                    " WHERE media_file_id = ? AND kind = 'edited' AND id < ? "
                    "   AND NOT EXISTS (SELECT 1 FROM media_file_event u "
                    "                    WHERE u.media_file_id = e.media_file_id "
                    "                      AND u.kind = 'undone' AND u.id < ? "
                    "                      AND json_extract(u.detail, '$.undo_of') = e.edit_job_id) "
                    " ORDER BY id DESC LIMIT 1",
                    (row['media_file_id'], row['id'], row['id'])).fetchone()
                out.append({
                    'media_file_id': row['media_file_id'], 'media_type': row['media_type'],
                    'rel_path': row['path_after'] or row['rel_path'],
                    'path_before': row['path_before'] or row['path_after'] or row['rel_path'],
                    'kind': row['kind'], 'at': row['at'],
                    'backup_capture_id': row['backup_capture_id'],
                    'edit': dict(edit) if edit is not None else None,
                })
        return out

    def summary(self) -> Dict[str, Any]:
        """Counts for the Media index page: files per library, edited, removed, checksums."""
        with self.db.get_connection() as conn:
            rows = conn.execute(
                "SELECT media_type, "
                "       SUM(state != 'removed') AS files, "
                "       SUM(CASE WHEN state != 'removed' THEN size ELSE 0 END) AS bytes, "
                "       SUM(state = 'edited') AS edited, "
                "       SUM(state = 'removed') AS removed, "
                "       SUM(state != 'removed' AND full_hash IS NOT NULL) AS full_hashed, "
                "       SUM(state != 'removed' AND media_title_id IS NULL) AS no_title "
                "  FROM media_file GROUP BY media_type").fetchall()
            events = conn.execute(
                'SELECT COUNT(*) AS n, MAX(at) AS last_at FROM media_file_event').fetchone()
        libraries = {}
        totals = {'files': 0, 'bytes': 0, 'edited': 0, 'removed': 0, 'full_hashed': 0,
                  'no_title': 0}
        for row in rows:
            item = {k: int(row[k] or 0) for k in totals}
            libraries[row['media_type']] = item
            for key in totals:
                totals[key] += item[key]
        return {'libraries': libraries, **totals,
                'events': int(events['n'] or 0), 'last_event_at': events['last_at']}

    # -- the one write path -------------------------------------------------------

    def record(self, kind: str, media_type: str, rel_path: str,
               facts: Optional[Dict[str, Any]] = None, *, actor,
               summary: Optional[str] = None, path_before: Optional[str] = None,
               state: Optional[str] = None, links: Optional[Dict[str, Any]] = None,
               detail: Optional[Dict[str, Any]] = None,
               type_before: Optional[str] = None) -> Optional[int]:
        """
        Change one file's row and add its history line, together.

        `rel_path` is where the file is after the change; `path_before` is
        where it was, for a rename or an upgrade to a new name. The row is
        found by the old path, then by the new one, and made if neither has
        one. A removed row already sitting at the new path is the same slot
        coming back: its history is moved onto this row and it goes.

        `type_before` is the library the file was in, when a move took it to
        another one: the row is found there and moves with the file, so the
        file keeps one history across libraries.

        `facts` are the file as it is now (see FACT_COLUMNS). Different bytes
        clear the full checksum and the cached metadata, which described the
        old ones. Returns the row id, or None if nothing could be written.
        """
        if kind not in KINDS or not media_type or not rel_path:
            return None
        facts = {k: v for k, v in (facts or {}).items() if k in FACT_COLUMNS}
        links = {k: v for k, v in (links or {}).items() if k in LINK_COLUMNS and v is not None}
        try:
            with self.db.get_connection() as conn:
                file_id = self._record(conn, kind, media_type, rel_path, facts, actor,
                                       summary, path_before, state, links, detail,
                                       type_before)
                conn.commit()
                return file_id
        except sqlite3.Error as exc:
            print(f"⚠️  media_file {kind} not recorded: {exc}")
            return None

    def _record(self, conn, kind, media_type, rel_path, facts, actor, summary,
                path_before, state, links, detail, type_before=None) -> int:
        stamp = now()
        row = None
        crossed = bool(type_before) and type_before != media_type
        if path_before and (path_before != rel_path or crossed):
            row = conn.execute('SELECT * FROM media_file WHERE media_type = ? AND rel_path = ?',
                               (type_before if crossed else media_type,
                                path_before)).fetchone()
        if crossed and row is not None:
            detail = dict(detail or {}, library_before=type_before, library_after=media_type)
        target = conn.execute('SELECT * FROM media_file WHERE media_type = ? AND rel_path = ?',
                              (media_type, rel_path)).fetchone()
        if row is None:
            row, target = target, None
        elif target is not None and target['id'] != row['id']:
            # Another row holds the destination: a file there was overwritten
            # or is long gone. Its history joins this row's.
            conn.execute('UPDATE media_file_event SET media_file_id = ? WHERE media_file_id = ?',
                         (row['id'], target['id']))
            conn.execute('DELETE FROM media_file_metadata WHERE media_file_id = ?',
                         (target['id'],))
            conn.execute('DELETE FROM media_file WHERE id = ?', (target['id'],))
            detail = dict(detail or {}, merged_row=target['id'])

        new_state = state or _STATE_AFTER.get(kind)
        # A removal, or an approved fix saying the file is gone: no file after.
        removed = new_state == STATE_REMOVED
        if row is None:
            values = {'media_type': media_type, 'rel_path': rel_path,
                      'placeholder': int(names_placeholder(rel_path)),
                      'size': facts.pop('size', None) or 0, 'mtime': facts.pop('mtime', None) or 0,
                      'state': new_state or STATE_ARRIVED, **facts,
                      'first_seen_at': stamp, 'updated_at': stamp}
            cols = ', '.join(values)
            marks = ', '.join('?' for _ in values)
            conn.execute(f'INSERT INTO media_file ({cols}) VALUES ({marks})',
                         tuple(values.values()))
            file_id = conn.execute('SELECT last_insert_rowid()').fetchone()[0]
            before = None
        else:
            file_id = row['id']
            before = row
            values = dict(facts)
            if rel_path != row['rel_path']:
                values['rel_path'] = rel_path
                values['placeholder'] = int(names_placeholder(rel_path))
            if media_type != row['media_type']:
                values['media_type'] = media_type
            if new_state and new_state != row['state']:
                values['state'] = new_state
            if _changed_content(row, facts) or removed:
                values['full_hash'] = None
                values['full_hash_at'] = None
                conn.execute('DELETE FROM media_file_metadata WHERE media_file_id = ?', (file_id,))
            values['updated_at'] = stamp
            sets = ', '.join(f'{k} = ?' for k in values)
            conn.execute(f'UPDATE media_file SET {sets} WHERE id = ?',
                         (*values.values(), file_id))

        after = conn.execute('SELECT * FROM media_file WHERE id = ?', (file_id,)).fetchone()
        kept = {}
        if before is not None:
            kept = {k: before[k] for k in _KEPT_IN_DETAIL if before[k] is not None}
        full_detail = dict(detail or {})
        if kept:
            full_detail['before'] = kept
        conn.execute(
            'INSERT INTO media_file_event (media_file_id, at, kind, actor_kind, actor_name, '
            'actor_account_id, summary, path_before, path_after, size_before, size_after, '
            'hash_before, hash_after, transfer_id, webhook_source, webhook_id, '
            'backup_capture_id, edit_job_id, detail) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (file_id, stamp, kind, actor.kind, actor.name, actor.account_id,
             summary or _DEFAULT_SUMMARY[kind],
             before['rel_path'] if before is not None else None,
             None if removed else after['rel_path'],
             before['size'] if before is not None else None,
             None if removed else after['size'],
             before['quick_hash'] if before is not None else None,
             None if removed else after['quick_hash'],
             links.get('transfer_id'), links.get('webhook_source'), links.get('webhook_id'),
             links.get('backup_capture_id'), links.get('edit_job_id'),
             json.dumps(full_detail, default=str) if full_detail else None))
        return file_id

    def add_indexed(self, rows: Iterable[Dict[str, Any]], *, actor) -> int:
        """
        The first fill: rows for files already here, each with an `indexed`
        line. A path that already has a row is left alone (a sync recorded it
        first, which is the better record). Returns how many were added.
        """
        added = 0
        stamp = now()
        try:
            with self.db.get_connection() as conn:
                for item in rows:
                    facts = {k: v for k, v in item.items() if k in FACT_COLUMNS}
                    values = {'media_type': item['media_type'], 'rel_path': item['rel_path'],
                              'placeholder': int(names_placeholder(item['rel_path'])),
                              'size': facts.pop('size', 0) or 0,
                              'mtime': facts.pop('mtime', 0) or 0,
                              'state': STATE_ARRIVED, 'arrived_via': 'index', **facts,
                              'first_seen_at': stamp, 'updated_at': stamp,
                              'last_checked_at': stamp}
                    cols = ', '.join(values)
                    marks = ', '.join('?' for _ in values)
                    cur = conn.execute(f'INSERT OR IGNORE INTO media_file ({cols}) VALUES ({marks})',
                                       tuple(values.values()))
                    if not cur.rowcount:
                        continue
                    file_id = cur.lastrowid
                    conn.execute(
                        'INSERT INTO media_file_event (media_file_id, at, kind, actor_kind, '
                        'actor_name, actor_account_id, summary, path_after, size_after, '
                        'hash_after) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                        (file_id, stamp, KIND_INDEXED, actor.kind, actor.name, actor.account_id,
                         _DEFAULT_SUMMARY[KIND_INDEXED], values['rel_path'], values['size'],
                         values.get('quick_hash')))
                    added += 1
                conn.commit()
        except sqlite3.Error as exc:
            print(f"⚠️  media_file index batch not saved: {exc}")
        return added

    def mark_synced(self, media_type: str, prefix: str, transfer_id: Optional[str]) -> int:
        """A sync finished for this folder: every file still in it was confirmed."""
        prefix = prefix.strip('/')
        if not media_type or not prefix:
            return 0
        start = prefix + '/'
        try:
            with self.db.get_connection() as conn:
                cur = conn.execute(
                    "UPDATE media_file SET last_synced_at = ?, last_transfer_id = ? "
                    " WHERE media_type = ? AND substr(rel_path, 1, ?) = ? AND state != 'removed'",
                    (now(), transfer_id, media_type, len(start), start))
                conn.commit()
                return cur.rowcount
        except sqlite3.Error as exc:
            print(f"⚠️  media_file sync time not saved: {exc}")
            return 0

    # -- what's inside ---------------------------------------------------------------

    def metadata(self, media_file_id: int, tool: str) -> Optional[Dict[str, Any]]:
        """A tool's last reading of this file, only if the file is unchanged since."""
        with self.db.get_connection() as conn:
            row = conn.execute(
                'SELECT m.*, f.size AS file_size, f.mtime AS file_mtime '
                '  FROM media_file_metadata m JOIN media_file f ON f.id = m.media_file_id '
                ' WHERE m.media_file_id = ? AND m.tool = ?', (media_file_id, tool)).fetchone()
        if row is None or row['for_size'] != row['file_size'] or row['for_mtime'] != row['file_mtime']:
            return None
        out = dict(row)
        for key in ('summary', 'raw'):
            try:
                out[key] = json.loads(out[key]) if out.get(key) else None
            except (TypeError, ValueError):
                out[key] = None
        return out

    def save_metadata(self, media_file_id: int, tool: str, *, size: int, mtime: int,
                      summary: Any = None, raw: Any = None,
                      tool_version: Optional[str] = None) -> bool:
        try:
            with self.db.get_connection() as conn:
                conn.execute(
                    'INSERT INTO media_file_metadata (media_file_id, tool, tool_version, read_at, '
                    'for_size, for_mtime, summary, raw) VALUES (?, ?, ?, ?, ?, ?, ?, ?) '
                    'ON CONFLICT(media_file_id, tool) DO UPDATE SET '
                    'tool_version = excluded.tool_version, read_at = excluded.read_at, '
                    'for_size = excluded.for_size, for_mtime = excluded.for_mtime, '
                    'summary = excluded.summary, raw = excluded.raw',
                    (media_file_id, tool, tool_version, now(), size, mtime,
                     json.dumps(summary, default=str) if summary is not None else None,
                     json.dumps(raw, default=str) if raw is not None else None))
                conn.commit()
                return True
        except sqlite3.Error as exc:
            print(f"⚠️  media_file metadata not saved: {exc}")
            return False

    def refresh_stamp(self, media_file_id: int, facts: Dict[str, Any]) -> None:
        """Fill fingerprints on an unchanged file (a reading, not a change: no history line)."""
        facts = {k: v for k, v in facts.items() if k in ('quick_hash', 'segment_uid', 'inode',
                                                         'device', 'last_checked_at')}
        if not facts:
            return
        try:
            with self.db.get_connection() as conn:
                sets = ', '.join(f'{k} = ?' for k in facts)
                conn.execute(f'UPDATE media_file SET {sets} WHERE id = ?',
                             (*facts.values(), media_file_id))
                conn.commit()
        except sqlite3.Error as exc:
            print(f"⚠️  media_file stamp not saved: {exc}")
