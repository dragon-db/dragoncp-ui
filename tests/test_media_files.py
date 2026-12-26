#!/usr/bin/env python3
"""
The master media table: one row per video file, its history, and what an MKV
tool read (models/media_file.py, services/media_files/).
"""

import os
import shutil
import struct
import tempfile
import time
import unittest
from datetime import datetime, timedelta

from actor import admin_actor
from models.database import DatabaseManager
from models.media_file import (
    KIND_ARRIVED, KIND_EDITED, KIND_FIXED, KIND_INDEXED, KIND_REMOVED, KIND_RENAMED,
    KIND_REPLACED, KIND_RESTORED, KIND_UNDONE, KIND_UPGRADED, STATE_ARRIVED, STATE_EDITED,
    STATE_REMOVED,
    MediaFileStore,
)
from models.media_title import MediaTitleStore
from services.media_files.fingerprint import read_file, segment_uid
from services.media_files.service import FixRefused, MediaFilesService

ADMIN = admin_actor('admin', 1)


class _Config:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


def _ebml(element_id: int, payload: bytes) -> bytes:
    """One EBML element with an 8-byte size, as some muxers write it."""
    width = (element_id.bit_length() + 7) // 8
    return element_id.to_bytes(width, 'big') + b'\x01' + struct.pack('>Q', len(payload))[1:] + payload


def _mkv(uid: bytes, body: bytes = b'') -> bytes:
    header = _ebml(0x1A45DFA3, _ebml(0x4282, b'matroska'))
    seek = _ebml(0x114D9B74, b'\x00' * 12)
    void = bytes([0xEC, 0x84]) + b'\x00' * 4
    info = _ebml(0x1549A966, _ebml(0x2AD7B1, b'\x0f\x42\x40') + _ebml(0x73A4, uid))
    segment = bytes.fromhex('18538067') + b'\x01\xff\xff\xff\xff\xff\xff\xff'
    return header + segment + seek + void + info + body


class FingerprintTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, data):
        path = os.path.join(self.tmp.name, name)
        with open(path, 'wb') as handle:
            handle.write(data)
        return path

    def test_segment_uid_is_read_from_the_header(self):
        uid = bytes(range(16))
        self.assertEqual(segment_uid(_mkv(uid)), uid.hex())

    def test_no_uid_for_other_files(self):
        self.assertIsNone(segment_uid(b'\x00\x00\x00\x18ftypisom' + b'\x00' * 64))
        self.assertIsNone(segment_uid(b''))

    def test_quick_hash_changes_with_the_content_not_the_name(self):
        data = _mkv(b'A' * 16, b'x' * (3 * 1024 * 1024))
        first = read_file(self.write('one.mkv', data))
        second = read_file(self.write('two.mkv', data))
        self.assertEqual(first['quick_hash'], second['quick_hash'])
        self.assertEqual(first['segment_uid'], (b'A' * 16).hex())
        changed = read_file(self.write('three.mkv', data[:-1] + b'y'))
        self.assertNotEqual(first['quick_hash'], changed['quick_hash'])


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = DatabaseManager(os.path.join(self.tmp.name, 'files.db'))
        self.store = MediaFileStore(self.db)
        self.titles = MediaTitleStore(self.db)
        self.roots = {}
        for media_type, key in (('movies', 'MOVIE_DEST_PATH'), ('tvshows', 'TVSHOW_DEST_PATH'),
                                ('anime', 'ANIME_DEST_PATH')):
            path = os.path.join(self.tmp.name, media_type)
            os.makedirs(path)
            self.roots[media_type] = path
        self.config = _Config({
            'MOVIE_DEST_PATH': self.roots['movies'],
            'TVSHOW_DEST_PATH': self.roots['tvshows'],
            'ANIME_DEST_PATH': self.roots['anime'],
        })
        self.service = MediaFilesService(self.db, self.config, test_mode=lambda: False)

    def put(self, media_type, rel, data=b'video', when=None):
        path = os.path.join(self.roots[media_type], *rel.split('/'))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as handle:
            handle.write(data)
        if when is not None:
            os.utime(path, (when, when))
        return path

    def kinds(self, file_id):
        return [e['kind'] for e in reversed(self.store.events(file_id))]

    def season(self):
        return os.path.join(self.roots['tvshows'], 'Example Show (2020)', 'Season 01')

    def index(self, service=None):
        service = service or self.service
        started, _ = service.start_index(ADMIN)
        self.assertTrue(started)
        service._thread.join(10)
        return service.overview()

    def capture(self, transfer_id, original_path, capture_id='cap1'):
        """Backups kept `original_path` from `transfer_id`."""
        with self.db.get_connection() as conn:
            conn.execute("INSERT INTO backup_capture (capture_id, source_transfer_id, library, "
                         "title, slot_key, capture_path, captured_at, reason) "
                         "VALUES (?, ?, 'shows', 'Example Show (2020)', 'k', 'p', "
                         "'2026-11-29', 'sync')", (capture_id, transfer_id))
            conn.execute("INSERT INTO backup_capture_file (capture_id, relative_path, "
                         "original_path, is_media) VALUES (?, 'x.mkv', ?, 1)",
                         (capture_id, original_path))
            conn.commit()


EP1 = 'Example Show (2020)/Season 01/Example Show - S01E01 - Pilot.mkv'
EP1_NEW = 'Example Show (2020)/Season 01/Example Show - S01E01 - Pilot [1080p].mkv'
EP2 = 'Example Show (2020)/Season 01/Example Show - S01E02 - Second.mkv'
TBA = 'Example Show (2020)/Season 01/Example Show - S01E05 - TBA [WEBDL-1080p][GRP].mkv'
TBA_TITLED = ('Example Show (2020)/Season 01/'
              'Example Show - S01E05 - The Fifth One [WEBDL-1080p][GRP].mkv')
EP3 = 'Example Show (2020)/Season 01/Example Show - S01E03 - Third.mkv'


class StoreTests(_Base):
    def test_a_file_gets_a_row_and_a_history_line_together(self):
        path = self.put('tvshows', EP1)
        file_id = self.service.arrived(path, actor=ADMIN, links={'transfer_id': 't1'})
        row = self.store.get(file_id)
        self.assertEqual((row['season'], row['episode'], row['state']), (1, 1, STATE_ARRIVED))
        self.assertEqual(row['slot_key'], 'shows|example_show_2020|S01E01')
        self.assertIsNotNone(row['quick_hash'])
        title = self.titles.get_by_id(row['media_title_id'])
        self.assertEqual((title['local_folder'], title['source']), ('Example Show (2020)', 'local'))
        events = self.store.events(file_id)
        self.assertEqual(events[0]['kind'], KIND_ARRIVED)
        self.assertEqual(events[0]['transfer_id'], 't1')
        self.assertEqual(events[0]['actor_name'], 'admin')

    def test_an_edit_and_its_undo(self):
        path = self.put('tvshows', EP1)
        file_id = self.service.arrived(path, actor=ADMIN)
        before = self.store.get(file_id)['quick_hash']
        self.put('tvshows', EP1, b'video, tracks tidied', when=time.time() + 5)
        self.service.edited(path, actor=ADMIN, edit_job_id='job1', recipe={'names': 'tidy'})
        row = self.store.get(file_id)
        self.assertEqual(row['state'], STATE_EDITED)
        self.assertNotEqual(row['quick_hash'], before)
        self.assertIn('tidy', row['last_recipe'])
        self.service.edited(path, actor=ADMIN, edit_job_id='job2', undone=True)
        self.assertEqual(self.store.get(file_id)['state'], STATE_ARRIVED)
        self.assertEqual(self.kinds(file_id), [KIND_ARRIVED, KIND_EDITED, KIND_UNDONE])
        self.assertEqual(self.store.events(file_id)[1]['edit_job_id'], 'job1')

    def test_a_file_still_named_tba_is_marked_until_it_is_renamed(self):
        folder = 'Example Show (2020)/Season 01'
        tba = f"{folder}/Example Show - S01E05 - TBA [WEBDL-1080p][GRP].mkv"
        titled = f"{folder}/Example Show - S01E05 - The Fifth One [WEBDL-1080p][GRP].mkv"
        path = self.put('tvshows', tba)
        file_id = self.service.arrived(path, actor=ADMIN)
        self.service.arrived(self.put('tvshows', EP1), actor=ADMIN)
        self.assertEqual(self.store.get(file_id)['placeholder'], 1)
        self.assertEqual([(r['rel_path'], r['season']) for r in self.store.placeholders('tvshows')],
                         [(tba, 1)])
        self.assertEqual(self.store.placeholders('anime'), [])

        new_path = os.path.join(self.roots['tvshows'], *titled.split('/'))
        os.rename(path, new_path)
        self.service.renamed(path, new_path, actor=ADMIN)
        self.assertEqual(self.store.get(file_id)['placeholder'], 0)
        self.assertEqual(self.store.placeholders(), [])

    def test_a_removed_file_named_tba_is_not_listed(self):
        tba = 'Example Show (2020)/Season 01/Example Show - S01E05 - TBA [WEBDL-1080p][GRP].mkv'
        path = self.put('tvshows', tba)
        self.service.arrived(path, actor=ADMIN)
        os.remove(path)
        self.service.removed(path, actor=ADMIN)
        self.assertEqual(self.store.placeholders(), [])

    def test_rows_from_before_are_marked_at_start_up(self):
        tba = 'Example Show (2020)/Season 01/Example Show - S01E05 - TBA [WEBDL-1080p][GRP].mkv'
        file_id = self.service.arrived(self.put('tvshows', tba), actor=ADMIN)
        other = self.service.arrived(self.put('tvshows', EP1), actor=ADMIN)
        with self.db.get_connection() as conn:
            conn.execute('UPDATE media_file SET placeholder = 0 WHERE id = ?', (file_id,))
            conn.execute('UPDATE media_file SET placeholder = 1 WHERE id = ?', (other,))
            conn.commit()
        DatabaseManager(self.db.db_path)
        self.assertEqual(self.store.get(file_id)['placeholder'], 1)
        self.assertEqual(self.store.get(other)['placeholder'], 0)

    def test_a_rename_keeps_the_row(self):
        path = self.put('tvshows', EP1)
        file_id = self.service.arrived(path, actor=ADMIN)
        new = os.path.join(self.roots['tvshows'], *EP1_NEW.split('/'))
        os.rename(path, new)
        self.assertEqual(self.service.renamed(path, new, actor=ADMIN), file_id)
        row = self.store.get(file_id)
        self.assertEqual(row['rel_path'], EP1_NEW)
        event = self.store.events(file_id)[0]
        self.assertEqual((event['kind'], event['path_before'], event['path_after']),
                         (KIND_RENAMED, EP1, EP1_NEW))

    def test_a_file_moved_to_another_library_keeps_its_row(self):
        path = self.put('tvshows', EP1)
        file_id = self.service.arrived(path, actor=ADMIN)
        new = os.path.join(self.roots['anime'], *EP1.split('/'))
        os.makedirs(os.path.dirname(new))
        os.rename(path, new)
        self.assertEqual(self.service.renamed(path, new, actor=ADMIN), file_id)
        row = self.store.get(file_id)
        self.assertEqual((row['media_type'], row['rel_path']), ('anime', EP1))
        self.assertIsNone(self.store.get_by_path('tvshows', EP1))
        self.assertEqual(self.kinds(file_id), ['arrived', KIND_RENAMED])
        detail = self.store.events(file_id)[0]['detail']
        self.assertEqual((detail['library_before'], detail['library_after']),
                         ('tvshows', 'anime'))

    def test_a_removed_file_coming_back_keeps_its_history(self):
        path = self.put('tvshows', EP1)
        file_id = self.service.arrived(path, actor=ADMIN)
        os.remove(path)
        self.service.removed(path, actor=ADMIN, links={'backup_capture_id': 'cap1'})
        self.assertEqual(self.store.get(file_id)['state'], STATE_REMOVED)
        self.put('tvshows', EP1)
        self.assertEqual(self.service.restored(path, actor=ADMIN, backup_capture_id='cap1'), file_id)
        self.assertEqual(self.kinds(file_id), [KIND_ARRIVED, KIND_REMOVED, KIND_RESTORED])

    def test_metadata_is_dropped_when_the_file_changes(self):
        path = self.put('tvshows', EP1)
        file_id = self.service.arrived(path, actor=ADMIN)
        self.assertTrue(self.service.save_metadata(path, 'mkvmerge', summary={'tracks': 3}))
        self.assertEqual(self.service.cached_metadata(path, 'mkvmerge')['summary'], {'tracks': 3})
        self.put('tvshows', EP1, b'other bytes', when=time.time() + 5)
        self.assertIsNone(self.service.cached_metadata(path, 'mkvmerge'), 'stale reading')
        self.service.edited(path, actor=ADMIN)
        self.assertIsNone(self.store.metadata(file_id, 'mkvmerge'))

    def test_files_outside_the_libraries_are_ignored(self):
        outside = os.path.join(self.tmp.name, 'elsewhere.mkv')
        with open(outside, 'wb') as handle:
            handle.write(b'x')
        self.assertIsNone(self.service.arrived(outside, actor=ADMIN))
        self.assertIsNone(self.service.arrived(self.put('tvshows', 'Example Show (2020)/a.nfo'),
                                               actor=ADMIN))


class LastEpisodeTests(_Base):
    """A file's last episode, which is what lets a double answer for both halves."""

    NUMBER_FIRST = 'Example Show (2020)/Season 01/Example Show - S01E01 - 12 Examples.mkv'
    DOUBLE = 'Example Show (2020)/Season 01/Example Show - S01E03-E04 - Two Parts.mkv'

    def test_a_title_that_starts_with_a_number_has_no_last_episode(self):
        found = self.service.identity('tvshows', self.NUMBER_FIRST)
        self.assertEqual((found['season'], found['episode'], found['episode_last']),
                         (1, 1, None))
        found = self.service.identity('tvshows', self.DOUBLE)
        self.assertEqual((found['episode'], found['episode_last']), (3, 4))

    def test_rows_written_before_are_put_right_at_start_up(self):
        with self.db.get_connection() as conn:
            for rel, last in ((self.NUMBER_FIRST, 12), (self.DOUBLE, 4)):
                conn.execute(
                    "INSERT INTO media_file (media_type, rel_path, size, mtime, season, "
                    "episode, episode_last) VALUES ('tvshows', ?, 5, 1, 1, ?, ?)",
                    (rel, 1 if rel == self.NUMBER_FIRST else 3, last))
            conn.commit()

        DatabaseManager(os.path.join(self.tmp.name, 'files.db'))

        with self.db.get_connection() as conn:
            rows = dict(conn.execute('SELECT rel_path, episode_last FROM media_file').fetchall())
        self.assertEqual(rows, {self.NUMBER_FIRST: None, self.DOUBLE: 4})


    def test_kept_versions_stop_counting_for_an_episode_they_do_not_hold(self):
        with self.db.get_connection() as conn:
            conn.execute(
                "INSERT INTO media_file (id, media_type, rel_path, size, mtime, season, "
                "episode, episode_last) VALUES (7, 'tvshows', ?, 5, 1, 1, 1, 12)",
                (self.NUMBER_FIRST,))
            for capture_id, slot, name, keys in (
                    ('one', 'S01E01', 'Example Show - S01E01 - 12 Examples.mkv',
                     ('S01E01', 'S01E12')),
                    ('two', 'S01E03', 'Example Show - S01E03-E04 - Two Parts.mkv',
                     ('S01E03', 'S01E04'))):
                conn.execute(
                    "INSERT INTO backup_capture (capture_id, library, title, slot_key, "
                    "season_number, capture_path, captured_at, reason) VALUES "
                    "(?, 'shows', 'Example Show (2020)', ?, 1, 'p', '2026-11-29', 'sync')",
                    (capture_id, f"shows|example_show_2020|{slot}"))
                conn.execute(
                    "INSERT INTO backup_capture_file (capture_id, relative_path, "
                    "original_path, is_media, media_file_id) VALUES (?, ?, ?, 1, 7)",
                    (capture_id, name, name))
                for key in keys:
                    conn.execute(
                        'INSERT INTO backup_capture_key (capture_id, slot_key) VALUES (?, ?)',
                        (capture_id, f"shows|example_show_2020|{key}"))
            conn.commit()

        DatabaseManager(os.path.join(self.tmp.name, 'files.db'))

        with self.db.get_connection() as conn:
            keys = sorted((r[0], r[1].rsplit('|', 1)[-1]) for r in conn.execute(
                'SELECT capture_id, slot_key FROM backup_capture_key').fetchall())
            links = [r[0] for r in conn.execute(
                'SELECT media_file_id FROM backup_capture_file').fetchall()]
        self.assertEqual(keys, [('one', 'S01E01'), ('two', 'S01E03'), ('two', 'S01E04')])
        # Links made to the row that was wrong are made again by the next check.
        self.assertEqual(links, [None, None])


class SyncHookTests(_Base):
    def test_new_files_arrive_and_known_ones_are_confirmed(self):
        self.service.arrived(self.put('tvshows', EP1), actor=ADMIN)
        self.put('tvshows', EP2)
        counts = self.service.folder_synced(self.season(), transfer_id='t2')
        self.assertEqual((counts['arrived'], counts['confirmed']), (1, 2))
        row = self.store.get_by_path('tvshows', EP2)
        self.assertEqual((row['last_transfer_id'], row['arrived_via']), ('t2', 'sync'))
        self.assertEqual(self.store.get_by_path('tvshows', EP1)['last_transfer_id'], 't2')

    def test_an_upgrade_moves_the_same_row(self):
        path = self.put('tvshows', EP1)
        file_id = self.service.arrived(path, actor=ADMIN)
        self.put('tvshows', EP1, b'edited', when=time.time() + 5)
        self.service.edited(path, actor=ADMIN, edit_job_id='job1')
        os.remove(path)
        self.put('tvshows', EP1_NEW, b'better video')
        counts = self.service.folder_synced(self.season(), transfer_id='t3',
                                            deleted=[os.path.basename(EP1)])
        self.assertEqual(counts['upgraded'], 1)
        row = self.store.get(file_id)
        self.assertEqual((row['rel_path'], row['state']), (EP1_NEW, STATE_ARRIVED))
        event = self.store.events(file_id)[0]
        self.assertEqual(event['kind'], KIND_UPGRADED)
        self.assertTrue(event['detail']['edit_replaced'])
        self.assertEqual(event['detail']['before']['state'], STATE_EDITED)

    def test_a_same_name_copy_is_replaced(self):
        path = self.put('tvshows', EP1, when=time.time() - 100)
        file_id = self.service.arrived(path, actor=ADMIN)
        self.put('tvshows', EP1, b'repaired download')
        counts = self.service.folder_synced(self.season(), transfer_id='t4')
        self.assertEqual(counts['replaced'], 1)
        self.assertEqual(self.kinds(file_id), [KIND_ARRIVED, KIND_REPLACED])

    def test_a_file_gone_with_nothing_in_its_place_is_removed(self):
        path = self.put('tvshows', EP2)
        file_id = self.service.arrived(path, actor=ADMIN)
        os.remove(path)
        counts = self.service.folder_synced(self.season(), transfer_id='t5',
                                            deleted=[os.path.basename(EP2)])
        self.assertEqual(counts['removed'], 1)
        self.assertEqual(self.store.get(file_id)['state'], STATE_REMOVED)

    def test_only_what_rsync_wrote_is_blamed_on_the_sync(self):
        self.put('tvshows', EP1)
        self.put('tvshows', EP2)
        counts = self.service.folder_synced(self.season(), transfer_id='t6',
                                            copied=['Example Show - S01E02 - Second.mkv'])
        self.assertEqual(counts['arrived'], 1)
        self.assertIsNone(self.store.get_by_path('tvshows', EP1))

    def test_a_folder_outside_the_libraries_does_nothing(self):
        counts = self.service.folder_synced(self.tmp.name, transfer_id='t7')
        self.assertEqual(sum(counts.values()), 0)


class WritePointTests(_Base):
    def test_the_sync_hook_reads_the_rsync_log_and_links_backups(self):
        old = self.put('tvshows', EP1)
        file_id = self.service.arrived(old, actor=ADMIN)
        with self.db.get_connection() as conn:
            conn.execute("INSERT INTO backup_capture (capture_id, source_transfer_id, library, "
                         "title, slot_key, capture_path, captured_at, reason) "
                         "VALUES ('cap9', 't9', 'shows', 'Example Show (2020)', 'k', 'p', "
                         "'2026-11-27', 'sync')")
            conn.execute("INSERT INTO backup_capture_file (capture_id, relative_path, "
                         "original_path, is_media) VALUES ('cap9', 'x.mkv', ?, 1)", (old,))
            conn.commit()
        os.remove(old)
        self.put('tvshows', EP1_NEW, b'better video')
        self.put('tvshows', EP2, b'not from this sync')
        counts = self.service.transfer_finished({
            'transfer_id': 't9', 'status': 'completed', 'is_simulation': 0,
            'dest_path': self.season(), 'started_by_kind': 'automated',
            'started_by_name': 'webhook-series',
            'logs': ['sending incremental file list',
                     'deleting Example Show - S01E01 - Pilot.mkv',
                     'Example Show - S01E01 - Pilot [1080p].mkv',
                     'sent 1,024 bytes  received 35 bytes'],
        })
        self.assertEqual((counts['upgraded'], counts['arrived']), (1, 0))
        event = self.store.events(file_id)[0]
        self.assertEqual((event['kind'], event['backup_capture_id'], event['actor_name']),
                         (KIND_UPGRADED, 'cap9', 'webhook-series'))
        self.assertIsNone(self.store.get_by_path('tvshows', EP2), 'not named by rsync')

    def test_a_file_after_a_title_merge_goes_to_the_title_that_survived(self):
        # The folder starts as a local-only title; Sonarr then lists the show
        # and takes the folder, which merges the local-only row away.
        first = self.service.arrived(self.put('tvshows', EP1), actor=ADMIN)
        local = self.store.get(first)['media_title_id']
        sonarr = self.titles.upsert('sonarr', 77, title='Example Show')
        self.assertNotEqual(sonarr, local)
        self.assertTrue(self.titles.set_folder(sonarr, 'tvshows', 'Example Show (2020)'))
        self.assertIsNone(self.titles.get_by_id(local), 'merged into Sonarr\'s row')

        second = self.service.arrived(self.put('tvshows', EP2), actor=ADMIN)
        self.assertEqual([self.store.get(first)['media_title_id'],
                          self.store.get(second)['media_title_id']], [sonarr, sonarr])

    def test_only_completed_real_transfers_count(self):
        self.put('tvshows', EP1)
        base = {'transfer_id': 't1', 'dest_path': self.season(), 'logs': []}
        self.assertEqual(self.service.transfer_finished(dict(base, status='failed')), {})
        self.assertEqual(self.service.transfer_finished(
            dict(base, status='completed', is_simulation=1)), {})

    def test_undo_returns_to_the_state_before_that_edit(self):
        path = self.put('tvshows', EP1)
        file_id = self.service.arrived(path, actor=ADMIN)
        self.put('tvshows', EP1, b'first edit', when=time.time() + 5)
        self.service.edited(path, actor=ADMIN, edit_job_id='jobA', recipe={'step': 'A'})
        self.put('tvshows', EP1, b'second edit', when=time.time() + 10)
        self.service.edited(path, actor=ADMIN, edit_job_id='jobB', recipe={'step': 'B'})
        self.put('tvshows', EP1, b'first edit', when=time.time() + 15)
        self.service.edited(path, actor=ADMIN, edit_job_id='jobC', undone=True, undo_of='jobB')
        row = self.store.get(file_id)
        self.assertEqual(row['state'], STATE_EDITED, 'edit A is still in the file')
        self.assertIn('"A"', row['last_recipe'])
        self.service.edited(path, actor=ADMIN, edit_job_id='jobD', undone=True, undo_of='jobA')
        self.assertEqual(self.store.get(file_id)['state'], STATE_ARRIVED)

    def test_a_restore_under_another_name_keeps_the_episode_row(self):
        current = self.put('tvshows', EP1_NEW)
        file_id = self.service.arrived(current, actor=ADMIN)
        os.remove(current)
        older = self.put('tvshows', EP1, b'the older version')
        self.assertEqual(self.service.restored(older, actor=ADMIN, backup_capture_id='cap2',
                                               replaced=current, displaced_to='cap3'), file_id)
        row = self.store.get(file_id)
        self.assertEqual(row['rel_path'], EP1)
        event = self.store.events(file_id)[0]
        self.assertEqual((event['kind'], event['backup_capture_id'], event['detail']['displaced_to']),
                         (KIND_RESTORED, 'cap2', 'cap3'))

    def test_a_move_out_of_the_libraries_is_a_removal(self):
        path = self.put('tvshows', EP1)
        file_id = self.service.arrived(path, actor=ADMIN)
        elsewhere = os.path.join(self.tmp.name, 'moved.mkv')
        os.rename(path, elsewhere)
        self.service.renamed(path, elsewhere, actor=ADMIN)
        self.assertEqual(self.store.get(file_id)['state'], STATE_REMOVED)


class RsyncLogTests(_Base):
    """Which lines of a transfer's log name a file the sync wrote."""

    SEASON = 'Example Show (2020)/Season 01/'
    COPIED = ['Example Show - S01E01 - Part 1: Opening.mkv', 'Example Show - S01E02.m2ts',
              'Example Show - S01E03.mpg', 'Example Show - S01E04.mpeg']
    NOT_COPIED = 'Example Show - S01E06.mkv'
    REMOTE = '/remote/tv/Example Show (2020)/Season 01'

    def logs(self):
        return [
            'sending incremental file list',
            'deleting Example Show - S01E05 - Part 2: Closing.mkv',
            *self.COPIED,
            # Messages that end in, or hold, a video file's name.
            f'rsync: send_files failed to open "{self.REMOTE}/{self.NOT_COPIED}": '
            'Permission denied (13)',
            f'rsync: [sender] read errors mapping "{self.REMOTE}/{self.NOT_COPIED}": '
            'Input/output error (5)',
            f'file has vanished: "{self.REMOTE}/{self.NOT_COPIED}"',
            f'cannot delete non-empty directory: {self.NOT_COPIED}',
            f'could not make way for new regular file: {self.NOT_COPIED}',
            f'skipping non-regular file "{self.NOT_COPIED}"',
            f'backed up {self.NOT_COPIED} to /backups/staging/{self.NOT_COPIED}',
            f'WARNING: {self.NOT_COPIED} failed verification -- update discarded.',
            'rsync error: some files/attrs were not transferred (see previous errors) '
            '(code 23) at main.c(1338) [sender=3.2.7]',
            f'Restored: {self.NOT_COPIED}',
            f'Kept the current copy: {self.NOT_COPIED}',
            f'Removed the replaced file: {self.NOT_COPIED}',
            f'🧪 TEST_MODE: would write {self.REMOTE}/{self.NOT_COPIED}',
            'sent 1,024 bytes  received 35 bytes  706.00 bytes/sec',
            'total size is 2,048  speedup is 1.93',
        ]

    def test_a_name_with_a_colon_and_every_video_kind_is_a_file(self):
        from services.notification_service import copied_files
        copied, removed = copied_files(self.logs())
        self.assertEqual(copied, self.COPIED)
        self.assertEqual(removed, ['Example Show - S01E05 - Part 2: Closing.mkv'])
        nested = [f'Season 01/{name}' for name in self.COPIED]
        self.assertEqual(copied_files(nested, keep_folders=True)[0], nested)

    def test_an_itemized_log_is_read_the_same(self):
        from services.notification_service import copied_files
        copied, removed = copied_files([
            f'>f+++++++++|1048576|Season 01/{self.COPIED[0]}',
            '.f         |1048576|Season 01/Example Show - S01E09.mkv',
            f'*deleting  |0|Season 01/{self.NOT_COPIED}'])
        self.assertEqual((copied, removed), ([self.COPIED[0]], [self.NOT_COPIED]))

    def test_the_history_records_what_the_log_names(self):
        for name in self.COPIED + [self.NOT_COPIED]:
            self.put('tvshows', self.SEASON + name)
        counts = self.service.transfer_finished({
            'transfer_id': 'tl', 'status': 'completed', 'is_simulation': 0,
            'dest_path': self.season(), 'start_time': _iso(-60), 'logs': self.logs()})
        self.assertEqual(counts['arrived'], len(self.COPIED))
        for name in self.COPIED:
            row = self.store.get_by_path('tvshows', self.SEASON + name)
            self.assertIsNotNone(row, name)
            self.assertEqual(row['last_transfer_id'], 'tl')
        self.assertIsNone(self.store.get_by_path('tvshows', self.SEASON + self.NOT_COPIED),
                          'named only by messages: not written by this sync')


def _iso(seconds_from_now: float) -> str:
    return (datetime.now() + timedelta(seconds=seconds_from_now)).isoformat()


class ProofTests(_Base):
    """Only what the disk shows is blamed on a sync, a removal or a rename."""

    def transfer(self, **extra):
        row = {'transfer_id': 'tp', 'status': 'completed', 'is_simulation': 0,
               'dest_path': self.season(), 'start_time': _iso(-60)}
        row.update(extra)
        return row

    def test_a_file_written_during_the_run_arrives(self):
        self.put('tvshows', EP2)
        counts = self.service.transfer_finished(self.transfer(
            logs=['sending incremental file list', os.path.basename(EP2)]))
        self.assertEqual(counts['arrived'], 1)
        self.assertEqual(self.store.get_by_path('tvshows', EP2)['last_transfer_id'], 'tp')

    def test_a_file_named_by_rsync_but_here_before_the_run_is_left_for_the_index(self):
        # A dry run's log, or a run that never wrote the file: rsync names it,
        # but it was on disk before the run began.
        self.put('tvshows', EP1)
        counts = self.service.transfer_finished(self.transfer(
            start_time=_iso(120), logs=[os.path.basename(EP1)]))
        self.assertEqual((counts['arrived'], counts['replaced']), (0, 0))
        self.assertIsNone(self.store.get_by_path('tvshows', EP1))
        self.index()
        row = self.store.get_by_path('tvshows', EP1)
        self.assertEqual(self.kinds(row['id']), [KIND_INDEXED], 'found here, not arrived')

    def test_a_same_name_file_not_rewritten_by_the_run_is_not_replaced(self):
        path = self.put('tvshows', EP1)
        file_id = self.service.arrived(path, actor=ADMIN)
        os.utime(path, (time.time() - 500, time.time() - 500))  # stamp differs, bytes don't
        counts = self.service.transfer_finished(self.transfer(
            start_time=_iso(120), logs=[os.path.basename(EP1)]))
        self.assertEqual(counts['replaced'], 0)
        self.assertEqual(self.kinds(file_id), [KIND_ARRIVED])

    def test_a_missing_file_without_proof_is_not_removed(self):
        path = self.put('tvshows', EP2)
        file_id = self.service.arrived(path, actor=ADMIN)
        os.remove(path)
        for deleted in (None, []):
            counts = self.service.folder_synced(self.season(), transfer_id='t1', deleted=deleted)
            self.assertEqual(counts['removed'], 0)
        self.assertEqual(self.store.get(file_id)['state'], STATE_ARRIVED)

    def test_a_missing_file_kept_by_backups_is_removed(self):
        path = self.put('tvshows', EP2)
        file_id = self.service.arrived(path, actor=ADMIN)
        self.capture('explore_ab', path)
        os.remove(path)
        counts = self.service.transfer_finished(self.transfer(transfer_id='explore_ab', logs=[]))
        self.assertEqual(counts['removed'], 1)
        event = self.store.events(file_id)[0]
        self.assertEqual((event['kind'], event['backup_capture_id']), (KIND_REMOVED, 'cap1'))

    def test_a_folder_that_is_not_on_disk_records_nothing(self):
        file_id = self.service.arrived(self.put('tvshows', EP1), actor=ADMIN)
        shutil.rmtree(os.path.join(self.roots['tvshows'], 'Example Show (2020)'))
        counts = self.service.transfer_finished(self.transfer(
            logs=['deleting ' + os.path.basename(EP1)]))
        self.assertEqual(sum(counts.values()), 0)
        row = self.store.get(file_id)
        self.assertEqual((row['state'], row['last_transfer_id']), (STATE_ARRIVED, None))

    def test_an_explore_remove_only_run_adds_nothing(self):
        self.put('tvshows', EP1)  # here, never recorded
        old = self.put('tvshows', EP2)
        file_id = self.service.arrived(old, actor=ADMIN)
        self.capture('explore_rm', old)
        os.remove(old)
        counts = self.service.transfer_finished(self.transfer(
            transfer_id='explore_rm', operation_type='explore_prune', start_time=_iso(0)))
        self.assertEqual((counts['removed'], counts['arrived']), (1, 0))
        self.assertIsNone(self.store.get_by_path('tvshows', EP1))
        self.assertEqual(self.store.get(file_id)['state'], STATE_REMOVED)

    def test_removed_is_refused_while_the_file_is_still_there(self):
        path = self.put('tvshows', EP1)
        file_id = self.service.arrived(path, actor=ADMIN)
        self.assertIsNone(self.service.removed(path, actor=ADMIN))
        self.assertEqual(self.store.get(file_id)['state'], STATE_ARRIVED)
        # Another file now has that name: the one the row describes is gone.
        other = self.put('tvshows', EP1 + '.part', b'another file')
        os.replace(other, path)
        self.assertEqual(self.service.removed(path, actor=ADMIN), file_id)
        self.assertEqual(self.store.get(file_id)['state'], STATE_REMOVED)

    def test_a_rename_is_refused_while_the_old_name_still_holds_the_file(self):
        path = self.put('tvshows', EP1)
        file_id = self.service.arrived(path, actor=ADMIN)
        new = os.path.join(self.roots['tvshows'], *EP1_NEW.split('/'))
        os.link(path, new)  # both names, one file: nothing was renamed
        self.assertIsNone(self.service.renamed(path, new, actor=ADMIN))
        self.assertEqual(self.store.get(file_id)['rel_path'], EP1)


class TestModeTests(_Base):
    """A rehearsal changes no file, so nothing is recorded; reading still works."""

    def setUp(self):
        super().setUp()
        self.real = self.service
        self.service = MediaFilesService(self.db, self.config, test_mode=lambda: True)

    def events(self):
        return self.store.summary()['events']

    def test_a_rehearsed_sync_records_nothing(self):
        path = self.put('tvshows', EP1)
        file_id = self.real.arrived(path, actor=ADMIN)
        self.put('tvshows', EP2)
        counts = self.service.transfer_finished({
            'transfer_id': 'tdry', 'status': 'completed', 'is_simulation': 0,
            'dest_path': self.season(), 'start_time': _iso(-60),
            'logs': [os.path.basename(EP1), os.path.basename(EP2)]})
        self.assertEqual(counts, {})
        self.assertIsNone(self.store.get_by_path('tvshows', EP2))
        self.assertIsNone(self.store.get(file_id)['last_transfer_id'], 'no "last synced"')
        self.assertEqual(self.events(), 1)

    def test_no_write_point_records_a_change(self):
        path = self.put('tvshows', EP1)
        self.real.arrived(path, actor=ADMIN)
        new = os.path.join(self.roots['tvshows'], *EP1_NEW.split('/'))
        self.assertIsNone(self.service.arrived(self.put('tvshows', EP2), actor=ADMIN))
        self.assertIsNone(self.service.edited(path, actor=ADMIN, edit_job_id='j'))
        self.assertIsNone(self.service.restored(path, actor=ADMIN))
        os.rename(path, new)
        self.assertIsNone(self.service.renamed(path, new, actor=ADMIN))
        os.remove(new)
        self.assertIsNone(self.service.removed(path, actor=ADMIN))
        self.assertEqual(sum(self.service.folder_synced(self.season(), deleted=[]).values()), 0)
        self.assertEqual(self.events(), 1)

    def test_index_files_and_whats_inside_still_work(self):
        path = self.put('tvshows', EP1)
        overview = self.index()
        self.assertTrue(overview['test_mode'])
        self.assertEqual(overview['summary']['files'], 1)
        row = self.store.get_by_path('tvshows', EP1)
        self.assertEqual(self.kinds(row['id']), [KIND_INDEXED])
        self.assertTrue(self.service.save_metadata(path, 'mkvmerge', summary={'tracks': 2}))
        self.assertEqual(self.service.cached_metadata(path, 'mkvmerge')['summary'], {'tracks': 2})
        self.put('tvshows', EP2)
        check = self.index()['index']['result']['libraries']['tvshows']
        self.assertEqual((check['checked'], check['new']), (2, 1), 'the check still compares')
        self.assertIsNone(self.store.get_by_path('tvshows', EP2), 'and changes nothing')


class IndexTests(_Base):
    def run_index(self):
        started, _ = self.service.start_index(ADMIN)
        self.assertTrue(started)
        self.service._thread.join(10)
        return self.service.overview()

    def test_first_fill_then_check(self):
        self.put('tvshows', EP1)
        self.put('tvshows', EP2)
        self.put('movies', 'Example Film (2024)/Example Film (2024).mkv')
        self.put('anime', 'Example Anime (2019)/Season 01/Example Anime - S01E01.mkv')
        overview = self.run_index()
        self.assertEqual(overview['summary']['files'], 4)
        self.assertEqual(set(overview['filled']), {'movies', 'tvshows', 'anime'})
        row = self.store.get_by_path('movies', 'Example Film (2024)/Example Film (2024).mkv')
        self.assertEqual(row['slot_key'], 'movies|example_film_2024|Y2024')
        self.assertEqual(self.kinds(row['id']), [KIND_INDEXED])

        # Filled: the next run only checks, and changes nothing.
        self.put('tvshows', 'Example Show (2020)/Season 01/Example Show - S01E03 - Third.mkv')
        os.remove(os.path.join(self.roots['tvshows'], *EP2.split('/')))
        overview = self.run_index()
        check = overview['index']['result']['libraries']['tvshows']
        self.assertEqual((check['new'], check['missing']), (1, 1))
        self.assertEqual(overview['summary']['files'], 4)

    def test_a_check_spots_a_moved_file(self):
        path = self.put('tvshows', EP1)
        self.run_index()
        os.rename(path, os.path.join(self.roots['tvshows'], *EP1_NEW.split('/')))
        check = self.run_index()['index']['result']['libraries']['tvshows']
        self.assertEqual((check['moved'], check['new'], check['missing']), (1, 0, 0))

    def test_an_empty_library_is_not_filled(self):
        self.put('tvshows', EP1)
        overview = self.run_index()
        self.assertEqual(set(overview['filled']), {'tvshows'})

    def test_cannot_start_twice(self):
        self.service._status = {'running': True}
        started, _ = self.service.start_index(ADMIN)
        self.assertFalse(started)



ANIME_OLD = 'Example Anime/Season 01/Example Anime - S01E0{}.mkv'
ANIME_NEW = 'EXAMPLE ANIME (2020)/Season 01/Example Anime - S01E0{}.mkv'


class CheckFixTests(_Base):
    """What Check files lists is recorded only when an admin asks, one kind at a time."""

    def check(self):
        overview = self.index()
        return overview['index']['result']['libraries']

    def fix(self, library, finding, expect, service=None, token=None):
        """Record a finding. Without `token`, as listed by a check made just now."""
        service = service or self.service
        if token is None:
            token = self.check()[library]['tokens'][finding]
        started, status = service.start_fix(ADMIN, library, finding, expect, token)
        self.assertTrue(started)
        self.assertEqual(status['fix'], {'library': library, 'finding': finding, 'expect': expect})
        service._thread.join(10)
        return service.overview()['index']['result']

    def move_folder(self, count=3):
        """A show's folder renamed by hand on the media server, after the first fill."""
        for n in range(1, count + 1):
            self.put('anime', ANIME_OLD.format(n), data=b'episode %d' % n)
        self.index()
        old_title = self.titles.get_by_folder('Example Anime', 'anime')['id']
        ids = [self.store.get_by_path('anime', ANIME_OLD.format(n))['id']
               for n in range(1, count + 1)]
        os.rename(os.path.join(self.roots['anime'], 'Example Anime'),
                  os.path.join(self.roots['anime'], 'EXAMPLE ANIME (2020)'))
        return old_title, ids

    # -- still named TBA ----------------------------------------------------------

    def test_index_files_marks_the_episodes_still_named_tba(self):
        self.put('tvshows', TBA)
        self.put('tvshows', EP1)
        self.assertIsNone(self.service.named_tba('tvshows'))     # not filled: not known yet
        self.index()
        self.assertEqual(self.service.named_tba('tvshows'),
                         {'Example Show (2020)': {'count': 1, 'seasons': {'Season 01': 1}}})
        self.assertIsNone(self.service.named_tba('anime'))       # an empty library is not filled
        page = self.store.search(state='tba')
        self.assertEqual((page['total'], page['counts']['tba']), (1, 1))
        self.assertEqual(page['rows'][0]['rel_path'], TBA)

    def test_a_nested_tba_file_is_not_counted_for_its_season(self):
        self.put('tvshows', TBA)
        self.put('tvshows', TBA.replace('Season 01/', 'Season 01/extra/'))
        self.index()
        self.assertEqual(len(self.store.placeholders('tvshows')), 2)
        self.assertEqual(self.service.named_tba('tvshows')['Example Show (2020)']['count'], 1)

    def test_a_file_titled_outside_dragoncp_stays_marked_until_the_check_records_it(self):
        path = self.put('tvshows', TBA)
        self.index()
        file_id = self.store.get_by_path('tvshows', TBA)['id']
        os.rename(path, os.path.join(self.roots['tvshows'], *TBA_TITLED.split('/')))

        # The known limit: the records only know what DragonCP did.
        self.assertEqual(self.service.named_tba('tvshows')['Example Show (2020)']['count'], 1)
        self.assertEqual(self.check()['tvshows']['moved'], 1)     # a check changes nothing
        self.assertEqual(self.store.get(file_id)['placeholder'], 1)

        self.fix('tvshows', 'moved', 1)
        row = self.store.get(file_id)
        self.assertEqual((row['rel_path'], row['placeholder']), (TBA_TITLED, 0))
        self.assertEqual(self.service.named_tba('tvshows'), {})

    def test_a_tba_file_put_here_outside_dragoncp_is_marked_when_the_check_records_it(self):
        self.put('tvshows', EP1)
        self.index()
        self.put('tvshows', TBA)
        self.assertEqual(self.service.named_tba('tvshows'), {})
        self.fix('tvshows', 'new', 1)
        self.assertEqual(self.service.named_tba('tvshows')['Example Show (2020)']['seasons'],
                         {'Season 01': 1})

    def test_moved_files_keep_their_rows_and_history_at_the_new_path(self):
        old_title, ids = self.move_folder()
        self.assertEqual(self.check()['anime']['moved'], 3)
        result = self.fix('anime', 'moved', 3)
        self.assertEqual(result['fixed']['done'], 3)
        self.assertIsNone(result['fixed']['refused'])
        self.assertEqual(result['libraries']['anime']['moved'], 0, 'the check after is clean')
        for n, file_id in enumerate(ids, start=1):
            row = self.store.get(file_id)
            self.assertEqual(row['rel_path'], ANIME_NEW.format(n), 'same row, new path')
            self.assertNotEqual(row['media_title_id'], old_title)
            self.assertEqual(row['media_title_id'],
                             self.titles.get_by_folder('EXAMPLE ANIME (2020)', 'anime')['id'])
        line = self.store.events(ids[0])[0]
        self.assertEqual((line['kind'], line['actor_name']), (KIND_FIXED, 'admin'))
        self.assertEqual((line['path_before'], line['path_after']),
                         (ANIME_OLD.format(1), ANIME_NEW.format(1)))
        self.assertIn('Moved outside DragonCP', line['summary'])
        self.assertEqual(line['detail']['finding'], 'moved')
        self.assertEqual(self.kinds(ids[0]), [KIND_INDEXED, KIND_FIXED])
        self.assertEqual(self.check()['anime']['moved'], 0, 'and stays clean')

    def test_a_count_that_changed_since_the_check_records_nothing(self):
        _, ids = self.move_folder()
        token = self.check()['anime']['tokens']['moved']
        os.rename(os.path.join(self.roots['anime'], *ANIME_NEW.format(3).split('/')),
                  os.path.join(self.roots['anime'], 'EXAMPLE ANIME (2020)', 'Season 01', 'x.mkv'))
        self.put('anime', 'Example Anime (2019)/Season 01/Other - S01E01.mkv')
        os.remove(os.path.join(self.roots['anime'], *ANIME_NEW.format(2).split('/')))
        result = self.fix('anime', 'moved', 3, token=token)
        self.assertEqual((result['fixed']['done'], result['fixed']['found']), (0, 2))
        self.assertIn('The disk changed since the check', result['fixed']['refused'])
        self.assertEqual(self.store.get(ids[0])['rel_path'], ANIME_OLD.format(1), 'untouched')
        self.assertEqual(result['libraries']['anime']['moved'], 2, 'the fresh list is shown')

    def test_one_file_swapped_for_another_since_the_check_records_nothing(self):
        self.put('tvshows', EP1)
        self.index()
        gone = self.put('tvshows', EP2)
        seen = self.check()['tvshows']
        self.assertEqual((seen['new'], seen['examples']['new']), (1, [EP2]))
        # Still one new file, but not the one that was listed.
        os.remove(gone)
        self.put('tvshows', EP3)
        result = self.fix('tvshows', 'new', 1, token=seen['tokens']['new'])
        self.assertEqual((result['fixed']['done'], result['fixed']['found']), (0, 1))
        self.assertIn('The disk changed since the check', result['fixed']['refused'])
        self.assertIsNone(self.store.get_by_path('tvshows', EP3), 'never listed, never approved')
        fresh = result['libraries']['tvshows']
        self.assertEqual(fresh['examples']['new'], [EP3], 'the fresh list is shown')
        self.assertNotEqual(fresh['tokens']['new'], seen['tokens']['new'])
        again = self.fix('tvshows', 'new', 1, token=fresh['tokens']['new'])
        self.assertEqual(again['fixed']['done'], 1)
        self.assertIsNotNone(self.store.get_by_path('tvshows', EP3))

    def test_a_file_replaced_under_the_same_name_since_the_check_records_nothing(self):
        self.put('tvshows', EP1)
        self.index()
        self.put('tvshows', EP2, data=b'the copy that was listed')
        seen = self.check()['tvshows']
        self.put('tvshows', EP2, data=b'another copy with the same name', when=time.time() + 120)
        result = self.fix('tvshows', 'new', 1, token=seen['tokens']['new'])
        self.assertIn('The disk changed since the check', result['fixed']['refused'])
        self.assertIsNone(self.store.get_by_path('tvshows', EP2))

    def test_a_token_names_the_whole_list(self):
        self.put('tvshows', EP1)
        self.index()
        clean = self.check()['tvshows']['tokens']
        self.assertEqual(set(clean), {'moved', 'new', 'missing', 'changed'})
        self.assertEqual(self.check()['tvshows']['tokens'], clean, 'the same list, the same token')
        self.put('tvshows', EP2)
        listed = self.check()['tvshows']['tokens']
        self.assertNotEqual(listed['new'], clean['new'])
        self.assertEqual(listed['missing'], clean['missing'], 'each kind has its own')

    def test_a_new_file_gets_a_row(self):
        self.put('tvshows', EP1)
        self.index()
        self.put('tvshows', EP2, data=_mkv(b'B' * 16, b'x' * 100))
        self.assertEqual(self.check()['tvshows']['new'], 1)
        result = self.fix('tvshows', 'new', 1)
        self.assertEqual(result['fixed']['done'], 1)
        row = self.store.get_by_path('tvshows', EP2)
        self.assertEqual((row['state'], row['arrived_via'], row['episode']),
                         (STATE_ARRIVED, 'check', 2))
        self.assertEqual(row['segment_uid'], (b'B' * 16).hex(), 'read like Index files reads')
        self.assertEqual(self.kinds(row['id']), [KIND_FIXED])
        self.assertEqual(self.store.summary()['files'], 2)

    def test_a_missing_file_is_marked_removed(self):
        path = self.put('tvshows', EP1)
        self.put('tvshows', EP2)
        self.index()
        file_id = self.store.get_by_path('tvshows', EP1)['id']
        os.remove(path)
        result = self.fix('tvshows', 'missing', 1)
        self.assertEqual(result['fixed']['done'], 1)
        row = self.store.get(file_id)
        self.assertEqual((row['state'], row['rel_path']), (STATE_REMOVED, EP1))
        line = self.store.events(file_id)[0]
        self.assertEqual((line['kind'], line['path_after'], line['size_after']),
                         (KIND_FIXED, None, None))
        self.assertEqual(self.store.summary()['files'], 1)
        self.put('tvshows', EP1)
        self.assertEqual(self.fix('tvshows', 'new', 1)['fixed']['done'], 1)
        self.assertEqual(self.kinds(file_id), [KIND_INDEXED, KIND_FIXED, KIND_FIXED],
                         'coming back carries the same history on')

    def test_a_changed_file_gets_its_new_size_and_fingerprint(self):
        path = self.put('tvshows', EP1, data=b'first copy')
        self.index()
        before = self.store.get_by_path('tvshows', EP1)
        self.put('tvshows', EP1, data=b'a longer second copy', when=time.time() + 120)
        self.assertEqual(self.check()['tvshows']['changed'], 1)
        result = self.fix('tvshows', 'changed', 1)
        self.assertEqual(result['fixed']['done'], 1)
        row = self.store.get(before['id'])
        self.assertEqual(row['size'], os.path.getsize(path))
        self.assertNotEqual(row['quick_hash'], before['quick_hash'])
        line = self.store.events(before['id'])[0]
        self.assertEqual((line['kind'], line['size_before'], line['size_after']),
                         (KIND_FIXED, 10, 20))

    def test_a_file_not_as_the_check_saw_it_is_skipped(self):
        path = self.put('tvshows', EP1)
        self.index()
        self.assertFalse(self.service._fix_one('tvshows', 'missing', EP1, ADMIN), 'still there')
        self.assertFalse(self.service._fix_one('tvshows', 'new', EP1, ADMIN), 'already has a row')
        self.assertFalse(self.service._fix_one('tvshows', 'changed', EP1, ADMIN), 'unchanged')
        os.rename(path, os.path.join(self.roots['tvshows'], *EP1_NEW.split('/')))
        self.put('tvshows', EP1, data=b'another file')
        self.assertFalse(self.service._fix_one('tvshows', 'moved', {'from': EP1, 'to': EP1_NEW},
                                               ADMIN), 'the old name holds a file again')
        self.assertEqual(self.kinds(self.store.get_by_path('tvshows', EP1)['id']), [KIND_INDEXED])

    def test_requests_that_cannot_run_are_refused(self):
        self.put('tvshows', EP1)
        with self.assertRaises(FixRefused):
            self.service.start_fix(ADMIN, 'tvshows', 'moved', 1, 'token')  # not filled yet
        self.index()
        for library, finding, expect in (('tvshows', 'deleted', 1), ('elsewhere', 'moved', 1),
                                         ('tvshows', 'moved', 0), ('tvshows', 'moved', 'x')):
            with self.assertRaises(FixRefused, msg=(library, finding, expect)):
                self.service.start_fix(ADMIN, library, finding, expect, 'token')
        for token in (None, '', '  ', 7):
            with self.assertRaises(FixRefused, msg=repr(token)):
                self.service.start_fix(ADMIN, 'tvshows', 'moved', 1, token)  # what was listed?
        self.service._status = {'running': True}
        started, _ = self.service.start_fix(ADMIN, 'tvshows', 'moved', 1, 'token')
        self.assertFalse(started, 'one index job at a time')

    def test_it_works_in_test_mode_like_index_files(self):
        _, ids = self.move_folder(count=1)
        rehearsing = MediaFilesService(self.db, self.config, test_mode=lambda: True)
        result = self.fix('anime', 'moved', 1, service=rehearsing)
        self.assertEqual(result['fixed']['done'], 1, 'it records what is on disk, changes no file')
        self.assertEqual(self.store.get(ids[0])['rel_path'], ANIME_NEW.format(1))


if __name__ == '__main__':
    unittest.main()
