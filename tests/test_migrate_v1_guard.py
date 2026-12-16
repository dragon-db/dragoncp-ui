#!/usr/bin/env python3
"""
The v1 to v2 migration only ever runs on a v1 database.

`transfers` and `app_settings` exist in both schemas and both are in the
script's drop list. Without a check, running it by mistake on a live v2 install
erased the transfer history and every setting while leaving a database that
still looked structurally valid. These tests pin the refusal: a database that
is not v1 comes out byte-for-byte unchanged, with no backup copy made, and the
exit code says so.
"""

import hashlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / 'scripts' / 'migrate_v1_to_v2.py'

sys.path.insert(0, str(REPO_ROOT / 'scripts'))
import migrate_v1_to_v2 as migrate  # noqa: E402


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _run(db_path, *flags):
    return subprocess.run(
        [sys.executable, str(SCRIPT), '--db-path', str(db_path), *flags],
        capture_output=True, text=True, timeout=60,
    )


class MigrationGuardTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.db = self.dir / 'scratch.db'

    def _make(self, statements):
        conn = sqlite3.connect(self.db)
        for statement in statements:
            conn.execute(statement)
        conn.commit()
        conn.close()

    def _make_v2(self):
        """A v2 database built by the script's own schema, with rows in it."""
        conn = sqlite3.connect(self.db)
        migrate.create_v2_schema(conn)
        conn.execute(
            "INSERT INTO transfers (transfer_id, media_type, folder_name, "
            "source_path, dest_path, operation_type) "
            "VALUES ('t-1', 'tvshows', 'Example Show', '/src', '/dst', 'folder')"
        )
        conn.execute("INSERT INTO app_settings (key, value) VALUES ('k', 'v')")
        conn.commit()
        conn.close()

    def _make_v1(self):
        self._make([
            "CREATE TABLE transfers (id INTEGER PRIMARY KEY, transfer_id TEXT, "
            "transfer_type TEXT, process_id INTEGER, episode_name TEXT)",
            "CREATE TABLE webhook_notifications (id INTEGER PRIMARY KEY)",
            "CREATE TABLE series_webhook_notifications (id INTEGER PRIMARY KEY)",
            "CREATE TABLE rename_notifications (id INTEGER PRIMARY KEY)",
            "CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, "
            "updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
            "CREATE TABLE transfer_backups (id INTEGER PRIMARY KEY)",
            "CREATE TABLE transfer_backup_files (id INTEGER PRIMARY KEY)",
            "INSERT INTO app_settings (key, value) VALUES ('k', 'v')",
        ])


class RefusesAnythingThatIsNotV1(MigrationGuardTestCase):
    def test_a_v2_database_is_left_untouched(self):
        self._make_v2()
        before = _digest(self.db)

        result = _run(self.db, '--backup', '--migrate-data')

        self.assertEqual(result.returncode, migrate.REFUSED_EXIT_CODE)
        self.assertIn('Refusing to migrate', result.stdout)
        self.assertIn('already has the v2 schema', result.stdout)
        self.assertIn('Nothing was changed', result.stdout)
        self.assertEqual(_digest(self.db), before)

        conn = sqlite3.connect(self.db)
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM transfers').fetchone()[0], 1)
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM app_settings').fetchone()[0], 1)
        conn.close()

    def test_a_refused_run_makes_no_backup_copy(self):
        self._make_v2()
        _run(self.db, '--backup')
        self.assertEqual([p.name for p in self.dir.iterdir()], ['scratch.db'])

    def test_a_half_migrated_database_is_refused(self):
        """v1 leftovers beside v2 tables is still not a database to wipe."""
        self._make_v2()
        self._make(["CREATE TABLE webhook_notifications (id INTEGER PRIMARY KEY)"])
        before = _digest(self.db)

        result = _run(self.db)

        self.assertEqual(result.returncode, migrate.REFUSED_EXIT_CODE)
        self.assertEqual(_digest(self.db), before)

    def test_v2_columns_alone_are_enough_to_refuse(self):
        self._make([
            "CREATE TABLE transfers (id INTEGER PRIMARY KEY, operation_type TEXT)",
            "CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT)",
            "INSERT INTO transfers (operation_type) VALUES ('folder')",
        ])
        before = _digest(self.db)

        result = _run(self.db)

        self.assertEqual(result.returncode, migrate.REFUSED_EXIT_CODE)
        self.assertIn('transfers.operation_type', result.stdout)
        self.assertEqual(_digest(self.db), before)

    def test_a_database_with_no_v1_marks_is_refused(self):
        self._make([
            "CREATE TABLE transfers (id INTEGER PRIMARY KEY, transfer_id TEXT)",
            "CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT)",
            "INSERT INTO app_settings (key, value) VALUES ('k', 'v')",
        ])
        before = _digest(self.db)

        result = _run(self.db)

        self.assertEqual(result.returncode, migrate.REFUSED_EXIT_CODE)
        self.assertIn('nothing to migrate', result.stdout)
        self.assertEqual(_digest(self.db), before)

    def test_a_file_that_is_not_a_database_is_refused(self):
        self.db.write_bytes(b'not a database at all, just some bytes\n' * 8)
        before = _digest(self.db)

        result = _run(self.db)

        self.assertEqual(result.returncode, migrate.REFUSED_EXIT_CODE)
        self.assertEqual(_digest(self.db), before)


class StillMigratesARealV1Database(MigrationGuardTestCase):
    def test_a_v1_database_is_migrated(self):
        self._make_v1()

        result = _run(self.db, '--migrate-data')

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Migration completed successfully', result.stdout)

        conn = sqlite3.connect(self.db)
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue(set(migrate.V2_ONLY_TABLES) <= tables)
        self.assertFalse(set(migrate.V1_ONLY_TABLES) & tables)
        self.assertEqual(
            conn.execute("SELECT value FROM app_settings WHERE key = 'k'").fetchone()[0], 'v')
        conn.close()

    def test_running_it_twice_refuses_the_second_time(self):
        self._make_v1()
        self.assertEqual(_run(self.db, '--migrate-data').returncode, 0)
        before = _digest(self.db)

        second = _run(self.db, '--migrate-data')

        self.assertEqual(second.returncode, migrate.REFUSED_EXIT_CODE)
        self.assertEqual(_digest(self.db), before)

    def test_inspect_schema_reads_only(self):
        self._make_v1()
        before = _digest(self.db)
        self.assertEqual(migrate.inspect_schema(str(self.db)), (True, ''))
        self.assertEqual(_digest(self.db), before)


if __name__ == '__main__':
    unittest.main()
