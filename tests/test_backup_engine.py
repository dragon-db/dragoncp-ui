#!/usr/bin/env python3
"""
The Backup Engine: every way a file gets into Backups, comes back out of it,
or is deleted from it.

Real folders on disk and a real database throughout. The transfer queue, the
transfer table and Jellyfin are stood in for, because the engine only asks each
of them one small question.

Media names are synthetic.
"""

import json
import os
import shutil
import sqlite3
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import activity_log  # noqa: E402
from models.activity import Activity  # noqa: E402
from models.backup_run import (  # noqa: E402
    ITEM_DONE, ITEM_SKIPPED, BackupRunStore,
)
from services.backup_engine import stages as S  # noqa: E402
from services.backup_engine.engine import BackupEngine  # noqa: E402
from services.backup_engine.intake import NOT_ARRIVED, WATCHED  # noqa: E402
from services.backups import files as file_facts  # noqa: E402
from services.backups.files import MANIFEST_NAME  # noqa: E402
from services.backups.identity import episodes_in_name, new_capture_id  # noqa: E402
from services.backups.layout import BackupPathNotConfigured  # noqa: E402
from services.backups.service import BackupsService  # noqa: E402
from services.jellyfin.playback import Verdict  # noqa: E402
from services.queue_manager import QueueManager  # noqa: E402
from tests.test_backups import (  # noqa: E402
    FILM, SHOW, BackupsTestCase, _TransferSpy, _settings_service, touch,
)

SEASON = 'Season 01'


def episode(number, tag='', ext='mkv'):
    """`Example Show (2024) - S01E01 - 1080p.mkv`."""
    return f"{SHOW} - S01E{number:02d}{' - ' + tag if tag else ''}.{ext}"


class Queue(QueueManager):
    """
    The folder lock the engine takes for a restore: the real queue with its
    real overlap rule, remembering what was asked of it. `busy` is the real
    list of folders being written to, by who writes there.
    """

    def __init__(self):
        super().__init__(transfer_model=None)
        self.held = []
        self.released = []

    @property
    def busy(self):
        return self.active_destinations

    def hold_folder(self, hold_id, folder, before_queued=False):
        held, existing = super().hold_folder(hold_id, folder, before_queued)
        if held:
            self.held.append((hold_id, folder))
        return held, existing

    def unregister_transfer(self, hold_id, folder=None):
        super().unregister_transfer(hold_id, folder)
        self.released.append((hold_id, folder))


class Notifier:
    def __init__(self):
        self.sent = []

    def send_backup_retention_notification(self, payload):
        self.sent.append(payload)


class Coordinator:
    def __init__(self, queue):
        self.queue_manager = queue
        self.notification_service = Notifier()


class Guard:
    """Jellyfin, answering "who is watching these files"."""

    def __init__(self):
        self.watched = set()
        self.asked = []

    def watching(self, files=None, folders=None):
        files = list(files or [])
        self.asked.append(files)
        hit = [f for f in files if os.path.normpath(f) in self.watched]
        if hit:
            return Verdict('watched', streams=[
                {'path': path, 'user': 'someone', 'title': os.path.basename(path)}
                for path in hit])
        return Verdict('clear')


class Transfers:
    """The transfer table, as far as the engine reads it."""

    ACTIVE_STATUSES = ('running', 'pending', 'queued', 'paused')

    def __init__(self):
        self.rows = {}
        self.logs = []

    def create(self, data):
        self.rows[data['transfer_id']] = dict(data)

    def get(self, transfer_id):
        row = self.rows.get(transfer_id)
        return dict(row) if row else None

    def update(self, transfer_id, updates):
        self.rows.setdefault(transfer_id, {'transfer_id': transfer_id}).update(updates)
        return True

    def add_log(self, transfer_id, message):
        self.logs.append((transfer_id, message))


class Stack:
    """
    A real engine over temp folders, for tests of the features that call it.

    `libraries` is a config object, or the library folders by setting name
    (then `backup_path` is the Backups folder). `transfers` is whatever
    answers `get(transfer_id)` for the copies the test talks about.
    """

    def __init__(self, tmp, transfers=None, libraries=None, backup_path=None,
                 coordinator=None, db=None):
        from models.backup_capture import BackupCapture
        from models.database import DatabaseManager
        from tests.test_backups import FakeConfig
        self.config = libraries if hasattr(libraries, 'get_destination_paths') else \
            FakeConfig(dict(libraries or {}, BACKUP_PATH=backup_path or ''))
        self.transfers = transfers if transfers is not None else Transfers()
        self.db = db or DatabaseManager(os.path.join(tmp, 'engine_stack.db'))
        self.captures = BackupCapture(self.db)
        self.service = BackupsService(self.config, self.db, self.captures, self.transfers,
                                      coordinator=coordinator)
        self.store = BackupRunStore(self.db)
        self.engine = BackupEngine(self.store, self.service, self.config,
                                   coordinator=coordinator, db_manager=self.db)
        self.guard = Guard()
        self.engine.playback_guard = self.guard

    def attach(self, coordinator):
        """Give a stand-in coordinator what the real one has."""
        coordinator.backups = self.service
        coordinator.backup_engine = self.engine
        return self

    def versions(self):
        return self.captures.recent(limit=1000)

    def kept_files(self):
        """Every kept file, as the path it had inside its library."""
        return sorted(f['library_path'] for row in self.versions()
                      for f in self.captures.files(row['capture_id']))

    def runs(self, kind=None):
        return [run for run in self.store.list(limit=500)
                if kind is None or run['kind'] == kind]

    def copy_ended(self, transfer_id, dest, status='completed', media_type='tvshows',
                   **more):
        """The copy of an Explore download ended: settle it, as the coordinator does."""
        row = {'transfer_id': transfer_id, 'media_type': media_type, 'dest_path': dest,
               'status': status, 'explore_files_from': 'files.txt'}
        row.update(more)
        self.transfers.create(row)
        return self.engine.settle_transfer(transfer_id, status)


class EngineCase(BackupsTestCase):
    """A Backups folder, three libraries, a database and an engine over them."""

    test_mode = False

    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {'TEST_MODE': '1' if self.test_mode else '0'})
        env.start()
        self.addCleanup(env.stop)

        self.activity = Activity(self.db)
        activity_log.set_store(self.activity)
        self.addCleanup(activity_log.set_store, None)

        self.transfers = _TransferSpy()
        self.queue = Queue()
        self.coordinator = Coordinator(self.queue)
        self.settings = _settings_service(self.config, self.db)
        self.service = BackupsService(self.config, self.db, self.captures, self.transfers,
                                      coordinator=self.coordinator, settings=self.settings)
        self.store = BackupRunStore(self.db)
        self.engine = BackupEngine(self.store, self.service, self.config,
                                   coordinator=self.coordinator, settings=self.settings,
                                   db_manager=self.db)
        self.guard = Guard()
        self.engine.playback_guard = self.guard
        self.season_dir = os.path.join(self.tv_root, SHOW, SEASON)
        os.makedirs(self.season_dir)

    # ---- the library ------------------------------------------------------

    def lib(self, name, size=2048, text=None):
        """A file in the season folder."""
        return touch(os.path.join(self.season_dir, name), size, text)

    def read(self, path):
        with open(path, 'rb') as handle:
            return handle.read()

    def library(self):
        """Every file in the TV library, relative to its root."""
        found = []
        for root, _dirs, names in os.walk(self.tv_root):
            for name in names:
                found.append(os.path.relpath(os.path.join(root, name), self.tv_root)
                             .replace(os.sep, '/'))
        return sorted(found)

    # ---- a sync -----------------------------------------------------------

    def transfer(self, transfer_id, dest=None, **more):
        row = {'transfer_id': transfer_id, 'media_type': 'tvshows',
               'dest_path': dest or self.season_dir, 'folder_name': SHOW,
               'season_name': SEASON, 'operation_type': 'folder', 'status': 'completed'}
        row.update(more)
        self.transfers.create(row)
        return row

    def upgrade(self, transfer_id, old, new, status='completed', sidecars=(), arrive=True,
                old_text=None, new_text=None):
        """
        One upgrade, as the two engines see it: the old file is in the library,
        the Sync Engine planned its replacement, the copy ran, the settle follows.
        """
        if not os.path.exists(os.path.join(self.season_dir, old)):
            self.lib(old, text=old_text or f"old {old}")
        for sidecar in sidecars:
            self.lib(sidecar, text='sidecar')
        planned_at = time.time()
        if arrive:
            self.lib(new, text=new_text or f"new {new}")
        self.transfer(transfer_id, status=status)
        plan = {'dest_path': self.season_dir, 'planned_at': planned_at,
                'replaced': [{'old': old, 'by': [new], 'sidecars': list(sidecars)}]}
        said = []
        result = self.engine.settle_transfer(transfer_id, status, plan, said.append)
        return result, said

    def keep_version(self, number=1, tag='old', when=None, pin=False, keep_new=False,
                     sweep=False):
        """
        A kept version of an episode, made by a real settle. Returns its index row.

        `keep_new` leaves the file that replaced it in the library. `sweep`
        lets the settle run auto-delete, as a real one does.
        """
        transfer_id = f"t{number}{tag}".replace(' ', '')
        old, new = episode(number, tag), episode(number, tag + ' new')
        if sweep:
            result, _said = self.upgrade(transfer_id, old, new)
        else:
            with patch.object(self.engine, 'auto_delete',
                              return_value={'ran': False, 'why': 'not in this test'}):
                result, _said = self.upgrade(transfer_id, old, new)
        self.assertEqual(result['versions'], 1, result)
        if not keep_new:
            os.remove(os.path.join(self.season_dir, new))
        capture_id = self.kept_ids(result['run_id'])[0]
        if when is not None:
            self.age(capture_id, when)
        if pin:
            self.engine.set_pinned(capture_id, True)
        return self.captures.get(capture_id)

    def age(self, capture_id, when):
        """Make a version look as if it was kept at `when`."""
        with self.db.get_connection() as conn:
            conn.execute('UPDATE backup_capture SET captured_at = ? WHERE capture_id = ?',
                         (when, capture_id))
            conn.commit()

    def weigh(self, capture_id, size):
        """Make a version look `size` bytes big to the rule."""
        with self.db.get_connection() as conn:
            conn.execute('UPDATE backup_capture SET total_size = ? WHERE capture_id = ?',
                         (size, capture_id))
            conn.commit()

    def snapshot(self):
        """Both trees, with every file's content, and what the index says of each version."""
        def walk(root):
            out = {}
            for folder, _dirs, names in os.walk(root):
                for name in names:
                    full = os.path.join(folder, name)
                    rel = os.path.relpath(full, root).replace(os.sep, '/')
                    if name == MANIFEST_NAME:
                        continue
                    out[rel] = self.read(full)
            return out
        index = {row['capture_id']: (row['captured_at'], row['reason'], row['pinned'],
                                     row['capture_path'], row['kind'], row['title'],
                                     row['season_number'], row['episode_number'],
                                     sorted((f['relative_path'], f['library_path'])
                                            for f in self.captures.files(row['capture_id'])))
                 for row in self.captures.recent(limit=1000)}
        return walk(self.tv_root), walk(self.backup_root), index

    def tearDown(self):
        # No run is ever left "working", whatever the test did.
        for run in self.store.list(limit=500):
            if run['state'] != S.WAITING_STATE:
                self.assertIn(run['state'], S.TERMINAL_STATES, run)
                self.assertEqual(self.events(run['run_id'])[-1], 'run.closed', run)
        super().tearDown()

    @staticmethod
    def days_ago(days):
        moment = datetime.now(timezone.utc) - timedelta(days=days)
        return moment.isoformat().replace('+00:00', 'Z')

    # ---- reading a run ----------------------------------------------------

    def kept_ids(self, run_id):
        return list(dict.fromkeys(i['capture_id'] for i in self.store.items(run_id)
                                  if i['capture_id'] and i['state'] == ITEM_DONE))

    def events(self, run_id):
        return [e['event'] for e in self.store.events(run_id)]

    def event(self, run_id, name):
        found = [e for e in self.store.events(run_id) if e['event'] == name]
        self.assertTrue(found, f"no {name} record in {self.events(run_id)}")
        return found[-1]

    def runs(self, kind=None):
        rows = self.store.list(limit=200)
        return [r for r in rows if kind is None or r['kind'] == kind]

    def manifest(self, capture_id):
        row = self.captures.get(capture_id)
        return file_facts.read_manifest(self.layout.absolute(row['capture_path']))

    def version_dir(self, capture_id):
        return self.layout.absolute(self.captures.get(capture_id)['capture_path'])

    def assertEveryRunIsClosed(self):
        """Each run ends with `run.closed`, and uses only catalogued event names."""
        for run in self.runs():
            names = self.events(run['run_id'])
            self.assertEqual(names[-1], 'run.closed', (run['kind'], names))
            self.assertEqual(names.count('run.closed'), 1, (run['kind'], names))
            for name in names:
                S.EVENTS.get(name)                     # raises on an unknown name
            self.assertIn(run['state'], S.TERMINAL_STATES)


# ===========================================================================
# After a sync: new file first, old file after
# ===========================================================================

class SettleTests(EngineCase):
    def test_the_old_file_moves_once_the_new_one_is_on_disk(self):
        old, new = episode(1, '720p'), episode(1, '1080p')
        result, said = self.upgrade('t1', old, new, sidecars=[episode(1, '720p', 'en.srt')])

        self.assertEqual(result['moved'], [old])
        self.assertEqual(result['sidecars'], [episode(1, '720p', 'en.srt')])
        self.assertEqual(result['left'], [])
        self.assertEqual(result['errors'], [])
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{new}"])
        self.assertTrue(any(old in line for line in said))

        run = self.store.get(result['run_id'])
        self.assertEqual((run['kind'], run['state']), (S.SYNC, S.COMPLETED))
        self.assertEqual((run['library'], run['title'], run['season_number']),
                         ('shows', SHOW, 1))
        self.assertEqual(run['expected_files'], 2)
        self.assertEqual(run['actual_files'], 2)
        self.assertEveryRunIsClosed()

    def test_each_kept_file_knows_its_path_and_its_episode(self):
        old = episode(3, '720p')
        result, _ = self.upgrade('t1', old, episode(3, '1080p'))
        capture_id = self.kept_ids(result['run_id'])[0]

        row = self.captures.get(capture_id)
        self.assertEqual((row['kind'], row['library'], row['title'], row['season_number'],
                          row['episode_number'], row['reason'], row['origin'], row['run_id']),
                         ('slot', 'shows', SHOW, 1, 3, S.REASON_SYNC, S.SYNC,
                          result['run_id']))
        files = self.captures.files(capture_id)
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]['library_path'], f"{SHOW}/{SEASON}/{old}")
        self.assertEqual((files[0]['season_number'], files[0]['episode_number'],
                          files[0]['role']), (1, 3, 'video'))

        item = [i for i in self.store.items(result['run_id']) if i['state'] == ITEM_DONE][0]
        self.assertEqual((item['library'], item['library_path'], item['title'],
                          item['season_number'], item['episode_number'], item['capture_id']),
                         ('shows', f"{SHOW}/{SEASON}/{old}", SHOW, 1, 3, capture_id))
        self.assertTrue(os.path.isfile(item['to_path']))

    def test_the_version_carries_its_own_manifest(self):
        old = episode(1, '720p')
        result, _ = self.upgrade('t1', old, episode(1, '1080p'))
        capture_id = self.kept_ids(result['run_id'])[0]

        manifest = self.manifest(capture_id)
        self.assertEqual(manifest['version_id'], capture_id)
        self.assertEqual((manifest['library'], manifest['title'], manifest['season'],
                          manifest['episode'], manifest['reason'], manifest['origin'],
                          manifest['run_id']),
                         ('shows', SHOW, 1, 1, S.REASON_SYNC, S.SYNC, result['run_id']))
        self.assertEqual([f['library_path'] for f in manifest['files']],
                         [f"{SHOW}/{SEASON}/{old}"])

    def test_nothing_leaves_when_the_new_file_did_not_arrive(self):
        old = episode(1, '720p')
        result, said = self.upgrade('t1', old, episode(1, '1080p'), arrive=False)

        self.assertEqual(result['moved'], [])
        self.assertEqual([entry['why'] for entry in result['left']], [NOT_ARRIVED])
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{old}"])
        self.assertEqual(self.tree(), [])
        self.assertTrue(any('did not arrive' in line for line in said))
        self.assertEqual(self.store.get(result['run_id'])['state'], S.COMPLETED)
        self.assertEveryRunIsClosed()

    def test_a_file_that_was_there_before_the_plan_proves_nothing(self):
        """The replacement must have landed after the plan, not merely exist."""
        old, new = episode(1, '720p'), episode(1, '1080p')
        self.lib(old)
        stale = self.lib(new)
        self.transfer('t1')
        long_ago = time.time() - 3600
        os.utime(stale, (long_ago, long_ago))
        plan = {'dest_path': self.season_dir, 'planned_at': time.time() + 600,
                'replaced': [{'old': old, 'by': [new]}]}
        result = self.engine.settle_transfer('t1', 'completed', plan)
        self.assertEqual(result['moved'], [])
        self.assertTrue(os.path.isfile(os.path.join(self.season_dir, old)))

    def test_a_copy_that_did_not_finish_moves_nothing(self):
        for status in ('failed', 'cancelled'):
            with self.subTest(status=status):
                old = episode(1, f"720p {status}")
                result, _ = self.upgrade(f"t-{status}", old, episode(1, f"1080p {status}"),
                                         status=status)
                self.assertEqual(result['moved'], [])
                self.assertTrue(os.path.isfile(os.path.join(self.season_dir, old)))
        self.assertEqual(self.tree(), [])

    def test_a_watched_file_stays_and_is_reported(self):
        old, new = episode(1, '720p'), episode(1, '1080p')
        self.guard.watched.add(os.path.join(self.season_dir, old))
        result, said = self.upgrade('t1', old, new, sidecars=[episode(1, '720p', 'en.srt')])

        self.assertEqual(result['moved'], [])
        self.assertEqual([(e['old'], e['why']) for e in result['left']], [(old, WATCHED)])
        self.assertEqual(result['left'][0]['item'], {'old': old, 'by': [new],
                                                     'sidecars': [episode(1, '720p', 'en.srt')]})
        # The subtitle stays with the video it belongs to.
        self.assertIn(f"{SHOW}/{SEASON}/{episode(1, '720p', 'en.srt')}", self.library())
        self.assertIn(f"{SHOW}/{SEASON}/{old}", self.library())
        self.assertTrue(any('being watched' in line for line in said))
        self.assertEqual(self.event(result['run_id'], 'guard.playback')['outcome'], 'skipped')

    def test_one_watched_and_one_not(self):
        self.lib(episode(1, '720p'))
        self.lib(episode(2, '720p'))
        planned_at = time.time()
        self.lib(episode(1, '1080p'))
        self.lib(episode(2, '1080p'))
        self.transfer('t1')
        self.guard.watched.add(os.path.join(self.season_dir, episode(1, '720p')))
        plan = {'dest_path': self.season_dir, 'planned_at': planned_at, 'replaced': [
            {'old': episode(1, '720p'), 'by': [episode(1, '1080p')]},
            {'old': episode(2, '720p'), 'by': [episode(2, '1080p')]}]}
        result = self.engine.settle_transfer('t1', 'completed', plan)
        self.assertEqual(result['moved'], [episode(2, '720p')])
        self.assertEqual([e['old'] for e in result['left']], [episode(1, '720p')])
        self.assertEqual(self.guard.asked[-1],
                         [os.path.join(self.season_dir, episode(1, '720p')),
                          os.path.join(self.season_dir, episode(2, '720p'))])

    def test_a_sync_that_replaced_nothing_opens_no_run(self):
        self.lib(episode(1, '1080p'))
        self.transfer('t1')
        result = self.engine.settle_transfer('t1', 'completed', None)
        self.assertIsNone(result['run_id'])
        self.assertEqual(self.runs(), [])
        result = self.engine.settle_transfer('t1', 'completed',
                                             {'dest_path': self.season_dir, 'replaced': []})
        self.assertEqual(self.runs(), [])

    def test_a_copy_nobody_knows_is_left_alone(self):
        self.assertIsNone(self.engine.settle_transfer('nope', 'completed')['run_id'])

    def test_a_same_name_file_rsync_set_aside_is_filed(self):
        """rsync's --backup-dir moved the old file into the tray as the new one landed."""
        name = episode(1, '1080p')
        self.lib(name, text='the new one')
        touch(os.path.join(self.engine.tray('t1'), name), text='the old one')
        self.transfer('t1')
        result = self.engine.settle_transfer('t1', 'completed', None)

        self.assertEqual(result['versions'], 1)
        capture_id = self.kept_ids(result['run_id'])[0]
        kept = os.path.join(self.version_dir(capture_id), name)
        self.assertEqual(self.read(kept), b'the old one')
        self.assertEqual(self.read(os.path.join(self.season_dir, name)), b'the new one')
        self.assertEqual(self.captures.files(capture_id)[0]['library_path'],
                         f"{SHOW}/{SEASON}/{name}")
        self.assertFalse(os.path.exists(self.engine.tray('t1')))
        self.assertEveryRunIsClosed()

    def test_a_plan_for_another_folder_moves_nothing(self):
        old = episode(1, '720p')
        self.lib(old)
        self.lib(episode(1, '1080p'))
        self.transfer('t1')
        plan = {'dest_path': os.path.join(self.tv_root, 'Another Show'), 'planned_at': 0,
                'replaced': [{'old': old, 'by': [episode(1, '1080p')]}]}
        result = self.engine.settle_transfer('t1', 'completed', plan)
        self.assertEqual(result['moved'], [])
        self.assertTrue(os.path.isfile(os.path.join(self.season_dir, old)))

    def test_an_unsafe_name_in_the_plan_is_refused(self):
        outside = touch(os.path.join(self.tmp.name, 'outside.mkv'))
        self.lib(episode(1, '1080p'))
        self.transfer('t1')
        plan = {'dest_path': self.season_dir, 'planned_at': 0,
                'replaced': [{'old': '../../../outside.mkv', 'by': [episode(1, '1080p')]}]}
        self.engine.settle_transfer('t1', 'completed', plan)
        self.assertTrue(os.path.isfile(outside))
        self.assertEqual(self.tree(), [])

    def test_the_wrapper_folder_an_old_file_sat_in_is_not_left_empty(self):
        wrapped = os.path.join('Old Release', episode(1, '720p'))
        self.lib(wrapped)
        planned_at = time.time()
        self.lib(episode(1, '1080p'))
        self.transfer('t1')
        plan = {'dest_path': self.season_dir, 'planned_at': planned_at,
                'replaced': [{'old': wrapped.replace(os.sep, '/'),
                              'by': [episode(1, '1080p')]}]}
        result = self.engine.settle_transfer('t1', 'completed', plan)
        self.assertEqual(result['errors'], [])
        self.assertFalse(os.path.exists(os.path.join(self.season_dir, 'Old Release')))

    def test_a_simulation_files_nothing_and_opens_no_run(self):
        sim_dest = os.path.join(self.tmp.name, '.simulations', 'run', 'dest', 'slot_1')
        os.makedirs(sim_dest)
        self.transfer('sim_1', dest=sim_dest, is_simulation=1)
        result = self.engine.settle_transfer('sim_1', 'completed')
        self.assertIsNone(result['run_id'])
        self.assertEqual(self.tree(), [])
        self.assertEqual(self.runs(), [])

    def test_the_keep_is_written_to_activity(self):
        result, _ = self.upgrade('t1', episode(1, '720p'), episode(1, '1080p'))
        entries = self.activity.query(action='backup.capture', limit=10)['entries']
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]['actor_kind'], 'automated')
        self.assertEqual(self.event(result['run_id'], 'finish.told')['outcome'], 'ok')

    def test_a_listing_shows_what_was_kept(self):
        self.upgrade('t1', episode(1, '720p'), episode(1, '1080p'))
        listing = self.service.slots()
        self.assertEqual(listing['total'], 1)
        self.assertEqual(listing['slots'][0]['display'], f"{SHOW} — S01E01")
        view = self.service.slot(listing['slots'][0]['slot_key'])
        self.assertEqual(view['current']['name'], episode(1, '1080p'))


class SettleInTestModeTests(EngineCase):
    test_mode = True

    def test_test_mode_only_rehearses(self):
        old, new = episode(1, '720p'), episode(1, '1080p')
        result, said = self.upgrade('t1', old, new)

        self.assertEqual(result['moved'], [])
        self.assertEqual(self.library(),
                         sorted([f"{SHOW}/{SEASON}/{old}", f"{SHOW}/{SEASON}/{new}"]))
        self.assertEqual(self.tree(), [])
        run = self.store.get(result['run_id'])
        self.assertEqual(run['state'], S.REHEARSED)
        self.assertEqual(run['rehearsal'], 1)
        self.assertTrue(any(line.startswith('🧪 Would move') and old in line for line in said))
        self.assertEqual(self.event(result['run_id'], 'guard.test_mode')['outcome'], 'skipped')
        self.assertEveryRunIsClosed()


# ===========================================================================
# Explore: write down what a download replaces, move it when the copy ended
# ===========================================================================

class ExploreTests(EngineCase):
    def expect(self, transfer_id, moves):
        return self.engine.expect(transfer_id, self.season_dir, 'tvshows', moves,
                                  label=f"{SHOW} {SEASON}")

    def explore_transfer(self, transfer_id, status='completed'):
        return self.transfer(transfer_id, status=status, operation_type='file',
                             explore_files_from='/tmp/plan/files.txt')

    def test_nothing_moves_until_the_copy_has_ended(self):
        old, new = episode(1, '720p'), episode(1, '1080p')
        self.lib(old, text='old')
        expected = self.expect('x1', [{'rel_path': old, 'by': new, 'code': 'upgrade'}])

        self.assertTrue(expected.ok)
        run = self.store.get(expected.run_id)
        self.assertEqual((run['kind'], run['state'], run['transfer_id']),
                         (S.EXPLORE, S.WAITING_STATE, 'x1'))
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{old}"])
        self.assertEqual(self.tree(), [])

        self.lib(new, text='new')
        self.explore_transfer('x1')
        result = self.engine.settle_transfer('x1', 'completed')

        self.assertEqual(result['run_id'], expected.run_id)
        self.assertEqual(result['moved'], [old])
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{new}"])
        run = self.store.get(expected.run_id)
        self.assertEqual(run['state'], S.COMPLETED)
        row = self.captures.get(self.kept_ids(expected.run_id)[0])
        self.assertEqual((row['reason'], row['origin'], row['episode_number']),
                         (S.REASON_EXPLORE, S.EXPLORE, 1))
        self.assertEveryRunIsClosed()

    def test_a_queue_that_refuses_the_download_keeps_nothing(self):
        old = episode(1, '720p')
        self.lib(old)
        expected = self.expect('x1', [{'rel_path': old, 'by': episode(1, '1080p')}])
        expected.undo()
        self.assertEqual(self.store.get(expected.run_id)['state'], S.REFUSED_STATE)
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{old}"])
        self.assertEqual(self.tree(), [])
        self.assertEveryRunIsClosed()

    def test_a_replacement_that_never_came_leaves_the_old_file(self):
        old = episode(1, '720p')
        self.lib(old)
        expected = self.expect('x1', [{'rel_path': old, 'by': episode(1, '1080p')}])
        self.explore_transfer('x1')
        result = self.engine.settle_transfer('x1', 'completed')
        self.assertEqual(result['moved'], [])
        self.assertEqual([e['why'] for e in result['left']], [NOT_ARRIVED])
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{old}"])
        self.assertEqual(self.store.get(expected.run_id)['state'], S.COMPLETED)

    def test_a_failed_download_leaves_the_old_file(self):
        old, new = episode(1, '720p'), episode(1, '1080p')
        self.lib(old)
        self.expect('x1', [{'rel_path': old, 'by': new}])
        self.lib(new)
        self.explore_transfer('x1', status='failed')
        result = self.engine.settle_transfer('x1', 'failed')
        self.assertEqual(result['moved'], [])
        self.assertIn(f"{SHOW}/{SEASON}/{old}", self.library())

    def test_a_retry_moves_what_the_first_try_left(self):
        old, new = episode(1, '720p'), episode(1, '1080p')
        self.lib(old)
        self.expect('x1', [{'rel_path': old, 'by': new}])
        self.explore_transfer('x1', status='failed')
        self.engine.settle_transfer('x1', 'failed')
        self.assertIn(f"{SHOW}/{SEASON}/{old}", self.library())

        # The same transfer is started again and this time the file arrives.
        self.lib(new)
        self.transfers.update('x1', {'status': 'completed'})
        result = self.engine.settle_transfer('x1', 'completed')
        self.assertEqual(result['moved'], [old])
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{new}"])

    def test_a_file_standing_where_the_new_one_lands_is_set_aside_at_once(self):
        self.set_aside()

    def set_aside(self):
        """`Season 01/<name>.mkv/<name>.mkv`: the new file cannot land beside it."""
        new = episode(1, '1080p')
        nested = f"{new}/{new}"
        self.lib(os.path.join(new, new), text='nested old')
        expected = self.expect('x1', [{'rel_path': nested, 'by': new}])

        self.assertTrue(expected.ok)
        self.assertEqual(self.library(), [])
        self.assertFalse(os.path.exists(os.path.join(self.season_dir, new)))
        aside = os.path.join(self.engine.tray('x1'), new, new)
        self.assertEqual(self.read(aside), b'nested old')
        return expected, new, nested

    def test_a_set_aside_file_becomes_a_version_when_its_replacement_lands(self):
        expected, new, nested = self.set_aside()
        self.lib(new, text='new')
        self.explore_transfer('x1')
        result = self.engine.settle_transfer('x1', 'completed')
        self.assertEqual(result['errors'], [])
        self.assertEqual(result['versions'], 1)
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{new}"])
        capture_id = self.kept_ids(expected.run_id)[0]
        self.assertEqual(self.captures.files(capture_id)[0]['library_path'],
                         f"{SHOW}/{SEASON}/{nested}")
        self.assertEqual(self.store.get(expected.run_id)['state'], S.COMPLETED)

    def test_a_set_aside_file_goes_back_when_the_copy_fails(self):
        expected, new, nested = self.set_aside()
        self.explore_transfer('x1', status='failed')
        result = self.engine.settle_transfer('x1', 'failed')
        self.assertEqual(result['put_back'], [nested])
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{nested}"])
        self.assertEqual(self.tree(), [])

    def test_a_set_aside_file_goes_back_when_the_queue_refuses(self):
        expected, new, nested = self.set_aside()
        expected.undo()
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{nested}"])
        self.assertEqual(self.store.get(expected.run_id)['state'], S.REFUSED_STATE)

    def test_an_unsafe_path_is_refused(self):
        outside = touch(os.path.join(self.tmp.name, 'outside.mkv'))
        expected = self.expect('x1', [{'rel_path': '../../../outside.mkv', 'by': 'a.mkv'}])
        self.assertFalse(expected.ok)
        self.assertTrue(os.path.isfile(outside))
        self.assertEveryRunIsClosed()

    def test_a_folder_outside_the_libraries_is_refused(self):
        expected = self.engine.expect('x1', self.tmp.name, 'tvshows',
                                      [{'rel_path': 'a.mkv', 'by': 'b.mkv'}], label='x')
        self.assertFalse(expected.ok)
        self.assertEqual(self.runs(), [])

    def test_no_moves_means_no_run(self):
        self.assertTrue(self.expect('x1', []).ok)
        self.assertEqual(self.runs(), [])


class ExploreInTestModeTests(EngineCase):
    test_mode = True

    def test_a_rehearsal_sets_nothing_aside_and_moves_nothing(self):
        new = episode(1, '1080p')
        self.lib(os.path.join(new, new))
        self.lib(episode(2, '720p'))
        expected = self.engine.expect(
            'x1', self.season_dir, 'tvshows',
            [{'rel_path': f"{new}/{new}", 'by': new},
             {'rel_path': episode(2, '720p'), 'by': episode(2, '1080p')}], label='x')
        self.assertTrue(expected.ok)
        self.assertEqual(len(self.library()), 2)
        self.transfer('x1', explore_files_from='/tmp/plan/files.txt')
        self.engine.settle_transfer('x1', 'completed')
        self.assertEqual(len(self.library()), 2)
        self.assertEqual(self.tree(), [])
        self.assertEqual(self.store.get(expected.run_id)['state'], S.REHEARSED)


# ===========================================================================
# Keeping on its own: a delete, a repair, an edit
# ===========================================================================

class KeepTests(EngineCase):
    def test_a_deleted_file_is_kept_as_a_version(self):
        path = self.lib(episode(1, '1080p'), text='mine')
        result = self.engine.displace([path], S.FILE_DELETE, label=SHOW, source_ref='job1')

        self.assertTrue(result['ok'])
        self.assertEqual(result['kinds'], {'slot': 1, 'extras': 0, 'unsorted': 0})
        self.assertEqual(self.library(), [])
        capture_id = result['kept'][os.path.normpath(path)]
        row = self.captures.get(capture_id)
        self.assertEqual((row['kind'], row['reason'], row['origin'], row['title'],
                          row['run_id']),
                         ('slot', S.REASON_FILE_DELETE, S.FILE_DELETE, SHOW, result['run_id']))
        self.assertEqual(self.read(os.path.join(self.version_dir(capture_id),
                                                episode(1, '1080p'))), b'mine')
        run = self.store.get(result['run_id'])
        self.assertEqual((run['kind'], run['state'], run['title'], run['season_number']),
                         (S.FILE_DELETE, S.COMPLETED, SHOW, 1))
        self.assertEveryRunIsClosed()

    def test_artwork_and_loose_files_are_kept_with_the_path_they_had(self):
        poster = touch(os.path.join(self.tv_root, SHOW, 'poster.jpg'))
        info = touch(os.path.join(self.tv_root, SHOW, SEASON, 'season.nfo'))
        loose = touch(os.path.join(self.tv_root, 'notes.txt'))
        result = self.engine.displace([poster, info, loose], S.FILE_DELETE, label=SHOW)

        self.assertTrue(result['ok'], result)
        self.assertEqual(self.library(), [])
        paths = sorted(f['library_path'] for capture_id in result['versions']
                       for f in self.captures.files(capture_id))
        self.assertEqual(paths, sorted([f"{SHOW}/poster.jpg", f"{SHOW}/{SEASON}/season.nfo",
                                        'notes.txt']))
        self.assertEqual(result['kinds']['slot'], 0)
        self.assertEqual(result['kinds']['extras'] + result['kinds']['unsorted'], 3)

    def test_a_file_outside_the_libraries_is_refused_and_stays(self):
        outside = touch(os.path.join(self.tmp.name, 'elsewhere', 'a.mkv'))
        result = self.engine.displace([outside], S.FILE_DELETE, label='x')
        self.assertFalse(result['ok'])
        self.assertEqual(list(result['failed']), [os.path.normpath(outside)])
        self.assertTrue(os.path.isfile(outside))
        self.assertEqual(self.tree(), [])
        self.assertEveryRunIsClosed()

    def test_a_file_that_is_gone_is_reported_not_invented(self):
        missing = os.path.join(self.season_dir, episode(9))
        result = self.engine.displace([missing], S.FILE_DELETE, label='x')
        self.assertFalse(result['ok'])
        self.assertEqual(result['kept'], {})

    def test_nothing_older_is_cleared_to_make_room(self):
        for number in range(4):
            path = self.lib(episode(1, '1080p'), text=f"copy {number}")
            self.engine.displace([path], S.FILE_DELETE, label=SHOW)
        self.assertEqual(self.captures.totals()['capture_count'], 4)
        self.assertEqual(len(self.tree()), 4)

    def test_several_steps_are_one_run(self):
        first = self.lib(episode(1, '1080p'))
        second = self.lib(episode(2, '1080p'))
        with self.engine.keeping(S.REPAIR, label=SHOW, source_ref=SHOW) as keeping:
            one = keeping.keep([first])
            two = keeping.keep([second])
        self.assertTrue(one['ok'] and two['ok'])
        self.assertEqual(one['run_id'], two['run_id'])
        self.assertEqual(len(self.runs()), 1)
        run = self.runs()[0]
        self.assertEqual((run['kind'], run['state'], run['actual_files']),
                         (S.REPAIR, S.COMPLETED, 2))
        self.assertEqual({self.captures.get(v)['reason'] for v in keeping.result['versions']},
                         {S.REASON_REPAIR})
        self.assertEveryRunIsClosed()

    def test_a_session_that_keeps_nothing_leaves_no_run(self):
        with self.engine.keeping(S.REPAIR, label=SHOW) as keeping:
            self.assertEqual(keeping.keep([])['ok'], True)
        self.assertIsNone(keeping.run_id)
        self.assertEqual(self.runs(), [])

    def test_put_back_returns_the_file_and_drops_the_version(self):
        path = self.lib(episode(1, '1080p'), text='mine')
        keeping = self.engine.keeping(S.REPAIR, label=SHOW)
        keeping.keep([path])
        self.assertEqual(self.library(), [])

        self.assertTrue(keeping.put_back([path], 'the move it made room for failed'))
        result = keeping.close()

        self.assertEqual(self.read(path), b'mine')
        self.assertEqual(self.tree(), [])
        self.assertEqual(self.captures.totals()['capture_count'], 0)
        self.assertEqual(result['kept'], {})
        item = self.store.items(keeping.run_id)[0]
        self.assertEqual(item['state'], ITEM_SKIPPED)
        self.assertEqual(self.event(keeping.run_id, 'move.put_back')['outcome'], 'ok')
        self.assertEveryRunIsClosed()

    def test_put_back_of_one_file_leaves_the_others_kept(self):
        first = self.lib(episode(1, '1080p'))
        second = self.lib(episode(2, '1080p'))
        keeping = self.engine.keeping(S.REPAIR, label=SHOW)
        keeping.keep([first, second])
        self.assertTrue(keeping.put_back([second]))
        keeping.close()
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{episode(2, '1080p')}"])
        self.assertEqual(self.captures.totals()['capture_count'], 1)

    def test_a_stop_before_the_move_keeps_nothing(self):
        path = self.lib(episode(1, '1080p'))
        result = self.engine.displace([path], S.FILE_DELETE, label=SHOW,
                                      should_stop=lambda: True)
        self.assertFalse(result['ok'])
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(self.tree(), [])

    # ---- Edit tracks ------------------------------------------------------

    def test_an_edited_file_takes_the_originals_place(self):
        path = self.lib(episode(1, '1080p'), text='original')
        incoming = touch(os.path.join(self.season_dir, '.edit.tmp'), text='rewritten')
        ok, _message, capture_id = self.engine.replace_file(path, incoming, source_ref='job1')

        self.assertTrue(ok)
        self.assertEqual(self.read(path), b'rewritten')
        self.assertFalse(os.path.exists(incoming))
        self.assertEqual(self.read(os.path.join(self.version_dir(capture_id),
                                                episode(1, '1080p'))), b'original')
        row = self.captures.get(capture_id)
        self.assertEqual((row['reason'], row['origin']), (S.REASON_TRACK_EDIT, S.TRACK_EDIT))
        run = self.runs(S.TRACK_EDIT)[0]
        self.assertEqual((run['state'], run['source_ref']), (S.COMPLETED, 'job1'))
        self.assertEveryRunIsClosed()

    def test_when_the_new_file_cannot_be_placed_the_original_goes_back(self):
        path = self.lib(episode(1, '1080p'), text='original')
        incoming = touch(os.path.join(self.season_dir, '.edit.tmp'), text='rewritten')
        with patch('services.backup_engine.intake.os.replace', side_effect=OSError('disk full')):
            ok, message, capture_id = self.engine.replace_file(path, incoming)

        self.assertFalse(ok)
        self.assertIsNone(capture_id)
        self.assertIn('disk full', message)
        self.assertEqual(self.read(path), b'original')
        self.assertEqual(self.read(incoming), b'rewritten')
        self.assertEqual(self.tree(), [])
        self.assertEqual(self.captures.totals()['capture_count'], 0)
        self.assertEqual(self.runs()[0]['state'], S.FAILED_STATE)
        self.assertEveryRunIsClosed()

    def test_a_missing_file_changes_nothing(self):
        path = self.lib(episode(1, '1080p'), text='original')
        ok, _message, _ = self.engine.replace_file(
            path, os.path.join(self.season_dir, 'not-there.tmp'))
        self.assertFalse(ok)
        self.assertEqual(self.read(path), b'original')
        self.assertEqual(self.runs()[0]['state'], S.REFUSED_STATE)

    def test_a_track_rename_is_noted_and_keeps_no_copy(self):
        path = self.lib(episode(1, '1080p'))
        run_id = self.engine.note_in_place_edit(path, True, 'Renamed 2 tracks.',
                                                source_ref='job1')
        run = self.store.get(run_id)
        self.assertEqual((run['kind'], run['state'], run['title'], run['season_number']),
                         (S.TRACK_RENAME, S.COMPLETED, SHOW, 1))
        self.assertEqual(self.tree(), [])
        self.assertTrue(os.path.isfile(path))
        item = self.store.items(run_id)[0]
        self.assertEqual((item['state'], item['episode_number']), (ITEM_DONE, 1))

        failed = self.engine.note_in_place_edit(path, False, 'mkvpropedit said no')
        self.assertEqual(self.store.get(failed)['state'], S.FAILED_STATE)
        self.assertEveryRunIsClosed()


class KeepInTestModeTests(EngineCase):
    test_mode = True

    def test_a_rehearsed_keep_moves_nothing(self):
        path = self.lib(episode(1, '1080p'))
        result = self.engine.displace([path], S.FILE_DELETE, label=SHOW)
        self.assertTrue(result['rehearsed'])
        self.assertEqual(result['kept'], {})
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(self.tree(), [])
        self.assertEqual(self.runs()[0]['state'], S.REHEARSED)

    def test_a_rehearsed_edit_changes_nothing(self):
        path = self.lib(episode(1, '1080p'), text='original')
        incoming = touch(os.path.join(self.season_dir, '.edit.tmp'), text='rewritten')
        ok, _message, capture_id = self.engine.replace_file(path, incoming)
        self.assertTrue(ok)
        self.assertIsNone(capture_id)
        self.assertEqual(self.read(path), b'original')
        self.assertTrue(os.path.isfile(incoming))
        self.assertEqual(self.runs()[0]['state'], S.REHEARSED)


# ===========================================================================
# Restore: the kept version and the library file swap places
# ===========================================================================

class RestoreCase(EngineCase):
    def kept(self, number=1, tag='720p', **more):
        """An old version in Backups and the file that replaced it in the library."""
        row = self.keep_version(number, tag, keep_new=True, **more)
        return row, episode(number, tag), episode(number, tag + ' new')


class RestoreTests(RestoreCase):
    def test_the_plan_names_the_file_it_takes_the_place_of(self):
        row, old, new = self.kept()
        plan = self.engine.plan_restore([row['capture_id']])
        self.assertIsNone(plan['blocked'])
        self.assertEqual(len(plan['operations']), 1)
        operation = plan['operations'][0]
        self.assertEqual(operation['target'], os.path.join(self.season_dir, old))
        self.assertEqual(operation['library_path'], f"{SHOW}/{SEASON}/{old}")
        self.assertEqual(operation['replaces'], os.path.join(self.season_dir, new))
        self.assertEqual([d['name'] for d in plan['displaced']], [new])
        self.assertTrue(plan['instant'])
        self.assertEqual(plan['method'], 'rename')
        # A plan reads only.
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{new}"])
        self.assertEqual(self.runs(S.RESTORE), [])

    def test_the_two_files_swap_places(self):
        row, old, new = self.kept()
        ok, message, detail = self.engine.restore([row['capture_id']])

        self.assertTrue(ok, message)
        self.assertEqual(detail['state'], S.COMPLETED)
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{old}"])
        self.assertEqual(self.read(os.path.join(self.season_dir, old)), f"old {old}".encode())

        # The version that came back is gone from Backups; the file it took
        # the place of is the one kept now.
        self.assertIsNone(self.captures.get(row['capture_id']))
        self.assertEqual(len(detail['swapped_into']), 1)
        swapped = self.captures.get(detail['swapped_into'][0])
        self.assertEqual((swapped['reason'], swapped['origin'], swapped['run_id'],
                          swapped['episode_number']),
                         (S.REASON_RESTORE, S.RESTORE, detail['run_id'], 1))
        self.assertEqual(swapped['swap']['for'], row['capture_id'])
        self.assertEqual(self.captures.files(swapped['capture_id'])[0]['library_path'],
                         f"{SHOW}/{SEASON}/{new}")
        self.assertEqual(self.tree(), [f"{swapped['capture_path']}/{new}"])

        run = self.store.get(detail['run_id'])
        self.assertEqual((run['kind'], run['state'], run['title'], run['season_number']),
                         (S.RESTORE, S.COMPLETED, SHOW, 1))
        self.assertEqual((run['expected_files'], run['actual_files']), (2, 2))
        self.assertTrue(detail['undo']['available'])
        # The folder was locked for the swap and freed after it.
        self.assertEqual([f for _id, f in self.queue.held], [self.season_dir])
        self.assertEqual(len(self.queue.released), 1)
        entry = self.activity.query(action='backup.restore', limit=5)['entries'][0]
        self.assertEqual(entry['outcome'], 'ok')
        self.assertEveryRunIsClosed()

    def test_an_empty_place_is_simply_filled(self):
        row, old, new = self.kept()
        os.remove(os.path.join(self.season_dir, new))
        ok, _message, detail = self.engine.restore([row['capture_id']])
        self.assertTrue(ok)
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{old}"])
        self.assertEqual(detail['swapped_into'], [])
        self.assertEqual(self.tree(), [])

    def test_a_file_with_the_same_name_is_swapped_not_overwritten(self):
        row, old, new = self.kept()
        os.remove(os.path.join(self.season_dir, new))
        self.lib(old, text='a later download with the same name')
        ok, _message, detail = self.engine.restore([row['capture_id']])
        self.assertTrue(ok)
        self.assertEqual(self.read(os.path.join(self.season_dir, old)), f"old {old}".encode())
        swapped = self.version_dir(detail['swapped_into'][0])
        self.assertEqual(self.read(os.path.join(swapped, old)),
                         b'a later download with the same name')

    def test_the_subtitle_of_the_replaced_file_leaves_with_it(self):
        row, old, new = self.kept()
        self.lib(episode(1, '720p new', 'en.srt'))
        ok, _message, detail = self.engine.restore([row['capture_id']])
        self.assertTrue(ok)
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{old}"])
        self.assertEqual(len(self.captures.files(detail['swapped_into'][0])), 2)

    def test_another_episode_is_never_touched(self):
        row, old, new = self.kept()
        other = self.lib(episode(2, '1080p'), text='episode two')
        self.engine.restore([row['capture_id']])
        self.assertEqual(self.read(other), b'episode two')

    def test_several_versions_go_back_as_one_run(self):
        one, old1, _new1 = self.kept(1)
        two, old2, _new2 = self.kept(2)
        ok, _message, detail = self.engine.restore([one['capture_id'], two['capture_id']])

        self.assertTrue(ok)
        self.assertEqual(self.library(), sorted([f"{SHOW}/{SEASON}/{old1}",
                                                 f"{SHOW}/{SEASON}/{old2}"]))
        self.assertEqual(len(self.runs(S.RESTORE)), 1)
        self.assertEqual(len(detail['swapped_into']), 2)
        run = self.store.get(detail['run_id'])
        self.assertEqual((run['expected_files'], run['actual_files']), (4, 4))

    def test_two_versions_of_one_episode_cannot_both_go_back(self):
        first = self.keep_version(1, 'a')
        second = self.keep_version(1, 'b')
        before = self.snapshot()
        ok, message, detail = self.engine.restore([first['capture_id'], second['capture_id']])
        self.assertFalse(ok)
        self.assertIn('pick one', message.lower())
        self.assertEqual(detail['state'], S.REFUSED_STATE)
        self.assertEqual(self.snapshot(), before)

    def test_chosen_files_only(self):
        self.lib(episode(1, '720p'), text='old video')
        result, _ = self.upgrade('t1', episode(1, '720p'), episode(1, '1080p'),
                                 sidecars=[episode(1, '720p', 'en.srt')])
        capture_id = self.kept_ids(result['run_id'])[0]
        ok, _message, _detail = self.engine.restore(
            [capture_id], files=[episode(1, '720p', 'en.srt')])

        self.assertTrue(ok)
        self.assertEqual(self.library(), sorted([
            f"{SHOW}/{SEASON}/{episode(1, '1080p')}",
            f"{SHOW}/{SEASON}/{episode(1, '720p', 'en.srt')}"]))
        # The video stays kept; the version now lists only what is left in it.
        self.assertEqual([f['relative_path'] for f in self.captures.files(capture_id)],
                         [episode(1, '720p')])

    def test_choosing_a_file_the_version_does_not_hold_is_refused(self):
        row, _old, _new = self.kept()
        ok, message, _detail = self.engine.restore([row['capture_id']], files=['nope.mkv'])
        self.assertFalse(ok)
        self.assertIn('Nothing to restore', message)

    def test_a_version_that_is_gone_is_refused(self):
        ok, message, detail = self.engine.restore(['20240101T000000.000Z__gone'])
        self.assertFalse(ok)
        self.assertIn('no longer in Backups', message)
        self.assertEqual(detail['state'], S.REFUSED_STATE)
        ok, message, _ = self.engine.restore([])
        self.assertFalse(ok)

    def test_unidentified_files_have_nowhere_to_go_back_to(self):
        touch(os.path.join(self.engine.tray('t9'), 'mystery.bin'))
        self.transfer('t9', dest=os.path.join(self.tmp.name, 'unknown-root'))
        self.engine.settle_transfer('t9', 'completed')
        unsorted = self.captures.by_kind('unsorted')
        self.assertEqual(len(unsorted), 1)
        plan = self.engine.plan_restore([unsorted[0]['capture_id']])
        self.assertTrue(plan['blocked'])

    def test_a_busy_folder_refuses_and_changes_nothing(self):
        row, _old, _new = self.kept()
        before = self.snapshot()
        self.queue.busy[self.season_dir] = 'transfer_9'
        ok, message, detail = self.engine.restore([row['capture_id']])
        self.assertFalse(ok)
        self.assertIn('transfer_9', message)
        self.assertEqual(detail['state'], S.REFUSED_STATE)
        self.assertEqual(self.snapshot(), before)
        self.assertEveryRunIsClosed()

    def test_a_watched_file_refuses_until_told_to_go_ahead(self):
        row, old, new = self.kept()
        before = self.snapshot()
        self.guard.watched.add(os.path.join(self.season_dir, new))

        ok, message, detail = self.engine.restore([row['capture_id']])
        self.assertFalse(ok)
        self.assertEqual(detail['playback'], 'watched')
        self.assertEqual(detail['watching'][0]['user'], 'someone')
        self.assertIn('being watched', message)
        self.assertEqual(self.snapshot(), before)
        # The lock it took is given back.
        self.assertEqual(len(self.queue.released), len(self.queue.held))

        ok, _message, detail = self.engine.restore([row['capture_id']], ignore_playback=True)
        self.assertTrue(ok)
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{old}"])
        self.assertTrue(self.event(detail['run_id'], 'guard.playback')['data']['overridden'])

    def test_a_move_that_fails_puts_everything_back(self):
        """All or nothing: the file already swapped out returns to the library."""
        row, _old, new = self.kept()
        before = self.snapshot()
        real = file_facts.move_file

        def failing(source, target):
            if os.path.normpath(target).startswith(os.path.normpath(self.tv_root)) \
                    and MANIFEST_NAME not in source \
                    and os.path.normpath(source).startswith(os.path.normpath(self.backup_root)) \
                    and not failing.done:
                failing.done = True
                raise OSError('no space left on device')
            return real(source, target)
        failing.done = False

        with patch.object(file_facts, 'move_file', side_effect=failing):
            ok, message, detail = self.engine.restore([row['capture_id']])

        self.assertFalse(ok)
        self.assertIn('Everything was put back', message)
        self.assertEqual(detail['state'], S.FAILED_STATE)
        self.assertEqual(self.snapshot(), before)
        run = self.store.get(detail['run_id'])
        self.assertEqual(run['state'], S.FAILED_STATE)
        self.assertEqual(run['actual_files'], 0)
        self.assertFalse(self.engine.undo_state(run)['available'])
        self.assertEqual(len(self.queue.released), len(self.queue.held))
        entry = self.activity.query(action='backup.restore', limit=5)['entries'][0]
        self.assertEqual(entry['outcome'], 'failed')
        self.assertEveryRunIsClosed()

    def test_the_second_of_two_failing_takes_the_first_back_too(self):
        one, _old1, _new1 = self.kept(1)
        two, _old2, _new2 = self.kept(2)
        before = self.snapshot()
        real = file_facts.move_file
        calls = []

        def failing(source, target):
            into_library = os.path.normpath(target).startswith(os.path.normpath(self.tv_root))
            if into_library:
                calls.append(target)
                if len(calls) == 2:
                    raise OSError('read-only file system')
            return real(source, target)

        with patch.object(file_facts, 'move_file', side_effect=failing):
            ok, _message, _detail = self.engine.restore([one['capture_id'], two['capture_id']])
        self.assertFalse(ok)
        self.assertEqual(self.snapshot(), before)

    def test_the_same_version_cannot_be_restored_twice_at_once(self):
        row, _old, _new = self.kept()
        self.engine._claim([row['capture_id']], 'another-run')
        ok, message, _detail = self.engine.restore([row['capture_id']])
        self.assertFalse(ok)
        self.assertIn('already being restored', message)

    def test_a_caller_can_say_where_the_file_goes(self):
        """Undoing a track edit: the original returns under the file's new name."""
        row, old, new = self.kept()
        renamed = os.path.join(self.season_dir, episode(1, 'renamed since'))
        os.rename(os.path.join(self.season_dir, new), renamed)
        ok, _message, detail = self.engine.restore(
            [row['capture_id']], files=[old], place_at={old: renamed},
            caller_holds=True, history=False)
        self.assertTrue(ok)
        self.assertEqual(self.read(renamed), f"old {old}".encode())
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{episode(1, 'renamed since')}"])
        self.assertEqual(self.queue.held, [])
        self.assertEqual(self.event(detail['run_id'], 'file.history')['outcome'], 'skipped')


class RestoreInTestModeTests(RestoreCase):
    def test_a_rehearsed_restore_moves_nothing(self):
        row, _old, _new = self.kept()
        before = self.snapshot()
        with patch.dict(os.environ, {'TEST_MODE': '1'}):
            ok, message, detail = self.engine.restore([row['capture_id']])
        self.assertTrue(ok)
        self.assertTrue(detail['rehearsed'] and detail['dry_run'])
        self.assertEqual(detail['state'], S.REHEARSED)
        self.assertIn('nothing was moved', message)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.queue.held, [])
        self.assertFalse(self.engine.undo_state(self.store.get(detail['run_id']))['available'])


# ===========================================================================
# Undo: the swap, backwards
# ===========================================================================

class UndoTests(RestoreCase):
    def restored(self, **more):
        row, old, new = self.kept(**more)
        before = self.snapshot()
        ok, message, detail = self.engine.restore([row['capture_id']])
        self.assertTrue(ok, message)
        return row, old, new, before, detail

    def test_undo_puts_everything_back_exactly(self):
        row, _old, _new, before, detail = self.restored(pin=True)
        ok, message, undone = self.engine.undo(detail['run_id'])

        self.assertTrue(ok, message)
        self.assertEqual(undone['state'], S.COMPLETED)
        self.assertEqual(self.snapshot(), before)
        # Its old date and its pin came back with it.
        again = self.captures.get(row['capture_id'])
        self.assertEqual((again['captured_at'], again['pinned']), (row['captured_at'], 1))
        self.assertEqual(self.manifest(row['capture_id'])['pinned'], 1)

        restore_run = self.store.get(detail['run_id'])
        self.assertEqual(restore_run['options']['undone_by'], undone['run_id'])
        run = self.store.get(undone['run_id'])
        self.assertEqual((run['kind'], run['parent_run_id']), (S.UNDO, detail['run_id']))
        self.assertEqual(self.activity.query(action='backup.undo', limit=5)['entries'][0]
                         ['outcome'], 'ok')
        self.assertEveryRunIsClosed()

    def test_undo_of_several_at_once(self):
        one, _o1, _n1 = self.kept(1)
        two, _o2, _n2 = self.kept(2)
        before = self.snapshot()
        ok, _message, detail = self.engine.restore([one['capture_id'], two['capture_id']])
        self.assertTrue(ok)
        ok, message, _undone = self.engine.undo(detail['run_id'])
        self.assertTrue(ok, message)
        self.assertEqual(self.snapshot(), before)

    def test_undo_when_the_restore_filled_an_empty_place(self):
        row, _old, new = self.kept()
        os.remove(os.path.join(self.season_dir, new))
        before = self.snapshot()
        ok, _message, detail = self.engine.restore([row['capture_id']])
        self.assertTrue(ok)
        ok, message, _undone = self.engine.undo(detail['run_id'])
        self.assertTrue(ok, message)
        self.assertEqual(self.snapshot(), before)

    def test_it_can_only_be_undone_once(self):
        _row, _old, _new, _before, detail = self.restored()
        self.assertTrue(self.engine.undo(detail['run_id'])[0])
        state = self.engine.undo_state(self.store.get(detail['run_id']))
        self.assertFalse(state['available'])
        self.assertIn('already undone', state['reason'])
        ok, message, undone = self.engine.undo(detail['run_id'])
        self.assertFalse(ok)
        self.assertEqual(undone['state'], S.REFUSED_STATE)

    def test_not_offered_once_the_library_file_changed(self):
        _row, old, _new, _before, detail = self.restored()
        placed = os.path.join(self.season_dir, old)
        with open(placed, 'ab') as handle:
            handle.write(b' edited since')
        state = self.engine.undo_state(self.store.get(detail['run_id']))
        self.assertFalse(state['available'])
        self.assertIn('has changed since the restore', state['reason'])

        after = self.snapshot()
        ok, message, undone = self.engine.undo(detail['run_id'])
        self.assertFalse(ok)
        self.assertIn('has changed since the restore', message)
        self.assertEqual(self.snapshot(), after)
        self.assertEqual(self.event(undone['run_id'], 'guard.undo')['outcome'], 'failed')

    def test_not_offered_once_the_library_file_is_gone(self):
        _row, old, _new, _before, detail = self.restored()
        os.remove(os.path.join(self.season_dir, old))
        state = self.engine.undo_state(self.store.get(detail['run_id']))
        self.assertFalse(state['available'])
        self.assertIn('no longer in the library', state['reason'])

    def test_not_offered_once_the_swapped_out_version_is_deleted(self):
        _row, _old, _new, _before, detail = self.restored()
        self.engine.delete(capture_ids=detail['swapped_into'], include_pinned=True)
        state = self.engine.undo_state(self.store.get(detail['run_id']))
        self.assertFalse(state['available'])
        self.assertIn('no longer in Backups', state['reason'])
        self.assertFalse(self.engine.undo(detail['run_id'])[0])

    def test_not_offered_when_a_new_file_took_the_old_name(self):
        _row, _old, new, _before, detail = self.restored()
        self.lib(new, text='a later sync brought it again')
        state = self.engine.undo_state(self.store.get(detail['run_id']))
        self.assertFalse(state['available'])
        self.assertIn('new file', state['reason'])

    def test_only_a_restore_can_be_undone(self):
        row = self.keep_version(1)
        run = self.store.get(row['run_id'])
        self.assertFalse(self.engine.undo_state(run)['available'])
        self.assertFalse(self.engine.undo('no-such-run')[0])

    def test_a_watched_file_refuses_an_undo(self):
        _row, old, _new, _before, detail = self.restored()
        after = self.snapshot()
        self.guard.watched.add(os.path.join(self.season_dir, old))
        ok, _message, undone = self.engine.undo(detail['run_id'])
        self.assertFalse(ok)
        self.assertEqual(undone['playback'], 'watched')
        self.assertEqual(self.snapshot(), after)
        self.assertTrue(self.engine.undo(detail['run_id'], ignore_playback=True)[0])

    def test_a_failed_undo_leaves_the_restore_in_place(self):
        _row, _old, _new, _before, detail = self.restored()
        after = self.snapshot()
        real = file_facts.move_file
        calls = []

        def failing(source, target):
            calls.append(target)
            if len(calls) == 2:
                raise OSError('input/output error')
            return real(source, target)

        with patch.object(file_facts, 'move_file', side_effect=failing):
            ok, message, undone = self.engine.undo(detail['run_id'])
        self.assertFalse(ok)
        self.assertIn('Everything was put back', message)
        self.assertEqual(self.snapshot(), after)
        self.assertTrue(self.engine.undo_state(self.store.get(detail['run_id']))['available'])

    def test_a_rehearsed_undo_moves_nothing(self):
        _row, _old, _new, _before, detail = self.restored()
        after = self.snapshot()
        with patch.dict(os.environ, {'TEST_MODE': '1'}):
            ok, _message, undone = self.engine.undo(detail['run_id'])
        self.assertTrue(ok)
        self.assertEqual(undone['state'], S.REHEARSED)
        self.assertEqual(self.snapshot(), after)
        self.assertTrue(self.engine.undo_state(self.store.get(detail['run_id']))['available'])

    def test_the_run_list_says_whether_undo_is_on_offer(self):
        _row, _old, _new, _before, detail = self.restored()
        listed = self.engine.runs(kinds=[S.RESTORE])
        self.assertEqual(listed['total'], 1)
        self.assertTrue(listed['runs'][0]['undo']['available'])
        full = self.engine.run(detail['run_id'])
        self.assertEqual([s['id'] for s in full['stages']], list(S.STAGE_IDS))
        self.assertTrue(all(s['status'] in S.STAGE_DONE for s in full['stages']))
        self.assertEqual(len(full['items']), 2)
        self.assertTrue(full['undo']['available'])


# ===========================================================================
# A swap and everything that can happen in the middle of it
# ===========================================================================

class Killed(BaseException):
    """DragonCP stopping dead: nothing after this line runs, no `except` sees it."""


class MidSwapCase(RestoreCase):
    def restored(self, number=1, **more):
        row, old, new = self.kept(number, **more)
        ok, message, detail = self.engine.restore([row['capture_id']])
        self.assertTrue(ok, message)
        return row, old, new, detail

    def on_move(self, number, act, after=False):
        """Run `act()` just before (or after) the numbered file move of a swap."""
        real = file_facts.move_file
        calls = []

        def moving(source, target):
            calls.append(target)
            if len(calls) != number:
                return real(source, target)
            if after:
                real(source, target)
                return act()
            act()
            return real(source, target)
        return patch.object(file_facts, 'move_file', side_effect=moving)

    @staticmethod
    def die(*_args, **_kwargs):
        raise Killed()

    def restart(self, settle=True):
        """A new DragonCP over the same folders and database."""
        self.queue = Queue()
        self.coordinator = Coordinator(self.queue)
        self.service = BackupsService(self.config, self.db, self.captures, self.transfers,
                                      coordinator=self.coordinator, settings=self.settings)
        self.engine = BackupEngine(self.store, self.service, self.config,
                                   coordinator=self.coordinator, settings=self.settings,
                                   db_manager=self.db)
        self.engine.playback_guard = self.guard
        if settle:
            self.engine._close_interrupted(self.store.live())

    def fragments(self):
        return [name for root in (self.tv_root, self.backup_root)
                for _folder, _dirs, names in os.walk(root) for name in names
                if name.endswith('.dragoncp-part')]


class DeleteDuringSwapTests(MidSwapCase):
    """A version that is being copied is not anybody's to delete."""

    def held_back(self, capture_id):
        """Try both deletes on a version. Returns their answers."""
        self.age(capture_id, self.days_ago(40))
        return (self.engine.auto_delete(max_age_days=1),
                self.engine.delete(capture_ids=[capture_id], include_pinned=True))

    def assertHeldBack(self, answers, capture_id, words):
        for answer in answers:
            self.assertEqual(answer['deleted'], [])
            self.assertEqual([h['capture_id'] for h in answer['held_back']], [capture_id])
            self.assertIn(words, answer['held_back'][0]['reason'])
            run = self.store.get(answer['run_id'])
            self.assertEqual(run['state'], S.REFUSED_STATE)
            self.assertIn(words, run['outcome_message'])
            self.assertEqual(self.event(answer['run_id'], 'move.left')['outcome'], 'skipped')

    def test_a_version_being_restored_is_not_deleted(self):
        row, old, _new = self.kept()
        answers = []
        with self.on_move(2, lambda: answers.extend(self.held_back(row['capture_id']))):
            ok, message, _detail = self.engine.restore([row['capture_id']])
        self.assertTrue(ok, message)
        self.assertHeldBack(answers, row['capture_id'], 'being restored')
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{old}"])
        self.assertEqual(self.read(os.path.join(self.season_dir, old)), f"old {old}".encode())
        self.assertEveryRunIsClosed()

    def test_a_version_an_undo_is_bringing_back_is_not_deleted(self):
        _row, _old, new, detail = self.restored()
        swapped = detail['swapped_into'][0]
        answers = []
        with self.on_move(2, lambda: answers.extend(self.held_back(swapped))):
            ok, message, _undone = self.engine.undo(detail['run_id'])
        self.assertTrue(ok, message)
        self.assertHeldBack(answers, swapped, 'undo')
        self.assertEqual(self.read(os.path.join(self.season_dir, new)), f"new {new}".encode())

    def test_a_version_being_deleted_cannot_be_restored(self):
        row, _old, new = self.kept()
        real = self.service._remove_capture_files
        said = []

        def removing(record):
            said.append(self.engine.restore([row['capture_id']]))
            return real(record)

        with patch.object(self.service, '_remove_capture_files', side_effect=removing):
            result = self.engine.delete(capture_ids=[row['capture_id']])
        self.assertEqual(result['deleted'], [row['capture_id']])
        self.assertFalse(said[0][0])
        self.assertIn('being deleted', said[0][1])
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{new}"])

    def test_nothing_stays_taken_after_a_swap(self):
        row, _old, _new, detail = self.restored()
        self.assertTrue(self.engine.undo(detail['run_id'])[0])
        self.assertEqual(self.engine._swapping, {})
        self.assertEqual(self.engine.delete(capture_ids=[row['capture_id']])['deleted'],
                         [row['capture_id']])
        self.assertEqual(self.engine._swapping, {})


class RestartDuringSwapTests(MidSwapCase):
    """Whole or nothing also holds when DragonCP is stopped half way."""

    def copied_not_removed(self, number):
        """Between disks: the copy is finished and the original not yet removed."""
        real = file_facts.move_file
        calls = []

        def moving(source, target):
            calls.append(target)
            if len(calls) != number:
                return real(source, target)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(source, target)
            raise Killed()
        return patch.object(file_facts, 'move_file', side_effect=moving)

    def half_copied(self, number):
        """Between disks: part of the file is written under its working name."""
        real = file_facts.move_file
        calls = []

        def moving(source, target):
            calls.append(target)
            if len(calls) != number:
                return real(source, target)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target + file_facts.PART_SUFFIX, 'wb') as handle:
                handle.write(b'half')
            raise Killed()
        return patch.object(file_facts, 'move_file', side_effect=moving)

    def every_point(self):
        """
        Each place a stop can fall, in the order a swap reaches them, and
        whether every file has moved by then.
        """
        for number in (1, 2):
            yield f"before move {number}", False, lambda n=number: self.on_move(n, self.die)
            yield f"half copied, move {number}", False, lambda n=number: self.half_copied(n)
            yield f"copied, move {number}", False, lambda n=number: self.copied_not_removed(n)
            yield f"after move {number}", number == 2, lambda n=number: self.on_move(
                n, self.die, after=True)
        yield 'while the version is filed', False, lambda: patch.object(
            self.engine.sorter, '_write_manifest', side_effect=self.die)
        for step in ('_index_versions', '_version_left', '_version_back', '_refresh_version',
                     '_history', '_verify', '_scan_jellyfin'):
            yield f"at {step}", True, lambda s=step: patch.object(self.engine, s, side_effect=self.die)

    def assertRolledBack(self, before, kind, where):
        run = self.runs(kind)[0]
        self.assertEqual(self.snapshot(), before, where)
        self.assertEqual(self.fragments(), [], where)
        self.assertEqual(run['state'], S.INTERRUPTED, where)
        self.assertRegex(run['outcome_message'],
                         'Everything was put back as it was|No file had moved yet', where)
        self.assertEqual(run['actual_files'], 0, where)
        self.assertEveryRunIsClosed()
        self.assertEqual(self.engine._swapping, {}, where)
        self.assertEqual(self.queue.active_destinations, {}, where)

    def assertFinished(self, kind, where):
        run = self.runs(kind)[0]
        self.assertEqual(run['state'], S.COMPLETED, (where, run))
        self.assertEqual(run['actual_files'], 2, where)
        self.assertEqual(self.fragments(), [], where)
        told = [e for e in self.activity.for_target('backup_run', run['run_id'])
                if e['action'] == f"backup.{kind}"]
        self.assertEqual([e['outcome'] for e in told], ['ok'], where)
        self.assertEqual(self.engine._swapping, {}, where)
        self.assertEqual(self.queue.active_destinations, {}, where)
        self.assertEveryRunIsClosed()
        return run

    def test_a_restore_cut_short_anywhere_is_whole_or_nothing(self):
        """Cut short part-way it goes back; with every file moved it is finished."""
        stopped = 0
        for number, (where, all_moved, stop) in enumerate(self.every_point(), start=1):
            with self.subTest(where):
                row, _old, _new = self.kept(number, pin=True)
                before = self.snapshot()
                try:
                    with stop():
                        self.engine.restore([row['capture_id']])
                    os.remove(os.path.join(self.season_dir, episode(number, '720p')))
                    continue                   # a restore does not pass this point
                except Killed:
                    stopped += 1
                self.restart()
                if not all_moved:
                    self.assertRolledBack(before, S.RESTORE, where)
                    told = self.activity.for_target('backup_run', self.runs(S.RESTORE)[0]['run_id'])
                    self.assertEqual([e['outcome'] for e in told], ['failed'], where)
                    continue
                run = self.assertFinished(S.RESTORE, where)
                self.assertIn(f"{SHOW}/{SEASON}/{episode(number, '720p')}", self.library())
                self.assertIsNone(self.captures.get(row['capture_id']), where)
                # The records are whole: an Undo gives back exactly what was.
                ok, message, _undone = self.engine.undo(run['run_id'])
                self.assertTrue(ok, (where, message))
                self.assertEqual(self.snapshot(), before, where)
        self.assertGreaterEqual(stopped, 13)

    def test_an_undo_cut_short_anywhere_is_whole_or_nothing(self):
        stopped = 0
        for number, (where, all_moved, stop) in enumerate(self.every_point(), start=1):
            with self.subTest(where):
                row, _old, _new = self.kept(number, pin=True)
                never_restored = self.snapshot()
                ok, message, detail = self.engine.restore([row['capture_id']])
                self.assertTrue(ok, message)
                before = self.snapshot()
                try:
                    with stop():
                        self.engine.undo(detail['run_id'])
                    continue                   # an undo does not pass this point
                except Killed:
                    stopped += 1
                self.restart()
                if all_moved:
                    run = self.assertFinished(S.UNDO, where)
                    self.assertEqual(self.snapshot(), never_restored, where)
                    self.assertEqual(self.store.get(detail['run_id'])['options']['undone_by'],
                                     run['run_id'], where)
                    continue
                self.assertRolledBack(before, S.UNDO, where)
                # The restore stands again, and can still be undone.
                state = self.engine.undo_state(self.store.get(detail['run_id']))
                self.assertTrue(state['available'], (where, state))
        self.assertGreaterEqual(stopped, 12)

    def test_a_file_with_the_same_name_goes_back_too(self):
        for number, all_moved in ((1, False), (2, True)):
            row, old, new = self.kept(number)
            os.remove(os.path.join(self.season_dir, new))
            self.lib(old, text='a later download with the same name')
            before = self.snapshot()
            with self.assertRaises(Killed), self.on_move(2, self.die, after=all_moved):
                self.engine.restore([row['capture_id']])
            self.restart()
            if all_moved:
                run = self.assertFinished(S.RESTORE, 'same name')
                self.assertTrue(self.engine.undo(run['run_id'])[0])
                self.assertEqual(self.snapshot(), before)
            else:
                self.assertRolledBack(before, S.RESTORE, 'same name')

    def test_a_file_that_took_the_place_is_never_written_over(self):
        row, old, new = self.kept()
        with self.assertRaises(Killed), self.on_move(2, self.die):
            self.engine.restore([row['capture_id']])
        self.assertEqual(self.library(), [])
        taken = self.lib(new, text='a sync brought this in the meantime')
        self.restart()

        self.assertEqual(self.read(taken), b'a sync brought this in the meantime')
        # The file that could not go back is listed in Backups, and named.
        listed = [r for r in self.captures.recent() if r['capture_id'] != row['capture_id']]
        self.assertEqual(len(listed), 1)
        kept_at = os.path.join(self.version_dir(listed[0]['capture_id']), new)
        self.assertEqual(self.read(kept_at), f"new {new}".encode())
        self.assertEqual(listed[0]['reason'], S.REASON_RESTORE)
        self.assertEqual(self.captures.files(listed[0]['capture_id'])[0]['library_path'],
                         f"{SHOW}/{SEASON}/{new}")
        self.assertIsNotNone(self.captures.get(row['capture_id']))
        run = self.runs(S.RESTORE)[0]
        self.assertNotIn('Everything', run['outcome_message'])
        self.assertIn(kept_at, run['outcome_message'])
        item = next(i for i in self.store.items(run['run_id']) if i['action'] == 'keep')
        self.assertEqual((item['state'], item['to_path']), ('failed', kept_at))
        self.assertIn('Another file has its place', item['reason'])
        self.assertEveryRunIsClosed()

    def test_test_mode_touches_nothing_on_disk(self):
        row, _old, _new = self.kept()
        with self.assertRaises(Killed), self.on_move(2, self.die):
            self.engine.restore([row['capture_id']])
        files = self.snapshot()[:2]
        with patch.dict(os.environ, {'TEST_MODE': '1'}):
            self.restart()
        self.assertEqual(self.snapshot()[:2], files)
        self.assertEqual(self.runs(S.RESTORE)[0]['state'], S.INTERRUPTED)


class QueueRunner(Coordinator):
    """The part of the coordinator that starts what the queue promotes."""

    series_webhook_model = None

    def __init__(self, queue, look):
        super().__init__(queue)
        self.look = look
        self.started = []
        self.any_started = threading.Event()

    def _hook(self, *_args):
        pass

    def start_queued_transfer(self, transfer_id):
        self.started.append((transfer_id, self.look()))
        self.any_started.set()


class TransferTable(_TransferSpy):
    def get_all(self, statuses=None, include_logs=False):
        return [dict(row) for row in self.rows.values()
                if not statuses or row['status'] in statuses]


class QueueAtRestartTests(MidSwapCase):
    """A copy into the folder must not come before the files are put back."""

    def cut_short_with(self, status, dest=None):
        """A restore stopped between its two moves, and a sync of the season."""
        row, _old, _new = self.kept()
        before = self.snapshot()
        with self.assertRaises(Killed), self.on_move(2, self.die):
            self.engine.restore([row['capture_id']])
        self.assertEqual(self.library(), [])
        self.transfers = TransferTable()
        self.transfer('sync1', dest=dest, status=status, queue_reason='path', created_at='2026')
        return row, before

    def start_up(self, while_rolling_back=None):
        """Start as `TransferCoordinator` does: queue rebuilt, engine, then the queue moves."""
        self.queue = Queue()
        self.queue.transfer_model = self.transfers
        self.coordinator = QueueRunner(self.queue, self.library)
        self.queue.set_coordinator(self.coordinator)
        self.queue.force_unregister_stale_transfers(promote=False)
        self.service = BackupsService(self.config, self.db, self.captures, self.transfers,
                                      coordinator=self.coordinator, settings=self.settings)
        self.engine = BackupEngine(self.store, self.service, self.config,
                                   coordinator=self.coordinator, settings=self.settings,
                                   db_manager=self.db)
        self.engine.playback_guard = self.guard
        queue_moved = threading.Event()
        real = self.engine.roll_back_interrupted

        def slow(handle, run):
            queue_moved.wait(20)               # the slowest rollback there is
            return real(handle, run)

        with patch.object(self.engine, 'roll_back_interrupted', side_effect=slow):
            self.engine.start()
            self.queue.promote_waiting()
            self.assertEqual(self.coordinator.started, [])
            queue_moved.set()
            for thread in threading.enumerate():
                if thread.name == 'backup-engine-start':
                    thread.join(60)

    def test_a_queued_sync_waits_until_the_files_are_back(self):
        for dest in (self.season_dir, os.path.dirname(self.season_dir)):
            with self.subTest(dest):
                _row, before = self.cut_short_with('queued', dest)
                self.start_up()
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(self.runs(S.RESTORE)[0]['state'], S.INTERRUPTED)
                self.assertTrue(self.coordinator.any_started.wait(10))
                self.assertEqual(self.coordinator.started,
                                 [('sync1', [f"{SHOW}/{SEASON}/{episode(1, '720p new')}"])])
                self.assertEveryRunIsClosed()
                self.transfers.update('sync1', {'status': 'failed'})
                self.queue.unregister_transfer('sync1', dest)
                os.remove(os.path.join(self.season_dir, episode(1, '720p new')))
                self.engine.delete(capture_ids=[r['capture_id'] for r in self.captures.recent()])

    def test_a_running_copy_leaves_the_restore_open_until_it_has_ended(self):
        row, before = self.cut_short_with('running')
        stopped = self.snapshot()
        self.start_up()
        run = self.runs(S.RESTORE)[0]
        self.assertEqual(run['state'], S.RUNNING_STATE)
        self.assertIn('sync1', run['outcome_message'])
        self.assertEqual(self.snapshot()[:2], stopped[:2])
        # Its versions stay out of reach of a delete while it is open.
        self.assertEqual(self.engine.delete(capture_ids=[row['capture_id']])['deleted'], [])
        self.engine.pickup()
        self.assertEqual(self.runs(S.RESTORE)[0]['state'], S.RUNNING_STATE)
        self.assertEqual(self.events(run['run_id']).count('pickup.interrupted'), 1)
        self.assertEqual(self.events(run['run_id']).count('pickup.put_off'), 1)

        self.transfers.update('sync1', {'status': 'failed'})
        self.queue.unregister_transfer('sync1', self.season_dir)
        self.engine.pickup(scheduled=True)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.runs(S.RESTORE)[0]['state'], S.INTERRUPTED)
        self.assertEqual(self.engine._swapping, {})
        self.assertEqual(self.queue.active_destinations, {})
        self.assertEveryRunIsClosed()


class DiskAwayAtRestartTests(MidSwapCase):
    """A disk that is not mounted proves nothing about a swap."""

    def cut_short(self):
        row, _old, _new = self.kept()
        before = self.snapshot()
        with self.assertRaises(Killed), self.on_move(2, self.die):
            self.engine.restore([row['capture_id']])
        return before

    def assertPutBackOnceMounted(self, root, mount_point):
        before = self.cut_short()
        away = root + '.unmounted'
        os.rename(root, away)
        if mount_point:
            os.makedirs(root)
        self.restart()
        run = self.runs(S.RESTORE)[0]
        self.assertEqual(run['state'], S.RUNNING_STATE)
        self.assertIn('cannot be read', run['outcome_message'])
        self.assertEqual(os.listdir(root) if mount_point else os.path.exists(root),
                         [] if mount_point else False)
        if mount_point:
            os.rmdir(root)
        os.rename(away, root)
        self.engine.pickup()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.runs(S.RESTORE)[0]['state'], S.INTERRUPTED)
        self.assertEqual(self.engine._swapping, {})
        self.assertEveryRunIsClosed()

    def test_the_backups_folder_is_missing(self):
        self.assertPutBackOnceMounted(self.backup_root, False)

    def test_the_backups_folder_is_an_empty_mount_point(self):
        self.assertPutBackOnceMounted(self.backup_root, True)

    def test_the_library_folder_is_missing(self):
        self.assertPutBackOnceMounted(self.tv_root, False)

    def test_the_library_folder_is_an_empty_mount_point(self):
        self.assertPutBackOnceMounted(self.tv_root, True)


class LateRollBackTests(MidSwapCase):
    """Putting files back never leaves two videos for one episode."""

    def videos_of(self, number):
        return [name for name in self.library() if f"S01E{number:02d}" in name]

    def test_a_file_is_not_put_back_beside_an_upgrade_that_came_since(self):
        row, _old, new = self.kept()
        with self.assertRaises(Killed), self.on_move(2, self.die):
            self.engine.restore([row['capture_id']])
        # The Backups disk is away at the start, so the roll-back waits.
        away = self.backup_root + '.unmounted'
        os.rename(self.backup_root, away)
        self.restart()
        self.assertEqual(self.runs(S.RESTORE)[0]['state'], S.RUNNING_STATE)
        os.rename(away, self.backup_root)
        # Before the next try, a sync brings the episode in under another name.
        touch(os.path.join(self.season_dir, episode(1, '2160p upgrade')))
        self.engine.pickup()
        self.assertEqual(self.videos_of(1), [f"{SHOW}/{SEASON}/{episode(1, '2160p upgrade')}"])
        run = self.runs(S.RESTORE)[0]
        self.assertEqual(run['state'], S.INTERRUPTED)
        self.assertNotIn('Everything was put back', run['outcome_message'])
        self.assertIn(new, run['outcome_message'])
        kept = [name for _folder, _dirs, names in os.walk(self.backup_root) for name in names]
        self.assertIn(new, kept, 'the file that could not go back left Backups')
        self.assertEveryRunIsClosed()

    def test_a_file_is_not_put_back_beside_a_restored_one_that_could_not_leave(self):
        first, old1, _new1 = self.kept(1)
        second, _old2, new2 = self.kept(2)
        real = file_facts.move_file
        calls = []

        def moving(source, target):
            calls.append(target)
            if len(calls) == 4:
                raise OSError(28, 'No space left on device')
            if len(calls) > 4 and os.path.basename(source) == old1:
                raise OSError(28, 'No space left on device')     # it cannot leave again
            return real(source, target)

        with patch.object(file_facts, 'move_file', side_effect=moving):
            ok, message, _detail = self.engine.restore([first['capture_id'],
                                                        second['capture_id']])
        self.assertFalse(ok)
        self.assertEqual(self.videos_of(1), [f"{SHOW}/{SEASON}/{old1}"],
                         'two files for one episode')
        self.assertEqual(self.videos_of(2), [f"{SHOW}/{SEASON}/{new2}"])
        self.assertNotIn('Everything was put back', message)
        self.assertEveryRunIsClosed()

    def test_a_swap_found_finished_is_marked_before_anything_else(self):
        row, old, _new = self.kept()
        with self.assertRaises(Killed), self.on_move(2, self.die, after=True):
            self.engine.restore([row['capture_id']])
        run_id = self.runs(S.RESTORE)[0]['run_id']
        self.assertFalse(self.store.get(run_id)['options'].get('all_moved'))
        with patch.object(BackupEngine, '_version_left',
                          side_effect=sqlite3.OperationalError('database is locked')):
            self.restart()
        self.assertTrue(self.store.get(run_id)['options'].get('all_moved'))
        # A sync upgrades the episode before the records can be written.
        os.remove(os.path.join(self.season_dir, old))
        touch(os.path.join(self.season_dir, episode(1, '2160p upgrade')))
        self.engine.pickup()
        self.assertEqual(self.videos_of(1), [f"{SHOW}/{SEASON}/{episode(1, '2160p upgrade')}"])
        self.assertNotEqual(self.store.get(run_id)['state'], S.INTERRUPTED)
        self.assertEveryRunIsClosed()

    def test_a_short_database_error_at_the_end_does_not_cost_the_undo(self):
        row, old, _new = self.kept()
        failed = []

        def once(*_args):
            if not failed:
                failed.append(1)
                raise sqlite3.OperationalError('database is locked')

        with patch('services.backup_engine.swap.time.sleep'), \
                patch.object(self.engine, '_scan_jellyfin', side_effect=once):
            ok, message, detail = self.engine.restore([row['capture_id']])
        self.assertTrue(ok, message)
        run = self.store.get(detail['run_id'])
        self.assertEqual(run['state'], S.COMPLETED)
        self.assertTrue(self.engine.undo_state(run)['available'])
        self.assertEqual(self.videos_of(1), [f"{SHOW}/{SEASON}/{old}"])
        self.assertEveryRunIsClosed()

    def test_two_cut_short_swaps_in_one_folder_never_let_the_queue_in_between(self):
        first, _old1, new1 = self.kept(1)
        with self.assertRaises(Killed), self.on_move(2, self.die):
            self.engine.restore([first['capture_id']])
        self.restart(settle=False)
        second, _old2, new2 = self.kept(2)
        with self.assertRaises(Killed), self.on_move(2, self.die):
            self.engine.restore([second['capture_id']])
        self.restart(settle=False)
        live = self.store.live()
        held = self.engine._hold_interrupted(live)
        self.assertEqual(len(held), 1, 'a folder has one holder')
        after_each_release = []
        real = self.queue.unregister_transfer

        def watched(hold_id, folder=None):
            real(hold_id, folder)
            after_each_release.append(dict(self.queue.active_destinations))

        with patch.object(self.queue, 'unregister_transfer', side_effect=watched):
            self.engine._close_interrupted(live, held)
        self.assertEqual(after_each_release, [{}], 'the folder was free before both were back')
        self.assertEqual(self.library(), sorted(f"{SHOW}/{SEASON}/{name}"
                                                for name in (new1, new2)))
        self.assertEqual({run['state'] for run in self.runs(S.RESTORE)}, {S.INTERRUPTED})
        self.assertEveryRunIsClosed()


class DatabaseGoneAtTheEndTests(MidSwapCase):
    """The admin was told the files were swapped. Nothing may swap them back."""

    def with_no_database_at_the_end(self, act):
        """Run a swap whose database stops for good once every file has moved."""
        gone = patch.object(self.db, 'get_connection',
                            side_effect=sqlite3.OperationalError('disk is full'))
        with patch('services.backup_engine.swap.time.sleep'), \
                patch.object(self.engine, '_scan_jellyfin', side_effect=lambda *_a: gone.start()):
            try:
                ok, message, _detail = act()
            finally:
                gone.stop()
        self.assertTrue(ok, message)
        self.assertIn('were swapped', message)
        self.assertEqual(self.queue.active_destinations, {})

    def undone(self):
        """A restore, then an undo that could not be closed. The state before both."""
        row, _old, _new = self.kept(pin=True)
        before = self.snapshot()
        _ok, _message, detail = self.engine.restore([row['capture_id']])
        self.with_no_database_at_the_end(lambda: self.engine.undo(detail['run_id']))
        return before

    def test_a_restore_stands_and_can_be_undone(self):
        for number, again in ((1, self.restart), (2, lambda: self.engine.pickup())):
            row, old, _new = self.kept(number, pin=True)
            before = self.snapshot()
            self.with_no_database_at_the_end(lambda: self.engine.restore([row['capture_id']]))
            run_id = self.runs(S.RESTORE)[0]['run_id']
            self.assertEqual(self.store.get(run_id)['state'], S.RUNNING_STATE)
            again()
            self.assertEqual(self.store.get(run_id)['state'], S.COMPLETED)
            self.assertIn(f"{SHOW}/{SEASON}/{old}", self.library())
            self.assertEveryRunIsClosed()
            self.assertTrue(self.engine.undo(run_id)[0])
            self.assertEqual(self.snapshot(), before)

    def test_an_undo_stands(self):
        before = self.undone()
        self.restart()
        self.assertEqual(self.runs(S.UNDO)[0]['state'], S.COMPLETED)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.engine.undo_state(self.runs(S.RESTORE)[0])['available'])
        self.assertEveryRunIsClosed()

    def test_a_run_opened_later_closes_it(self):
        before = self.undone()
        self.engine.check(asked=True)
        self.assertEqual(self.runs(S.UNDO)[0]['state'], S.COMPLETED)
        self.assertEqual(self.snapshot(), before)

    def test_a_later_sync_of_the_episode_is_not_touched(self):
        """Days later the library has moved on. Closing the run changes no file."""
        row, old, _new = self.kept()
        self.with_no_database_at_the_end(lambda: self.engine.restore([row['capture_id']]))
        os.remove(os.path.join(self.season_dir, old))
        self.lib(episode(1, '2160p'), text='a later sync')
        files = self.snapshot()[:2]
        self.restart()
        self.assertEqual(self.snapshot()[:2], files)
        run = self.runs(S.RESTORE)[0]
        self.assertEqual(run['state'], S.COMPLETED)
        self.assertFalse(self.engine.undo_state(run)['available'])
        self.assertEveryRunIsClosed()

    def test_the_file_history_has_the_restore_once(self):
        for number, step in enumerate(('_history', '_verify', '_scan_jellyfin'), start=1):
            with self.subTest(step):
                lines = []

                class History:
                    @staticmethod
                    def restored(path, **facts):
                        lines.append((path, facts['backup_capture_id'], facts['replaced'],
                                      facts['displaced_to']))
                        return len(lines)
                row, old, new = self.kept(number)
                with patch('services.backup_engine.swap.media_files_recorder',
                           return_value=History):
                    with self.assertRaises(Killed), \
                            patch.object(self.engine, step, side_effect=self.die):
                        self.engine.restore([row['capture_id']])
                    self.restart()
                kept = next(i['capture_id'] for i in self.store.items(
                    self.runs(S.RESTORE)[0]['run_id']) if i['action'] == 'keep')
                self.assertEqual(lines, [(os.path.join(self.season_dir, old), row['capture_id'],
                                          os.path.join(self.season_dir, new), kept)])


class DatabaseTroubleDuringSwapTests(MidSwapCase):
    """The files come first: a database that fails must not strand one."""

    def failing_write(self, number):
        """The numbered write of a file line fails, once."""
        real = self.store.update_item
        calls = []

        def writing(item_id, **fields):
            calls.append(item_id)
            if len(calls) == number:
                raise sqlite3.OperationalError('database is locked')
            return real(item_id, **fields)
        return patch.object(self.store, 'update_item', side_effect=writing)

    def test_a_failed_write_puts_a_restore_back(self):
        for number in (1, 2):
            with self.subTest(number):
                row, _old, _new = self.kept(number)
                before = self.snapshot()
                with self.failing_write(number):
                    ok, message, detail = self.engine.restore([row['capture_id']])
                self.assertFalse(ok)
                self.assertEqual(self.snapshot(), before)
                self.assertIn('Everything was put back', message)
                self.assertEqual(detail['state'], S.FAILED_STATE)
                self.assertEqual(self.store.get(detail['run_id'])['actual_files'], 0)
        self.assertEveryRunIsClosed()

    def test_a_failed_first_read_claims_no_swap(self):
        row, _old, _new = self.kept()
        before = self.snapshot()
        real_swap, real_get = self.engine._swap_in, self.store.get

        def swap_in(*args):
            reads = []

            def get(run_id):
                reads.append(run_id)
                if len(reads) == 1:
                    raise sqlite3.OperationalError('database is locked')
                return real_get(run_id)
            with patch.object(self.store, 'get', side_effect=get):
                return real_swap(*args)

        with patch.object(self.engine, '_swap_in', side_effect=swap_in):
            ok, message, detail = self.engine.restore([row['capture_id']])
        self.assertFalse(ok)
        self.assertIn('did not happen', message)
        self.assertNotIn('were swapped', message)
        self.assertEqual(detail['state'], S.FAILED_STATE)
        self.assertEqual(self.snapshot(), before)
        self.assertEveryRunIsClosed()

    def test_a_failed_write_puts_an_undo_back(self):
        for number in (1, 2):
            with self.subTest(number):
                _row, _old, _new, detail = self.restored(number)
                before = self.snapshot()
                with self.failing_write(number):
                    ok, message, _undone = self.engine.undo(detail['run_id'])
                self.assertFalse(ok)
                self.assertEqual(self.snapshot(), before)
                self.assertIn('Everything was put back', message)
        self.assertEveryRunIsClosed()

    def test_a_database_that_stays_down_does_not_stop_the_rollback(self):
        row, _old, _new = self.kept()
        before = self.snapshot()
        gone = patch.object(self.db, 'get_connection',
                            side_effect=sqlite3.OperationalError('disk I/O error'))
        self.addCleanup(patch.stopall)
        with patch('services.backup_engine.swap.time.sleep'), \
                self.on_move(2, gone.start, after=False):
            ok, message, _detail = self.engine.restore([row['capture_id']])
            gone.stop()
        self.assertFalse(ok)
        self.assertIn('Everything was put back', message)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.queue.active_destinations, {})
        # Nothing could be written, so the next start closes the run.
        self.assertEqual(self.runs(S.RESTORE)[0]['state'], S.RUNNING_STATE)
        self.restart()
        self.assertEqual(self.snapshot(), before)
        self.assertEveryRunIsClosed()

    def test_the_message_says_what_the_disk_shows(self):
        """A file that cannot go back is named, with the place it is at."""
        row, _old, new = self.kept()
        real = file_facts.move_file

        def moving(source, target):
            if os.path.normpath(target).startswith(os.path.normpath(self.tv_root)):
                raise OSError('read-only file system')
            return real(source, target)

        with patch.object(file_facts, 'move_file', side_effect=moving):
            ok, message, detail = self.engine.restore([row['capture_id']])
        self.assertFalse(ok)
        self.assertNotIn('Everything was put back', message)
        stuck = [r for r in self.captures.recent() if r['capture_id'] != row['capture_id']]
        self.assertEqual(len(stuck), 1)
        self.assertIn(os.path.join(self.version_dir(stuck[0]['capture_id']), new), message)
        self.assertEqual(self.store.get(detail['run_id'])['failed_files'], 2)

    def test_a_swap_that_cannot_be_written_down_is_still_closed(self):
        row, old, _new = self.kept()
        with patch.object(self.engine, '_verify',
                          side_effect=sqlite3.OperationalError('database is locked')):
            ok, message, detail = self.engine.restore([row['capture_id']])
        self.assertTrue(ok)
        self.assertIn('not everything could be written', message)
        self.assertEqual(detail['state'], S.PARTIAL)
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{old}"])
        self.assertEqual(self.queue.active_destinations, {})
        self.assertEveryRunIsClosed()


class FolderLockTests(MidSwapCase):
    def kept_info_file(self):
        """A series info file kept in Backups. Returns its version."""
        path = touch(os.path.join(self.tv_root, SHOW, 'tvshow.nfo'), text='about the show')
        return self.engine.displace([path], S.FILE_DELETE, label=SHOW)['versions'][0]

    def test_a_show_file_and_an_episode_go_back_together(self):
        """The show's folder holds the season's: the run must not block itself."""
        info = self.kept_info_file()
        row, old, _new = self.kept()
        ok, message, _detail = self.engine.restore([info, row['capture_id']])
        self.assertTrue(ok, message)
        self.assertEqual(self.library(), sorted([f"{SHOW}/{SEASON}/{old}",
                                                 f"{SHOW}/tvshow.nfo"]))
        self.assertEqual([folder for _id, folder in self.queue.held],
                         [os.path.dirname(self.season_dir)])
        self.assertEqual(self.queue.active_destinations, {})

    def test_a_movie_with_a_subtitle_folder_goes_back_whole(self):
        folder = os.path.join(self.movie_root, FILM)
        video = touch(os.path.join(folder, f"{FILM}.mkv"), text='film')
        subtitle = touch(os.path.join(folder, 'Subs', f"{FILM}.en.srt"), text='words')
        version = self.engine.displace([video, subtitle], S.FILE_DELETE,
                                       label=FILM)['versions'][0]
        ok, message, _detail = self.engine.restore([version])
        self.assertTrue(ok, message)
        self.assertEqual((self.read(video), self.read(subtitle)), (b'film', b'words'))

    def test_a_real_transfer_still_blocks_and_is_blocked(self):
        info = self.kept_info_file()
        row, _old, _new = self.kept()
        before = self.snapshot()
        # A copy into another season of the show collides with the show's folder.
        other = os.path.join(os.path.dirname(self.season_dir), 'Season 02')
        self.queue.busy[other] = 'transfer_9'
        ok, message, _detail = self.engine.restore([info, row['capture_id']])
        self.assertFalse(ok)
        self.assertIn('transfer_9', message)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.queue.active_destinations, {other: 'transfer_9'})
        del self.queue.busy[other]
        # And while the swap runs, no sync can start in the season under it.
        seen = []
        with self.on_move(1, lambda: seen.append(
                self.queue.check_duplicate_destination(self.season_dir, 'transfer_10')[0])):
            self.assertTrue(self.engine.restore([info, row['capture_id']])[0])
        self.assertEqual(seen, [True])


class SecondPlanTests(MidSwapCase):
    """What was planned before the folder was locked is not what is there after."""

    def just_before_the_lock(self, act):
        real = self.engine._hold
        done = []

        def holding(handle, folders):
            if not done:
                done.append(True)
                act()
            return real(handle, folders)
        return patch.object(self.engine, '_hold', side_effect=holding)

    def test_two_restores_of_one_episode_leave_one_video(self):
        first = self.keep_version(1, 'b')
        second = self.keep_version(1, 'c')
        self.lib(episode(1, 'a'), text='in the library')
        with self.just_before_the_lock(
                lambda: self.assertTrue(self.engine.restore([first['capture_id']])[0])):
            ok, message, detail = self.engine.restore([second['capture_id']])
        self.assertTrue(ok, message)
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{episode(1, 'c')}"])
        self.assertEqual(sorted(os.path.basename(path) for path in self.tree()),
                         [episode(1, 'a'), episode(1, 'b')])
        # The run lists the file it really swapped out, and only that.
        items = self.store.items(detail['run_id'])
        self.assertEqual([os.path.basename(i['from_path']) for i in items],
                         [episode(1, 'b'), episode(1, 'c')])
        self.assertEqual({i['state'] for i in items}, {ITEM_DONE})
        self.assertTrue(detail['undo']['available'])
        self.assertEveryRunIsClosed()

    def test_a_version_that_left_before_the_lock_is_refused(self):
        row, _old, _new = self.kept()
        with self.just_before_the_lock(
                lambda: shutil.rmtree(self.version_dir(row['capture_id']))):
            before = self.library()
            ok, message, detail = self.engine.restore([row['capture_id']])
        self.assertFalse(ok)
        self.assertIn('missing from Backups', message)
        self.assertEqual((detail['state'], self.library()), (S.REFUSED_STATE, before))
        self.assertEqual(self.queue.active_destinations, {})

    def test_an_undo_is_asked_again_under_the_lock(self):
        other = self.keep_version(1, 'other')
        _row, _old, _new, detail = self.restored()
        with self.just_before_the_lock(
                lambda: self.assertTrue(self.engine.restore([other['capture_id']])[0])):
            ok, message, undone = self.engine.undo(detail['run_id'])
        self.assertFalse(ok)
        self.assertIn('no longer in the library', message)
        self.assertEqual(undone['state'], S.REFUSED_STATE)
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{episode(1, 'other')}"])
        self.assertEveryRunIsClosed()


class DoubleEpisodeTests(MidSwapCase):
    """One file can hold two episodes, and it counts for both of them."""

    DOUBLE = f"{SHOW} - S01E01E02 - Double.mkv"

    def keep(self, name):
        path = self.lib(name, text=f"kept {name}")
        return self.engine.displace([path], S.FILE_DELETE, label=SHOW)['versions'][0]

    def test_a_double_takes_the_place_of_both_singles(self):
        version = self.keep(self.DOUBLE)
        for number in (1, 2, 3):
            self.lib(episode(number, 'single'), text=f"single {number}")
        self.lib(episode(2, 'single', 'en.srt'), text='words')
        before = self.snapshot()

        plan = self.engine.plan_restore([version])
        self.assertEqual([d['name'] for d in plan['displaced']],
                         [episode(1, 'single'), episode(2, 'single'),
                          episode(2, 'single', 'en.srt')])
        self.assertEqual(len(plan['warnings']), 1)
        self.assertIn('S01E01 and S01E02', plan['warnings'][0])
        self.assertIn('2 files', plan['warnings'][0])

        ok, message, detail = self.engine.restore([version])
        self.assertTrue(ok, message)
        self.assertEqual(self.library(), sorted([f"{SHOW}/{SEASON}/{self.DOUBLE}",
                                                 f"{SHOW}/{SEASON}/{episode(3, 'single')}"]))
        self.assertIn('S01E02', self.event(detail['run_id'], 'identify.episodes')['message'])
        self.assertTrue(self.engine.undo(detail['run_id'])[0])
        self.assertEqual(self.snapshot(), before)

    def test_a_single_over_a_double_says_which_episode_leaves(self):
        version = self.keep(episode(1, 'single'))
        self.lib(self.DOUBLE, text='both')
        plan = self.engine.plan_restore([version])
        self.assertEqual([d['name'] for d in plan['displaced']], [self.DOUBLE])
        self.assertEqual(len(plan['warnings']), 1)
        self.assertIn('S01E02 is no longer in the library', plan['warnings'][0])

    def test_the_second_single_also_takes_the_place_of_the_double(self):
        version = self.keep(episode(2, 'single'))
        self.lib(self.DOUBLE, text='both')
        ok, message, _detail = self.engine.restore([version])
        self.assertTrue(ok, message)
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{episode(2, 'single')}"])

    def test_both_singles_over_a_double_lose_nothing_and_warn_of_nothing(self):
        versions = [self.keep(episode(1, 'single')), self.keep(episode(2, 'single'))]
        self.lib(self.DOUBLE, text='both')
        before = self.snapshot()
        self.assertEqual(self.engine.plan_restore(versions)['warnings'], [])
        ok, message, detail = self.engine.restore(versions)
        self.assertTrue(ok, message)
        self.assertEqual(self.library(), sorted(
            f"{SHOW}/{SEASON}/{episode(n, 'single')}" for n in (1, 2)))
        self.assertTrue(self.engine.undo(detail['run_id'])[0])
        self.assertEqual(self.snapshot(), before)

    def test_a_double_and_its_second_half_cannot_both_go_back(self):
        versions = [self.keep(self.DOUBLE), self.keep(episode(2, 'single'))]
        plan = self.engine.plan_restore(versions)
        self.assertIn('S01E02', plan['blocked'])
        self.assertIn('pick one', plan['blocked'])

    def test_a_number_that_starts_a_title_is_not_an_episode(self):
        """"S01E01 - 12 Examples" is episode 1. Episode 12 is not its business."""
        numbered = f"{SHOW} - S01E01 - 12 Examples.mkv"
        version = self.keep(numbered)
        twelve = self.lib(episode(12, 'single'), text='twelve')
        self.assertEqual(self.engine.plan_restore([version])['displaced'], [])
        self.assertTrue(self.engine.restore([version])[0])
        self.assertEqual(self.read(twelve), b'twelve')
        other = self.keep(episode(12, 'older'))
        self.assertEqual([d['name'] for d in self.engine.plan_restore([other])['displaced']],
                         [episode(12, 'single')])
        self.keep(numbered)
        self.assertEqual(self.engine.versions_for('shows', SHOW)['episodes']['S01E12']
                         ['versions'], 1)

    def test_every_way_sonarr_names_several_episodes(self):
        for name, held in (
                ('S01E01-02-03', (1, 2, 3)), ('S01E01.S01E02', (1, 2)),
                ('S01E01 S01E02', (1, 2)), ('S01E01E02E03', (1, 2, 3)),
                ('S01E01-E02-E03', (1, 2, 3)), ('S01E01-03', (1, 2, 3)),
                ('S01E01-E03', (1, 2, 3)), ('S01E01-S01E03', (1, 2, 3)),
                ('S01E100-101', (100, 101)), ('S01E100-E101', (100, 101)),
                # One episode: a title that starts with a number, the absolute
                # number of an anime, and numbers that are no last episode.
                ('S01E01 - 12 Examples', (1,)), ('S01E11 - 011 - Title', (11,)),
                ('S01E05-03', (5,)), ('S01E05-05', (5,)), ('S01E01-22', (1,)),
                ('S01E01-1080p', (1,)), ('S01E01-2024', (1,)), ('S01E01', (1,))):
            with self.subTest(name):
                self.assertEqual({(key.season, key.episode) for key in
                                  episodes_in_name(f"{SHOW} - {name}.mkv", 1)},
                                 {(1, number) for number in held})

    def test_a_range_takes_the_place_of_the_episode_in_its_middle(self):
        version = self.keep(f"{SHOW} - S01E01-E03 - Triple.mkv")
        for number in (1, 2, 3, 4):
            self.lib(episode(number, 'single'))
        self.assertEqual([d['name'] for d in self.engine.plan_restore([version])['displaced']],
                         [episode(number, 'single') for number in (1, 2, 3)])

    def test_each_episode_page_shows_its_own_library_file(self):
        version = self.keep(self.DOUBLE)
        for number in (1, 2):
            self.lib(episode(number, 'single'))
        keys = {key[-6:]: key for key in self.captures.slot_keys_for(version)}
        self.assertEqual(sorted(keys), ['S01E01', 'S01E02'])
        for number in (1, 2):
            page = self.service.slot(keys[f"S01E0{number}"])
            self.assertEqual(page['current']['name'], episode(number, 'single'))
            self.assertTrue(page['display'].endswith(f"S01E0{number}"), page['display'])

    def test_explore_lists_a_double_under_both_episodes(self):
        version = self.keep(self.DOUBLE)
        self.keep(episode(2, 'single'))
        listing = self.engine.versions_for('shows', SHOW)
        self.assertEqual(listing['total'], 2)
        self.assertEqual({key: entry['versions'] for key, entry in listing['episodes'].items()},
                         {'S01E01': 1, 'S01E02': 2})
        for key, entry in listing['episodes'].items():
            self.assertTrue(entry['slot_key'].endswith(key))
            self.assertEqual(f"S01E{entry['episode']:02d}", key)
        listed = next(v for v in listing['versions'] if v['capture_id'] == version)
        self.assertEqual((listed['where'], listed['wheres']), ('S01E01', ['S01E01', 'S01E02']))


class RestoredSlotsTests(MidSwapCase):
    def test_a_listed_restore_names_the_episodes_it_put_back(self):
        row, _old, _new, _detail = self.restored(2)
        listed = self.engine.runs(kinds=[S.RESTORE])['runs'][0]
        self.assertNotIn('consumed', listed['options'])
        self.assertEqual(listed['restored'], [
            {'capture_id': row['capture_id'], 'slot_keys': [row['slot_key']],
             'wheres': ['S01E02']}])
        self.assertNotIn('restored', self.engine.runs(kinds=[S.SYNC])['runs'][0])


class HalfCopyTests(MidSwapCase):
    def test_a_half_copied_file_is_not_a_kept_file(self):
        row = self.keep_version(1)
        folder = self.version_dir(row['capture_id'])
        touch(os.path.join(folder, episode(1, 'x') + '.dragoncp-part'))
        self.engine.rebuild_index()
        self.assertEqual([f['relative_path'] for f in self.captures.files(row['capture_id'])],
                         [episode(1, 'old')])

    def test_a_folder_with_only_a_half_copy_is_not_a_version(self):
        row = self.keep_version(1)
        slot = os.path.dirname(self.version_dir(row['capture_id']))
        touch(os.path.join(slot, '20991231T000000.000Z__restore',
                           episode(1, 'x') + '.dragoncp-part'))
        self.assertEqual(self.engine.rebuild_index()['indexed'], 1)
        self.assertEqual([r['capture_id'] for r in self.captures.recent()], [row['capture_id']])

    def test_a_half_copy_in_a_tray_is_not_a_leftover(self):
        self.transfer('t1', status='completed')
        touch(os.path.join(self.engine.tray('t1'), episode(1, 'x') + '.dragoncp-part'))
        self.assertEqual(self.engine.pickup()['trays'], 0)
        self.assertEqual(self.captures.recent(), [])


class PinDuringRestoreTests(MidSwapCase):
    def partly_restored(self, **more):
        """Only the video goes back; its subtitle stays kept."""
        self.lib(episode(1, '720p'), text='old video')
        result, _said = self.upgrade('t1', episode(1, '720p'), episode(1, '1080p'),
                                     sidecars=[episode(1, '720p', 'en.srt')])
        capture_id = self.kept_ids(result['run_id'])[0]
        if more.get('pin'):
            self.engine.set_pinned(capture_id, True)
        ok, message, detail = self.engine.restore([capture_id], files=[episode(1, '720p')])
        self.assertTrue(ok, message)
        return capture_id, detail['run_id']

    def test_a_pin_set_after_a_partial_restore_survives_its_undo(self):
        for pinned_before in (False, True):
            capture_id, run_id = self.partly_restored(pin=pinned_before)
            self.engine.set_pinned(capture_id, not pinned_before)
            ok, message, _undone = self.engine.undo(run_id)
            self.assertTrue(ok, message)
            self.assertEqual(len(self.captures.files(capture_id)), 2)
            self.assertEqual(self.captures.get(capture_id)['pinned'], int(not pinned_before))
            self.assertEqual(self.manifest(capture_id)['pinned'], int(not pinned_before))
            self.engine.delete(capture_ids=[capture_id], include_pinned=True)
            os.remove(os.path.join(self.season_dir, episode(1, '1080p')))


    def test_a_pin_set_while_the_whole_version_moves_survives_the_undo(self):
        for number, cut_short in ((1, False), (2, True)):
            for pinned_before in (False, True):
                with self.subTest(cut_short=cut_short, pinned_before=pinned_before):
                    row, old, new = self.kept(number, pin=pinned_before)
                    capture_id = row['capture_id']
                    pin = self.on_move(2, lambda: self.engine.set_pinned(
                        capture_id, not pinned_before))
                    if cut_short:
                        with self.assertRaises(Killed), pin, \
                                patch.object(self.engine, '_version_left', side_effect=self.die):
                            self.engine.restore([capture_id])
                        self.restart()
                    else:
                        with pin:
                            self.assertTrue(self.engine.restore([capture_id])[0])
                    self.assertIsNone(self.captures.get(capture_id))
                    ok, message, _undone = self.engine.undo(self.runs(S.RESTORE)[0]['run_id'])
                    self.assertTrue(ok, message)
                    self.assertEqual(self.captures.get(capture_id)['pinned'],
                                     int(not pinned_before))
                    self.assertEqual(self.manifest(capture_id)['pinned'], int(not pinned_before))
                    self.engine.delete(capture_ids=[capture_id], include_pinned=True)
                    os.remove(os.path.join(self.season_dir, new))


# ===========================================================================
# Deleting kept versions by hand
# ===========================================================================

class DeleteTests(EngineCase):
    def test_a_version_and_its_files_go_together(self):
        row = self.keep_version(1)
        result = self.engine.delete(capture_ids=[row['capture_id']])
        self.assertEqual(result['deleted'], [row['capture_id']])
        self.assertEqual(result['reclaimed'], row['total_size'])
        self.assertEqual(result['deleted_items'][0]['capture_id'], row['capture_id'])
        self.assertIn(SHOW, result['deleted_items'][0]['display'])
        self.assertEqual(self.tree(), [])
        self.assertFalse(os.path.exists(os.path.join(self.backup_root, 'shows')))
        self.assertIsNone(self.captures.get(row['capture_id']))
        run = self.store.get(result['run_id'])
        self.assertEqual((run['kind'], run['state']), (S.MANUAL_DELETE, S.COMPLETED))
        self.assertEveryRunIsClosed()

    def test_a_pinned_version_is_held_back_and_counted(self):
        pinned = self.keep_version(1, 'a', pin=True)
        plain = self.keep_version(1, 'b')
        result = self.engine.delete(capture_ids=[pinned['capture_id'], plain['capture_id']])
        self.assertEqual(result['deleted'], [plain['capture_id']])
        self.assertEqual(result['skipped_pinned'], 1)
        self.assertIsNotNone(self.captures.get(pinned['capture_id']))

        result = self.engine.delete(capture_ids=[pinned['capture_id']], include_pinned=True)
        self.assertEqual(result['deleted'], [pinned['capture_id']])

    def test_a_delete_names_its_versions_and_never_counts_them_itself(self):
        """Clearing an episode down to its newest N is `keep_newest`, not this."""
        with self.assertRaises(TypeError):
            self.engine.delete(slot_keys=['shows|example|S01E01'], keep_newest=1)

    def test_unidentified_files_are_deleted_by_id_like_any_version(self):
        """There is no "clear everything unidentified": it took what no screen showed."""
        kept = self.keep_version(1)
        for name in ('t8', 't9'):
            touch(os.path.join(self.engine.tray(name), f'{name}.bin'))
            self.transfer(name, dest=os.path.join(self.tmp.name, 'unknown-root'))
            self.engine.settle_transfer(name, 'completed')
        first, second = sorted(row['capture_id'] for row in self.captures.by_kind('unsorted'))

        with self.assertRaises(TypeError):
            self.engine.delete(unidentified=True)
        self.assertEqual(len(self.captures.by_kind('unsorted')), 2)

        state = self.engine.link_of(self.captures.get(first))['state']
        result = self.engine.delete(capture_ids=[first], seen_links={first: state})
        self.assertEqual(result['deleted'], [first])
        self.assertEqual([row['capture_id'] for row in self.captures.by_kind('unsorted')],
                         [second])
        self.assertIsNotNone(self.captures.get(kept['capture_id']))

    def test_choosing_nothing_deletes_nothing_and_opens_no_run(self):
        self.keep_version(1)
        result = self.engine.delete(capture_ids=['20240101T000000.000Z__gone'])
        self.assertEqual(result['deleted'], [])
        self.assertIsNone(result['run_id'])
        self.assertEqual(self.runs(S.MANUAL_DELETE), [])
        self.assertEqual(self.engine.delete()['deleted'], [])

    def test_files_already_gone_are_not_counted_as_space_freed(self):
        import shutil
        row = self.keep_version(1)
        shutil.rmtree(self.version_dir(row['capture_id']))
        result = self.engine.delete(capture_ids=[row['capture_id']])
        self.assertEqual(result['deleted'], [row['capture_id']])
        self.assertEqual(result['reclaimed'], 0)

    def test_test_mode_only_rehearses_a_delete(self):
        row = self.keep_version(1)
        before = self.snapshot()
        with patch.dict(os.environ, {'TEST_MODE': '1'}):
            result = self.engine.delete(capture_ids=[row['capture_id']])
        self.assertTrue(result['rehearsed'])
        self.assertEqual(result['deleted'], [])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.store.get(result['run_id'])['state'], S.REHEARSED)


# ===========================================================================
# Auto-delete
# ===========================================================================

class AutoDeleteTests(EngineCase):
    def versions(self, *ages, number=1):
        return [self.keep_version(number, f"v{index}", when=self.days_ago(days))
                for index, days in enumerate(ages)]

    def left(self):
        return {row['capture_id'] for row in self.captures.recent(limit=1000)}

    def test_the_rule_out_of_the_box_is_the_one_it_always_was(self):
        rule = self.engine.auto_delete_rule()
        self.assertEqual((rule['enabled'], rule['keep'], rule['grace_hours'], rule['daily']),
                         (True, 2, 168, False))
        for name in ('keep_movies', 'keep_shows', 'keep_anime', 'max_age_days',
                     'extras_days', 'unidentified_days', 'max_gb'):
            self.assertEqual(rule[name], 0, name)
        self.assertTrue(rule['in_words'])

    def test_it_keeps_the_two_newest_of_each_episode(self):
        rows = self.versions(10, 9, 8, 7)
        other = self.versions(10, number=2)
        result = self.engine.auto_delete()

        self.assertTrue(result['ran'])
        self.assertEqual(sorted(result['deleted']),
                         sorted([rows[0]['capture_id'], rows[1]['capture_id']]))
        self.assertEqual(self.left(), {rows[2]['capture_id'], rows[3]['capture_id'],
                                       other[0]['capture_id']})
        self.assertEqual(result['reclaimed'], rows[0]['total_size'] + rows[1]['total_size'])
        run = self.store.get(result['run_id'])
        self.assertEqual((run['kind'], run['state']), (S.AUTO_DELETE, S.COMPLETED))
        self.assertEqual(run['requested_by_kind'], 'automated')
        removed = [e for e in self.store.events(result['run_id']) if e['event'] == 'move.removed']
        self.assertEqual({e['data']['rule'] for e in removed}, {'keep'})
        self.assertEveryRunIsClosed()

    def test_a_young_version_is_protected_by_the_grace_period(self):
        rows = self.versions(10, 9, 8)
        self.age(rows[0]['capture_id'], self.days_ago(0.5))     # 12 hours old
        result = self.engine.auto_delete()
        # Ranked by age it is now the newest, so the 10-day-old is not it; and
        # the one that fell out of the newest two is older than a day.
        self.assertEqual(result['deleted'], [rows[1]['capture_id']])

        rows = self.versions(0.1, 0.2, 0.3, number=3)
        self.assertEqual(self.engine.auto_delete()['deleted'], [])
        self.assertEqual(len([r for r in self.left() if r in {x['capture_id'] for x in rows}]), 3)

        recent = self.versions(4, 3, 2, 1, number=4)
        self.assertEqual(self.engine.auto_delete()['deleted'], [])
        self.assertEqual(
            len([r for r in self.left() if r in {x['capture_id'] for x in recent}]), 4
        )

    def test_a_pinned_version_is_never_removed(self):
        rows = self.versions(10, 9, 8)
        self.engine.set_pinned(rows[0]['capture_id'], True)
        result = self.engine.auto_delete()
        self.assertEqual(result['deleted'], [])
        self.assertIn(rows[0]['capture_id'], self.left())

    def test_the_only_version_of_an_episode_is_never_removed(self):
        rows = self.versions(400)
        self.assertEqual(self.engine.auto_delete()['deleted'], [])
        self.assertEqual(self.left(), {rows[0]['capture_id']})

    def test_a_version_an_undo_still_needs_is_protected(self):
        first = self.keep_version(1, 'a', keep_new=True)
        os.rename(os.path.join(self.season_dir, episode(1, 'a new')),
                  os.path.join(self.season_dir, 'current.S01E01.mkv'))
        second = self.keep_version(1, 'b', when=self.days_ago(10))
        third = self.keep_version(1, 'c', when=self.days_ago(9))
        ok, message, detail = self.engine.restore([first['capture_id']])
        self.assertTrue(ok, message)
        swapped = detail['swapped_into'][0]
        self.age(swapped, self.days_ago(30))

        # Keep 1: the swapped-out file is the oldest of three, but an Undo
        # that is still on offer needs it.
        preview = self.engine.auto_delete_preview(keep=1)
        self.assertEqual([c['capture_id'] for c in preview['candidates']],
                         [second['capture_id']])
        result = self.engine.auto_delete(keep=1)
        self.assertEqual(result['deleted'], [second['capture_id']])
        self.assertIn(swapped, self.left())
        self.assertIn(third['capture_id'], self.left())

        # Once the Undo is used up, it is a version like any other.
        self.assertTrue(self.engine.undo(detail['run_id'])[0])

    def test_a_library_can_keep_a_different_number(self):
        rows = self.versions(10, 9)
        self.assertEqual(self.engine.auto_delete()['deleted'], [])
        result = self.engine.auto_delete(keep_shows=1)
        self.assertEqual(result['deleted'], [rows[0]['capture_id']])
        # A number for another library changes nothing here.
        rows = self.versions(10, 9, number=2)
        self.assertEqual(self.engine.auto_delete(keep_movies=1)['deleted'], [])

    def test_a_maximum_age_removes_even_the_last_version(self):
        old = self.versions(40)[0]
        young = self.versions(20, number=2)[0]
        result = self.engine.auto_delete(max_age_days=30)
        self.assertEqual(result['deleted'], [old['capture_id']])
        self.assertIn(young['capture_id'], self.left())
        event = [e for e in self.store.events(result['run_id']) if e['event'] == 'move.removed']
        self.assertEqual(event[0]['data']['rule'], 'max_age')

    def extras(self, days):
        poster = touch(os.path.join(self.tv_root, SHOW, f"poster-{days}.jpg"))
        result = self.engine.displace([poster], S.FILE_DELETE, label=SHOW)
        self.age(result['versions'][0], self.days_ago(days))
        self.assertEqual(self.captures.get(result['versions'][0])['kind'], 'extras')
        return result['versions'][0]

    def unidentified(self, days, name='mystery.bin'):
        touch(os.path.join(self.engine.tray(f"u{days}"), name))
        self.transfer(f"u{days}", dest=os.path.join(self.tmp.name, 'unknown-root'))
        with patch.object(self.engine, 'auto_delete', return_value={'ran': False}):
            result = self.engine.settle_transfer(f"u{days}", 'completed')
        capture_id = self.kept_ids(result['run_id'])[0]
        self.assertEqual(self.captures.get(capture_id)['kind'], 'unsorted')
        self.age(capture_id, self.days_ago(days))
        return capture_id

    def test_artwork_and_info_files_can_have_their_own_age(self):
        episode_version = self.versions(50)[0]
        old, young = self.extras(10), self.extras(2)
        self.assertEqual(self.engine.auto_delete()['deleted'], [])      # off by default
        result = self.engine.auto_delete(extras_days=5)
        self.assertEqual(result['deleted'], [old])
        self.assertEqual(self.left(), {episode_version['capture_id'], young})

    def test_unidentified_files_can_have_their_own_age(self):
        episode_version = self.versions(50)[0]
        old, young = self.unidentified(10), self.unidentified(2)
        self.assertEqual(self.engine.auto_delete()['deleted'], [])
        result = self.engine.auto_delete(unidentified_days=5)
        self.assertEqual(result['deleted'], [old])
        self.assertEqual(self.left(), {episode_version['capture_id'], young})

    def test_a_size_limit_removes_the_oldest_but_never_the_newest_of_a_file(self):
        gigabyte = 1024 ** 3
        rows = self.versions(10, 9)                     # two of episode 1: both within keep
        single = self.versions(30, number=2)[0]         # the only one of episode 2, oldest
        for row in rows + [single]:
            self.weigh(row['capture_id'], 2 * gigabyte)

        preview = self.engine.auto_delete_preview(max_gb=3)
        self.assertEqual([c['capture_id'] for c in preview['candidates']],
                         [rows[0]['capture_id']])
        self.assertEqual(preview['by_rule'], {'storage_cap': {'count': 1,
                                                              'size': 2 * gigabyte}})
        self.assertEqual(len(self.left()), 3)           # a preview deletes nothing

        result = self.engine.auto_delete(max_gb=3)
        # Six GB kept against a limit of three: the oldest that is not the
        # newest of its file goes. The two "newest of a file" stay, over the limit or not.
        self.assertEqual(result['deleted'], [rows[0]['capture_id']])
        self.assertEqual(self.left(), {rows[1]['capture_id'], single['capture_id']})

    def test_switched_off_it_does_nothing_unless_run_by_hand(self):
        rows = self.versions(10, 9, 8)
        self.engine.save_auto_delete(enabled=False)
        result = self.engine.auto_delete()
        self.assertFalse(result['ran'])
        self.assertIn('switched off', result['why'])
        self.assertEqual(len(self.left()), 3)

        result = self.engine.auto_delete(trigger='by an admin', by_hand=True)
        self.assertTrue(result['ran'])
        self.assertEqual(result['deleted'], [rows[0]['capture_id']])

    def test_saving_the_rule_writes_it_to_the_database_and_clamps_it(self):
        rule = self.engine.save_auto_delete(keep=5, grace_hours=2, keep_movies=3,
                                            max_age_days=90, daily=True)
        self.assertEqual((rule['keep'], rule['grace_hours'], rule['keep_movies'],
                          rule['max_age_days'], rule['daily']), (5, 2, 3, 90, True))
        self.assertEqual(self.config.values.get('BACKUP_RETENTION_KEEP'), None)
        self.assertEqual(self.engine.auto_delete_rule()['keep'], 5)
        self.assertEqual(self.engine.save_auto_delete(keep=0)['keep'], 1)
        self.assertEqual(self.engine.save_auto_delete(keep=9999)['keep'], 50)

    def test_without_a_settings_store_saving_is_refused(self):
        self.engine.settings = None
        with self.assertRaises(RuntimeError):
            self.engine.save_auto_delete(keep=3)

    def test_a_sync_that_keeps_something_runs_it_and_says_so(self):
        self.engine.save_auto_delete(keep=1, grace_hours=0)
        first = self.keep_version(1, 'a', sweep=True)
        self.age(first['capture_id'], self.days_ago(3))
        second = self.keep_version(1, 'b', sweep=True)

        self.assertEqual(self.left(), {second['capture_id']})
        sync_run = self.store.get(second['run_id'])
        swept = self.event(sync_run['run_id'], 'finish.auto_delete')
        self.assertEqual(swept['outcome'], 'ok')
        auto = self.store.get(swept['data']['run'])
        self.assertEqual((auto['kind'], auto['parent_run_id']),
                         (S.AUTO_DELETE, sync_run['run_id']))

        entry = self.activity.query(action='backup.retention_apply', limit=5)['entries'][0]
        self.assertEqual(entry['actor_kind'], 'automated')
        self.assertIn(SHOW, entry['summary'])
        self.assertEqual(len(self.coordinator.notification_service.sent), 1)
        self.assertEqual(self.coordinator.notification_service.sent[0]['deleted_count'], 1)

    def test_a_sync_that_removes_nothing_says_nothing(self):
        self.keep_version(1, 'a', sweep=True)
        self.assertEqual(self.runs(S.AUTO_DELETE), [])
        self.assertEqual(self.activity.query(action='backup.retention_apply',
                                             limit=5)['entries'], [])
        self.assertEqual(self.coordinator.notification_service.sent, [])

    def test_a_notifier_that_fails_does_not_fail_the_sync(self):
        self.engine.save_auto_delete(keep=1, grace_hours=0)
        self.coordinator.notification_service.send_backup_retention_notification = \
            lambda payload: (_ for _ in ()).throw(RuntimeError('webhook down'))
        first = self.keep_version(1, 'a', sweep=True)
        self.age(first['capture_id'], self.days_ago(3))
        second = self.keep_version(1, 'b', sweep=True)
        self.assertEqual(self.left(), {second['capture_id']})
        self.assertEqual(self.store.get(second['run_id'])['state'], S.COMPLETED)

    def test_a_double_episode_stays_while_either_episode_still_wants_it(self):
        double = f"{SHOW} - S01E01-E02 - Double.mkv"
        self.lib(double)
        result = self.engine.displace([os.path.join(self.season_dir, double)],
                                      S.FILE_DELETE, label=SHOW)
        double_id = result['versions'][0]
        self.age(double_id, self.days_ago(20))
        for index, days in enumerate((10, 9)):
            self.keep_version(1, f"e1v{index}", when=self.days_ago(days))
        # Episode 1 has two newer versions; episode 2 has only the double.
        self.assertEqual(self.engine.auto_delete()['deleted'], [])
        self.assertIn(double_id, self.left())


class AutoDeleteInTestModeTests(EngineCase):
    def test_it_never_runs_in_test_mode(self):
        rows = [self.keep_version(1, f"v{index}", when=self.days_ago(days))
                for index, days in enumerate((10, 9, 8))]
        with patch.dict(os.environ, {'TEST_MODE': '1'}):
            result = self.engine.auto_delete()
            by_hand = self.engine.auto_delete(by_hand=True)
            preview = self.engine.auto_delete_preview()
        self.assertFalse(result['ran'])
        self.assertIn('test mode', result['why'])
        self.assertFalse(by_hand['ran'])
        self.assertTrue(preview['test_mode'])
        self.assertEqual(preview['candidate_count'], 1)
        self.assertEqual(self.captures.totals()['capture_count'], len(rows))
        self.assertEqual(self.runs(S.AUTO_DELETE), [])


# ===========================================================================
# Pins, the index, and leftovers
# ===========================================================================

class HousekeepingTests(EngineCase):
    def test_a_pin_is_written_into_the_version_itself(self):
        row = self.keep_version(1)
        self.assertEqual(self.engine.set_pinned(row['capture_id'], True), (True, 'Pinned'))
        self.assertEqual(self.captures.get(row['capture_id'])['pinned'], 1)
        self.assertEqual(self.manifest(row['capture_id'])['pinned'], 1)
        self.assertEqual(self.engine.set_pinned(row['capture_id'], False), (True, 'Unpinned'))
        self.assertEqual(self.manifest(row['capture_id'])['pinned'], 0)
        self.assertFalse(self.engine.set_pinned('20240101T000000.000Z__gone', True)[0])

    def test_test_mode_pins_in_the_index_only(self):
        row = self.keep_version(1)
        with patch.dict(os.environ, {'TEST_MODE': '1'}):
            self.engine.set_pinned(row['capture_id'], True)
        self.assertEqual(self.captures.get(row['capture_id'])['pinned'], 1)
        self.assertFalse(self.manifest(row['capture_id']).get('pinned'))

    def test_a_rebuilt_index_keeps_every_fact(self):
        row = self.keep_version(3, when=None)
        self.engine.set_pinned(row['capture_id'], True)
        before = self.captures.get(row['capture_id'])
        files_before = self.captures.files(row['capture_id'])

        self.captures.clear()
        result = self.engine.rebuild_index()

        self.assertEqual((result['indexed'], result['files']), (1, 1))
        after = self.captures.get(row['capture_id'])
        for key in ('library', 'title', 'season_number', 'episode_number', 'kind', 'reason',
                    'origin', 'run_id', 'pinned', 'captured_at', 'capture_path',
                    'source_transfer_id', 'slot_key', 'total_size'):
            self.assertEqual(after[key], before[key], key)
        files_after = self.captures.files(row['capture_id'])
        for key in ('relative_path', 'library_path', 'role', 'season_number',
                    'episode_number', 'file_size'):
            self.assertEqual(files_after[0][key], files_before[0][key], key)
        run = self.store.get(result['run_id'])
        self.assertEqual((run['kind'], run['state']), (S.REBUILD, S.COMPLETED))
        self.assertEveryRunIsClosed()

    def test_a_rebuild_drops_what_is_no_longer_on_disk(self):
        import shutil
        row = self.keep_version(1)
        shutil.rmtree(self.version_dir(row['capture_id']))
        result = self.engine.rebuild_index()
        self.assertEqual(result['indexed'], 0)
        self.assertIsNone(self.captures.get(row['capture_id']))

    # ---- pickup -----------------------------------------------------------

    def orphan(self, transfer_id, name, status='failed', text='left behind'):
        self.transfer(transfer_id, status=status)
        return touch(os.path.join(self.engine.tray(transfer_id), name), text=text)

    def test_a_leftover_whose_place_is_empty_goes_back(self):
        name = episode(1, '720p')
        self.orphan('t1', name)
        result = self.engine.pickup()
        self.assertEqual((result['trays'], result['put_back'], result['filed']), (1, 1, 0))
        self.assertEqual(self.read(os.path.join(self.season_dir, name)), b'left behind')
        self.assertEqual(self.tree(), [])
        self.assertFalse(os.path.exists(self.engine.tray('t1')))
        run = self.store.get(result['run_id'])
        self.assertEqual((run['kind'], run['state']), (S.PICKUP, S.COMPLETED))
        self.assertEveryRunIsClosed()

    def test_a_leftover_whose_place_is_taken_is_kept_as_a_version(self):
        name = episode(1, '1080p')
        self.lib(name, text='the new one')
        self.orphan('t1', name, status='completed', text='the old one')
        result = self.engine.pickup()
        self.assertEqual((result['put_back'], result['filed']), (0, 1))
        self.assertEqual(self.read(os.path.join(self.season_dir, name)), b'the new one')
        capture_id = self.kept_ids(result['run_id'])[0]
        row = self.captures.get(capture_id)
        self.assertEqual((row['origin'], row['episode_number']), (S.PICKUP, 1))
        self.assertEqual(self.read(os.path.join(self.version_dir(capture_id), name)),
                         b'the old one')

    def test_a_copy_still_going_keeps_its_tray(self):
        name = episode(1, '720p')
        for status in ('running', 'paused', 'queued', 'pending'):
            self.orphan(f"t-{status}", name, status=status)
        result = self.engine.pickup()
        self.assertEqual(result['trays'], 0)
        self.assertEqual(self.runs(S.PICKUP), [])
        self.assertEqual(self.library(), [])

    def test_a_tray_nobody_knows_is_left_alone(self):
        stray = touch(os.path.join(self.layout.staging_dir('not_ours'), episode(1, '720p')))
        result = self.engine.pickup()
        self.assertEqual((result['trays'], result['not_ours']), (0, 1))
        self.assertTrue(os.path.isfile(stray))
        self.assertEqual(self.event(result['run_id'], 'pickup.not_ours')['outcome'], 'skipped')

    def test_half_copied_pieces_are_not_leftovers(self):
        self.transfer('t1', status='failed')
        touch(os.path.join(self.engine.tray('t1'), '.rsync-partial', 'half.mkv'))
        self.assertEqual(self.engine.pickup()['trays'], 0)
        self.assertEqual(self.runs(S.PICKUP), [])

    def test_pickup_never_runs_in_test_mode(self):
        name = episode(1, '720p')
        leftover = self.orphan('t1', name)
        with patch.dict(os.environ, {'TEST_MODE': '1'}):
            result = self.engine.pickup()
        self.assertEqual(result['trays'], 0)
        self.assertTrue(os.path.isfile(leftover))
        self.assertEqual(self.runs(), [])

    # ---- a restart --------------------------------------------------------

    def test_a_run_a_restart_cut_short_is_closed_as_interrupted(self):
        handle = self.engine._open(S.RESTORE, 'Example', 'asked')
        handle.stage(S.MOVE, S.RUNNING)
        closed = self.engine._close_interrupted(self.store.live())
        self.assertEqual(closed, 1)
        run = self.store.get(handle.id)
        self.assertEqual(run['state'], S.INTERRUPTED)
        self.assertEqual(self.event(handle.id, 'pickup.interrupted')['outcome'], 'failed')
        self.assertEveryRunIsClosed()

    def test_a_waiting_run_whose_copy_is_still_queued_keeps_waiting(self):
        self.lib(episode(1, '720p'))
        expected = self.engine.expect('x1', self.season_dir, 'tvshows',
                                      [{'rel_path': episode(1, '720p'),
                                        'by': episode(1, '1080p')}], label='x')
        self.transfer('x1', status='queued', explore_files_from='/tmp/plan/files.txt')
        self.assertEqual(self.engine._close_interrupted(self.store.live()), 0)
        self.assertEqual(self.store.get(expected.run_id)['state'], S.WAITING_STATE)

    def test_a_waiting_run_whose_copy_ended_while_down_is_settled(self):
        new = episode(1, '1080p')
        self.lib(os.path.join(new, new), text='nested old')
        expected = self.engine.expect('x1', self.season_dir, 'tvshows',
                                      [{'rel_path': f"{new}/{new}", 'by': new}], label='x')
        self.transfer('x1', status='failed', explore_files_from='/tmp/plan/files.txt')
        self.engine._close_interrupted(self.store.live())
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{new}/{new}"])
        self.assertIn(self.store.get(expected.run_id)['state'], S.TERMINAL_STATES)

    # ---- reading ----------------------------------------------------------

    def test_every_event_name_written_in_the_code_is_in_the_catalogue(self):
        # A typo in an event name would only raise when that line runs, which
        # for a failure path may be in production. Read the code instead.
        import re
        folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              'services', 'backup_engine')
        used = set()
        for name in sorted(os.listdir(folder)):
            if name.endswith('.py'):
                with open(os.path.join(folder, name), encoding='utf-8') as handle:
                    used |= set(re.findall(
                        r"\.record\(\s*'([a-z_]+\.[a-z_]+)'", handle.read()))
        self.assertGreater(len(used), 20, 'the engine writes far more events than that')
        self.assertEqual(sorted(name for name in used if name not in S.EVENTS), [])

    def test_the_catalogue_names_every_stage_kind_and_event(self):
        catalogue = self.engine.catalogue()
        self.assertEqual([s['id'] for s in catalogue['stages']], list(S.STAGE_IDS))
        self.assertEqual({k['id'] for k in catalogue['kinds']}, set(S.KINDS))
        json.dumps(catalogue)

    def test_coverage_counts_what_really_ran(self):
        self.keep_version(1)
        coverage = self.engine.coverage()
        json.dumps(coverage)
        ran = {e['name']: e for e in coverage['events']}
        self.assertTrue(ran['run.closed']['runs'] >= 1)
        self.assertFalse(ran['run.closed']['never_run'])
        self.assertTrue(ran['pickup.interrupted']['never_run'])

    def test_versions_of_one_title_are_listed_for_explore(self):
        one = self.keep_version(1, 'a')
        self.keep_version(1, 'b')
        self.keep_version(2, 'a')
        listing = self.engine.versions_for('shows', SHOW)
        self.assertEqual(listing['total'], 3)
        self.assertEqual(listing['episodes']['S01E01']['versions'], 2)
        self.assertEqual(listing['episodes']['S01E02']['versions'], 1)
        self.assertEqual(listing['episodes']['S01E01']['slot_key'], one['slot_key'])
        self.assertTrue(all(v['files'] and v['reason_label'] for v in listing['versions']))
        self.assertEqual(self.engine.versions_for('shows', SHOW, season=2)['total'], 0)
        self.assertEqual(self.engine.versions_for('shows', 'Another Show')['total'], 0)
        story = self.engine.runs_for_version(one['capture_id'])
        self.assertEqual([entry['kind'] for entry in story], [S.SYNC])

    def test_the_three_clock_jobs_are_named(self):
        jobs = {job.name: job for job in self.engine.scheduler_jobs()}
        self.assertEqual(sorted(jobs),
                         ['backup_auto_delete', 'backup_index_check', 'backup_pickup'])
        daily = jobs['backup_auto_delete']
        self.assertIsNone(daily.interval())             # the daily run is off by default
        self.engine.save_auto_delete(daily=True)
        self.assertEqual(daily.interval(), 24 * 3600.0)


class MovieTests(EngineCase):
    """A movie is one folder and one file; the same flow, one level up."""

    def test_a_movie_swaps_like_an_episode(self):
        folder = os.path.join(self.movie_root, FILM)
        old = touch(os.path.join(folder, f"{FILM} - 720p.mkv"), text='old film')
        planned_at = time.time()
        new = touch(os.path.join(folder, f"{FILM} - 1080p.mkv"), text='new film')
        self.transfer('m1', dest=folder, media_type='movies', folder_name=FILM,
                      season_name=None)
        plan = {'dest_path': folder, 'planned_at': planned_at,
                'replaced': [{'old': os.path.basename(old), 'by': [os.path.basename(new)]}]}
        result = self.engine.settle_transfer('m1', 'completed', plan)
        self.assertEqual(result['moved'], [os.path.basename(old)])
        capture_id = self.kept_ids(result['run_id'])[0]
        row = self.captures.get(capture_id)
        self.assertEqual((row['library'], row['title'], row['season_number']),
                         ('movies', FILM, None))
        self.assertEqual(self.captures.files(capture_id)[0]['library_path'],
                         f"{FILM}/{FILM} - 720p.mkv")

        ok, message, detail = self.engine.restore([capture_id])
        self.assertTrue(ok, message)
        self.assertEqual(sorted(os.listdir(folder)), [f"{FILM} - 720p.mkv"])
        self.assertEqual(self.read(old), b'old film')
        self.assertTrue(self.engine.undo(detail['run_id'])[0])
        self.assertEqual(sorted(os.listdir(folder)), [f"{FILM} - 1080p.mkv"])
        self.assertEqual(self.read(new), b'new film')




class OlderVersionTests(EngineCase):
    """A version kept before 2.4.6 knows what it is, but not each file's path."""

    def forget(self, capture_id):
        with self.db.get_connection() as conn:
            conn.execute('UPDATE backup_capture_file SET library_path = NULL, role = NULL, '
                         "season_number = NULL, episode_number = NULL, original_path = '' "
                         'WHERE capture_id = ?', (capture_id,))
            conn.commit()

    def test_the_path_is_worked_out_from_what_the_version_is(self):
        row = self.keep_version(3, 'old')
        self.forget(row['capture_id'])
        self.assertIsNone(self.captures.files(row['capture_id'])[0]['library_path'])

        self.assertEqual(self.engine.check()['links']['paths'], 1)
        kept = self.captures.files(row['capture_id'])[0]
        self.assertEqual(kept['library_path'], f"{SHOW}/{SEASON}/{episode(3, 'old')}")
        self.assertEqual((kept['season_number'], kept['episode_number']), (1, 3))
        self.assertEqual(kept['role'], 'video')
        # Done once: a second pass finds nothing left to work out.
        self.assertEqual(self.engine.check()['links']['paths'], 0)

    def test_the_season_folder_is_the_one_on_disk(self):
        row = self.keep_version(4, 'old')
        self.forget(row['capture_id'])
        os.rename(self.season_dir, os.path.join(os.path.dirname(self.season_dir), 'Season 1'))
        self.engine.check()
        self.assertEqual(self.captures.files(row['capture_id'])[0]['library_path'],
                         f"{SHOW}/Season 1/{episode(4, 'old')}")

    def test_a_rebuilt_index_still_knows_the_paths(self):
        row = self.keep_version(5, 'old')
        os.remove(os.path.join(self.version_dir(row['capture_id']), MANIFEST_NAME))
        self.forget(row['capture_id'])
        self.engine.rebuild_index()
        self.assertEqual(self.captures.files(row['capture_id'])[0]['library_path'],
                         f"{SHOW}/{SEASON}/{episode(5, 'old')}")


class _Readers:
    """Stands in for the media tools: says which file it was asked to read."""

    def __init__(self):
        self.kept, self.library = [], []

    def probe_kept(self, full):
        self.kept.append(full)
        return {'ok': True, 'path': os.path.basename(full), 'size': os.path.getsize(full),
                'info': {'tracks': []}}

    def probe(self, side, library, path):
        self.library.append((side, library, path))
        return {'ok': True, 'path': path, 'info': {'tracks': []}}


class CompareTests(RestoreCase):
    """A kept file and the file in the library, read side by side."""

    def setUp(self):
        super().setUp()
        self.readers = _Readers()
        self.engine.media_tools = self.readers

    def test_both_files_are_read_and_nothing_moves(self):
        row, old, new = self.kept()
        before = self.snapshot()
        result = self.engine.compare(row['capture_id'])

        self.assertEqual(os.path.basename(result['file']), old)
        self.assertEqual(result['current_file'], new)
        # The kept file is read where the index says it is, inside Backups.
        self.assertEqual(len(self.readers.kept), 1)
        self.assertTrue(self.readers.kept[0].startswith(self.backup_root + os.sep))
        self.assertTrue(os.path.isfile(self.readers.kept[0]))
        # The library file is read by its path inside its library.
        self.assertEqual(self.readers.library,
                         [('local', 'tvshows', f"{SHOW}/{SEASON}/{new}")])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.runs(S.RESTORE), [])

    def test_with_nothing_in_the_library_only_the_kept_file_is_read(self):
        row, _old, new = self.kept()
        os.remove(os.path.join(self.season_dir, new))
        result = self.engine.compare(row['capture_id'])
        self.assertIsNone(result['current'])
        self.assertEqual(self.readers.library, [])
        self.assertEqual(len(self.readers.kept), 1)

    def test_a_kept_double_episode_says_which_library_file_it_was_read_against(self):
        both = f"{SHOW} - S01E01E02 - old.mkv"
        version = self.engine.displace([self.lib(both)], S.FILE_DELETE,
                                       label=SHOW)['versions'][0]
        first = episode(1, 'new')
        self.lib(first)
        self.assertIsNone(self.engine.compare(version)['note'])
        second = episode(2, 'new')
        self.lib(second)
        result = self.engine.compare(version)
        self.assertEqual(result['current_file'], first)
        self.assertIn('compared with only one of them', result['note'])
        self.assertIn(first, result['note'])
        self.assertIn(second, result['note'])

    def test_a_file_the_version_does_not_hold_is_refused(self):
        row, _old, _new = self.kept()
        with self.assertRaises(LookupError):
            self.engine.compare(row['capture_id'], '../outside.mkv')
        with self.assertRaises(LookupError):
            self.engine.compare('20260101T000000.000Z__gone')
        self.assertEqual(self.readers.kept, [])


class Crash(BaseException):
    """DragonCP is killed: nothing after this line runs, no `except` tidies up."""


class CrashCase(EngineCase):
    """A second engine over the same disk and the same records is the next start."""

    def crash_on(self, target, name, call=1, before=False):
        """Kill the engine at the `call`-th use of `target.name`, after it did its work."""
        real, seen = getattr(target, name), []

        def acting(*args, **kwargs):
            seen.append(args)
            if len(seen) == call and before:
                raise Crash()
            result = real(*args, **kwargs)
            if len(seen) == call:
                raise Crash()
            return result
        return patch.object(target, name, side_effect=acting)

    def restart(self):
        """Start again, and wait until the start-up steps are done."""
        self.engine = BackupEngine(self.store, self.service, self.config,
                                   coordinator=self.coordinator, settings=self.settings,
                                   db_manager=self.db)
        self.engine.playback_guard = self.guard
        self.engine.start()
        for thread in threading.enumerate():
            if thread.name == 'backup-engine-start':
                thread.join(60)
        return self.engine

    def ended(self, transfer_id, status='completed', **more):
        return self.transfer(transfer_id, status=status,
                             end_time=datetime.now().isoformat(), **more)

    def three_upgrades(self):
        """Three old files, their three replacements on disk, and the sync's plan."""
        olds = [episode(n, '720p') for n in (1, 2, 3)]
        news = [episode(n, '1080p') for n in (1, 2, 3)]
        for old in olds:
            self.lib(old, text=f"old {old}")
        planned_at = time.time()
        for new in news:
            self.lib(new, text=f"new {new}")
        self.ended('t1')
        return olds, news, {'dest_path': self.season_dir, 'planned_at': planned_at,
                            'replaced': [{'old': old, 'by': [new], 'sidecars': []}
                                         for old, new in zip(olds, news)]}

    def in_library(self, *names):
        return sorted(f"{SHOW}/{SEASON}/{name}" for name in names)

    def kept_names(self):
        return sorted(os.path.basename(path) for path in self.tree())


class CutShortTests(CrashCase):
    """A restart in the middle of keeping old files does not leave them behind."""

    def test_a_crash_on_the_second_move_is_finished_at_the_next_start(self):
        olds, news, plan = self.three_upgrades()
        with self.crash_on(file_facts, 'move_file', call=2), self.assertRaises(Crash):
            self.engine.settle_transfer('t1', 'completed', plan)
        self.assertEqual(self.library(), self.in_library(olds[2], *news))

        self.restart()
        self.assertEqual(self.library(), self.in_library(*news))
        self.assertEqual(self.kept_names(), sorted(olds))
        for old in olds:
            path = next(p for p in self.tree() if p.endswith(old))
            self.assertEqual(self.read(os.path.join(self.backup_root, path)),
                             f"old {old}".encode())
        first, second = sorted(self.runs(S.SYNC), key=lambda run: run['created_at'])
        self.assertEqual((first['state'], second['state']), (S.INTERRUPTED, S.COMPLETED))
        self.assertEqual(len(self.kept_ids(second['run_id'])), 3)
        self.assertEveryRunIsClosed()

        # Started again, there is nothing more to do.
        self.restart()
        self.assertEqual(len(self.runs(S.SYNC)), 2)

    def test_the_plan_the_sync_saved_is_used_with_the_same_proof(self):
        olds, news, plan = self.three_upgrades()
        with self.crash_on(file_facts, 'move_file', call=1), self.assertRaises(Crash):
            self.engine.settle_transfer('t1', 'completed', plan)
        os.remove(os.path.join(self.season_dir, news[2]))       # the third is not there now
        asked = []

        def again(transfer_id, status):
            asked.append((transfer_id, status))
            self.engine.settle_transfer(transfer_id, status, plan)
        self.coordinator.settle_backups_again = again
        self.restart()
        self.assertEqual(asked, [('t1', 'completed')])
        self.assertEqual(self.library(), self.in_library(olds[2], news[0], news[1]))
        self.assertEqual(self.kept_names(), sorted(olds[:2]))

    def test_a_copy_between_disks_cut_off_before_its_last_step(self):
        olds, news, plan = self.three_upgrades()
        with self.crash_on(file_facts, 'move_file', call=1, before=True), \
                self.assertRaises(Crash):
            self.engine.settle_transfer('t1', 'completed', plan)
        # The whole copy is in the tray and the original was not removed yet.
        old = os.path.join(self.season_dir, olds[0])
        in_tray = os.path.join(self.engine.tray('t1'), olds[0])
        os.makedirs(os.path.dirname(in_tray), exist_ok=True)
        shutil.copy2(old, in_tray)
        self.restart()
        self.assertEqual(self.library(), self.in_library(*news))
        self.assertEqual(self.kept_names(), sorted(olds))

    def test_a_settled_copy_is_not_settled_again(self):
        olds, _news, plan = self.three_upgrades()
        self.engine.settle_transfer('t1', 'completed', plan)
        self.assertFalse(self.engine.settle_unfinished('t1'))
        self.lib(olds[0], text='restored by an admin')
        self.restart()
        self.assertIn(self.in_library(olds[0])[0], self.library())
        self.assertEqual(len(self.runs(S.SYNC)), 1)

    def test_an_error_in_the_settle_closes_the_run_and_the_pickup_finishes(self):
        olds, news, plan = self.three_upgrades()
        with patch.object(self.engine.sorter, 'sort_transfer',
                          side_effect=RuntimeError('a bug')):
            result = self.engine.settle_transfer('t1', 'completed', plan)
        self.assertIn('a bug', result['errors'][0])
        run, = self.runs(S.SYNC)
        self.assertEqual(run['state'], S.FAILED_STATE)
        self.assertIn('3 old files had left the library', run['outcome_message'])
        self.assertEveryRunIsClosed()
        self.assertEqual(self.engine.pickup()['finished'], 1)
        self.assertEqual(self.library(), self.in_library(*news))
        self.assertEqual(self.kept_names(), sorted(olds))
        self.assertEveryRunIsClosed()


class EditCutShortTests(CrashCase):
    """Edit tracks: there is no moment at which the episode is missing."""

    def edited(self):
        path = self.lib(episode(1, '1080p'), text='original')
        incoming = self.lib('.rewritten.mkv', text='edited')
        return path, incoming

    def locked_after_filing(self):
        """The database is busy from the moment the original is in Backups."""
        busy = []
        real = self.engine.sorter.file_entries

        def filing(*args, **kwargs):
            result = real(*args, **kwargs)
            busy.append(True)
            return result

        def guarded(write):
            def writing(*args, **kwargs):
                if busy:
                    raise sqlite3.OperationalError('database is locked')
                return write(*args, **kwargs)
            return writing
        self.busy = busy
        patches = [patch.object(self.engine.sorter, 'file_entries', side_effect=filing),
                   patch('services.backup_engine.engine.CLOSE_WAITS', (0, 0), create=True)]
        for name in ('update', 'update_item', 'set_stage', 'add_event', 'add_items'):
            patches.append(patch.object(self.store, name, guarded(getattr(self.store, name))))
        return patches

    def test_a_busy_database_never_leaves_the_episode_missing(self):
        path, incoming = self.edited()
        patches = self.locked_after_filing()
        for each in patches:
            each.start()
        try:
            try:
                ok, _message, version = self.engine.replace_file(path, incoming)
            except sqlite3.OperationalError:
                ok, version = None, None
        finally:
            for each in reversed(patches):
                each.stop()
        self.assertTrue(os.path.isfile(path), 'the episode is missing from the library')
        self.assertEqual(self.read(path), b'edited')
        self.assertTrue(ok)
        self.assertTrue(version)
        self.assertEqual([self.read(os.path.join(self.backup_root, p)) for p in self.tree()],
                         [b'original'])
        # The database answers again: the run is closed by whatever runs next.
        self.busy.clear()
        self.engine.pickup()
        run, = self.runs(S.TRACK_EDIT)
        self.assertIn(run['state'], (S.COMPLETED, S.PARTIAL))
        self.assertIn('original', run['outcome_message'])
        item, = self.store.items(run['run_id'])
        self.assertEqual((item['state'], item['capture_id']), (ITEM_DONE, version))
        self.assertEveryRunIsClosed()

    def test_a_crash_before_the_new_file_is_placed_leaves_the_original(self):
        path, incoming = self.edited()
        with self.crash_on(self.engine.sorter, 'file_entries'), self.assertRaises(Crash):
            self.engine.replace_file(path, incoming)
        self.assertTrue(os.path.isfile(path), 'the episode is missing from the library')
        self.assertEqual(self.read(path), b'original')
        self.restart()
        self.assertEqual(self.read(path), b'original')
        self.assertEqual([name for name in os.listdir(self.season_dir)
                          if name.endswith(file_facts.PART_SUFFIX)], [])
        self.assertEveryRunIsClosed()

    def test_on_a_disk_without_hard_links_the_original_comes_back(self):
        path, incoming = self.edited()
        with patch('services.backup_engine.intake.os.link', side_effect=OSError('no links')), \
                self.crash_on(self.engine.sorter, 'file_entries'), self.assertRaises(Crash):
            self.engine.replace_file(path, incoming)
        self.assertFalse(os.path.exists(path))
        self.restart()
        self.assertEqual(self.read(path), b'original')
        self.assertEveryRunIsClosed()

    def test_a_new_file_that_cannot_be_placed_changes_nothing(self):
        path, incoming = self.edited()
        real = os.replace

        def refusing(source, target):
            if source == incoming:
                raise OSError('read-only')
            return real(source, target)
        with patch('services.backup_engine.intake.os.replace', side_effect=refusing):
            ok, message, version = self.engine.replace_file(path, incoming)
        self.assertEqual((ok, version), (False, None))
        self.assertIn('read-only', message)
        self.assertEqual((self.read(path), self.read(incoming)), (b'original', b'edited'))
        self.assertEqual(os.stat(path).st_nlink, 1)
        self.assertEqual(self.tree(), [])


class SharedDiskInTestModeTests(EngineCase):
    """The test server shares the real Backups folder, and writes nothing in it."""

    test_mode = True

    def test_the_pieces_of_a_copy_stay_in_the_tray(self):
        tray = self.engine.tray('t1')
        piece = touch(os.path.join(tray, '.rsync-partial', episode(1, '1080p')), text='half')
        self.transfer('t1')
        self.engine.settle_transfer('t1', 'completed')
        self.assertTrue(os.path.isfile(piece))
        self.assertEveryRunIsClosed()

    def test_a_missing_backups_folder_is_not_made(self):
        shutil.rmtree(self.backup_root)
        try:
            self.engine.tray('t1')
            self.layout.base(for_writing=True)
        except OSError:
            pass
        self.transfer('t1')
        self.engine.settle_transfer('t1', 'completed')
        made = os.path.exists(self.backup_root)
        os.makedirs(self.backup_root, exist_ok=True)
        self.assertFalse(made)

    def test_plan_folders_are_this_servers_own(self):
        away = patch('tempfile.gettempdir', return_value=self.tmp.name)
        away.start()
        self.addCleanup(away.stop)
        plans = self.engine.plans_dir('plan-1')
        self.assertFalse(plans.startswith(self.backup_root + os.sep), plans)
        # Everyone who asks gets the same place, and the live server's stays its own.
        self.assertEqual(plans, self.service.layout.plans_dir('plan-1'))
        with patch.dict(os.environ, {'TEST_MODE': '0'}):
            self.assertTrue(self.engine.plans_dir('plan-1').startswith(self.backup_root))


class WatchedLibraryFileTests(EngineCase):
    """A repair, a delete and Edit tracks ask who is watching, like a sync does."""

    def test_nothing_of_a_step_moves_while_one_of_its_files_is_watched(self):
        watched = self.lib(episode(1, '720p'))
        other = self.lib(episode(2, '720p'))
        self.guard.watched = {watched}
        before = self.library()
        for kind in (S.FILE_DELETE, S.REPAIR):
            result = self.engine.displace([watched, other], kind, label=SHOW)
            self.assertFalse(result['ok'])
            self.assertEqual(result['kept'], {})
            self.assertEqual(set(result['failed']), {watched, other})
            self.assertIn('someone', result['failed'][watched])
            self.assertIn('is being watched', result['failed'][watched])
            self.assertEqual(self.event(result['run_id'], 'guard.playback')['outcome'], 'skipped')
        self.assertEqual((self.library(), self.tree()), (before, []))
        self.assertEveryRunIsClosed()
        self.guard.watched = set()
        self.assertTrue(self.engine.displace([watched, other], S.FILE_DELETE, label=SHOW)['ok'])

    def test_a_watched_file_is_not_rewritten(self):
        path = self.lib(episode(1, '1080p'), text='original')
        incoming = self.lib('.rewritten.mkv', text='edited')
        self.guard.watched = {path}
        ok, message, version = self.engine.replace_file(path, incoming)
        self.assertEqual((ok, version), (False, None))
        self.assertIn('someone', message)
        self.assertEqual((self.read(path), self.read(incoming)), (b'original', b'edited'))
        self.assertEqual(self.tree(), [])
        self.assertEveryRunIsClosed()


class ExploreLeftoverTests(CrashCase):
    """What an Explore download had to leave is finished by the engine itself."""

    def explore(self, transfer_id, status='completed', **more):
        return self.ended(transfer_id, status, operation_type='file',
                          explore_files_from='/tmp/plan/files.txt', **more)

    def left_for_a_viewer(self):
        old, new = episode(1, '720p'), episode(1, '1080p')
        path = self.lib(old, text='old')
        self.engine.expect('x1', self.season_dir, 'tvshows', [{'rel_path': old, 'by': new}],
                           label=SHOW)
        self.lib(new, text='new')
        self.guard.watched = {path}
        self.explore('x1')
        result = self.engine.settle_transfer('x1', 'completed')
        self.assertEqual([entry['why'] for entry in result['left']], [WATCHED])
        self.assertEqual(self.library(), self.in_library(old, new))
        return path, old, new

    def test_the_pickup_moves_it_once_nobody_is_watching(self):
        _path, old, new = self.left_for_a_viewer()
        runs = len(self.runs())
        self.engine.pickup(scheduled=True)
        self.assertEqual(self.library(), self.in_library(old, new), 'still being watched')
        self.assertEqual(len(self.runs()), runs, 'and no run is opened to say so')

        self.guard.watched = set()
        self.engine.pickup(scheduled=True)
        self.assertEqual(self.library(), self.in_library(new))
        self.assertEqual(self.kept_names(), [old])
        newest = self.runs(S.EXPLORE)[0]
        self.assertEqual((newest['transfer_id'], newest['state']), ('x1', S.COMPLETED))
        self.event(newest['run_id'], 'move.kept')
        self.assertEveryRunIsClosed()

    def test_a_later_copy_into_the_folder_moves_it(self):
        _path, old, new = self.left_for_a_viewer()
        self.guard.watched = set()
        self.ended('t2')
        self.engine.settle_transfer('t2', 'completed')
        self.assertEqual(self.library(), self.in_library(new))
        self.assertEqual(self.kept_names(), [old])

    def test_a_file_put_there_since_is_not_taken(self):
        path, old, new = self.left_for_a_viewer()
        self.guard.watched = set()
        os.remove(path)
        self.lib(old, text='put here by hand')
        self.engine.pickup(scheduled=True)
        self.assertEqual(self.library(), self.in_library(old, new))

    def blocked(self):
        """The old file stands where the new one lands, so it is set aside at once."""
        new = episode(1, '1080p')
        nested = f"{new}/{new}"
        self.lib(os.path.join(new, new), text='nested old')
        return new, nested

    def test_a_set_aside_file_with_no_transfer_comes_back_after_a_crash(self):
        new, nested = self.blocked()
        # Killed right after the file moved, before the queue took the download.
        with self.crash_on(file_facts, 'prune_empty_folders'), self.assertRaises(Crash):
            self.engine.expect('x1', self.season_dir, 'tvshows',
                               [{'rel_path': nested, 'by': new}], label=SHOW)
        self.assertEqual(self.library(), [])
        self.restart()
        self.assertEqual(self.library(), self.in_library(nested))
        self.assertEqual(self.read(os.path.join(self.season_dir, new, new)), b'nested old')
        self.assertEqual(self.tree(), [])
        self.assertFalse(os.path.exists(self.engine.tray('x1')))
        run, = self.runs(S.EXPLORE)
        self.assertIn('ut back', run['outcome_message'])
        self.assertEveryRunIsClosed()

    def test_an_error_while_setting_aside_puts_everything_back(self):
        new, nested = self.blocked()
        with patch('services.backup_engine.intake.file_facts.prune_empty_folders',
                   side_effect=RuntimeError('a bug')):
            expected = self.engine.expect('x1', self.season_dir, 'tvshows',
                                          [{'rel_path': nested, 'by': new}], label=SHOW)
        self.assertFalse(expected.ok)
        self.assertEqual(self.library(), self.in_library(nested))
        self.assertEveryRunIsClosed()

    def test_a_retry_sets_the_file_in_the_way_aside_again(self):
        new, nested = self.blocked()
        self.engine.expect('x1', self.season_dir, 'tvshows',
                           [{'rel_path': nested, 'by': new}], label=SHOW)
        self.explore('x1', 'failed')
        self.engine.settle_transfer('x1', 'failed')
        self.assertEqual(self.library(), self.in_library(nested))

        again = self.engine.expect_again('x1')
        self.assertTrue(again.ok, again.message)
        self.assertEqual(self.library(), [])
        # This try fails too: it goes back once more, and the next one works.
        self.engine.settle_transfer('x1', 'failed')
        self.assertEqual(self.library(), self.in_library(nested))
        self.assertTrue(self.engine.expect_again('x1').ok)
        self.lib(new, text='new')
        self.explore('x1')
        self.engine.settle_transfer('x1', 'completed')
        self.assertEqual(self.read(os.path.join(self.season_dir, new)), b'new')
        self.assertEqual(self.kept_names(), [new])
        self.assertEveryRunIsClosed()


class UndecodableNameTests(EngineCase):
    """A file name is bytes. One that is not UTF-8 is kept like any other."""

    OLD = os.fsdecode(f"{SHOW} - S01E01 - Caf".encode() + b'\xe9' + b' 720p.mkv')
    SHOWN = f"{SHOW} - S01E01 - Caf\ufffd 720p.mkv"

    def test_a_planned_old_file(self):
        result, said = self.upgrade('t1', self.OLD, episode(1, '1080p'), old_text='old')
        self.assertEqual((result['errors'], result['versions']), ([], 1))
        self.assertEqual(result['moved'], [self.SHOWN])
        for line in said:
            line.encode('utf-8')
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{episode(1, '1080p')}"])
        run, = self.runs(S.SYNC)
        self.assertEqual(run['state'], S.COMPLETED)
        # The name in the index is the name in Backups, so it can be restored.
        capture_id, = self.kept_ids(run['run_id'])
        kept, = self.captures.files(capture_id)
        self.assertEqual(kept['library_path'], f"{SHOW}/{SEASON}/{self.SHOWN}")
        path = os.path.join(self.version_dir(capture_id), kept['relative_path'])
        self.assertEqual(self.read(path), b'old')
        # The run remembers the exact path, and shows a readable one.
        item, = self.store.items(run['run_id'])
        self.assertEqual(item['from_path'], os.path.join(self.season_dir, self.OLD))
        json.dumps(self.engine.run(run['run_id']), ensure_ascii=False).encode('utf-8')

    def test_a_file_rsync_moved_aside(self):
        self.lib(self.OLD, text='new')
        touch(os.path.join(self.engine.tray('t1'), self.OLD), text='old')
        self.transfer('t1')
        result = self.engine.settle_transfer('t1', 'completed')
        self.assertEqual((result['errors'], result['versions']), ([], 1))
        self.assertEqual([self.read(os.path.join(self.backup_root, p)) for p in self.tree()],
                         [b'old'])
        self.assertEveryRunIsClosed()

    def test_the_other_ways_a_file_is_kept(self):
        path = self.lib(self.OLD, text='one')
        result = self.engine.displace([path], S.FILE_DELETE, label=SHOW)
        self.assertTrue(result['ok'], result)
        path = self.lib(self.OLD, text='two')
        ok, message, _version = self.engine.replace_file(path, self.lib('.new.mkv', text='three'))
        self.assertTrue(ok, message)
        self.assertEqual(self.read(path), b'three')
        self.transfer('t9', status='failed')
        os.remove(path)
        touch(os.path.join(self.engine.tray('t9'), self.OLD), text='four')
        self.assertEqual(self.engine.pickup()['put_back'], 1)
        self.assertEqual(self.read(path), b'four')
        self.assertEveryRunIsClosed()


class PickupRuleTests(EngineCase):
    """What the pickup may put into the library, and what never goes there."""

    def in_tray(self, transfer_id, name, status, text='old', **more):
        self.transfer(transfer_id, status=status, **more)
        return touch(os.path.join(self.engine.tray(transfer_id), name), text=text)

    def test_a_half_copied_file_is_named_and_left_where_it_is(self):
        half = episode(1, '720p') + '.dragoncp-part'
        path = self.in_tray('t1', half, 'failed', 'only half')
        for _again in range(2):
            self.engine.pickup()
            self.assertEqual((self.library(), self.captures.recent()), ([], []))
            self.assertEqual(self.read(path), b'only half')
        run, = self.runs(S.PICKUP)              # said once, not every six hours
        record = self.event(run['run_id'], 'pickup.leftover')
        self.assertIn(half, record['message'])
        self.assertEqual(record['data']['files'], [half])
        self.assertEveryRunIsClosed()

    def test_it_also_stays_beside_a_file_that_is_picked_up(self):
        half = self.in_tray('t1', episode(2, '720p') + '.dragoncp-part', 'failed', 'half')
        whole = episode(1, '720p')
        self.in_tray('t1', whole, 'failed')
        result = self.engine.pickup()
        self.assertEqual((result['put_back'], result['unfinished']), (1, 1))
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{whole}"])
        self.assertTrue(os.path.isfile(half))

    def test_the_old_file_of_a_finished_copy_never_comes_back(self):
        old, new = episode(1, '720p'), episode(1, '1080p')
        self.lib(new, text='new')
        self.in_tray('t1', old, 'completed')
        result = self.engine.pickup()
        self.assertEqual((result['put_back'], result['filed']), (0, 1))
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{new}"])
        self.assertEqual([os.path.basename(path) for path in self.tree()], [old])

    def test_an_old_file_does_not_come_back_beside_another_one(self):
        old, new = episode(1, '720p'), episode(1, '1080p')
        self.lib(new, text='new')
        self.in_tray('t1', old, 'failed')
        result = self.engine.pickup()
        self.assertEqual((result['put_back'], result['filed']), (0, 1))
        self.assertEqual(self.library(), [f"{SHOW}/{SEASON}/{new}"])
        record = self.event(result['run_id'], 'move.left')
        self.assertIn(new, record['message'])
        self.assertIn('Kept as a version', record['message'])

    def test_a_movie_comes_back_beside_its_trailer_but_not_beside_a_movie(self):
        folder = os.path.join(self.movie_root, FILM)
        touch(os.path.join(folder, f"{FILM}-trailer.mkv"), text='trailer')
        for transfer_id, tag, expected in (('m1', '720p', (1, 0)), ('m2', '480p', (0, 1))):
            self.transfer(transfer_id, dest=folder, status='failed', media_type='movies')
            touch(os.path.join(self.engine.tray(transfer_id), f"{FILM} {tag}.mkv"), text=tag)
            result = self.engine.pickup()
            self.assertEqual((result['put_back'], result['filed']), expected)
        self.assertEqual(sorted(os.listdir(folder)),
                         [f"{FILM} 720p.mkv", f"{FILM}-trailer.mkv"])


class OfflineBackupsTests(EngineCase):
    """The disk with the Backups folder is not mounted."""

    def test_the_folder_is_not_made_again_when_versions_are_listed(self):
        self.keep_version(1)
        away = self.backup_root + '.away'
        os.rename(self.backup_root, away)
        with self.assertRaises(BackupPathNotConfigured) as caught:
            self.engine.tray('t2')
        self.assertIn('Its disk is probably not mounted', str(caught.exception))
        self.assertFalse(os.path.exists(self.backup_root))
        os.makedirs(self.backup_root)           # an empty mount point is the same thing
        with self.assertRaises(BackupPathNotConfigured):
            self.engine.tray('t2')
        # A copy that ends meanwhile moves nothing, and is finished later.
        old, new = episode(2, '720p'), episode(2, '1080p')
        planned_at = time.time()
        result, _said = self.upgrade('t2', old, new)
        self.assertEqual(result['moved'], [])
        self.assertIn(f"{SHOW}/{SEASON}/{old}", self.library())
        self.assertEqual(os.listdir(self.backup_root), [])
        self.assertEveryRunIsClosed()
        os.rmdir(self.backup_root)
        os.rename(away, self.backup_root)
        # The coordinator asks the sync for the plan it saved.
        self.coordinator.settle_backups_again = lambda transfer_id, status: \
            self.engine.settle_transfer(transfer_id, status, {
                'dest_path': self.season_dir, 'planned_at': planned_at,
                'replaced': [{'old': old, 'by': [new], 'sidecars': []}]})
        self.engine.pickup()
        self.assertNotIn(f"{SHOW}/{SEASON}/{old}", self.library())

    def test_the_first_ever_setup_makes_it(self):
        shutil.rmtree(self.backup_root)
        self.engine.tray('t1')
        self.layout.base(for_writing=True)
        self.assertTrue(os.path.isdir(self.backup_root))


class DotsAndLinksTests(EngineCase):
    def test_a_title_with_dots_in_its_name_is_filed_under_it(self):
        title = 'Example Show... Again (2024)'
        folder = os.path.join(self.tv_root, title, SEASON)
        path = touch(os.path.join(folder, f"{title} - S01E01.mkv"), text='old')
        result = self.engine.displace([path], S.FILE_DELETE, label=title)
        self.assertEqual(result['kinds'], {'slot': 1, 'extras': 0, 'unsorted': 0})
        row = self.captures.get(result['versions'][0])
        self.assertEqual((row['title'], row['episode_number']), (title, 1))
        ok, message, _detail = self.engine.restore(result['versions'])
        self.assertTrue(ok, message)
        self.assertEqual(self.read(path), b'old')
        # A title that begins with them, too.
        dotted = touch(os.path.join(self.tv_root, '...Example', SEASON,
                                    '...Example - S01E01.mkv'))
        self.assertIsNotNone(file_facts.locate(self.config, dotted))

    def test_real_traversal_is_still_refused(self):
        from security import validate_path_component, validate_relative_path
        for name in ('..', '.', ' .. ', '../up', 'a/../b', 'a\\..\\b', '', 'a/b'):
            self.assertFalse(validate_path_component(name), name)
        for path in ('..', '../x', 'a/../x', 'a/..', '/etc/x', 'a/b/../../../x'):
            self.assertFalse(validate_relative_path(path), path)
        for name in ('Example Show... Again', '...Example', 'Example..mkv'):
            self.assertTrue(validate_path_component(name), name)
            self.assertTrue(validate_relative_path(f"{name}/{SEASON}/x.mkv"), name)
        outside = os.path.join(self.tv_root, '..', 'elsewhere.mkv')
        self.assertIsNone(file_facts.locate(self.config, outside))

    def test_an_old_file_that_is_a_link_stays_and_the_record_says_so(self):
        real = touch(os.path.join(self.tv_root, 'elsewhere.mkv'), text='the data')
        old, new = episode(1, '720p'), episode(1, '1080p')
        link = os.path.join(self.season_dir, old)
        os.symlink(real, link)
        result, _said = self.upgrade('t1', old, new)
        self.assertTrue(os.path.islink(link))
        self.assertEqual(self.read(real), b'the data')
        self.assertFalse(os.path.exists(self.engine.tray('t1')))
        self.assertEqual([entry['old'] for entry in result['left']], [old])
        run = self.store.get(result['run_id'])
        self.assertIn('1 left in the library', run['outcome_message'])
        self.assertIn('link', self.event(result['run_id'], 'move.left')['message'])

    def test_a_link_rsync_replaced_is_not_stranded_in_the_tray(self):
        real = touch(os.path.join(self.tv_root, 'elsewhere.mkv'), text='the data')
        name = episode(1, '1080p')
        self.lib(name, text='new')
        os.makedirs(self.engine.tray('t1'))
        os.symlink(real, os.path.join(self.engine.tray('t1'), name))
        self.transfer('t1')
        result = self.engine.settle_transfer('t1', 'completed')
        self.assertFalse(os.path.lexists(self.engine.tray('t1')))
        self.assertEqual(self.read(real), b'the data')
        self.assertEqual(self.event(result['run_id'], 'move.leftover')['data']['pointed_to'], real)
        self.assertNotEqual(self.store.get(result['run_id'])['outcome_message'],
                            'Nothing was moved.')


# ===========================================================================
# PR review, round one: five ways a backup could be lost
# ===========================================================================

class LikeForLikeTests(EngineCase):
    """A video is pushed out only by newer copies of that video."""

    def kept(self, path, days=None):
        version = self.engine.displace([path], S.FILE_DELETE, label=SHOW)['versions'][0]
        if days is not None:
            self.age(version, self.days_ago(days))
        return version

    def film(self, name, text=None):
        return touch(os.path.join(self.movie_root, FILM, name), text=text or name)

    def test_a_subtitle_and_an_info_file_do_not_push_out_the_only_video(self):
        video = self.kept(self.lib(episode(1, 'only')), days=10)
        self.kept(self.lib(episode(1, 'later', 'srt')))
        self.kept(self.lib(episode(1, 'latest', 'nfo')))
        self.assertEqual(self.engine.auto_delete_preview()['candidate_count'], 0)
        self.assertEqual(self.engine.auto_delete()['deleted'], [])
        self.assertTrue(os.path.isdir(self.version_dir(video)))

    def test_a_poster_does_not_make_the_only_movie_file_fair_game_for_the_size_limit(self):
        video = self.kept(self.film('Feature.mkv'), days=16)
        self.weigh(video, 2 * 1024 ** 3)
        self.kept(self.film('poster.jpg'))
        self.assertEqual(self.engine.auto_delete(max_gb=1)['deleted'], [])
        self.assertTrue(self.captures.get(video))

    def test_a_trailer_and_a_sample_are_not_newer_copies_of_the_movie(self):
        video = self.kept(self.film('Feature.mkv'), days=16)
        self.weigh(video, 2 * 1024 ** 3)
        for tag in ('trailer', 'sample'):
            self.kept(self.film(f"Feature-{tag}.mkv"))
        self.assertEqual(self.engine.auto_delete()['deleted'], [])           # keep 2
        self.assertEqual(self.engine.auto_delete(max_gb=1)['deleted'], [])   # size limit
        self.assertTrue(self.captures.get(video))

    def test_a_newer_version_whose_video_is_gone_from_disk_does_not_count(self):
        video = self.kept(self.lib(episode(1, 'only')), days=30)
        for tag in ('a', 'b'):
            newer = self.engine.displace(
                [self.lib(episode(1, tag)), self.lib(episode(1, tag, 'srt'))],
                S.FILE_DELETE, label=SHOW)['versions'][0]
            os.unlink(os.path.join(self.version_dir(newer), episode(1, tag)))
        self.assertNotIn(video, self.engine.auto_delete()['deleted'])
        self.assertTrue(self.captures.get(video))

    def test_a_newer_video_that_was_emptied_does_not_count(self):
        video = self.kept(self.lib(episode(1, 'only')), days=30)
        for tag in ('a', 'b'):
            newer = self.kept(self.lib(episode(1, tag)))
            open(os.path.join(self.version_dir(newer), episode(1, tag)), 'wb').close()
        self.assertEqual(self.engine.auto_delete_preview()['candidate_count'], 0)
        self.assertEqual(self.engine.auto_delete()['deleted'], [])
        self.assertTrue(self.captures.get(video))

    def test_a_newer_video_renamed_inside_its_folder_does_not_count(self):
        video = self.kept(self.lib(episode(1, 'only')), days=30)
        for tag in ('a', 'b'):
            folder = self.version_dir(self.kept(self.lib(episode(1, tag))))
            os.rename(os.path.join(folder, episode(1, tag)),
                      os.path.join(folder, episode(2, tag)))
        self.assertEqual(self.engine.auto_delete()['deleted'], [])
        self.assertTrue(self.captures.get(video))

    def test_a_video_kept_empty_is_not_a_copy_of_the_video(self):
        """The list and the folder agree: it was empty when it was kept."""
        video = self.kept(self.lib(episode(1, 'only')), days=30)
        for tag in ('a', 'b'):
            self.kept(self.lib(episode(1, tag), size=0))
        self.assertEqual(self.engine.auto_delete()['deleted'], [])
        self.assertTrue(self.captures.get(video))

    def test_a_video_that_changed_after_the_choice_fails_the_last_look(self):
        old = self.kept(self.lib(episode(1, 'a')), days=30)
        newer = [self.kept(self.lib(episode(1, tag)), days=days)
                 for tag, days in (('b', 20), ('c', 10))]
        chosen = self.engine._select_by_rule(dict(self.engine.auto_delete_rule(), enabled=True))
        self.assertEqual([entry['capture']['capture_id'] for entry in chosen], [old])
        with open(os.path.join(self.version_dir(newer[0]), episode(1, 'b')), 'ab') as handle:
            handle.truncate(10)
        self.assertIn('newer version', self.engine._newer_gone(chosen[0], 'run'))

    def test_real_newer_videos_still_push_out_the_oldest(self):
        """The rule itself is unchanged for the ordinary case."""
        old = self.kept(self.lib(episode(1, 'a')), days=30)
        self.kept(self.lib(episode(1, 'b')), days=20)
        self.kept(self.lib(episode(1, 'c')), days=10)
        self.kept(self.lib(episode(1, 'later', 'srt')))
        self.assertEqual(self.engine.auto_delete()['deleted'], [old])

    def test_side_files_are_counted_among_their_own_kind(self):
        """Three kept subtitles: the oldest goes. An info file is not a newer subtitle."""
        first = self.kept(self.lib(episode(1, 'a', 'en.srt')), days=30)
        second = self.kept(self.lib(episode(1, 'b', 'en.srt')), days=20)
        self.kept(self.lib(episode(1, 'c', 'nfo')), days=10)
        self.assertEqual(self.engine.auto_delete()['deleted'], [])
        self.kept(self.lib(episode(1, 'd', 'en.srt')), days=9)
        self.assertEqual(self.engine.auto_delete()['deleted'], [first])
        self.assertTrue(self.captures.get(second))

    def test_the_last_look_counts_only_newer_versions_that_still_hold_the_video(self):
        """Between the choice and the removal a newer version lost its video."""
        old = self.kept(self.lib(episode(1, 'a')), days=30)
        newer = [self.engine.displace(
            [self.lib(episode(1, tag)), self.lib(episode(1, tag, 'srt'))],
            S.FILE_DELETE, label=SHOW)['versions'][0] for tag in ('b', 'c')]
        for version, days in zip(newer, (20, 10)):
            self.age(version, self.days_ago(days))
        chosen = self.engine._select_by_rule(dict(self.engine.auto_delete_rule(), enabled=True))
        self.assertEqual([entry['capture']['capture_id'] for entry in chosen], [old])
        self.assertIsNone(self.engine._newer_gone(chosen[0], 'run'))
        os.unlink(os.path.join(self.version_dir(newer[0]), episode(1, 'b')))
        self.assertIn('newer version', self.engine._newer_gone(chosen[0], 'run'))


class DeleteByHandGuardTests(EngineCase):
    """A delete by hand rests on what the screen said about the version."""

    def kept(self):
        return self.engine.displace([self.lib(episode(1, 'only'))], S.FILE_DELETE,
                                    label=SHOW)['versions'][0]

    def assertHeldBack(self, version, result, words):
        self.assertEqual(result['deleted'], [])
        self.assertEqual([entry['capture_id'] for entry in result['held_back']], [version])
        self.assertIn(words, result['held_back'][0]['reason'])
        self.assertTrue(os.path.isdir(self.version_dir(version)))

    def test_it_goes_when_nothing_changed(self):
        version = self.kept()
        seen = self.engine.link_of(self.captures.get(version))['state']
        result = self.engine.delete([version], seen_links={version: seen})
        self.assertEqual(result['deleted'], [version])

    def test_it_stays_when_the_library_copy_went_away_since(self):
        version = self.kept()
        current = self.lib(episode(1, 'now'))
        seen = self.engine.link_of(self.captures.get(version))['state']
        os.unlink(current)
        self.assertHeldBack(version, self.engine.delete([version], seen_links={version: seen}),
                            'changed since the list was shown')

    def test_it_stays_when_the_library_went_away_a_moment_after_it_was_read(self):
        """The answer "the library can be read" is a few seconds old by now."""
        version = self.kept()
        os.makedirs(os.path.join(self.tv_root, 'Other Show (2020)'))
        shutil.rmtree(os.path.join(self.tv_root, SHOW))
        self.engine.forget_links()
        seen = self.engine.link_of(self.captures.get(version))['state']
        self.assertEqual(seen, 'title_gone')
        os.rename(self.tv_root, self.tv_root + '.offline')
        self.assertHeldBack(version, self.engine.delete([version], seen_links={version: seen}),
                            'library cannot be read')

    def test_it_stays_when_the_screen_itself_showed_the_library_as_unreadable(self):
        version = self.kept()
        os.rename(self.tv_root, self.tv_root + '.offline')
        self.engine.forget_links()
        seen = self.engine.link_of(self.captures.get(version))['state']
        self.assertEqual(seen, 'library_offline')
        self.assertHeldBack(version, self.engine.delete([version], seen_links={version: seen}),
                            'library cannot be read')


    def test_a_caller_that_showed_no_list_gets_the_same_check(self):
        version = self.kept()
        os.rename(self.tv_root, self.tv_root + '.offline')
        self.assertHeldBack(version, self.engine.delete([version]), 'library cannot be read')
        os.rename(self.tv_root + '.offline', self.tv_root)
        self.assertEqual(self.engine.delete([version])['deleted'], [version])

    def test_the_rule_removes_nothing_while_the_library_cannot_be_read(self):
        version = self.kept()
        self.age(version, self.days_ago(40))
        os.rename(self.tv_root, self.tv_root + '.offline')
        self.assertHeldBack(version, self.engine.auto_delete(max_age_days=30),
                            'library cannot be read')
        os.rename(self.tv_root + '.offline', self.tv_root)
        self.assertEqual(self.engine.auto_delete(max_age_days=30)['deleted'], [version])


class ExploreRangeTests(EngineCase):
    """One file that holds three episodes, replaced by three single files."""

    def plan(self):
        from services.explore.executor import ExploreExecutor, build_execution_spec
        from services.explore.planner import plan_season_sync
        from tests.test_explore_planner import REMOTE_ROOT, diff_for, ep
        remote = [(ep(SHOW, SEASON, f"S01E{n:02d}", 'Bluray-1080p', 'NEW'), 300, 200)
                  for n in (1, 2, 3)]
        local = [(ep(SHOW, SEASON, 'S01E01-E03'), 600, 100)]
        series = diff_for(remote, local).find(SHOW)
        plan = plan_season_sync('tvshows', series, series.seasons[0], REMOTE_ROOT, self.tv_root)
        unit = build_execution_spec(plan)['units'][0]
        moves = ExploreExecutor._planned_moves(unit, unit['transfers'], self.season_dir,
                                               [self.tv_root])
        return os.path.basename(local[0][0]), unit['transfers'], moves

    def settle(self, arrivals):
        old_name, new_names, moves = self.plan()
        old = self.lib(old_name, size=600)
        self.assertTrue(self.engine.expect('x1', self.season_dir, 'tvshows', moves,
                                           label=SHOW).ok)
        for name in new_names[:arrivals]:
            self.lib(name, size=300)
        self.transfer('x1', operation_type='file', explore_files_from='plan/files.txt')
        return old, self.engine.settle_transfer('x1', 'completed')

    def test_the_plan_names_the_old_file_once_with_all_three_arrivals(self):
        old_name, new_names, moves = self.plan()
        self.assertEqual([move['rel_path'] for move in moves], [old_name])
        self.assertEqual(sorted(moves[0]['by']), sorted(new_names))

    def test_it_stays_while_only_one_of_the_three_has_arrived(self):
        old, result = self.settle(1)
        self.assertTrue(os.path.isfile(old))
        self.assertEqual(result['moved'], [])
        self.assertEqual([entry['why'] for entry in result['left']], [NOT_ARRIVED])

    def test_it_stays_while_two_of_the_three_have_arrived(self):
        old, result = self.settle(2)
        self.assertTrue(os.path.isfile(old))
        self.assertEqual(result['moved'], [])

    def test_it_moves_once_when_all_three_have_arrived(self):
        old, result = self.settle(3)
        self.assertFalse(os.path.exists(old))
        self.assertEqual(result['moved'], [os.path.basename(old)])
        self.assertEqual(result['errors'], [])
        self.assertEqual(result['versions'], 1)
        self.assertEqual(self.store.get(result['run_id'])['state'], S.COMPLETED)

    def test_lines_for_one_file_are_one_move_whoever_sends_them(self):
        """An approved plan stored before this fix has one line per arrival."""
        old = SHOW + ' - S01E01-E02 - old.mkv'
        path = self.lib(old)
        new = [episode(1, 'new'), episode(2, 'new')]
        self.assertTrue(self.engine.expect(
            'x1', self.season_dir, 'tvshows',
            [{'rel_path': old, 'by': name} for name in new], label=SHOW).ok)
        run = self.store.latest_for_transfer('x1', [S.EXPLORE])
        items = self.store.items(run['run_id'])
        self.assertEqual([(i['data']['rel'], i['data']['by']) for i in items], [(old, new)])
        self.lib(new[0])
        self.transfer('x1', explore_files_from='list')
        self.engine.settle_transfer('x1', 'completed')
        self.assertTrue(os.path.isfile(path))

    def test_a_retry_beside_a_blocking_file_keeps_every_arrival_of_the_range(self):
        old = SHOW + ' - S01E01-E02 - old.mkv'
        path = self.lib(old)
        block = episode(4, 'wrapper')
        self.lib(block + '/' + block)
        new = [episode(1, 'new'), episode(2, 'new')]
        moves = [{'rel_path': old, 'by': new},
                 {'rel_path': block + '/' + block, 'by': block}]
        self.assertTrue(self.engine.expect('x1', self.season_dir, 'tvshows', moves,
                                           label=SHOW).ok)
        self.transfer('x1', status='failed', explore_files_from='list')
        self.engine.settle_transfer('x1', 'failed')
        self.assertTrue(self.engine.expect_again('x1').ok)
        again = self.store.latest_for_transfer('x1', [S.EXPLORE])
        by = {i['data']['rel']: i['data']['by'] for i in self.store.items(again['run_id'])}
        self.assertEqual(by[old], new)
        # The retry brings only the first of the two.
        self.lib(new[0])
        self.lib(block)
        self.transfers.update('x1', {'status': 'completed'})
        self.engine.settle_transfer('x1', 'completed')
        self.assertTrue(os.path.isfile(path))
        # A second retry brings the other: now the old file may go, once.
        self.lib(new[1])
        result = self.engine.settle_transfer('x1', 'completed')
        self.assertFalse(os.path.exists(path))
        self.assertEqual(result['errors'], [])


class OfflineLibraryRestoreTests(EngineCase):
    """A library folder that is missing or empty is an unmounted disk."""

    def kept(self):
        return self.engine.displace([self.lib(episode(1, 'only'))], S.FILE_DELETE,
                                    label=SHOW)['versions'][0]

    def assertNothingRestored(self, version, outcome):
        ok, message, _detail = outcome
        self.assertFalse(ok, message)
        self.assertIn('cannot be read', message)
        self.assertTrue(self.captures.get(version))
        self.assertTrue(os.path.isfile(os.path.join(self.version_dir(version),
                                                    episode(1, 'only'))))

    def test_a_missing_library_folder_is_not_created_again(self):
        version = self.kept()
        os.rename(self.tv_root, self.tv_root + '.offline')
        self.engine.forget_links()
        self.assertEqual(self.engine.link_of(self.captures.get(version))['state'],
                         'library_offline')
        self.assertTrue(self.engine.plan_restore([version])['blocked'])
        self.assertNothingRestored(version, self.engine.restore([version]))
        self.assertFalse(os.path.exists(self.tv_root))

    @unittest.skipIf(os.geteuid() == 0, 'root can read every folder')
    def test_a_season_or_title_folder_that_cannot_be_read_is_not_empty(self):
        """The restored file would land beside the one that is there."""
        version = self.kept()
        season = os.path.dirname(self.lib(episode(1, 'newer')))
        for folder in (season, os.path.dirname(season)):
            with self.subTest(folder=os.path.basename(folder)):
                before = sorted(os.listdir(season))
                os.chmod(folder, 0)
                try:
                    outcome = self.engine.restore([version])
                finally:
                    os.chmod(folder, 0o755)
                self.assertNothingRestored(version, outcome)
                self.assertEqual(sorted(os.listdir(season)), before)

    def test_an_empty_library_folder_is_left_empty(self):
        """What a disk that is not mounted leaves behind."""
        version = self.kept()
        shutil.rmtree(self.tv_root)
        os.makedirs(self.tv_root)
        self.assertNothingRestored(version, self.engine.restore([version]))
        self.assertEqual(os.listdir(self.tv_root), [])

    def test_a_library_that_goes_away_after_the_folder_is_locked_is_refused_too(self):
        version = self.kept()
        real = self.engine._hold

        def lose(*args, **kwargs):
            answer = real(*args, **kwargs)
            os.rename(self.tv_root, self.tv_root + '.offline')
            return answer

        with patch.object(self.engine, '_hold', side_effect=lose):
            self.assertNothingRestored(version, self.engine.restore([version]))
        self.assertFalse(os.path.exists(self.tv_root))

    def test_a_missing_title_in_a_library_that_can_be_read_is_still_restored(self):
        version = self.kept()
        os.makedirs(os.path.join(self.tv_root, 'Other Show (2020)'))
        shutil.rmtree(os.path.join(self.tv_root, SHOW))
        ok, message, _detail = self.engine.restore([version])
        self.assertTrue(ok, message)
        self.assertTrue(os.path.isfile(os.path.join(self.season_dir, episode(1, 'only'))))


# ===========================================================================
# PR review, round two
# ===========================================================================

def _aged(folder, seconds=600):
    """Make a version folder look settled, so a check reads it."""
    then = time.time() - seconds
    os.utime(folder, (then, then))


class RoundTwoCase(EngineCase):
    def kept(self, name, text='kept'):
        return self.engine.displace([self.lib(name, text=text)], S.FILE_DELETE,
                                    label=SHOW)['versions'][0]

    def link_title(self):
        """Give the show a row in the title table, so its versions carry its id."""
        from models.media_title import MediaTitleStore
        self.engine.titles = MediaTitleStore(self.db)
        self.title_id = self.engine.titles.add_local('tvshows', SHOW)

    def rename_title(self, new_name, flat=False):
        """Rename the show's folder, as a library manager does, and tell the title table."""
        os.rename(os.path.join(self.tv_root, SHOW), os.path.join(self.tv_root, new_name))
        self.season_dir = os.path.join(self.tv_root, new_name, SEASON)
        if flat:
            os.rmdir(self.season_dir)
            self.season_dir = os.path.join(self.tv_root, new_name)
        self.engine.titles.set_folder(self.title_id, 'tvshows', new_name)


class RenamedTitleRestoreTests(RoundTwoCase):
    """Two kept versions of one episode, kept under two names of the same title."""

    def test_the_same_episode_cannot_go_back_twice(self):
        self.link_title()
        first = self.kept(episode(1, 'old'))
        self.rename_title('Renamed Example Show (2024)')
        second = self.kept(episode(1, 'new'))
        self.assertNotEqual(self.captures.get(first)['slot_key'],
                            self.captures.get(second)['slot_key'])
        plan = self.engine.plan_restore([first, second])
        self.assertIn('Only one can be in the library', plan['blocked'])
        before = self.snapshot()
        self.assertFalse(self.engine.restore([first, second])[0])
        self.assertEqual(self.snapshot(), before)

    def test_not_when_the_title_keeps_its_episodes_elsewhere_now_either(self):
        """Renamed, and the season folder is gone: the two would land in two folders."""
        self.link_title()
        first = self.kept(episode(1, 'old'))
        self.rename_title('Another Example (2024)', flat=True)
        second = self.kept(episode(1, 'new'))
        self.assertTrue(self.engine.plan_restore([first, second])['blocked'])

    def test_a_range_and_one_of_its_middle_episodes_cannot_go_back_together(self):
        self.link_title()
        whole = self.kept(f"{SHOW} - S01E01-E03 - Range.mkv")
        self.rename_title('Example Show Alternative (2024)')
        middle = self.kept(episode(2, 'single'))
        other = self.kept(episode(4, 'single'))
        self.assertFalse(self.engine.plan_restore([whole, other])['blocked'])
        plan = self.engine.plan_restore([whole, middle])
        self.assertIn('S01E02', plan['blocked'])

    def test_different_episodes_of_a_renamed_title_still_go_back_together(self):
        self.link_title()
        first = self.kept(episode(1, 'old'))
        self.rename_title('Renamed Example Show (2024)')
        second = self.kept(episode(2, 'new'))
        ok, message, _detail = self.engine.restore([first, second])
        self.assertTrue(ok, message)
        self.assertEqual(sorted(os.listdir(self.season_dir)),
                         [episode(1, 'old'), episode(2, 'new')])


class UndoBringsAnEpisodeBackTwiceTests(RoundTwoCase):
    """A single episode restored over a file that held more than that episode."""

    def restored_over(self, wide):
        version = self.kept(episode(1, 'single'))
        self.lib(wide, text='shared')
        ok, message, detail = self.engine.restore([version])
        self.assertTrue(ok, message)
        return detail['run_id']

    def test_it_is_refused_when_the_other_episode_was_downloaded_again(self):
        run_id = self.restored_over(f"{SHOW} - S01E01E02 - Double.mkv")
        self.lib(episode(2, 'later'), text='later')
        before = self.snapshot()
        ok, message, _detail = self.engine.undo(run_id)
        self.assertFalse(ok)
        self.assertIn('S01E02', message)
        self.assertIn('twice', message)
        self.assertEqual(self.snapshot(), before)
        state = self.engine.undo_state(self.store.get(run_id))
        self.assertFalse(state['available'])
        self.assertIn(episode(2, 'later'), state['reason'])

    def test_it_is_refused_for_the_middle_of_a_range_too(self):
        run_id = self.restored_over(f"{SHOW} - S01E01-E03 - Range.mkv")
        self.lib(episode(2, 'later'), text='later')
        self.assertFalse(self.engine.undo(run_id)[0])

    def test_it_is_refused_when_the_file_arrives_after_the_folder_is_locked(self):
        run_id = self.restored_over(f"{SHOW} - S01E01-E03 - Range.mkv")
        real = self.engine._hold

        def later(*args, **kwargs):
            answer = real(*args, **kwargs)
            self.lib(episode(2, 'later'), text='later')
            return answer

        with patch.object(self.engine, '_hold', side_effect=later):
            self.assertFalse(self.engine.undo(run_id)[0])
        self.assertEqual(sorted(os.listdir(self.season_dir)),
                         [episode(1, 'single'), episode(2, 'later')])

    def test_another_episode_in_the_folder_does_not_stop_it(self):
        run_id = self.restored_over(f"{SHOW} - S01E01-E03 - Range.mkv")
        self.lib(episode(4, 'later'), text='unrelated')
        ok, message, _detail = self.engine.undo(run_id)
        self.assertTrue(ok, message)
        self.assertEqual(sorted(os.listdir(self.season_dir)),
                         [f"{SHOW} - S01E01-E03 - Range.mkv", episode(4, 'later')])


class CheckNowFileByFileTests(RoundTwoCase):
    """The check compares each kept file, not the count and the total size."""

    def listed(self, version):
        return {row['relative_path']: row['file_size'] for row in self.captures.files(version)}

    def test_a_kept_file_renamed_inside_its_folder_is_read_again(self):
        version = self.kept(episode(1, 'old'))
        folder = self.version_dir(version)
        os.rename(os.path.join(folder, episode(1, 'old')),
                  os.path.join(folder, episode(1, 'new')))
        _aged(folder)
        report = self.engine.check(asked=True, deep=True)
        self.assertEqual(len(report['reread']), 1)
        self.assertEqual(list(self.listed(version)), [episode(1, 'new')])
        ok, message, _detail = self.engine.restore([version])
        self.assertTrue(ok, message)
        self.assertTrue(os.path.isfile(os.path.join(self.season_dir, episode(1, 'new'))))

    def test_two_files_that_changed_size_with_the_same_total_are_read_again(self):
        names = [episode(1, 'old'), episode(1, 'old', 'srt')]
        version = self.engine.displace([self.lib(name, text='abcd') for name in names],
                                       S.FILE_DELETE, label=SHOW)['versions'][0]
        folder = self.version_dir(version)
        Path(folder, names[0]).write_bytes(b'a')
        Path(folder, names[1]).write_bytes(b'1234567')
        for name in names:
            os.utime(os.path.join(folder, name), (time.time() - 600,) * 2)
        _aged(folder)
        self.engine.check(asked=True, deep=True)
        self.assertEqual(sorted(self.listed(version).values()), [1, 7])

    def test_a_folder_that_cannot_be_read_in_full_keeps_its_entry_as_it_is(self):
        version = self.kept(episode(1, 'old'))
        folder = self.version_dir(version)
        os.rename(os.path.join(folder, episode(1, 'old')),
                  os.path.join(folder, episode(1, 'new')))
        _aged(folder)
        real = file_facts.read_version

        def partly(path):
            found, readable = real(path)
            return found, readable and os.path.normpath(path) != os.path.normpath(folder)

        with patch.object(file_facts, 'read_version', side_effect=partly):
            report = self.engine.check(asked=True, deep=True)
        self.assertEqual(report['reread'], [])
        self.assertFalse(report['in_step'])
        self.assertIn('could not be read', report['not_listed'][0]['why'])
        self.assertEqual(list(self.listed(version)), [episode(1, 'old')])
        self.assertIsNotNone(self.captures.get(version))

    def test_a_file_renamed_to_another_episode_counts_against_neither(self):
        """Filed under episode 1, named as episode 2: nobody can tell which it is."""
        old_one = self.kept(episode(1, 'keep'))
        old_two = self.kept(episode(2, 'keep'))
        for version in (old_one, old_two):
            self.age(version, self.days_ago(20))
        for tag in ('a', 'b'):
            folder = self.version_dir(self.kept(episode(1, tag)))
            os.rename(os.path.join(folder, episode(1, tag)),
                      os.path.join(folder, episode(2, tag)))
            _aged(folder)
        self.engine.check(asked=True, deep=True)
        self.assertEqual(self.engine.auto_delete()['deleted'], [])
        self.assertEqual(self.engine.auto_delete(max_gb=0.000001)['deleted'], [])
        for version in (old_one, old_two):
            self.assertIsNotNone(self.captures.get(version))


class CompareWithTheRestoreTargetTests(EngineCase):
    """Compare reads the library file a restore would swap with."""

    def setUp(self):
        super().setUp()
        self.readers = _Readers()
        self.engine.media_tools = self.readers
        self.folder = os.path.join(self.movie_root, FILM)

    def kept_feature(self):
        target = touch(os.path.join(self.folder, 'Feature.mkv'), text='old')
        return self.engine.displace([target], S.FILE_DELETE, label=FILM)['versions'][0], target

    def test_a_trailer_that_sorts_first_is_not_the_movie(self):
        version, target = self.kept_feature()
        touch(os.path.join(self.folder, 'A-trailer.mkv'), text='trailer')
        touch(target, text='current')
        planned = self.engine.plan_restore([version])['displaced']
        self.assertEqual([entry['path'] for entry in planned], [target])
        result = self.engine.compare(version)
        self.assertEqual(result['current_file'], 'Feature.mkv')
        self.assertIsNone(result['note'])
        self.assertEqual(self.readers.library, [('local', 'movies', f"{FILM}/Feature.mkv")])
        self.engine.forget_links()
        link = self.engine.link_of(self.captures.get(version))
        self.assertEqual(link['current']['name'], 'Feature.mkv')

    def test_several_videos_and_none_with_its_name_is_said_not_guessed(self):
        version, _target = self.kept_feature()
        for name in ('A-trailer.mkv', 'Feature - Other Cut.mkv'):
            touch(os.path.join(self.folder, name), text=name)
        self.assertEqual(self.engine.plan_restore([version])['displaced'], [])
        result = self.engine.compare(version)
        self.assertIsNone(result['current'])
        self.assertIsNone(result['current_file'])
        self.assertIn('2 videos', result['note'])
        self.assertEqual(self.readers.library, [])

    def test_the_only_video_is_the_movie_whatever_it_is_called(self):
        version, _target = self.kept_feature()
        touch(os.path.join(self.folder, 'Feature - Upgraded.mkv'), text='new')
        self.assertEqual(self.engine.compare(version)['current_file'],
                         'Feature - Upgraded.mkv')


class AutoDeleteQueueTests(RoundTwoCase):
    """The queue on the Backups page is the rule's own answer."""

    def aged(self, name, days):
        version = self.kept(name)
        self.age(version, self.days_ago(days))
        return version

    def listed(self, days=7):
        return self.engine.auto_delete_queue(days)

    def ids(self, queue, due_now=None):
        return [item['version']['capture_id'] for item in queue['items']
                if due_now is None or item['due_now'] is due_now]

    def test_due_now_is_what_the_next_run_removes(self):
        old = self.aged(episode(1, 'a'), 30)
        self.aged(episode(1, 'b'), 20)
        self.aged(episode(1, 'c'), 10)
        queue = self.listed(0)
        self.assertEqual(self.ids(queue), [old])
        self.assertEqual((queue['due_now_count'], queue['soon_count']), (1, 0))
        item = queue['items'][0]
        self.assertTrue(item['due_now'])
        self.assertEqual(item['rule'], 'keep')
        self.assertEqual(item['version']['files'][0]['name'], episode(1, 'a'))
        preview = self.engine.auto_delete_preview()
        self.assertEqual(self.ids(queue), [c['capture_id'] for c in preview['candidates']])
        self.assertEqual(self.engine.auto_delete()['deleted'], [old])

    def test_what_comes_later_is_listed_with_its_date_and_is_not_due(self):
        soon = self.aged(episode(2, 'a'), 5)             # the grace period ends in 2 days
        self.aged(episode(2, 'b'), 4)
        self.aged(episode(2, 'c'), 3)
        self.assertEqual(self.ids(self.listed(0)), [])
        self.assertEqual(self.ids(self.listed(1)), [])
        queue = self.listed(3)
        self.assertEqual(self.ids(queue), [soon])
        self.assertEqual((queue['due_now_count'], queue['soon_count']), (0, 1))
        item = queue['items'][0]
        self.assertFalse(item['due_now'])
        ends = datetime.fromisoformat(item['eligible_at'].replace('Z', '+00:00'))
        left = (ends - datetime.now(timezone.utc)).total_seconds() / 86400
        self.assertTrue(1.9 < left < 2.1, left)
        self.assertEqual(self.engine.auto_delete()['deleted'], [])

    def test_a_double_episode_stays_out_while_one_of_its_episodes_has_no_other_copy(self):
        self.aged(f"{SHOW} - S01E01E02 - Double.mkv", 10)
        self.kept(episode(1, 'later'))
        self.kept(episode(1, 'latest'))
        queue = self.listed(30)
        self.assertEqual(self.ids(queue, due_now=True), [])
        self.assertEqual(queue['due_now_count'],
                         self.engine.auto_delete_preview()['candidate_count'])
        self.assertEqual(self.ids(queue), [])

    def test_side_files_kept_later_do_not_put_the_only_video_in_the_queue(self):
        self.aged(episode(1, 'only'), 10)
        self.kept(episode(1, 'later', 'srt'))
        self.kept(episode(1, 'latest', 'nfo'))
        self.assertEqual(self.ids(self.listed(30)), [])

    def test_a_pinned_version_is_not_in_it(self):
        old = self.aged(episode(1, 'a'), 30)
        self.aged(episode(1, 'b'), 20)
        self.aged(episode(1, 'c'), 10)
        self.engine.set_pinned(old, True)
        self.assertEqual(self.ids(self.listed(30)), [])

    def test_the_size_limit_and_the_age_limit_are_part_of_it(self):
        old = self.aged(episode(1, 'a'), 30)
        newer = self.aged(episode(1, 'b'), 20)
        self.weigh(old, 2 * 1024 ** 3)
        self.assertEqual(self.ids(self.listed(30)), [])
        self.engine.save_auto_delete(max_gb=1)
        queue = self.listed(0)
        self.assertEqual([(i['version']['capture_id'], i['rule']) for i in queue['items']],
                         [(old, 'storage_cap')])
        self.engine.save_auto_delete(max_gb=0, max_age_days=25)
        self.assertEqual(self.ids(self.listed(0)), [old])
        later = self.listed(10)
        self.assertEqual(self.ids(later, due_now=False), [newer])
        self.assertEqual(later['items'][-1]['rule'], 'max_age')

    def test_the_far_end_is_ninety_days(self):
        self.assertEqual(self.listed(4000)['days'], 90)
        self.assertEqual(self.listed(-3)['days'], 0)


class KeepNewestBySelectionTests(RoundTwoCase):
    """An admin ticks versions and asks to keep the newest N of each movie or episode."""

    def aged(self, name, days):
        version = self.kept(name)
        self.age(version, self.days_ago(days))
        return version

    def going(self, ids, keep=1):
        preview = self.engine.keep_newest_preview(ids, keep)
        return [entry['capture_id'] for entry in preview['candidates']]

    def clean(self, ids, keep=1):
        return self.engine.keep_newest(ids, keep, approved=self.going(ids, keep))

    def test_the_older_ones_of_the_selection_go_and_the_newest_stays(self):
        old, mid, new = (self.aged(episode(1, tag), days)
                         for tag, days in (('a', 3), ('b', 2), ('c', 1)))
        other = self.aged(episode(2, 'a'), 3)
        ids = [old, mid, new, other]
        preview = self.engine.keep_newest_preview(ids, 1)
        self.assertEqual(sorted(self.going(ids)), sorted([old, mid]))     # no grace period
        self.assertEqual((preview['selected'], preview['staying']), (4, 2))
        self.assertEqual(sorted(self.going(ids, keep=2)), [old])
        result = self.clean(ids)
        self.assertEqual(sorted(result['deleted']), sorted([old, mid]))
        for version in (new, other):
            self.assertIsNotNone(self.captures.get(version))

    def test_only_a_ticked_version_can_go_but_every_version_is_counted(self):
        old, mid, new = (self.aged(episode(1, tag), days)
                         for tag, days in (('a', 3), ('b', 2), ('c', 1)))
        self.assertEqual(self.going([mid]), [mid])       # one newer copy exists, unticked
        self.assertEqual(self.going([new]), [])
        result = self.clean([mid])
        self.assertEqual(result['deleted'], [mid])
        self.assertIsNotNone(self.captures.get(old))

    def test_a_pinned_version_and_side_files_do_not_count_as_they_would_not_for_the_rule(self):
        video = self.aged(episode(1, 'only'), 3)
        subtitle = self.aged(episode(1, 'later', 'srt'), 2)
        info = self.aged(episode(1, 'latest', 'nfo'), 1)
        self.assertEqual(self.going([video, subtitle, info]), [])
        pinned = self.aged(episode(2, 'a'), 3)
        self.aged(episode(2, 'b'), 2)
        self.engine.set_pinned(pinned, True)
        self.assertEqual(self.going([pinned]), [])

    def test_a_double_episode_goes_only_when_each_of_its_episodes_has_newer_copies(self):
        double = self.aged(f"{SHOW} - S01E01E02 - Double.mkv", 5)
        self.aged(episode(1, 'later'), 2)
        self.assertEqual(self.going([double]), [])
        self.aged(episode(2, 'later'), 1)
        self.assertEqual(self.going([double]), [double])

    def test_the_same_title_under_two_names_is_one_title(self):
        self.link_title()
        old = self.aged(episode(1, 'old'), 3)
        self.rename_title('Renamed Example Show (2024)')
        self.aged(episode(1, 'new'), 1)
        self.assertEqual(self.going([old]), [old])

    def test_only_the_list_that_was_shown_is_removed(self):
        old, mid, _new = (self.aged(episode(1, tag), days)
                          for tag, days in (('a', 3), ('b', 2), ('c', 1)))
        ids = [old, mid]
        result = self.engine.keep_newest(ids, 1, approved=[old])
        self.assertEqual(result['deleted'], [old])
        self.assertEqual(result['not_previewed'], [mid])
        self.assertIsNotNone(self.captures.get(mid))

    def test_a_newer_copy_that_left_since_the_preview_saves_the_older_one(self):
        old = self.aged(episode(1, 'a'), 3)
        new = self.aged(episode(1, 'b'), 1)
        approved = self.going([old])
        self.assertEqual(approved, [old])
        os.unlink(os.path.join(self.version_dir(new), episode(1, 'b')))
        result = self.engine.keep_newest([old], 1, approved=approved)
        self.assertEqual(result['deleted'], [])
        self.assertIsNotNone(self.captures.get(old))

    def test_test_mode_deletes_nothing(self):
        old = self.aged(episode(1, 'a'), 3)
        self.aged(episode(1, 'b'), 1)
        with patch.dict(os.environ, {'TEST_MODE': '1'}):
            result = self.engine.keep_newest([old], 1, approved=[old])
        self.assertEqual(result['deleted'], [])
        self.assertIn('test mode', result['why'])
        self.assertIsNotNone(self.captures.get(old))


class BackupListPagingTests(RoundTwoCase):
    """The Backups list: whole titles a page at a time, and its filters."""

    def setUp(self):
        super().setUp()
        self.versions = {}
        for show, names in (('Alpha Show (2020)', [episode(1, 'a'), episode(2, 'a')]),
                            ('Bravo Show (2021)', [episode(1, 'b')]),
                            ('Charlie Show (2022)', [episode(1, 'c'),
                                                     f"{SHOW} - S02E01 - c.mkv"])):
            for name in names:
                folder = os.path.join(self.tv_root, show,
                                      'Season 02' if 'S02' in name else SEASON)
                path = touch(os.path.join(folder, name),
                             text=name * (3 if 'Bravo' in show else 1))
                self.versions[(show, name)] = self.engine.displace(
                    [path], S.FILE_DELETE, label=show)['versions'][0]
        self.engine.forget_links()

    def page(self, **options):
        return self.engine.index_view(**options)

    def titles(self, answer):
        return list(dict.fromkeys(entry['title_folder'] for entry in answer['versions']))

    def test_a_page_is_whole_titles_and_every_title_can_be_reached(self):
        first = self.page(titles_limit=2)
        self.assertEqual((first['total'], first['titles_total'], first['titles_shown']),
                         (5, 3, 2))
        self.assertEqual(self.titles(first), ['Charlie Show (2022)', 'Bravo Show (2021)'])
        self.assertEqual(len(first['versions']), 3)
        rest = self.page(titles_limit=2, titles_offset=2)
        self.assertEqual(self.titles(rest), ['Alpha Show (2020)'])
        self.assertEqual(len(rest['versions']), 2)
        self.assertEqual(self.page(titles_limit=2, titles_offset=4)['versions'], [])

    def test_newest_first_holds_for_a_file_kept_on_the_whole_second(self):
        second = datetime(2040, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        moments = iter([second, second + timedelta(milliseconds=400)])
        with patch('services.backups.sorter.new_capture_id',
                   lambda ref, moment=None: new_capture_id(ref, moment or next(moments))):
            earlier, later = [self.engine.displace(
                [touch(os.path.join(self.tv_root, SHOW, SEASON, episode(1, name)))],
                S.FILE_DELETE, label=SHOW)['versions'][0] for name in ('x', 'y')]
        self.assertEqual([entry['capture_id'] for entry in self.page(limit=2)['versions']],
                         [later, earlier])

    def test_largest_first_is_sorted_over_everything_not_over_one_page(self):
        answer = self.page(titles_limit=1, sort='size')
        self.assertEqual(self.titles(answer), ['Bravo Show (2021)'])
        everything = self.page(titles_limit=50, sort='size')
        sizes = {}
        for entry in everything['versions']:
            sizes[entry['title_folder']] = (sizes.get(entry['title_folder'], 0)
                                            + entry['total_size'])
        self.assertEqual(list(sizes.values()), sorted(sizes.values(), reverse=True))

    def test_without_title_paging_the_old_version_paging_still_answers(self):
        answer = self.page(limit=2)
        self.assertEqual(len(answer['versions']), 2)
        self.assertNotIn('titles_total', answer)

    def test_a_title_a_season_and_an_episode_narrow_the_list(self):
        charlie = self.page(title='charlie show (2022)')
        self.assertEqual(charlie['total'], 2)
        self.assertEqual(sorted(charlie['counts']['by_season']), ['1', '2'])
        second = self.page(title='Charlie Show (2022)', season=2)
        self.assertEqual([entry['season_number'] for entry in second['versions']], [2])
        # The seasons on offer are what the other filters leave, not what the season leaves.
        self.assertEqual(sorted(second['counts']['by_season']), ['1', '2'])
        one = self.page(title='Alpha Show (2020)', episode='S01E02')
        self.assertEqual([entry['capture_id'] for entry in one['versions']],
                         [self.versions[('Alpha Show (2020)', episode(2, 'a'))]])
        self.assertEqual(self.page(episode='movie')['total'], 0)

    def test_an_episode_inside_a_file_with_several_is_found(self):
        whole = self.kept(f"{SHOW} - S01E01-E03 - Range.mkv")
        self.engine.forget_links()
        for code in ('S01E01', 'S01E02', 'S01E03'):
            found = self.page(title=SHOW, episode=code)
            self.assertEqual([entry['capture_id'] for entry in found['versions']],
                             [whole], code)
        self.assertEqual(self.page(title=SHOW, episode='S01E04')['total'], 0)

    def test_the_versions_of_the_same_episode_as_one_version(self):
        whole = self.kept(f"{SHOW} - S01E01-E03 - Range.mkv")
        middle = self.kept(episode(2, 'single'))
        other = self.kept(episode(4, 'single'))
        self.engine.forget_links()
        same = [entry['capture_id'] for entry in self.page(same_as=middle)['versions']]
        self.assertEqual(sorted(same), sorted([whole, middle]))
        self.assertEqual([entry['capture_id']
                          for entry in self.page(same_as=other)['versions']], [other])
        # All of them, whatever the page size: the details pop-up lists every one.
        self.assertEqual(len(self.page(same_as=middle, limit=1)['versions']), 2)


if __name__ == '__main__':
    unittest.main()
