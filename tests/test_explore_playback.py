#!/usr/bin/env python3
"""
An Explore sync and someone watching (2.4.5).

The real executor on the real sync engine, with Jellyfin and the queue stood
in for. Until this was fixed, Explore moved the old files to Backups first and
asked Jellyfin afterwards: the watched file was already gone, the sync that
waited was reported as "could not start" and its moves put back, and the engine
still ran it later without them.

- nothing moves while a file the plan replaces is being watched;
- the waiting sync is an accepted one, not a failure, and it is the only one;
- when playback ends, or on Go now, exactly the approved files move and the
  copy starts;
- cancelled while it waits, it has moved nothing and never runs;
- a queue that refuses it gets the files put back.
"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from services.explore.executor import WAITING, ExploreExecutor  # noqa: E402
from services.jellyfin.playback import PlaybackGuard  # noqa: E402
from services.sync_engine import stages as S  # noqa: E402
from services.sync_engine.engine import PLAYBACK_MODE, PLAYBACK_RECHECK_SECONDS  # noqa: E402
from tests.test_playback_guard import (  # noqa: E402
    E11, IN_JELLYFIN, NEW_E01, NEW_E02, OLD_E01, OLD_E02, SHOW, FakeJellyfin, playing, write)
from tests.test_sync_engine import REMOTE_TV, EngineTestCase  # noqa: E402


class FakeLayout:
    def __init__(self, root):
        self.root = root

    def plans_dir(self, transfer_id):
        return os.path.join(self.root, 'plans', transfer_id)


class FakeBackups:
    def __init__(self, root):
        self.root = root
        self.layout = FakeLayout(root)

    def staging_dir(self, transfer_id):
        path = os.path.join(self.root, 'staging', transfer_id)
        os.makedirs(path, exist_ok=True)
        return path


class FakeStore:
    def __init__(self):
        self.recorded = {}

    def record_files(self, transfer_id, records):
        self.recorded.setdefault(transfer_id, []).extend(records)


class ExploreCase(EngineTestCase):

    def setUp(self):
        super().setUp()
        self.jellyfin = FakeJellyfin()
        self.engine.playback_guard = PlaybackGuard(
            lambda: self.jellyfin, self.config.get_destination_paths)
        self.dest = f"{self.config.get('TVSHOW_DEST_PATH')}/{SHOW}/Season 01"
        self.coordinator.sync_engine = self.engine
        self.coordinator.backups = FakeBackups(os.path.join(self.tmp.name, 'backups'))
        self.files = FakeStore()
        self.executor = ExploreExecutor(self.config, self.coordinator, self.files)
        write(self.here(OLD_E01), 'old one')
        write(self.here(OLD_E02), 'old two')

    def here(self, name):
        return os.path.join(self.dest, name)

    def staged(self, transfer_id, name):
        return os.path.join(self.coordinator.backups.staging_dir(transfer_id), name)

    def plan(self, pairs=((NEW_E01, OLD_E01),), also=(), mode='sync'):
        """An approved plan: each new file with the local one it replaces."""
        rels = [new for new, _old in pairs] + list(also)
        return {
            'plan_id': 'plan-1', 'media_type': 'tvshows', 'series': SHOW, 'safe': True,
            'exec': {'units': [{
                'season_label': 'Season 01', 'season_name': 'Season 01',
                'source_root': f"{REMOTE_TV}/{SHOW}/Season 01", 'dest_root': self.dest,
                'mode': mode, 'transfers': rels,
                'backups': [{'action': 'supersede', 'rel': new, 'local_rel': old,
                             'local_size': 7} for new, old in pairs if old],
                'sizes': {rel: 100 for rel in rels}, 'codes': {}, 'season_labels': {},
            }]},
        }

    def watch(self, name=OLD_E01):
        self.jellyfin.now_playing = [playing(f"{IN_JELLYFIN}/{name}")]

    def stop_watching(self):
        self.jellyfin.now_playing = []

    def later(self):
        self.clock.advance(PLAYBACK_RECHECK_SECONDS)
        self.tick()

    def runs(self):
        return self.store.list(limit=50)

    def only_run(self):
        runs = self.runs()
        self.assertEqual(len(runs), 1, 'one sync, and no second one behind it')
        return self.get_run(runs[0]['run_id'])


class WatchedTests(ExploreCase):

    def test_nothing_moves_while_the_old_file_is_being_watched(self):
        self.watch()
        ok, message, runs = self.executor.execute(self.plan())
        # Accepted, and said to be waiting: not a failure that runs later.
        self.assertTrue(ok, message)
        self.assertEqual(runs[0]['state'], WAITING)
        self.assertIn('1 waiting for playback to end', message)
        self.assertIn('Nothing has moved yet', message)
        run = self.only_run()
        self.assertEqual(run['state'], S.WAITING_STATE)
        self.assertEqual(run['ready_mode'], PLAYBACK_MODE)
        self.assertEqual(run['transfer_id'], runs[0]['transfer_id'])
        # The file being watched is where it was, and nothing was copied.
        self.assertTrue(os.path.isfile(self.here(OLD_E01)))
        self.assertFalse(os.path.exists(self.staged(runs[0]['transfer_id'], OLD_E01)))
        self.assertEqual(self.coordinator.started, [])
        self.assertEqual(self.files.recorded, {})
        self.assertIn(OLD_E01, self.stage(run['run_id'], S.SAFETY)['summary'])

    def test_when_playback_ends_the_approved_files_move_and_the_copy_starts(self):
        self.watch()
        _ok, _message, runs = self.executor.execute(
            self.plan(pairs=((NEW_E01, OLD_E01), (NEW_E02, OLD_E02)), also=(E11,)))
        transfer_id = runs[0]['transfer_id']
        # Something that arrives in the folder during the wait is not the plan's.
        write(self.here('Example Show - S01E03 - Charlie [WEBDL-1080p].mkv'), 'later')
        self.later()
        self.assertTrue(os.path.isfile(self.here(OLD_E01)), 'still watched: still here')

        self.stop_watching()
        self.later()
        run = self.only_run()
        self.assertEqual(run['state'], S.TRANSFERRING)
        self.assertEqual(self.coordinator.started, [transfer_id])
        for old in (OLD_E01, OLD_E02):
            self.assertFalse(os.path.exists(self.here(old)))
            self.assertTrue(os.path.isfile(self.staged(transfer_id, old)))
        self.assertTrue(os.path.isfile(
            self.here('Example Show - S01E03 - Charlie [WEBDL-1080p].mkv')))
        # The copy is held to the list that was approved.
        row = self.coordinator.transfer_model.get(transfer_id)
        with open(row['explore_files_from'], encoding='utf-8') as handle:
            self.assertEqual(handle.read().split('\n')[:-1], [NEW_E01, NEW_E02, E11])
        recorded = self.files.recorded[transfer_id]
        self.assertEqual([(r['action'], r['rel_path']) for r in recorded],
                         [('supersede', OLD_E01), ('supersede', OLD_E02),
                          ('fetch', NEW_E01), ('fetch', NEW_E02), ('fetch', E11)])
        self.assertEqual(recorded[0]['backup_path'], self.staged(transfer_id, OLD_E01))

    def test_cancelled_while_it_waits_it_has_moved_nothing_and_never_runs(self):
        self.watch()
        _ok, _message, runs = self.executor.execute(self.plan())
        run = self.only_run()
        self.assertTrue(self.engine.cancel_run(run['run_id']).ok)
        self.stop_watching()
        self.later()
        self.later()
        self.assertTrue(os.path.isfile(self.here(OLD_E01)))
        self.assertFalse(os.path.exists(self.staged(runs[0]['transfer_id'], OLD_E01)))
        self.assertEqual(self.coordinator.started, [])
        self.assertEqual(self.files.recorded, {})
        self.assertEqual(len(self.runs()), 1)

    def test_go_now_moves_the_files_and_starts(self):
        self.watch()
        _ok, _message, runs = self.executor.execute(self.plan())
        run = self.only_run()
        self.assertTrue(self.engine.go_now(run['run_id']).ok)
        self.tick()
        self.assertEqual(self.coordinator.started, [runs[0]['transfer_id']])
        self.assertTrue(os.path.isfile(self.staged(runs[0]['transfer_id'], OLD_E01)))

    def test_the_plan_survives_a_restart_during_the_wait(self):
        self.watch()
        _ok, _message, runs = self.executor.execute(self.plan())
        options = self.only_run()['options']
        self.assertEqual([move['rel_path'] for move in options['explore_moves']], [OLD_E01])
        self.assertEqual(options['playback_files'], [self.here(OLD_E01)])
        # A new process: the executor is built again and knows only the sync.
        self.engine.explore_moves = None
        ExploreExecutor(self.config, self.coordinator, self.files)
        self.stop_watching()
        self.later()
        self.assertTrue(os.path.isfile(self.staged(runs[0]['transfer_id'], OLD_E01)))
        self.assertEqual(self.coordinator.started, [runs[0]['transfer_id']])

    def test_a_file_an_arrival_writes_over_counts_too(self):
        # Same name here and there: rsync puts the new one in its place.
        write(self.here(E11), 'here already')
        self.watch(E11)
        ok, _message, runs = self.executor.execute(self.plan(pairs=(), also=(E11,)))
        self.assertTrue(ok)
        self.assertEqual(runs[0]['state'], WAITING)
        self.assertEqual(self.coordinator.started, [])

    def test_a_download_writes_over_nothing_so_it_is_not_held_for_that(self):
        write(self.here(E11), 'here already')
        self.watch(E11)
        ok, _message, runs = self.executor.execute(
            self.plan(pairs=(), also=(E11,), mode='download'))
        self.assertTrue(ok)
        self.assertEqual(runs[0]['state'], 'running')

    def test_someone_watching_a_file_the_plan_leaves_alone_does_not_hold_it(self):
        self.watch(OLD_E02)
        ok, _message, runs = self.executor.execute(self.plan())
        self.assertTrue(ok)
        self.assertEqual(runs[0]['state'], 'running')
        self.assertTrue(os.path.isfile(self.here(OLD_E02)))
        self.assertTrue(os.path.isfile(self.staged(runs[0]['transfer_id'], OLD_E01)))


class NobodyWatchingTests(ExploreCase):

    def test_the_files_move_as_the_queue_takes_it(self):
        ok, message, runs = self.executor.execute(self.plan())
        self.assertTrue(ok, message)
        self.assertEqual(runs[0]['state'], 'running')
        self.assertNotIn('waiting for playback', message)
        transfer_id = runs[0]['transfer_id']
        self.assertFalse(os.path.exists(self.here(OLD_E01)))
        self.assertTrue(os.path.isfile(self.staged(transfer_id, OLD_E01)))
        self.assertEqual(self.files.recorded[transfer_id][0]['rel_path'], OLD_E01)
        self.assertEqual(self.only_run()['state'], S.TRANSFERRING)

    def test_a_queue_that_refuses_it_gets_the_files_put_back(self):
        with patch.object(self.coordinator, 'start_transfer', return_value=(False, 'refused')):
            ok, message, runs = self.executor.execute(self.plan())
        self.assertFalse(ok)
        self.assertIn('could not start', message)
        self.assertEqual(runs, [])
        self.assertTrue(os.path.isfile(self.here(OLD_E01)))
        self.assertEqual(self.files.recorded, {})
        self.assertEqual(self.only_run()['state'], S.FAILED_STATE)

    def test_a_move_that_fails_stops_the_sync_and_puts_back_what_moved(self):
        real_move = __import__('shutil').move

        def move(source, target):
            if source.endswith(OLD_E02):
                raise OSError('disk full')
            return real_move(source, target)

        with patch('services.explore.executor.shutil.move', side_effect=move):
            ok, message, _runs = self.executor.execute(
                self.plan(pairs=((NEW_E01, OLD_E01), (NEW_E02, OLD_E02))))
        self.assertFalse(ok)
        self.assertIn('disk full', message)
        self.assertTrue(os.path.isfile(self.here(OLD_E01)))
        self.assertTrue(os.path.isfile(self.here(OLD_E02)))
        self.assertEqual(self.coordinator.started, [])

    def test_a_path_outside_the_library_is_refused_before_anything_is_asked(self):
        plan = self.plan()
        plan['exec']['units'][0]['backups'][0]['local_rel'] = '../../outside.mkv'
        ok, _message, _runs = self.executor.execute(plan)
        self.assertFalse(ok)
        self.assertEqual(self.runs(), [])
        self.assertTrue(os.path.isfile(self.here(OLD_E01)))

    def test_a_rehearsal_moves_nothing(self):
        with patch('services.explore.executor.test_mode_enabled', return_value=True):
            ok, _message, runs = self.executor.execute(self.plan())
        self.assertTrue(ok)
        self.assertTrue(os.path.isfile(self.here(OLD_E01)))
        self.assertFalse(os.path.exists(self.staged(runs[0]['transfer_id'], OLD_E01)))


if __name__ == '__main__':
    unittest.main()
