#!/usr/bin/env python3
"""
An Explore sync and someone watching.

The real executor on the real sync engine and the real Backup Engine, with
Jellyfin and the queue stood in for.

- nothing is asked of Backups while a file the plan replaces is being watched;
- the waiting sync is an accepted one, not a failure, and it is the only one;
- when playback ends, or on Go now, the copy starts and the Backup Engine is
  told exactly the approved files. They stay in the library until the copy has
  ended and their replacements are on disk;
- cancelled while it waits, it has moved nothing and never runs;
- a queue that refuses it leaves the library as it was.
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
from tests.test_backup_engine import Stack  # noqa: E402
from tests.test_sync_engine import REMOTE_TV, EngineTestCase  # noqa: E402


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
        self.config.values['BACKUP_PATH'] = os.path.join(self.tmp.name, 'backups')
        self.backup = Stack(self.tmp.name, transfers=self.coordinator.transfer_model,
                            libraries=self.config,
                            coordinator=self.coordinator).attach(self.coordinator)
        self.files = FakeStore()
        self.executor = ExploreExecutor(self.config, self.coordinator, self.files)
        write(self.here(OLD_E01), 'old one')
        write(self.here(OLD_E02), 'old two')

    def here(self, name):
        return os.path.join(self.dest, name)

    def staged(self, transfer_id, name):
        """Where this copy's tray would hold the file."""
        return os.path.join(self.backup.engine.tray(transfer_id), name)

    def expected(self, transfer_id):
        """The Backup Engine's run for this copy, or None."""
        runs = [run for run in self.backup.runs('explore')
                if run.get('transfer_id') == transfer_id]
        self.assertLessEqual(len(runs), 1, 'one backup run for one copy')
        return runs[0] if runs else None

    def copy_ends(self, transfer_id, arrived=(), status='completed'):
        """The copy ended with these new files on disk: the Backup Engine settles it."""
        for name in arrived:
            write(self.here(name), 'new')
        self.coordinator.transfer_model.update(transfer_id, {'status': status})
        return self.backup.engine.settle_transfer(transfer_id, status)

    def plan(self, pairs=((NEW_E01, OLD_E01),), also=(), mode='sync'):
        """An approved plan: each new file with the local one it replaces."""
        rels = [new for new, _old in pairs] + list(also)
        return {
            'plan_id': 'plan-1', 'media_type': 'tvshows', 'series': SHOW, 'safe': True,
            'exec': {'units': [{
                'season_label': 'Season 01', 'season_name': 'Season 01', 'folder_name': SHOW,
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
        # The file being watched is where it was, and nothing was copied or
        # asked of Backups.
        self.assertTrue(os.path.isfile(self.here(OLD_E01)))
        self.assertIsNone(self.expected(runs[0]['transfer_id']))
        self.assertEqual(self.coordinator.started, [])
        self.assertEqual(self.files.recorded, {})
        self.assertIn(OLD_E01, self.stage(run['run_id'], S.SAFETY)['summary'])

    def test_when_playback_ends_the_copy_starts_and_the_approved_files_move_after_it(self):
        self.watch()
        _ok, _message, runs = self.executor.execute(
            self.plan(pairs=((NEW_E01, OLD_E01), (NEW_E02, OLD_E02)), also=(E11,)))
        transfer_id = runs[0]['transfer_id']
        # Something that arrives in the folder during the wait is not the plan's.
        other = 'Example Show - S01E03 - Charlie [WEBDL-1080p].mkv'
        write(self.here(other), 'later')
        self.later()
        self.assertTrue(os.path.isfile(self.here(OLD_E01)), 'still watched: still here')
        self.assertIsNone(self.expected(transfer_id))

        self.stop_watching()
        self.later()
        run = self.only_run()
        self.assertEqual(run['state'], S.TRANSFERRING)
        self.assertEqual(self.coordinator.started, [transfer_id])
        # New file first, old file after: the copy is running and both old
        # files are still in the library, written down for when it ends.
        for old in (OLD_E01, OLD_E02):
            self.assertTrue(os.path.isfile(self.here(old)))
        self.assertEqual(self.expected(transfer_id)['state'], 'waiting')
        # The copy is held to the list that was approved.
        row = self.coordinator.transfer_model.get(transfer_id)
        with open(row['explore_files_from'], encoding='utf-8') as handle:
            self.assertEqual(handle.read().split('\n')[:-1], [NEW_E01, NEW_E02, E11])
        recorded = self.files.recorded[transfer_id]
        self.assertEqual([(r['action'], r['rel_path']) for r in recorded],
                         [('supersede', OLD_E01), ('supersede', OLD_E02),
                          ('fetch', NEW_E01), ('fetch', NEW_E02), ('fetch', E11)])
        self.assertEqual(recorded[0]['backup_path'], self.staged(transfer_id, OLD_E01))

        # The copy ends with both new files in place: exactly the two approved
        # old files become kept versions.
        result = self.copy_ends(transfer_id, arrived=(NEW_E01, NEW_E02, E11))
        self.assertEqual(len(result['moved']), 2)
        for old in (OLD_E01, OLD_E02):
            self.assertFalse(os.path.exists(self.here(old)))
        self.assertEqual(self.backup.kept_files(),
                         sorted(f"{SHOW}/Season 01/{old}" for old in (OLD_E01, OLD_E02)))
        self.assertTrue(os.path.isfile(self.here(other)))
        self.assertEqual(self.expected(transfer_id)['state'], 'completed')

    def test_cancelled_while_it_waits_it_has_moved_nothing_and_never_runs(self):
        self.watch()
        _ok, _message, runs = self.executor.execute(self.plan())
        run = self.only_run()
        self.assertTrue(self.engine.cancel_run(run['run_id']).ok)
        self.stop_watching()
        self.later()
        self.later()
        self.assertTrue(os.path.isfile(self.here(OLD_E01)))
        self.assertIsNone(self.expected(runs[0]['transfer_id']))
        self.assertEqual(self.backup.versions(), [])
        self.assertEqual(self.coordinator.started, [])
        self.assertEqual(self.files.recorded, {})
        self.assertEqual(len(self.runs()), 1)

    def test_sync_again_still_replaces_the_old_files(self):
        # Without the approved list the new files would arrive and the old ones
        # stay beside them.
        self.watch()
        self.executor.execute(self.plan())
        first = self.only_run()
        self.assertTrue(self.engine.cancel_run(first['run_id']).ok)
        self.stop_watching()
        again = self.engine.sync_again(first['run_id'])
        self.assertTrue(again.ok, again.message)
        self.tick()
        run = self.engine.store.get(again.run_id)
        self.assertEqual(run['options']['playback_files'], [self.here(OLD_E01)])
        self.assertEqual(self.expected(run['transfer_id'])['state'], 'waiting')
        self.copy_ends(run['transfer_id'], arrived=(NEW_E01,))
        self.assertEqual(self.backup.kept_files(), [f"{SHOW}/Season 01/{OLD_E01}"])

    def test_go_now_starts_the_copy_and_tells_backups_what_it_replaces(self):
        self.watch()
        _ok, _message, runs = self.executor.execute(self.plan())
        run = self.only_run()
        self.assertTrue(self.engine.go_now(run['run_id']).ok)
        self.tick()
        transfer_id = runs[0]['transfer_id']
        self.assertEqual(self.coordinator.started, [transfer_id])
        self.assertEqual(self.expected(transfer_id)['state'], 'waiting')
        self.assertTrue(os.path.isfile(self.here(OLD_E01)), 'not before its replacement')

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
        transfer_id = runs[0]['transfer_id']
        self.assertEqual(self.coordinator.started, [transfer_id])
        self.assertEqual(self.expected(transfer_id)['state'], 'waiting')
        # And the list it was approved with is the one that is settled.
        self.copy_ends(transfer_id, arrived=(NEW_E01,))
        self.assertEqual(self.backup.kept_files(), [f"{SHOW}/Season 01/{OLD_E01}"])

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
        self.assertEqual(self.expected(runs[0]['transfer_id'])['state'], 'waiting')


class NobodyWatchingTests(ExploreCase):

    def test_backups_is_told_as_the_queue_takes_it_and_moves_after_the_copy(self):
        ok, message, runs = self.executor.execute(self.plan())
        self.assertTrue(ok, message)
        self.assertEqual(runs[0]['state'], 'running')
        self.assertNotIn('waiting for playback', message)
        transfer_id = runs[0]['transfer_id']
        self.assertTrue(os.path.isfile(self.here(OLD_E01)), 'the copy has not ended yet')
        self.assertFalse(os.path.exists(self.staged(transfer_id, OLD_E01)))
        self.assertEqual(self.expected(transfer_id)['state'], 'waiting')
        self.assertEqual(self.files.recorded[transfer_id][0]['rel_path'], OLD_E01)
        self.assertEqual(self.only_run()['state'], S.TRANSFERRING)

        self.copy_ends(transfer_id, arrived=(NEW_E01,))
        self.assertFalse(os.path.exists(self.here(OLD_E01)))
        self.assertEqual(self.backup.kept_files(), [f"{SHOW}/Season 01/{OLD_E01}"])

    def test_a_copy_that_brought_nothing_leaves_the_old_file_where_it_is(self):
        _ok, _message, runs = self.executor.execute(self.plan())
        transfer_id = runs[0]['transfer_id']
        result = self.copy_ends(transfer_id, status='failed')
        self.assertEqual(result['moved'], [])
        self.assertTrue(os.path.isfile(self.here(OLD_E01)))
        self.assertEqual(self.backup.versions(), [])
        self.assertNotEqual(self.expected(transfer_id)['state'], 'waiting')

    def test_a_queue_that_refuses_it_leaves_the_library_as_it_was(self):
        with patch.object(self.coordinator, 'start_transfer', return_value=(False, 'refused')):
            ok, message, runs = self.executor.execute(self.plan())
        self.assertFalse(ok)
        self.assertIn('could not start', message)
        self.assertEqual(runs, [])
        self.assertTrue(os.path.isfile(self.here(OLD_E01)))
        self.assertEqual(self.files.recorded, {})
        self.assertEqual(self.only_run()['state'], S.FAILED_STATE)
        # Backups is not left waiting for a copy that will never end.
        self.assertNotIn('waiting', [run['state'] for run in self.backup.runs()])
        self.assertEqual(self.backup.versions(), [])

    def nested(self, name):
        """A file stranded in a folder that has its own name."""
        path = os.path.join(self.dest, name, name)
        write(path, 'stranded')
        return path

    def test_a_queue_that_refuses_it_gets_a_set_aside_file_put_back(self):
        # The one file that cannot wait: it sits where the new file must land.
        stranded = self.nested(NEW_E01)
        plan = self.plan(pairs=((NEW_E01, f"{NEW_E01}/{NEW_E01}"),))
        with patch.object(self.coordinator, 'start_transfer', return_value=(False, 'refused')):
            ok, _message, _runs = self.executor.execute(plan)
        self.assertFalse(ok)
        self.assertTrue(os.path.isfile(stranded))
        self.assertEqual(self.backup.versions(), [])

    def test_a_set_aside_that_fails_stops_the_sync_and_puts_back_what_moved(self):
        first, second = self.nested(NEW_E01), self.nested(NEW_E02)
        from services.backups import files as file_facts
        real_move = file_facts.move_file

        def move(source, target):
            if source == second:
                raise OSError('disk full')
            return real_move(source, target)

        with patch('services.backup_engine.intake.file_facts.move_file', side_effect=move):
            ok, message, _runs = self.executor.execute(self.plan(pairs=(
                (NEW_E01, f"{NEW_E01}/{NEW_E01}"), (NEW_E02, f"{NEW_E02}/{NEW_E02}"))))
        self.assertFalse(ok)
        self.assertIn('disk full', message)
        self.assertTrue(os.path.isfile(first))
        self.assertTrue(os.path.isfile(second))
        self.assertEqual(self.coordinator.started, [])
        self.assertNotIn('waiting', [run['state'] for run in self.backup.runs()])

    def test_a_path_outside_the_library_is_refused_before_anything_is_asked(self):
        plan = self.plan()
        plan['exec']['units'][0]['backups'][0]['local_rel'] = '../../outside.mkv'
        ok, _message, _runs = self.executor.execute(plan)
        self.assertFalse(ok)
        self.assertEqual(self.runs(), [])
        self.assertEqual(self.backup.runs(), [])
        self.assertTrue(os.path.isfile(self.here(OLD_E01)))

    def test_a_rehearsal_moves_nothing(self):
        # Test mode: the whole flow runs and reports, and no file is touched,
        # not even once the "copy" has ended with the new file in place.
        with patch.dict(os.environ, {'TEST_MODE': '1'}):
            ok, _message, runs = self.executor.execute(self.plan())
            self.assertTrue(ok)
            transfer_id = runs[0]['transfer_id']
            self.copy_ends(transfer_id, arrived=(NEW_E01,))
        self.assertTrue(os.path.isfile(self.here(OLD_E01)))
        self.assertFalse(os.path.exists(self.staged(transfer_id, OLD_E01)))
        self.assertEqual(self.backup.versions(), [])

class RetryTests(ExploreCase):
    """A download blocked by a same-named folder, tried again after it failed."""

    def setUp(self):
        super().setUp()
        self.blocker = os.path.join(self.dest, NEW_E01, NEW_E01)
        write(self.blocker, 'stranded')
        ok, message, runs = self.executor.execute(
            self.plan(pairs=((NEW_E01, f"{NEW_E01}/{NEW_E01}"),)))
        self.assertTrue(ok, message)
        self.transfer_id = runs[0]['transfer_id']
        self.assertFalse(os.path.exists(self.blocker), 'set aside: it is in the way')

    def fails(self):
        """The copy ends with nothing: the file goes back, the sync closes."""
        self.backup.engine.settle_transfer(self.transfer_id, 'failed')
        self.coordinator.finish(self.transfer_id, 'failed')
        with open(self.blocker, encoding='utf-8') as handle:
            self.assertEqual(handle.read(), 'stranded')

    def retry(self):
        result = self.engine.restart_transfer(self.transfer_id)
        self.assertTrue(result.ok, result.message)
        self.tick()
        return result

    def test_a_retry_sets_the_file_in_the_way_aside_again(self):
        self.fails()
        self.retry()
        self.assertEqual(self.coordinator.requeued, [self.transfer_id])
        self.assertFalse(os.path.exists(os.path.join(self.dest, NEW_E01)),
                         'the new file can land now')
        # Failing once more puts it back once more.
        self.coordinator.launch(self.transfer_id)
        self.fails()
        self.assertEqual(self.backup.versions(), [])

        # And when the new file does arrive, the old one is a kept version.
        self.retry()
        self.coordinator.launch(self.transfer_id)
        write(self.here(NEW_E01), 'new')
        self.backup.engine.settle_transfer(self.transfer_id, 'completed')
        self.coordinator.finish(self.transfer_id, 'completed')
        self.assertTrue(os.path.isfile(self.here(NEW_E01)))
        kept, = self.backup.kept_files()
        self.assertTrue(kept.endswith(NEW_E01), kept)
        self.assertNotIn('waiting', [run['state'] for run in self.backup.runs()])
        self.assertNotIn('running', [run['state'] for run in self.backup.runs()])

    def test_a_retry_that_cannot_set_it_aside_does_not_start(self):
        self.fails()
        with patch('services.backup_engine.intake.file_facts.move_file',
                   side_effect=OSError('disk full')):
            self.engine.restart_transfer(self.transfer_id)
            self.tick()
        self.assertEqual(self.coordinator.requeued, [])
        self.assertTrue(os.path.isfile(self.blocker))
        self.assertNotIn('running', [run['state'] for run in self.backup.runs()])


if __name__ == '__main__':
    unittest.main()
