#!/usr/bin/env python3
"""
DragonCP Database Manager
Provides SQLite database initialization and connection management
"""

import json
import logging
import os
import re
import sqlite3
import time
import uuid
from typing import List

from telemetry.meters import waited_for_database

logger = logging.getLogger(__name__)

#: A statement that takes this long waited, or is one to look at.
WAITED_SECONDS = 0.1


class TimedConnection(sqlite3.Connection):
    """
    An ordinary connection that counts waits. SQLite has one writer at a time, and a
    statement that finds another one waits for up to 5 seconds and then fails.
    """

    def _timed(self, what, run, *args):
        began, refused = time.monotonic(), False
        try:
            return run(*args)
        except sqlite3.OperationalError as error:
            refused = 'locked' in str(error) or 'busy' in str(error)
            raise
        finally:
            took = time.monotonic() - began
            if refused or took >= WAITED_SECONDS:
                waited_for_database(what, round(took * 1000), refused=refused)

    def execute(self, sql, *args):
        return self._timed(_statement(sql), super().execute, sql, *args)

    def executemany(self, sql, *args):
        return self._timed(_statement(sql), super().executemany, sql, *args)

    def commit(self):
        return self._timed('commit', super().commit)

    def __exit__(self, *error):
        return self._timed('commit', super().__exit__, *error)


def _statement(sql: str) -> str:
    return 'read' if sql.lstrip()[:6].upper() in ('SELECT', 'PRAGMA') else 'write'


class DatabaseManager:
    """Database manager for SQLite operations"""
    
    def __init__(self, db_path: str = "dragoncp.db"):
        # Store database path relative to script directory
        script_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.db_path = os.path.join(script_dir, db_path)
        logger.debug(f"Database path: {self.db_path}")
        self.init_database()

    def _ensure_column(self, conn, table_name: str, column_name: str, column_sql: str):
        """Add a missing column to an existing table."""
        # table_xinfo, not table_info: the latter leaves generated columns out.
        existing_columns = {
            row[1] for row in conn.execute(f"PRAGMA table_xinfo({table_name})").fetchall()
        }

        if column_name in existing_columns:
            return

        conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_sql}")
        logger.info(f"Added missing column {table_name}.{column_name}")

    def _migrate_discord_to_connector(self, conn):
        """Move the single Discord webhook onto the connector layer.

        Discord used to be five `DISCORD_*` rows in `app_settings`: one URL,
        one on/off switch and three presentation URLs. It is now a connector
        with named destinations and per-event routing.

        The upgrade has to be invisible. The stored URL becomes a destination
        called "Default", and **no routing rows are written** — a missing route
        means "use the default", so every notification carries on going exactly
        where it went before.

        Guarded on the connector row already existing rather than on a version
        number, so it is safe to run on every start and safe to run twice.
        """
        already = conn.execute(
            "SELECT 1 FROM connector WHERE connector_id = 'discord'"
        ).fetchone()
        if already:
            return

        rows = conn.execute(
            "SELECT key, value FROM app_settings WHERE key LIKE 'DISCORD_%'"
        ).fetchall()
        if not rows:
            return

        values = {row[0]: (row[1] or '') for row in rows}
        webhook_url = values.get('DISCORD_WEBHOOK_URL', '').strip()
        enabled = values.get('DISCORD_NOTIFICATIONS_ENABLED', '').strip().lower() \
            in ('1', 'true', 'yes', 'on')
        config = {
            'app_url': values.get('DISCORD_APP_URL', '').strip(),
            'icon_url': values.get('DISCORD_ICON_URL', '').strip(),
            'manual_sync_thumbnail_url':
                values.get('DISCORD_MANUAL_SYNC_THUMBNAIL_URL', '').strip(),
        }
        config = {k: v for k, v in config.items() if v}

        if not webhook_url and not config and not enabled:
            # Rows existed but held nothing. Leave no connector row behind, so
            # the Integrations page shows Discord as never configured rather
            # than as configured-and-empty.
            conn.execute("DELETE FROM app_settings WHERE key LIKE 'DISCORD_%'")
            return

        conn.execute('''
            INSERT INTO connector (connector_id, display_name, enabled, config)
            VALUES ('discord', 'Discord', ?, ?)
        ''', (1 if enabled else 0, json.dumps(config)))

        if webhook_url:
            target_id = f"tgt_{uuid.uuid4().hex[:12]}"
            secret_ref = f"target:{target_id}"
            conn.execute('''
                INSERT INTO connector_secret (connector_id, name, value)
                VALUES ('discord', ?, ?)
            ''', (secret_ref, webhook_url))
            conn.execute('''
                INSERT INTO connector_target
                    (target_id, connector_id, label, secret_ref, is_default, enabled)
                VALUES (?, 'discord', 'Default', ?, 1, 1)
            ''', (target_id, secret_ref))

        # One value, one home. Leaving these behind would give the same
        # setting two places to live, which is the exact failure the settings
        # boundary was rebuilt to end.
        conn.execute("DELETE FROM app_settings WHERE key LIKE 'DISCORD_%'")
        logger.info("Migrated Discord settings onto the connector layer")

    # ---- the title index -------------------------------------------------

    _MEDIA_TITLE_SQL = '''
        CREATE TABLE IF NOT EXISTS media_title (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            external_id TEXT,
            media_type TEXT,
            service_item_id INTEGER,
            service_item_id_seen_at DATETIME,
            title TEXT,
            year INTEGER,
            title_slug TEXT,
            imdb_id TEXT,
            local_folder TEXT,
            present_in_service INTEGER DEFAULT 1,
            last_seen_in_service_at DATETIME,
            tmdb_kind TEXT,
            tmdb_id INTEGER,
            tmdb_name TEXT,
            tmdb_year INTEGER,
            tmdb_matched_by TEXT,
            tmdb_matched_at DATETIME,
            tmdb_picked_by TEXT,
            tmdb_searched_at DATETIME,
            tmdb_poster TEXT,
            first_seen_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            presence TEXT GENERATED ALWAYS AS ({presence}) VIRTUAL,
            tmdb_clash_kind TEXT,
            tmdb_clash_id INTEGER
        )
    '''

    #: Where a title is: `local` (a folder on the media server), `arr_only`
    #: (only in Sonarr's or Radarr's list, kept for the Library tab, the sync
    #: and Seerr), or `gone` (a local-only title whose folder was deleted,
    #: kept for its file history). Worked out by SQLite from the folder, so it
    #: cannot drift from it. The Media index shows `local` only.
    _MEDIA_TITLE_PRESENCE = (
        "CASE WHEN local_folder IS NOT NULL THEN 'local' "
        "WHEN source = 'local' THEN 'gone' ELSE 'arr_only' END"
    )

    # Counts are a cache of what the service said, which is why every row
    # carries the moment it was true. A reader that cannot see the age of an
    # answer ends up trusting a stale one.
    _MEDIA_TITLE_SEASON_SQL = '''
        CREATE TABLE IF NOT EXISTS media_title_season (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            media_title_id INTEGER NOT NULL,
            season_number INTEGER NOT NULL,
            episodes_total INTEGER,
            episodes_with_file INTEGER,
            episodes_monitored INTEGER,
            refreshed_at DATETIME,
            last_synced_transfer_id TEXT,
            last_synced_at DATETIME,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(media_title_id, season_number)
        )
    '''

    _MEDIA_ITEM_COLUMNS = (
        'id', 'source', 'external_id', 'media_type', 'service_item_id',
        'service_item_id_seen_at', 'title', 'year', 'title_slug', 'imdb_id',
        'local_folder', 'present_in_service', 'last_seen_in_service_at',
        'first_seen_at', 'updated_at',
    )

    def _create_title_index_tables(self, conn):
        """
        The title table, its seasons, and the columns that point at it.

        One row per show or film: every title Sonarr or Radarr lists, and
        every folder here they do not (`source = 'local'`). Keyed by the
        service's external id where there is one, and unique by
        (media type, folder) and by TMDB id. See models/media_title.py.

        Until this change the table was `media_item`, held only what the
        services list, and could not take a row without a service id. It is
        rebuilt once into `media_title`, keeping every row id, so the
        transfers and stored versions that point at a title still do.

        Plain nullable integers rather than declared foreign keys: no other
        table in this database declares one, and SQLite does not enforce them
        unless switched on per connection.
        """
        tables = self._table_names(conn)
        if 'media_item' in tables and 'media_title' not in tables:
            self._rename_media_item(conn, tables)

        conn.execute(self._MEDIA_TITLE_SQL.format(presence=self._MEDIA_TITLE_PRESENCE))
        conn.execute(self._MEDIA_TITLE_SEASON_SQL)
        # TMDB's poster path ("/abc.jpg"). NULL: not looked up yet; '': TMDB
        # has none. A path, not an address, so each screen picks its size.
        self._ensure_column(conn, 'media_title', 'tmdb_poster', "TEXT")
        self._ensure_column(conn, 'media_title', 'presence',
                            f"TEXT GENERATED ALWAYS AS ({self._MEDIA_TITLE_PRESENCE}) VIRTUAL")
        # The TMDB entry this title is, which another title already holds:
        # set when a match is refused or taken away for that reason, cleared
        # when the title gets an id. One show in two folders when both have a
        # folder here (models/media_title.py, SPLIT_*).
        self._ensure_column(conn, 'media_title', 'tmdb_clash_kind', "TEXT")
        self._ensure_column(conn, 'media_title', 'tmdb_clash_id', "INTEGER")
        self._ensure_column(conn, 'transfers', 'media_title_id', "INTEGER")
        self._ensure_column(conn, 'backup_capture', 'media_title_id', "INTEGER")
        conn.execute('DROP INDEX IF EXISTS idx_transfers_media_item')
        conn.execute('DROP INDEX IF EXISTS idx_backup_capture_media_item')

        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_title_folder ON media_title(local_folder)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_title_service ON media_title(source, service_item_id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_title_type ON media_title(media_type)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_title_season_title ON media_title_season(media_title_id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_transfers_media_title ON transfers(media_title_id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_capture_media_title ON backup_capture(media_title_id)')

        # Unique only where the value is there: a local-only title has no
        # service id, and a title with no folder here has no folder. If old
        # data already breaks one of these, the index waits (and the store
        # still refuses new duplicates) rather than stopping the start.
        for name, sql in (
            ('idx_media_title_identity',
             'ON media_title(source, external_id) WHERE external_id IS NOT NULL'),
            ('idx_media_title_disk',
             'ON media_title(media_type, local_folder) '
             'WHERE local_folder IS NOT NULL AND media_type IS NOT NULL'),
            ('idx_media_title_tmdb',
             'ON media_title(tmdb_kind, tmdb_id) WHERE tmdb_id IS NOT NULL'),
        ):
            try:
                conn.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS {name} {sql}')
            except sqlite3.IntegrityError as exc:
                logger.warning(f"{name} not created yet, existing rows repeat a value: {exc}")

        if 'title_link' in self._table_names(conn):
            self._fold_title_links(conn)

    @staticmethod
    def _table_names(conn) -> set:
        return {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}

    def _rename_media_item(self, conn, tables):
        """`media_item` -> `media_title`, all or nothing."""
        conn.commit()
        conn.execute('SAVEPOINT media_title_rename')
        try:
            conn.execute(self._MEDIA_TITLE_SQL.format(presence=self._MEDIA_TITLE_PRESENCE))
            old = {r[1] for r in conn.execute('PRAGMA table_info(media_item)')}
            cols = ', '.join(c for c in self._MEDIA_ITEM_COLUMNS if c in old)
            conn.execute(f'INSERT INTO media_title ({cols}) SELECT {cols} FROM media_item')
            moved = conn.execute('SELECT COUNT(*) FROM media_title').fetchone()[0]

            if 'media_item_season' in tables:
                conn.execute(self._MEDIA_TITLE_SEASON_SQL)
                conn.execute('''
                    INSERT INTO media_title_season
                        (id, media_title_id, season_number, episodes_total,
                         episodes_with_file, episodes_monitored, refreshed_at,
                         last_synced_transfer_id, last_synced_at, created_at, updated_at)
                    SELECT id, media_item_id, season_number, episodes_total,
                           episodes_with_file, episodes_monitored, refreshed_at,
                           last_synced_transfer_id, last_synced_at, created_at, updated_at
                      FROM media_item_season
                ''')
                conn.execute('DROP TABLE media_item_season')
            conn.execute('DROP TABLE media_item')

            for table in ('transfers', 'backup_capture'):
                have = {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}
                if 'media_item_id' in have and 'media_title_id' not in have:
                    conn.execute(f'ALTER TABLE {table} RENAME COLUMN media_item_id TO media_title_id')

            self._fill_title_facts(conn)
            conn.execute('RELEASE media_title_rename')
        except Exception:
            conn.execute('ROLLBACK TO media_title_rename')
            conn.execute('RELEASE media_title_rename')
            raise
        logger.info(f"Renamed the title index to media_title ({moved} titles)")

    @staticmethod
    def _fill_title_facts(conn):
        """
        What the rows already say but the old table never wrote down: a
        Radarr title is a film and its id is its TMDB id; a Sonarr title's
        TMDB id is on the notifications Sonarr sent for it.
        """
        conn.execute("""
            UPDATE media_title SET media_type = 'movies'
             WHERE source = 'radarr' AND (media_type IS NULL OR media_type = '')
        """)
        conn.execute("""
            UPDATE media_title
               SET tmdb_kind = 'movie', tmdb_id = CAST(external_id AS INTEGER),
                   tmdb_matched_by = 'radarr', tmdb_matched_at = CURRENT_TIMESTAMP
             WHERE source = 'radarr' AND tmdb_id IS NULL
               AND CAST(external_id AS INTEGER) > 0
        """)
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if 'sonarr_webhook' not in tables:
            return
        have = {r[1] for r in conn.execute('PRAGMA table_info(sonarr_webhook)')}
        if 'tmdb_id' in have:
            rows = conn.execute("""
                SELECT m.id, MAX(CAST(w.tmdb_id AS INTEGER))
                  FROM media_title m
                  JOIN sonarr_webhook w ON w.tvdb_id = m.external_id
                 WHERE m.source = 'sonarr' AND m.tmdb_id IS NULL
                   AND CAST(w.tmdb_id AS INTEGER) > 0
                 GROUP BY m.id
            """).fetchall()
            for title_id, tmdb_id in rows:
                if conn.execute("SELECT 1 FROM media_title WHERE tmdb_kind = 'tv' "
                                "AND tmdb_id = ?", (tmdb_id,)).fetchone():
                    continue
                conn.execute("""
                    UPDATE media_title SET tmdb_kind = 'tv', tmdb_id = ?,
                           tmdb_matched_by = 'sonarr', tmdb_matched_at = CURRENT_TIMESTAMP
                     WHERE id = ?
                """, (tmdb_id, title_id))
        if 'media_type' in have:
            rows = conn.execute("""
                SELECT m.id, MAX(w.media_type)
                  FROM media_title m
                  JOIN sonarr_webhook w ON w.tvdb_id = m.external_id
                 WHERE m.source = 'sonarr' AND (m.media_type IS NULL OR m.media_type = '')
                   AND w.media_type IN ('tvshows', 'anime')
                 GROUP BY m.id
            """).fetchall()
            for title_id, media_type in rows:
                conn.execute("""
                    UPDATE media_title SET media_type = ?
                     WHERE id = ? AND NOT EXISTS (
                        SELECT 1 FROM media_title o
                         WHERE o.media_type = ? AND o.local_folder = media_title.local_folder
                           AND o.id != media_title.id)
                """, (media_type, title_id, media_type))

    def _fold_title_links(self, conn):
        """
        Manual TMDB picks move from `title_link` onto the title they name.

        `title_link` held a TMDB show per series folder: picked by a person
        for a series Sonarr does not have, or found from Sonarr's ids. That
        is now the title's own TMDB id; a folder with no title row yet gets
        a local-only one.
        """
        year_suffix = re.compile(r'\s*\((\d{4})\)\s*$')
        conn.commit()
        conn.execute('SAVEPOINT fold_title_links')
        try:
            moved = skipped = 0
            rows = conn.execute(
                'SELECT media_type, folder, tmdb_id, tmdb_name, tmdb_year, source, '
                '       linked_by, linked_at FROM title_link').fetchall()
            for media_type, folder, tmdb_id, name, year, source, by, at in rows:
                kind = 'movie' if media_type == 'movies' else 'tv'
                matched_by = 'admin' if (source or 'manual') == 'manual' else 'sonarr'
                target = conn.execute(
                    'SELECT id, tmdb_matched_by FROM media_title WHERE local_folder = ? '
                    '   AND (media_type = ? OR media_type IS NULL) '
                    ' ORDER BY media_type IS NULL LIMIT 1',
                    (folder, media_type)).fetchone()
                if target is None:
                    found = year_suffix.search(folder or '')
                    conn.execute(
                        "INSERT INTO media_title (source, media_type, local_folder, title, "
                        "year, present_in_service) VALUES ('local', ?, ?, ?, ?, 0)",
                        (media_type, folder, year_suffix.sub('', folder or '') or folder,
                         int(found.group(1)) if found else None))
                    target = (conn.execute('SELECT last_insert_rowid()').fetchone()[0], None)
                elif target[1] == 'admin' and matched_by != 'admin':
                    skipped += 1
                    continue
                if conn.execute('SELECT 1 FROM media_title WHERE tmdb_kind = ? AND tmdb_id = ? '
                                'AND id != ?', (kind, tmdb_id, target[0])).fetchone():
                    skipped += 1
                    continue
                conn.execute('''
                    UPDATE media_title
                       SET media_type = COALESCE(media_type, ?), tmdb_kind = ?, tmdb_id = ?,
                           tmdb_name = ?, tmdb_year = ?, tmdb_matched_by = ?,
                           tmdb_matched_at = ?, tmdb_picked_by = ?,
                           updated_at = CURRENT_TIMESTAMP
                     WHERE id = ?
                ''', (media_type, kind, tmdb_id, name, year, matched_by, at,
                      by if matched_by == 'admin' else None, target[0]))
                moved += 1
            conn.execute('DROP TABLE title_link')
            conn.execute('RELEASE fold_title_links')
        except Exception:
            conn.execute('ROLLBACK TO fold_title_links')
            conn.execute('RELEASE fold_title_links')
            raise
        if moved or skipped:
            logger.info(f"Moved {moved} TMDB picks onto their titles"
                  + (f", {skipped} already taken" if skipped else ''))

    @staticmethod
    def _insert_title(conn, values: dict) -> bool:
        """One backfilled title. A folder or TMDB id another row already
        holds is left off rather than losing the title."""
        for drop in ((), ('local_folder',),
                     ('local_folder', 'tmdb_kind', 'tmdb_id', 'tmdb_matched_by')):
            row = {k: v for k, v in values.items() if k not in drop and v not in (None, '')}
            cols = ', '.join(row)
            try:
                conn.execute(f"INSERT INTO media_title ({cols}) "
                             f"VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
                return True
            except sqlite3.IntegrityError:
                if conn.execute('SELECT 1 FROM media_title WHERE source = ? AND external_id = ?',
                                (values['source'], values['external_id'])).fetchone():
                    return False
        return False

    def _backfill_media_titles(self, conn):
        """
        Build the title index out of rows this database already holds.

        No API call, no operator step. Every notification ever received carries
        the external identifier — `tvdb_id` on every series row, `tmdb_id`
        on every film row — and each one points at the transfer it
        started, which is where the library folder name actually lives. Between
        the two, the mapping this table exists to hold can simply be read off.

        Runs once: guarded on the table being empty rather than on a version
        number, so it is safe on every start and safe to run twice. An install
        with no history gets an empty table and fills it as webhooks arrive.
        Local-only folders are added by the folder scan, not here: that needs
        the library paths, which the database does not know.

        A title string is used in exactly one place here — attributing the
        transfers that were started by hand or by Explore and so never carried
        an identifier. That is a one-off at migration rather than a lookup on
        every operation, and anything it cannot match is left null and shown as
        unattributed rather than guessed at.
        """
        if conn.execute('SELECT COUNT(*) FROM media_title').fetchone()[0] > 0:
            return

        present = self._table_names(conn)
        made = 0

        # -- series, keyed by tvdb_id ---------------------------------------
        if 'sonarr_webhook' in present:
            rows = conn.execute("""
                SELECT tvdb_id,
                       MAX(series_title)      AS title,
                       MAX(series_title_slug) AS slug,
                       MAX(imdb_id)           AS imdb_id,
                       MAX(series_id)         AS service_item_id,
                       MAX(year)              AS year,
                       MAX(media_type)        AS media_type,
                       MAX(CAST(tmdb_id AS INTEGER)) AS tmdb_id
                  FROM sonarr_webhook
                 WHERE tvdb_id IS NOT NULL AND tvdb_id != ''
                 GROUP BY tvdb_id
            """).fetchall()
            # Positional rather than by name: this connection is the plain one
            # init_database opens, without a row factory.
            for tvdb_id, title, slug, imdb_id, service_item_id, year, media_type, tmdb_id in rows:
                folder = conn.execute("""
                    SELECT t.folder_name FROM transfers t
                      JOIN sonarr_webhook w ON w.transfer_id = t.transfer_id
                     WHERE w.tvdb_id = ? AND t.folder_name IS NOT NULL
                     ORDER BY t.created_at DESC LIMIT 1
                """, (tvdb_id,)).fetchone()
                has_tmdb = bool(tmdb_id and tmdb_id > 0)
                made += self._insert_title(conn, {
                    'source': 'sonarr', 'external_id': str(tvdb_id),
                    'media_type': media_type if media_type in ('tvshows', 'anime') else None,
                    'service_item_id': service_item_id, 'title': title, 'year': year,
                    'title_slug': slug, 'imdb_id': imdb_id,
                    'local_folder': folder[0] if folder else None,
                    'tmdb_kind': 'tv' if has_tmdb else None,
                    'tmdb_id': tmdb_id if has_tmdb else None,
                    'tmdb_matched_by': 'sonarr' if has_tmdb else None,
                })

        # -- films, keyed by tmdb_id ----------------------------------------
        if 'radarr_webhook' in present:
            rows = conn.execute("""
                SELECT tmdb_id,
                       MAX(title)   AS title,
                       MAX(imdb_id) AS imdb_id,
                       MAX(year)    AS year
                  FROM radarr_webhook
                 WHERE tmdb_id IS NOT NULL AND tmdb_id != ''
                 GROUP BY tmdb_id
            """).fetchall()
            for tmdb_id, title, imdb_id, year in rows:
                folder = conn.execute("""
                    SELECT t.folder_name FROM transfers t
                      JOIN radarr_webhook w ON w.transfer_id = t.transfer_id
                     WHERE w.tmdb_id = ? AND t.folder_name IS NOT NULL
                     ORDER BY t.created_at DESC LIMIT 1
                """, (tmdb_id,)).fetchone()
                try:
                    number = int(tmdb_id)
                except (TypeError, ValueError):
                    number = 0
                made += self._insert_title(conn, {
                    'source': 'radarr', 'external_id': str(tmdb_id), 'media_type': 'movies',
                    'title': title, 'year': year, 'imdb_id': imdb_id,
                    'local_folder': folder[0] if folder else None,
                    'tmdb_kind': 'movie' if number > 0 else None,
                    'tmdb_id': number if number > 0 else None,
                    'tmdb_matched_by': 'radarr' if number > 0 else None,
                })

        if not made:
            return

        # -- attach transfers, identifier first ------------------------------
        linked = 0
        for wh, col, src in (('sonarr_webhook', 'tvdb_id', 'sonarr'),
                             ('radarr_webhook', 'tmdb_id', 'radarr')):
            if wh not in present:
                continue
            cur = conn.execute(f"""
                UPDATE transfers SET media_title_id = (
                    SELECT m.id FROM media_title m
                      JOIN {wh} w ON w.{col} = m.external_id
                     WHERE w.transfer_id = transfers.transfer_id
                       AND m.source = '{src}'
                     LIMIT 1)
                 WHERE media_title_id IS NULL
                   AND transfer_id IN (SELECT transfer_id FROM {wh}
                                        WHERE transfer_id IS NOT NULL)
            """)
            linked += cur.rowcount or 0

        # -- then, and only then, by folder name -----------------------------
        by_name = conn.execute("""
            UPDATE transfers SET media_title_id = (
                SELECT m.id FROM media_title m
                 WHERE m.local_folder = transfers.folder_name LIMIT 1)
             WHERE media_title_id IS NULL AND folder_name IS NOT NULL
               AND EXISTS (SELECT 1 FROM media_title m
                            WHERE m.local_folder = transfers.folder_name)
        """).rowcount or 0

        # -- stored versions follow their transfer, or their folder ----------
        if 'backup_capture' in present:
            conn.execute("""
                UPDATE backup_capture SET media_title_id = (
                    SELECT t.media_title_id FROM transfers t
                     WHERE t.transfer_id = backup_capture.source_transfer_id
                       AND t.media_title_id IS NOT NULL LIMIT 1)
                 WHERE media_title_id IS NULL AND source_transfer_id IS NOT NULL
            """)
            conn.execute("""
                UPDATE backup_capture SET media_title_id = (
                    SELECT m.id FROM media_title m
                     WHERE m.local_folder = backup_capture.title LIMIT 1)
                 WHERE media_title_id IS NULL AND title IS NOT NULL
                   AND EXISTS (SELECT 1 FROM media_title m
                                WHERE m.local_folder = backup_capture.title)
            """)

        logger.info(f"Built the title index: {made} titles, "
              f"{linked} transfers by identifier, {by_name} by folder name")

    def _create_media_edit_tables(self, conn):
        """Track edits from Explore (TASK-029): what was changed in which file, for Undo."""
        # One press of Apply (or Undo): which title, what was asked, by whom.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS media_edit_job (
                id TEXT PRIMARY KEY,
                library TEXT NOT NULL,
                folder TEXT NOT NULL,
                kind TEXT NOT NULL,
                undo_of TEXT,
                recipe TEXT,
                actor TEXT,
                dry_run INTEGER DEFAULT 0,
                status TEXT NOT NULL,
                total INTEGER DEFAULT 0,
                done INTEGER DEFAULT 0,
                failed INTEGER DEFAULT 0,
                skipped INTEGER DEFAULT 0,
                summary TEXT,
                started_at DATETIME,
                finished_at DATETIME,
                undone_by TEXT
            )
        ''')
        conn.execute(
            'CREATE INDEX IF NOT EXISTS idx_media_edit_job_folder '
            'ON media_edit_job(library, folder, started_at DESC)'
        )
        # One file's edit: its tracks before and after, and its size and time
        # after, so Explore can tell the file is still what the edit left.
        # path is where the file was at that moment and does not follow a rename: find the
        #   file by media_file_id.
        # origin_size is the size before the first edit in a row of edits.
        # An edit counts only while the file still has size_after and mtime_after (whole
        #   seconds).
        conn.execute('''
            CREATE TABLE IF NOT EXISTS media_edit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                library TEXT NOT NULL,
                path TEXT NOT NULL,
                action TEXT NOT NULL,
                status TEXT NOT NULL,
                message TEXT,
                before TEXT,
                after TEXT,
                size_before INTEGER,
                mtime_before INTEGER,
                size_after INTEGER,
                mtime_after INTEGER,
                origin_size INTEGER,
                capture_id TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        conn.execute(
            'CREATE INDEX IF NOT EXISTS idx_media_edit_path ON media_edit(library, path, id DESC)'
        )
        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_edit_job_id ON media_edit(job_id)')
        # Words the operator strips from track names, pre-ticked next time.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS media_name_word (
                word TEXT PRIMARY KEY COLLATE NOCASE,
                added_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

    def _create_media_file_tables(self, conn):
        """
        The master media table: one row per video file on the media server,
        its history, and what an MKV tool read from it (TASK-034).

        `media_file.id` is the file's identity and never changes: a rename,
        an upgrade to a new file for the same episode, or an edit updates the
        row in place, so one episode keeps one timeline. A removed file keeps
        its row (`state = removed`) and gets it back if a file returns to that
        path. Every change writes the row and one `media_file_event` in the
        same transaction (models/media_file.py), so the two never disagree.
        """
        # quality and service_file_id are always NULL: no caller passes them.
        # remote_size and remote_mtime are the file's own size and time here on arrival. The
        #   remote server was never asked, and nothing reads them.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS media_file (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                media_type TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                media_title_id INTEGER,
                slot_key TEXT,
                season INTEGER,
                episode INTEGER,
                episode_last INTEGER,
                absolute_episode INTEGER,
                size INTEGER NOT NULL,
                mtime INTEGER NOT NULL,
                inode INTEGER,
                device INTEGER,
                quick_hash TEXT,
                full_hash TEXT,
                full_hash_at DATETIME,
                segment_uid TEXT,
                arrived_at DATETIME,
                arrived_via TEXT,
                remote_size INTEGER,
                remote_mtime INTEGER,
                service_file_id INTEGER,
                quality TEXT,
                last_synced_at DATETIME,
                last_transfer_id TEXT,
                state TEXT NOT NULL DEFAULT 'arrived',
                last_recipe TEXT,
                placeholder INTEGER NOT NULL DEFAULT 0,
                first_seen_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                last_checked_at DATETIME,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (media_type, rel_path)
            )
        ''')
        # 1 while the file's name still has TBA where its title goes. Read
        # from the name every time the path is written (models/media_file.py),
        # so it cannot disagree with it; rows from before are marked here.
        self._ensure_column(conn, 'media_file', 'placeholder', 'INTEGER NOT NULL DEFAULT 0')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_file_placeholder '
                     'ON media_file (media_type) WHERE placeholder = 1')
        self._mark_placeholders(conn)
        self._align_episode_reading(conn)
        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_file_title '
                     'ON media_file (media_title_id, season, episode)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_file_slot ON media_file (slot_key)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_file_inode ON media_file (device, inode)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_file_quick ON media_file (quick_hash)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_file_full ON media_file (full_hash)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_file_state ON media_file (state)')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS media_file_event (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                media_file_id INTEGER NOT NULL,
                at DATETIME DEFAULT CURRENT_TIMESTAMP,
                kind TEXT NOT NULL,
                actor_kind TEXT NOT NULL,
                actor_name TEXT NOT NULL,
                actor_account_id INTEGER,
                summary TEXT NOT NULL,
                path_before TEXT,
                path_after TEXT,
                size_before INTEGER,
                size_after INTEGER,
                hash_before TEXT,
                hash_after TEXT,
                transfer_id TEXT,
                webhook_source TEXT,
                webhook_id INTEGER,
                backup_capture_id TEXT,
                edit_job_id TEXT,
                detail TEXT
            )
        ''')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_file_event_file '
                     'ON media_file_event (media_file_id, id DESC)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_file_event_transfer '
                     'ON media_file_event (transfer_id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_file_event_backup '
                     'ON media_file_event (backup_capture_id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_file_event_edit '
                     'ON media_file_event (edit_job_id)')
        # What an MKV tool read, kept until the file changes: `for_size` and
        # `for_mtime` are the file as it was read; a row that no longer
        # matches the file is stale and is read again.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS media_file_metadata (
                media_file_id INTEGER NOT NULL,
                tool TEXT NOT NULL,
                tool_version TEXT,
                read_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                for_size INTEGER NOT NULL,
                for_mtime INTEGER NOT NULL,
                summary TEXT,
                raw TEXT,
                PRIMARY KEY (media_file_id, tool)
            )
        ''')
        self._ensure_column(conn, 'media_edit', 'media_file_id', 'INTEGER')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_media_edit_file ON media_edit (media_file_id)')

    @staticmethod
    def _mark_placeholders(conn):
        """Bring `media_file.placeholder` in line with each file's name.

        Only names that could be one are read, so this costs nothing on a
        start-up where every row is already right.
        """
        from models.media_file import names_placeholder
        rows = conn.execute(
            "SELECT id, rel_path, placeholder FROM media_file "
            " WHERE placeholder != 0 OR rel_path LIKE '%TBA%' OR rel_path LIKE '%TBD%'"
        ).fetchall()
        for row in rows:
            flag = 1 if names_placeholder(row[1]) else 0
            if flag != row[2]:
                conn.execute('UPDATE media_file SET placeholder = ? WHERE id = ?', (flag, row[0]))

    @staticmethod
    def _align_episode_reading(conn):
        """Bring what was stored from a file's name in line with how names are read.

        A number that starts an episode's title is no second episode (2.4.6).
        Rows written before that may say otherwise, in two places:

        - `media_file.episode_last`: a kept version of an episode in between
          would be linked to the wrong library file. The links already made to
          such a row are cleared, and the next index check makes them again.
        - `backup_capture_key`: a kept version would count as a version of an
          episode it does not hold, and "keep the newest N" would count it.

        Only rows that name more than one episode are read.
        """
        from services.explore.identity import parse_episode_keys, season_number_from_folder
        rows = conn.execute(
            'SELECT id, rel_path, episode_last FROM media_file WHERE episode_last IS NOT NULL'
        ).fetchall()
        for row in rows:
            parts = (row[1] or '').replace('\\', '/').split('/')
            hint = season_number_from_folder(parts[1]) if len(parts) >= 3 else None
            keys = parse_episode_keys(parts[-1], hint)
            last = keys[-1].episode if len(keys) > 1 else None
            if last != row[2]:
                conn.execute('UPDATE media_file SET episode_last = ? WHERE id = ?', (last, row[0]))
                conn.execute('UPDATE backup_capture_file SET media_file_id = NULL '
                             'WHERE media_file_id = ?', (row[0],))

        several = conn.execute(
            'SELECT capture_id FROM backup_capture_key GROUP BY capture_id HAVING COUNT(*) > 1'
        ).fetchall()
        for (capture_id,) in several:
            own = conn.execute('SELECT slot_key, season_number FROM backup_capture '
                               'WHERE capture_id = ?', (capture_id,)).fetchone()
            names = [(r[0] or '').replace('\\', '/').rsplit('/', 1)[-1] for r in conn.execute(
                'SELECT relative_path FROM backup_capture_file '
                'WHERE capture_id = ? AND is_media = 1', (capture_id,)).fetchall()]
            if not own or not names:
                continue
            held = {str(key) for name in names for key in parse_episode_keys(name, own[1])}
            for (slot_key,) in conn.execute(
                    'SELECT slot_key FROM backup_capture_key WHERE capture_id = ?',
                    (capture_id,)).fetchall():
                if slot_key != own[0] and (slot_key or '').rsplit('|', 1)[-1] not in held:
                    conn.execute('DELETE FROM backup_capture_key '
                                 'WHERE capture_id = ? AND slot_key = ?', (capture_id, slot_key))

    def _create_title_tables(self, conn):
        """Renames from Explore (TASK-028): titles, where they came from, who ran what."""
        # Who started a rename, and whether it was put back. Rows from before
        # this all came from Sonarr's webhook, which is what NULL reads as.
        self._ensure_column(conn, 'rename_webhook', 'trigger_kind', "TEXT")
        self._ensure_column(conn, 'rename_webhook', 'triggered_by', "TEXT")
        self._ensure_column(conn, 'rename_webhook', 'undone_at', "DATETIME")
        self._ensure_column(conn, 'rename_webhook', 'sonarr_message', "TEXT")

        # The last title check of one series folder: how many of its TBA
        # episodes have a title waiting, and the proposed name for each, so
        # Explore can show them without asking Sonarr on every view.
        # notified_ready: how many ready titles were already announced.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS title_check (
                media_type TEXT NOT NULL,
                folder TEXT NOT NULL,
                state TEXT NOT NULL,
                placeholders INTEGER DEFAULT 0,
                ready INTEGER DEFAULT 0,
                waiting INTEGER DEFAULT 0,
                skipped INTEGER DEFAULT 0,
                sonarr_series_id INTEGER,
                message TEXT,
                detail TEXT,
                notified_ready INTEGER DEFAULT 0,
                checked_at DATETIME,
                PRIMARY KEY (media_type, folder)
            )
        ''')
        # Episodes renamed to a TMDB title, so the title check can offer
        # Sonarr's own title once Sonarr has one.
        # file_name is the name the file got. If the file has another name now, the row no
        #   longer counts.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS episode_title (
                media_type TEXT NOT NULL,
                folder TEXT NOT NULL,
                season INTEGER NOT NULL,
                episode INTEGER NOT NULL,
                title TEXT,
                source TEXT NOT NULL,
                file_name TEXT,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (media_type, folder, season, episode)
            )
        ''')

    def _create_jellyfin_tables(self, conn):
        """Jellyfin (TASK-030): one row per play, the history Jellyfin does not keep.

        `source` is 'live' for a play DragonCP watched; the "how" columns
        (method, conversion, reasons) only exist for those. Times are UTC ISO.
        `transcode_reasons` is every reason seen during the play, as a JSON
        list; `transcode` and `source_media` the latest details, as JSON.
        `activity_log_id` in `jellyfin_play` is always NULL: it was made for an
        import of older plays that was never built (DCP-3).
        """
        conn.execute('''
            CREATE TABLE IF NOT EXISTS jellyfin_play (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL DEFAULT 'live',
                session_id TEXT,
                user_id TEXT,
                user_name TEXT,
                client TEXT,
                app_version TEXT,
                device_id TEXT,
                device_name TEXT,
                address TEXT,
                network TEXT,
                item_id TEXT,
                item_type TEXT,
                title TEXT,
                series_name TEXT,
                series_id TEXT,
                season INTEGER,
                episode INTEGER,
                year INTEGER,
                runtime_seconds INTEGER,
                path TEXT,
                provider_ids TEXT,
                started_at TEXT NOT NULL,
                last_seen_at TEXT,
                ended_at TEXT,
                watched_seconds INTEGER DEFAULT 0,
                max_position_seconds INTEGER DEFAULT 0,
                paused INTEGER DEFAULT 0,
                play_method TEXT,
                video_transcoded INTEGER DEFAULT 0,
                audio_transcoded INTEGER DEFAULT 0,
                transcode_reasons TEXT,
                transcode TEXT,
                source_media TEXT,
                activity_log_id INTEGER UNIQUE
            )
        ''')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_jellyfin_play_started '
                     'ON jellyfin_play(started_at DESC)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_jellyfin_play_open '
                     'ON jellyfin_play(ended_at) WHERE ended_at IS NULL')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_jellyfin_play_item '
                     'ON jellyfin_play(item_id)')

    def _create_seerr_tables(self, conn):
        """Seerr (TASK-030): the name, year and poster of each requested title.

        Seerr's request and issue rows carry only the title's TMDB id; the name
        comes from a second question per title, which Seerr answers out of
        TMDB. Keeping the answer here means a title is asked about once every
        few days, not on every page load, and a restart starts warm.
        `seasons` is a JSON list of [season number, episode count].
        """
        conn.execute('''
            CREATE TABLE IF NOT EXISTS seerr_title (
                media_type TEXT NOT NULL,
                tmdb_id INTEGER NOT NULL,
                title TEXT,
                year INTEGER,
                poster_path TEXT,
                seasons TEXT,
                fetched_at TEXT NOT NULL,
                PRIMARY KEY (media_type, tmdb_id)
            )
        ''')

    def _create_telemetry_tables(self, conn):
        """
        Records and numbers over time (2.4.8), written by `models/telemetry.py`.

        `app_event_day`, `app_stat_day` and `app_health_day` are kept for good. The
        other tables are cleaned by age.
        """
        conn.execute('''
            CREATE TABLE IF NOT EXISTS app_event (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                at TEXT NOT NULL,
                version TEXT NOT NULL,
                service TEXT NOT NULL,
                event TEXT NOT NULL,
                outcome TEXT NOT NULL,
                reason TEXT,
                message TEXT NOT NULL,
                job TEXT,
                trace TEXT,
                rehearsal INTEGER NOT NULL DEFAULT 0,
                facts TEXT,
                superseded INTEGER NOT NULL DEFAULT 0
            )
        ''')
        # Here to the end of `_carry_numbers`: the shape the beta had before the review of
        # 2.4.8. Goes once the beta has started with this.
        self._ensure_column(conn, 'app_event', 'superseded', 'INTEGER NOT NULL DEFAULT 0')
        older = self._older_numbers(conn)
        conn.execute('CREATE INDEX IF NOT EXISTS idx_app_event_at ON app_event(at)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_app_event_name ON app_event(event, id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_app_event_job ON app_event(job)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_app_event_trace ON app_event(trace)')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS app_event_day (
                day TEXT NOT NULL,
                version TEXT NOT NULL,
                service TEXT NOT NULL,
                event TEXT NOT NULL,
                outcome TEXT NOT NULL,
                rehearsal INTEGER NOT NULL DEFAULT 0,
                n INTEGER NOT NULL,
                first_at TEXT NOT NULL,
                last_at TEXT NOT NULL,
                PRIMARY KEY (day, version, service, event, outcome, rehearsal)
            )
        ''')
        # measure '': only how often. The others, such as bytes, have a sum and a spread.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS app_stat_day (
                day TEXT NOT NULL,
                version TEXT NOT NULL,
                service TEXT NOT NULL,
                event TEXT NOT NULL,
                kind TEXT NOT NULL,
                outcome TEXT NOT NULL,
                why TEXT NOT NULL,
                rehearsal INTEGER NOT NULL,
                measure TEXT NOT NULL,
                n INTEGER NOT NULL,
                total REAL NOT NULL,
                low REAL,
                high REAL,
                spread TEXT NOT NULL,
                PRIMARY KEY (day, version, service, event, kind, outcome, why, rehearsal, measure)
            ) WITHOUT ROWID
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS app_once (
                event TEXT NOT NULL,
                job TEXT NOT NULL,
                at TEXT NOT NULL,
                event_id INTEGER,
                took TEXT NOT NULL,
                PRIMARY KEY (event, job)
            )
        ''')
        # kind: 'call' to an outside service, 'web' for a request from the browser, 'login',
        # 'job' on the clock, 'database' for a wait.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS app_meter_hour (
                hour TEXT NOT NULL,
                version TEXT NOT NULL,
                kind TEXT NOT NULL,
                name TEXT NOT NULL,
                operation TEXT NOT NULL,
                rehearsal INTEGER NOT NULL,
                calls INTEGER NOT NULL,
                failed INTEGER NOT NULL,
                slow INTEGER NOT NULL,
                total_ms INTEGER NOT NULL,
                max_ms INTEGER NOT NULL,
                answers TEXT NOT NULL,
                outcomes TEXT NOT NULL,
                spread TEXT NOT NULL,
                PRIMARY KEY (hour, version, kind, name, operation, rehearsal)
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS app_health (
                at TEXT PRIMARY KEY,
                version TEXT NOT NULL,
                numbers TEXT NOT NULL
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS app_health_day (
                day TEXT NOT NULL,
                version TEXT NOT NULL,
                name TEXT NOT NULL,
                low REAL NOT NULL,
                high REAL NOT NULL,
                total REAL NOT NULL,
                readings INTEGER NOT NULL,
                PRIMARY KEY (day, version, name)
            )
        ''')
        self._carry_numbers(conn, older)

    @staticmethod
    def _older_numbers(conn) -> List[str]:
        """Put the number tables without a version aside, so they can be made anew."""
        older = []
        for table in ('app_meter_hour', 'app_health', 'app_health_day'):
            columns = {row[1] for row in conn.execute(f'PRAGMA table_info({table})')}
            if columns and 'version' not in columns:
                conn.execute(f'ALTER TABLE {table} RENAME TO {table}_before')
            # Asked anew: a start that was cut short here can have left it.
            if conn.execute(f'PRAGMA table_info({table}_before)').fetchall():
                older.append(table)
        return older

    @staticmethod
    def _carry_numbers(conn, older: List[str]) -> None:
        """Their rows, with no version: which one it was is not known."""
        for table, columns, values in (
                ('app_meter_hour', 'hour, version, kind, name, operation, rehearsal, calls, failed, '
                 'slow, total_ms, max_ms, answers, outcomes, spread',
                 "hour, '', kind, name, '', 1, calls, failed, slow, total_ms, max_ms, answers, "
                 "'{}', '{}'"),
                ('app_health', 'at, version, numbers', "at, '', numbers"),
                ('app_health_day', 'day, version, name, low, high, total, readings',
                 "day, '', name, low, high, total, readings")):
            if table in older:
                conn.execute(f'INSERT INTO {table} ({columns}) SELECT {values} FROM {table}_before')
                conn.execute(f'DROP TABLE {table}_before')

    def _create_storage_tables(self, conn):
        """The storage monitor (2.4.0): every disk reading, and what was last said.

        `storage_reading`: one row per disk per check, failed ones included,
        kept 90 days. `source` is local, disk_api or ssh. `storage_state`: one
        JSON row per disk (the band it is in) and one for the monitor (the
        last reminder sent), so a restart sends nothing twice.

        `storage_state` is also a small store for others: what Remote space last
        linked (`remote_links`), the last measurement of the download folders
        (`remote_measure`, compressed) and the download clients' last answers
        (`downloads_summary`, `download_clients`, `download_trackers`). Do not
        empty it to reset the alerts.
        """
        conn.execute('''
            CREATE TABLE IF NOT EXISTS storage_reading (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                disk_key TEXT NOT NULL,
                used_bytes INTEGER,
                total_bytes INTEGER,
                free_bytes INTEGER,
                source TEXT,
                ok INTEGER NOT NULL DEFAULT 1,
                error TEXT,
                at TEXT NOT NULL
            )
        ''')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_storage_reading_disk '
                     'ON storage_reading(disk_key, at DESC)')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS storage_state (
                key TEXT PRIMARY KEY,
                data TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        ''')
        # Remote space (2.4.0): one row per delete run an admin started.
        # `items` is the JSON list of seasons and films in it, each with how
        # far it got. A run left `running` by a restart is marked
        # `interrupted` at start-up and never resumed.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS remote_cleanup_job (
                job_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                rehearsal INTEGER NOT NULL DEFAULT 0,
                actor_name TEXT,
                actor_account_id INTEGER,
                created_at TEXT NOT NULL,
                finished_at TEXT,
                freed_bytes INTEGER NOT NULL DEFAULT 0,
                items TEXT NOT NULL,
                message TEXT,
                remote_percent REAL
            )
        ''')
        # How full the remote server was right after the run, for a run opened
        # again later. Added after the table first went out on test instances.
        self._ensure_column(conn, 'remote_cleanup_job', 'remote_percent', 'REAL')
        # 2.4.1: a run is either seasons and films ('library') or downloads
        # ('downloads'). One table, so only one of either runs at a time.
        self._ensure_column(conn, 'remote_cleanup_job', 'kind', "TEXT NOT NULL DEFAULT 'library'")
        # File manager (2.4.3): one row per rename, move, merge, new folder or
        # delete an admin ran on the media server. `steps` is the JSON list of
        # what it did to each file or folder. A run left `running` by a restart
        # is marked `interrupted` at start-up and never resumed.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS local_file_job (
                job_id TEXT PRIMARY KEY,
                action TEXT NOT NULL,
                status TEXT NOT NULL,
                rehearsal INTEGER NOT NULL DEFAULT 0,
                actor_name TEXT,
                actor_account_id INTEGER,
                created_at TEXT NOT NULL,
                finished_at TEXT,
                title TEXT,
                steps TEXT NOT NULL,
                progress TEXT,
                message TEXT
            )
        ''')
        # Leftover downloads (2.4.1): whether each torrent is from a private
        # tracker, once asked. A private one is never removed.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS download_privacy (
                hash TEXT PRIMARY KEY,
                private INTEGER NOT NULL,
                checked_at TEXT NOT NULL
            )
        ''')

    def _create_backup_engine_tables(self, conn):
        """The Backup Engine's memory: every run through the backup flow.

        One `backup_run` is one pass: a sync's old files being kept, a restore,
        an undo, an auto-delete sweep. `backup_run_stage` holds where each of
        the seven stages got to and why. `backup_run_event` is the records: a
        fixed event name, an outcome (ok / failed / skipped) and the facts.
        `backup_run_item` has one row per FILE the run touched: its library,
        its exact path inside it, title, season and episode, and where it
        went. That table is both halves of every swap, which is what makes a
        restore undoable.
        """
        conn.execute('''
            CREATE TABLE IF NOT EXISTS backup_run (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT UNIQUE NOT NULL,
                kind TEXT NOT NULL,
                state TEXT NOT NULL,
                current_stage TEXT,
                outcome TEXT,
                outcome_message TEXT,
                label TEXT,
                library TEXT,
                title TEXT,
                season_number INTEGER,
                media_title_id INTEGER,
                source_ref TEXT,
                transfer_id TEXT,
                sync_run_id TEXT,
                parent_run_id TEXT,
                undone_by_run_id TEXT,
                requested_by_kind TEXT,
                requested_by_name TEXT,
                requested_by_account_id INTEGER,
                rehearsal INTEGER NOT NULL DEFAULT 0,
                expected_files INTEGER NOT NULL DEFAULT 0,
                actual_files INTEGER NOT NULL DEFAULT 0,
                failed_files INTEGER NOT NULL DEFAULT 0,
                skipped_files INTEGER NOT NULL DEFAULT 0,
                bytes_moved INTEGER NOT NULL DEFAULT 0,
                options TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS backup_run_stage (
                run_id TEXT NOT NULL,
                stage TEXT NOT NULL,
                status TEXT NOT NULL,
                summary TEXT,
                detail TEXT,
                started_at TEXT,
                finished_at TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (run_id, stage)
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS backup_run_event (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                stage TEXT NOT NULL,
                event TEXT NOT NULL,
                outcome TEXT NOT NULL,
                reason TEXT,
                level TEXT NOT NULL DEFAULT 'info',
                message TEXT NOT NULL,
                data TEXT,
                created_at TEXT NOT NULL
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS backup_run_item (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                seq INTEGER NOT NULL,
                action TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'planned',
                reason TEXT,
                library TEXT,
                library_path TEXT,
                title TEXT,
                season_number INTEGER,
                episode_number INTEGER,
                role TEXT,
                size INTEGER,
                from_path TEXT,
                to_path TEXT,
                capture_id TEXT,
                method TEXT,
                placed_size INTEGER,
                placed_mtime INTEGER,
                data TEXT,
                updated_at TEXT NOT NULL
            )
        ''')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_run_state ON backup_run(state)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_run_kind ON backup_run(kind, id DESC)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_run_transfer ON backup_run(transfer_id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_run_title '
                     'ON backup_run(library, title, season_number)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_run_event_run '
                     'ON backup_run_event(run_id, id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_run_event_name '
                     'ON backup_run_event(event, outcome)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_run_item_run '
                     'ON backup_run_item(run_id, seq)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_run_item_capture '
                     'ON backup_run_item(capture_id)')

        # What each kept version and each kept file IS, written by the engine.
        # `run_id` and `origin` say which run made the version and which part
        # of DragonCP asked. `swap` holds, for a version a restore pushed out,
        # the details of the version that took its place (so Undo can give it
        # its old place, date and pin back). Per file: the exact path it had
        # inside its library, what it is, and its season and episode.
        self._ensure_column(conn, 'backup_capture', 'run_id', "TEXT")
        self._ensure_column(conn, 'backup_capture', 'origin', "TEXT")
        self._ensure_column(conn, 'backup_capture', 'swap', "TEXT")
        self._ensure_column(conn, 'backup_capture_file', 'library_path', "TEXT")
        self._ensure_column(conn, 'backup_capture_file', 'role', "TEXT")
        self._ensure_column(conn, 'backup_capture_file', 'season_number', "INTEGER")
        self._ensure_column(conn, 'backup_capture_file', 'episode_number', "INTEGER")
        conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_capture_run ON backup_capture(run_id)')

        # The links of the index (2.4.6). `checked_at`: when this version's
        # folder was last compared with its row. Per file: the row of the
        # media file index it stands behind (this database's own id), whether
        # its library path was written down when it was kept ('recorded') or
        # worked out afterwards from the folder it sits in ('derived'), and
        # its quick fingerprint, which is what proves "same as the file in
        # the library".
        self._ensure_column(conn, 'backup_capture', 'checked_at', "TEXT")
        self._ensure_column(conn, 'backup_capture_file', 'media_file_id', "INTEGER")
        self._ensure_column(conn, 'backup_capture_file', 'path_source', "TEXT")
        self._ensure_column(conn, 'backup_capture_file', 'quick_hash', "TEXT")
        conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_capture_file_media '
                     'ON backup_capture_file(media_file_id)')

    def _create_sync_engine_tables(self, conn):
        """The sync engine's memory: every pass through the pipeline, stage by stage.

        One `sync_run` is one pass — a batch of webhooks for a season, a manual
        sync, an Explore plan, a restart. It is written as it changes, so a
        restart can see what was in flight and say so instead of forgetting it.

        `sync_run_stage` holds one row per stage of a run: where it got to and a
        sentence saying why — including, always, why a stage was skipped.
        `sync_run_event` is the log, every line tagged with the stage it belongs
        to, which is what lets the interface show each stage's own output.
        """
        # next_check_at, timer_due_at and ready_deadline_at are seconds since 1970; every
        #   other time here is ISO text.
        # next_check_at is used again after the ready check, while someone watches a file.
        # ready_mode: NULL not decided yet, ask (Sonarr), timer (the fallback wait),
        #   playback (waits for a viewer), login (waits until a person connects again).
        # go_now = 1: a person released it, so an automatic sync counts as manual from here.
        # force_safety = 1: a person went on after a stopped safety check.
        # unit_key is the destination folder, spelled as the queue spells it.
        # mergeable = 0: a copy of named files (one file, an Explore list) or a simulation.
        #   It never joins or takes in another request.
        # transfer_id is no proof that this run copied: a retry carries the old one from
        #   the start. Look at its transfer stage.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS sync_run (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT UNIQUE NOT NULL,
                kind TEXT NOT NULL,
                source TEXT,
                media_type TEXT,
                unit_key TEXT,
                mergeable INTEGER NOT NULL DEFAULT 1,
                title TEXT,
                season_number INTEGER,
                season_name TEXT,
                folder_name TEXT,
                source_path TEXT,
                dest_path TEXT,
                operation_type TEXT DEFAULT 'folder',
                state TEXT NOT NULL,
                current_stage TEXT,
                outcome TEXT,
                outcome_message TEXT,
                transfer_id TEXT,
                parent_run_id TEXT,
                parent_relation TEXT,
                requested_by_kind TEXT,
                requested_by_name TEXT,
                requested_by_account_id INTEGER,
                is_simulation INTEGER NOT NULL DEFAULT 0,
                ready_mode TEXT,
                next_check_at REAL,
                timer_due_at REAL,
                ready_deadline_at REAL,
                checks_made INTEGER NOT NULL DEFAULT 0,
                go_now INTEGER NOT NULL DEFAULT 0,
                force_safety INTEGER NOT NULL DEFAULT 0,
                options TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS sync_run_stage (
                run_id TEXT NOT NULL,
                stage TEXT NOT NULL,
                status TEXT NOT NULL,
                summary TEXT,
                detail TEXT,
                started_at TEXT,
                finished_at TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (run_id, stage)
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS sync_run_event (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                stage TEXT NOT NULL,
                event TEXT,
                outcome TEXT,
                reason TEXT,
                level TEXT NOT NULL DEFAULT 'info',
                message TEXT NOT NULL,
                data TEXT,
                created_at TEXT NOT NULL
            )
        ''')
        # Before 2.4.8 a line had only its sentence. Remove once both copies have these.
        for column in ('event', 'outcome', 'reason'):
            self._ensure_column(conn, 'sync_run_event', column, 'TEXT')

        # Which run a webhook rides on, and which run owns a transfer. A column
        # rather than a join table: a webhook belongs to exactly one run at a
        # time, and "webhooks that belong to no run" is the question the
        # restart recovery asks.
        self._ensure_column(conn, 'sonarr_webhook', 'sync_run_id', "TEXT")
        self._ensure_column(conn, 'sonarr_webhook', 'sync_attached_at', "TEXT")
        self._ensure_column(conn, 'radarr_webhook', 'sync_run_id', "TEXT")
        self._ensure_column(conn, 'radarr_webhook', 'sync_attached_at', "TEXT")
        self._ensure_column(conn, 'transfers', 'sync_run_id', "TEXT")
        # A movie the safety check stopped, or a restart interrupted, carries
        # the same "needs a person" flag a series webhook does.
        self._ensure_column(conn, 'radarr_webhook', 'requires_manual_sync', "INTEGER DEFAULT 0")
        self._ensure_column(conn, 'radarr_webhook', 'manual_sync_reason', "TEXT")

        conn.execute('CREATE INDEX IF NOT EXISTS idx_sync_run_state ON sync_run(state)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_sync_run_unit ON sync_run(unit_key, state)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_sync_run_transfer ON sync_run(transfer_id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_sync_run_created ON sync_run(created_at DESC)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_sync_run_due ON sync_run(state, next_check_at)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_sync_event_run ON sync_run_event(run_id, id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_sonarr_webhook_sync_run ON sonarr_webhook(sync_run_id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_radarr_webhook_sync_run ON radarr_webhook(sync_run_id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_transfers_sync_run ON transfers(sync_run_id)')

        # ---- the Notifications tab -----------------------------------------
        # Everything that needs a person. An alert is opened by the engine (a
        # restart left work unfinished, a download is stuck, a sync was refused
        # or failed) and closed by an admin acting on it. `dedupe_key` keeps one
        # open alert per subject: a second occurrence bumps the first.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS alert (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                alert_id TEXT UNIQUE NOT NULL,
                kind TEXT NOT NULL,
                severity TEXT NOT NULL,
                title TEXT NOT NULL,
                message TEXT,
                state TEXT NOT NULL DEFAULT 'open',
                dedupe_key TEXT,
                run_id TEXT,
                transfer_id TEXT,
                unit_key TEXT,
                link TEXT,
                actions TEXT NOT NULL DEFAULT '[]',
                data TEXT NOT NULL DEFAULT '{}',
                occurrences INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                resolved_at TEXT,
                resolved_action TEXT,
                resolved_by_kind TEXT,
                resolved_by_name TEXT,
                resolved_by_account_id INTEGER
            )
        ''')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_alert_state ON alert(state, created_at DESC)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_alert_dedupe ON alert(dedupe_key, state)')

        # ---- the scheduler's memory -----------------------------------------
        # One row per background job: when it last ran, whether it worked, and
        # what it said. Kept so the interface can show a job's state after a
        # restart, and so a job failing again and again is noticed.
        # The row media_file_index is not a scheduler job: Index files keeps its last run
        # there, and which libraries had their first fill. Without it the fill starts over.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS scheduled_job (
                name TEXT PRIMARY KEY,
                last_run_at TEXT,
                last_finished_at TEXT,
                last_ok INTEGER,
                last_result TEXT,
                consecutive_failures INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )
        ''')

    def init_database(self):
        """Initialize database and create tables"""
        with sqlite3.connect(self.db_path) as conn:
            # ==========================================
            # Table: transfers
            # ==========================================
            # operation_type: folder, file, or explore_<mode>. Old rows with restore or
            #   explore_prune brought nothing from the remote server: leave them out when you
            #   ask what was synced (_NOT_A_SYNC in services/seerr/arrivals.py).
            # transport: 'ssh_fallback' began on the fast route and was finished over SSH.
            #   "Over SSH" is both values (SSH_TRANSPORTS in services/queue_manager.py).
            conn.execute('''
                CREATE TABLE IF NOT EXISTS transfers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    transfer_id TEXT UNIQUE NOT NULL,
                    media_type TEXT NOT NULL,
                    folder_name TEXT NOT NULL,
                    season_name TEXT,
                    source_path TEXT NOT NULL,
                    dest_path TEXT NOT NULL,
                    operation_type TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    progress TEXT DEFAULT '',
                    queue_reason TEXT,
                    rsync_process_id INTEGER,
                    logs TEXT DEFAULT '[]',
                    parsed_title TEXT,
                    parsed_season TEXT,
                    start_time DATETIME,
                    end_time DATETIME,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            
            # ==========================================
            # Table: radarr_webhook (movie webhooks from Radarr)
            # ==========================================
            # The paths in an arrival (folder_path, file_path, series_path, season_path) are on
            #   the remote server.
            # auto_sync_scheduled_at (sonarr_webhook only): when DragonCP looks at it next, not when it copies. It
            #   moves at each look. On an old row without a sync, a value here means automatic.
            # sync_attached_at: when it joined its sync. One that joined after rsync started was
            #   not in the file list, so it goes to a follow-up sync.
            # completed_at is also written when a queued copy starts, not only at the end.
            #   Use updated_at for "last change".
            conn.execute('''
                CREATE TABLE IF NOT EXISTS radarr_webhook (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    notification_id TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL,
                    year INTEGER,
                    folder_path TEXT NOT NULL,
                    poster_url TEXT,
                    requested_by TEXT,
                    file_path TEXT NOT NULL,
                    quality TEXT,
                    size INTEGER DEFAULT 0,
                    languages TEXT DEFAULT '[]',
                    subtitles TEXT DEFAULT '[]',
                    release_title TEXT,
                    release_indexer TEXT,
                    release_size INTEGER DEFAULT 0,
                    tmdb_id INTEGER,
                    imdb_id TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    error_message TEXT,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    completed_at DATETIME,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    transfer_id TEXT,
                    raw_webhook_data TEXT
                )
            ''')
            
            # ==========================================
            # Table: sonarr_webhook (series/anime webhooks from Sonarr)
            # ==========================================
            # The same as radarr_webhook where the columns have the same name.
            conn.execute('''
                CREATE TABLE IF NOT EXISTS sonarr_webhook (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    notification_id TEXT UNIQUE NOT NULL,
                    media_type TEXT NOT NULL,
                    series_title TEXT NOT NULL,
                    series_title_slug TEXT,
                    series_id INTEGER,
                    series_path TEXT NOT NULL,
                    year INTEGER,
                    tvdb_id INTEGER,
                    tv_maze_id INTEGER,
                    tmdb_id INTEGER,
                    imdb_id TEXT,
                    poster_url TEXT,
                    banner_url TEXT,
                    tags TEXT DEFAULT '[]',
                    original_language TEXT,
                    requested_by TEXT,
                    season_number INTEGER,
                    episode_count INTEGER DEFAULT 1,
                    episodes TEXT DEFAULT '[]',
                    episode_files TEXT DEFAULT '[]',
                    season_path TEXT NOT NULL,
                    release_title TEXT,
                    release_indexer TEXT,
                    release_size INTEGER DEFAULT 0,
                    download_client TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    error_message TEXT,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    completed_at DATETIME,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    transfer_id TEXT,
                    requires_manual_sync INTEGER DEFAULT 0,
                    manual_sync_reason TEXT,
                    auto_sync_scheduled_at DATETIME,
                    dry_run_result TEXT,
                    dry_run_performed_at DATETIME,
                    raw_webhook_data TEXT
                )
            ''')

            # ==========================================
            # Table: rename_webhook (file rename webhooks from Sonarr)
            # ==========================================
            # series_path is the folder on the remote server for a rename from Sonarr, and the
            #   folder here for one from Explore. Use only its last part.
            conn.execute('''
                CREATE TABLE IF NOT EXISTS rename_webhook (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    notification_id TEXT UNIQUE NOT NULL,
                    media_type TEXT NOT NULL,
                    series_title TEXT NOT NULL,
                    series_id INTEGER,
                    series_path TEXT NOT NULL,
                    renamed_files TEXT DEFAULT '[]',
                    total_files INTEGER DEFAULT 0,
                    success_count INTEGER DEFAULT 0,
                    failed_count INTEGER DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    error_message TEXT,
                    raw_webhook_data TEXT,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    completed_at DATETIME,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')

            # ==========================================
            # Table: app_settings (key-value store)
            # ==========================================
            conn.execute('''
                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            
            # ==========================================
            # Table: backup_capture (one displaced copy, at one moment)
            # ==========================================
            # The tree under BACKUP_PATH is the source of truth for these three
            # tables. They are an index over it and can be dropped and rebuilt
            # by walking the disk — see services/backups/indexer.py.
            conn.execute('''
                CREATE TABLE IF NOT EXISTS backup_capture (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    capture_id TEXT UNIQUE NOT NULL,
                    library TEXT,
                    title TEXT,
                    season_number INTEGER,
                    episode_number INTEGER,
                    release_year TEXT,
                    slot_key TEXT,
                    capture_path TEXT NOT NULL,
                    captured_at TEXT NOT NULL,
                    source_transfer_id TEXT,
                    source_ref TEXT,
                    reason TEXT,
                    kind TEXT NOT NULL DEFAULT 'slot',
                    file_count INTEGER DEFAULT 0,
                    total_size INTEGER DEFAULT 0,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    -- Always 'present'. A version whose files are gone loses its
                    -- row. A restore is a swap: the version moves into the library
                    -- and its row goes too. Who restored what is in backup_run.
                    -- restored_at and restored_by_* hold only values from before
                    -- 2.4.6; nothing writes them any more.
                    status TEXT NOT NULL DEFAULT 'present',
                    restored_at TEXT,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')

            # ==========================================
            # Table: backup_capture_file (files inside a capture)
            # ==========================================
            conn.execute('''
                CREATE TABLE IF NOT EXISTS backup_capture_file (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    capture_id TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    original_path TEXT NOT NULL,
                    file_size INTEGER DEFAULT 0,
                    modified_time INTEGER DEFAULT 0,
                    is_media INTEGER NOT NULL DEFAULT 0
                )
            ''')

            # ==========================================
            # Table: backup_capture_key (which slots a capture belongs to)
            # ==========================================
            # Normally one row per capture. A double episode (S01E01E02) has
            # two, so the one stored copy is reachable from both episodes
            # instead of being duplicated or findable from only the first.
            conn.execute('''
                CREATE TABLE IF NOT EXISTS backup_capture_key (
                    capture_id TEXT NOT NULL,
                    slot_key TEXT NOT NULL,
                    PRIMARY KEY (capture_id, slot_key)
                )
            ''')

            # ==========================================
            # Indexes
            # ==========================================
            # Backup capture indexes
            conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_capture_slot ON backup_capture(slot_key)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_capture_library_title ON backup_capture(library, title)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_capture_captured_at ON backup_capture(captured_at)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_capture_kind ON backup_capture(kind)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_capture_transfer ON backup_capture(source_transfer_id)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_capture_file_capture ON backup_capture_file(capture_id)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_backup_capture_key_slot ON backup_capture_key(slot_key)')

            # Transfer indexes
            conn.execute('CREATE INDEX IF NOT EXISTS idx_transfer_id ON transfers(transfer_id)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_status ON transfers(status)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_created_at ON transfers(created_at)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_dest_status ON transfers(dest_path, status)')
            
            # Radarr webhook indexes
            conn.execute('CREATE INDEX IF NOT EXISTS idx_radarr_webhook_notification_id ON radarr_webhook(notification_id)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_radarr_webhook_status ON radarr_webhook(status)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_radarr_webhook_created_at ON radarr_webhook(created_at)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_radarr_webhook_transfer_id ON radarr_webhook(transfer_id)')
            
            # Sonarr webhook indexes
            conn.execute('CREATE INDEX IF NOT EXISTS idx_sonarr_webhook_notification_id ON sonarr_webhook(notification_id)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_sonarr_webhook_status ON sonarr_webhook(status)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_sonarr_webhook_transfer_id ON sonarr_webhook(transfer_id)')
            
            # Rename webhook indexes
            conn.execute('CREATE INDEX IF NOT EXISTS idx_rename_webhook_notification_id ON rename_webhook(notification_id)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_rename_webhook_status ON rename_webhook(status)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_rename_webhook_created_at ON rename_webhook(created_at)')
            
            # Backward-compatible schema additions
            self._ensure_column(conn, 'transfers', 'queue_reason', "TEXT")

            # Structured rsync progress, parsed from the --info=progress2 output
            # so the UI can show speed/ETA/size without re-parsing log text.
            self._ensure_column(conn, 'transfers', 'progress_percent', "INTEGER")
            self._ensure_column(conn, 'transfers', 'bytes_transferred', "INTEGER")
            self._ensure_column(conn, 'transfers', 'total_bytes', "INTEGER")
            self._ensure_column(conn, 'transfers', 'speed_bps', "INTEGER")
            self._ensure_column(conn, 'transfers', 'eta_seconds', "INTEGER")

            # Pause/resume support
            self._ensure_column(conn, 'transfers', 'paused_at', "DATETIME")

            # When it joined the queue, kept by the `Transfer` model. Not `created_at`: a
            # copy can be resumed or held for a viewer long after it was made.
            self._ensure_column(conn, 'transfers', 'queued_at', "TEXT")

            # Rehearsals: rows created by the simulation tool. They run through
            # the real pipeline so they must live in the real tables, but they
            # are flagged so they can be shown as rehearsals and removed
            # afterwards without touching genuine history.
            self._ensure_column(conn, 'transfers', 'is_simulation', "INTEGER DEFAULT 0")
            # Speed ceiling in KB/s for a rehearsal, so a scenario can run slow
            # enough to exercise pause and resume, or fast enough to fill the
            # queue quickly. Survives a restart, unlike in-memory run state.
            self._ensure_column(conn, 'transfers', 'simulation_bwlimit', "INTEGER")
            self._ensure_column(conn, 'radarr_webhook', 'is_simulation', "INTEGER DEFAULT 0")
            self._ensure_column(conn, 'sonarr_webhook', 'is_simulation', "INTEGER DEFAULT 0")

            # Explore runs carry an explicit file list instead of mirroring a
            # whole directory, so rsync is given --files-from and never
            # --delete. Stored on the row so a queued, promoted, resumed or
            # restarted run rebuilds the same command.
            self._ensure_column(conn, 'transfers', 'explore_files_from', "TEXT")
            self._ensure_column(conn, 'transfers', 'explore_mode', "TEXT")
            self._ensure_column(conn, 'transfers', 'explore_plan_id', "TEXT")

            # How the transfer reached the remote host: 'daemon' for the fast
            # transfer server, 'ssh' for the original route, NULL for a run that
            # predates the choice or never left this machine (a simulation).
            #
            # Written when rsync starts, because the answer depends on what was
            # true at that moment — whether the server was up and would accept
            # us — and cannot be reconstructed afterwards. Without it, a
            # transfer that fell back and one that never had a faster option
            # look identical: both simply slow.
            self._ensure_column(conn, 'transfers', 'transport', "TEXT")

            # Not written since 2.4.6.
            self._ensure_column(conn, 'backup_capture', 'restored_at', "TEXT")
            conn.execute(
                "UPDATE backup_capture SET status = 'present' WHERE status = 'restored'"
            )

            # ==========================================
            # Table: explore_snapshot — a cached comparison of one scope
            # ==========================================
            conn.execute('''
                CREATE TABLE IF NOT EXISTS explore_snapshot (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    media_type TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    remote_ok INTEGER DEFAULT 1,
                    local_ok INTEGER DEFAULT 1,
                    error TEXT,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(media_type, scope)
                )
            ''')

            # ==========================================
            # Table: explore_plan — an evaluated operation awaiting approval
            # ==========================================
            conn.execute('''
                CREATE TABLE IF NOT EXISTS explore_plan (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    plan_id TEXT UNIQUE NOT NULL,
                    media_type TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    series TEXT NOT NULL,
                    season_label TEXT,
                    payload TEXT NOT NULL,
                    safe INTEGER DEFAULT 0,
                    consumed INTEGER DEFAULT 0,
                    created_by TEXT,
                    expires_at DATETIME NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')

            # ==========================================
            # Table: transfer_file — what a run actually did, file by file
            # ==========================================
            conn.execute('''
                CREATE TABLE IF NOT EXISTS transfer_file (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    transfer_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    size INTEGER DEFAULT 0,
                    code TEXT,
                    season_label TEXT,
                    backup_path TEXT,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')

            # ==========================================
            # Table: admin_account — who is allowed to sign in
            # ==========================================
            # Accounts are created and maintained from the server with
            # scripts/manage_admins.py; there is no account-management UI. Rows
            # are never deleted, because the activity trail refers back to them:
            # a departed admin is disabled and keeps their history.
            #
            # `id` is the stable identity. Usernames can be renamed, so anything
            # recording who did something stores this id alongside the name it
            # displayed at the time.
            #
            # `token_version` is what makes a disable or a password change take
            # effect immediately. Sign-in tokens carry the value they were minted
            # with, every request compares it against the row, and bumping it
            # here retires every token already issued for that account.
            #
            # `role` is reserved. Everyone is 'admin' today and nothing reads it;
            # it exists so a narrower role can arrive later without migrating
            # every account.
            conn.execute('''
                CREATE TABLE IF NOT EXISTS admin_account (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'admin',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    token_version INTEGER NOT NULL DEFAULT 1,
                    must_change_password INTEGER NOT NULL DEFAULT 0,
                    last_login_at DATETIME,
                    password_changed_at DATETIME,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')

            # ==========================================
            # Table: ended_session — sign-ins somebody signed out of
            # ==========================================
            # A token cannot be taken back, so its session id is refused until
            # the last token carrying it has expired.
            conn.execute('''
                CREATE TABLE IF NOT EXISTS ended_session (
                    session_id TEXT PRIMARY KEY,
                    expires_at DATETIME NOT NULL
                )
            ''')

            # ==========================================
            # Table: activity — who did what, and when
            # ==========================================
            # The record of every consequential action, whoever took it. Reads
            # are not recorded: browsing the library is not something anyone
            # needs held to account, and recording it would bury the actions
            # that matter.
            #
            # The actor is stored three ways on purpose. `actor_account_id` is
            # the stable identity that survives a rename; `actor_name` is the
            # name as it read at the time, so old entries keep saying what they
            # said; `actor_kind` separates a person from automation without
            # having to recognise names.
            #
            # `summary` is a finished sentence written at the call site, because
            # the code doing the work is the only place that knows what it did.
            # Rendering one later from ids would mean re-deriving facts that may
            # no longer exist — a restored capture that has since been pruned
            # still needs to read correctly.
            conn.execute('''
                CREATE TABLE IF NOT EXISTS activity (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    occurred_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    actor_kind TEXT NOT NULL,
                    actor_name TEXT NOT NULL,
                    actor_account_id INTEGER,
                    action TEXT NOT NULL,
                    target_type TEXT,
                    target_id TEXT,
                    target_label TEXT,
                    summary TEXT NOT NULL,
                    detail TEXT,
                    outcome TEXT NOT NULL DEFAULT 'ok',
                    request_ip TEXT
                )
            ''')

            # Who started a run. Stamped on the row as well as recorded in the
            # activity trail, because "who started this" is asked while looking
            # at the transfer itself, and a join per row to answer it would be
            # the wrong shape for a list that pages.
            self._ensure_column(conn, 'transfers', 'started_by_kind', "TEXT")
            self._ensure_column(conn, 'transfers', 'started_by_name', "TEXT")
            self._ensure_column(conn, 'transfers', 'started_by_account_id', "INTEGER")

            # Not written since 2.4.6: backup_run says who put a version back.
            self._ensure_column(conn, 'backup_capture', 'restored_by_kind', "TEXT")
            self._ensure_column(conn, 'backup_capture', 'restored_by_name', "TEXT")
            self._ensure_column(conn, 'backup_capture', 'restored_by_account_id', "INTEGER")

            # ---- the title index ------------------------------------------
            # One row per show or film, local-only ones too. See
            # models/media_title.py.
            self._create_title_index_tables(conn)

            # ---- what the library sweep has already seen -------------------
            # Without this the sweep has no memory: it re-derives the same gap
            # every run, re-announces it, and — when it is allowed to act —
            # starts the same transfer again. Measured before this existed: the
            # same five seasons queued 34 times in eight hours, and Discord got
            # a message for each round.
            #
            # A finding is keyed by what it is about, not by when it was found,
            # so the same gap seen an hour later updates a row rather than
            # adding one. `resolved_at` is what makes a reappearance tellable
            # from a persistence — a season that came back after being fetched
            # is news; one that has been missing all week is not.
            # last_transfer_id holds the id of a sync run, not of a transfer.
            # notified_at is never written.
            # season_number is NULL for a film, so UNIQUE does not stop a second row: look a
            #   row up with `season_number IS ?`.
            # sync_attempts starts again when a gap that was closed comes back.
            conn.execute('''
                CREATE TABLE IF NOT EXISTS sweep_finding (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    external_id TEXT NOT NULL,
                    season_number INTEGER,
                    title TEXT,
                    finding TEXT,
                    detail TEXT,
                    first_seen_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    last_seen_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    notified_at DATETIME,
                    sync_started_at DATETIME,
                    sync_attempts INTEGER DEFAULT 0,
                    last_transfer_id TEXT,
                    resolved_at DATETIME,
                    UNIQUE(source, external_id, season_number)
                )
            ''')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_sweep_finding_open '
                         'ON sweep_finding(source, resolved_at)')

            conn.execute('CREATE INDEX IF NOT EXISTS idx_activity_occurred ON activity(occurred_at DESC)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_activity_actor ON activity(actor_account_id)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_activity_action ON activity(action)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_activity_target ON activity(target_type, target_id)')

            # ==========================================
            # Tables: connectors
            # ==========================================
            # A connector is a link to one outside service. These are a *list*,
            # not a fixed set of keys, which is why they sit outside
            # `settings_registry` — that registry holds singleton values whose
            # existence is known at import time, and "the three Discord
            # webhooks this operator added" is not that.
            conn.execute('''
                CREATE TABLE IF NOT EXISTS connector (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    connector_id TEXT UNIQUE NOT NULL,
                    display_name TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    config TEXT NOT NULL DEFAULT '{}',
                    last_check_at DATETIME,
                    last_check_ok INTEGER,
                    last_check_message TEXT,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')

            # Secrets live in their own table under one rule: no read path
            # reaches a response body. Not redacted, not partially shown —
            # there is simply no route that serialises this. That is easier to
            # keep true than "remember which four keys inside a JSON blob need
            # masking", which is how the setting this replaces was handled.
            conn.execute('''
                CREATE TABLE IF NOT EXISTS connector_secret (
                    connector_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    value TEXT NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (connector_id, name)
                )
            ''')

            # One destination belonging to a connector — a named Discord
            # webhook today. The label is unique per connector because it is an
            # identifier an operator picked and reasons about, not decoration.
            conn.execute('''
                CREATE TABLE IF NOT EXISTS connector_target (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    target_id TEXT UNIQUE NOT NULL,
                    connector_id TEXT NOT NULL,
                    label TEXT NOT NULL,
                    secret_ref TEXT NOT NULL,
                    is_default INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    last_send_at DATETIME,
                    last_send_ok INTEGER,
                    last_send_error TEXT,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (connector_id, label)
                )
            ''')

            # Which destination an announcement goes to. A missing row means
            # "use the connector's default", so a newly added event type is
            # delivered rather than silently dropped.
            conn.execute('''
                CREATE TABLE IF NOT EXISTS notification_route (
                    event_key TEXT NOT NULL,
                    connector_id TEXT NOT NULL,
                    target_id TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (event_key, connector_id)
                )
            ''')

            # What actually happened, bounded. This is the whole answer to "why
            # didn't I get told about that", which before this table required
            # reading the server console while it was still in the buffer.
            conn.execute('''
                CREATE TABLE IF NOT EXISTS connector_delivery (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    connector_id TEXT NOT NULL,
                    target_id TEXT,
                    target_label TEXT,
                    event_key TEXT,
                    title TEXT,
                    ok INTEGER NOT NULL,
                    skipped_reason TEXT,
                    status_code INTEGER,
                    error TEXT,
                    duration_ms INTEGER DEFAULT 0,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')

            conn.execute('CREATE INDEX IF NOT EXISTS idx_activity_occurred ON activity(occurred_at DESC)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_activity_actor ON activity(actor_account_id)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_activity_action ON activity(action)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_activity_target ON activity(target_type, target_id)')

            conn.execute('CREATE INDEX IF NOT EXISTS idx_transfer_file_transfer ON transfer_file(transfer_id)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_explore_plan_expiry ON explore_plan(expires_at)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_admin_account_active ON admin_account(is_active)')

            # Who a message may ping: a Discord role, a user, @here or
            # @everyone, under a name the operator chose. Webhooks and routes
            # refer to these by id (JSON lists), so renaming one or fixing its
            # id changes every place it is used.
            conn.execute('''
                CREATE TABLE IF NOT EXISTS connector_mention (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mention_id TEXT UNIQUE NOT NULL,
                    connector_id TEXT NOT NULL,
                    label TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    value TEXT NOT NULL DEFAULT '',
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (connector_id, label)
                )
            ''')
            # A webhook's own pings, used for every message sent to it unless
            # the notification chooses others. NULL is nobody.
            self._ensure_column(conn, 'connector_target', 'mention_ids', "TEXT")
            # When a notification pings (never / warnings and failures /
            # always; NULL is the catalogue's default) and whom (NULL is the
            # webhook's own pings).
            self._ensure_column(conn, 'notification_route', 'ping_when', "TEXT")
            self._ensure_column(conn, 'notification_route', 'mention_ids', "TEXT")
            # Who a delivered message pinged, by name, for the delivery log.
            self._ensure_column(conn, 'connector_delivery', 'mentions', "TEXT")

            conn.execute('CREATE INDEX IF NOT EXISTS idx_connector_target_owner ON connector_target(connector_id)')
            conn.execute(
                'CREATE INDEX IF NOT EXISTS idx_connector_delivery_recent '
                'ON connector_delivery(connector_id, id DESC)'
            )

            self._create_title_tables(conn)
            self._create_sync_engine_tables(conn)
            self._create_backup_engine_tables(conn)
            self._create_jellyfin_tables(conn)
            self._create_seerr_tables(conn)
            self._create_media_edit_tables(conn)
            self._create_media_file_tables(conn)
            self._create_storage_tables(conn)
            self._create_telemetry_tables(conn)

            self._migrate_discord_to_connector(conn)
            self._backfill_media_titles(conn)

            conn.commit()
        
        logger.info(f"Database initialized: {self.db_path}")
    
    def get_connection(self):
        """Get database connection with row factory"""
        conn = sqlite3.connect(self.db_path, factory=TimedConnection)
        conn.row_factory = sqlite3.Row
        return conn
