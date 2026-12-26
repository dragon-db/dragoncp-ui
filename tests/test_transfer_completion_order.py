#!/usr/bin/env python3
"""
What a finished transfer left is read while its folder is still its own.

When a transfer ends, the Backup Engine keeps what it replaced and the master media
table records what it wrote. Both read the destination folder. Freeing the
folder in the queue starts the next transfer waiting for it at once, so the
folder is freed only after those two are done: read any later and the next
transfer's files are taken for this one's.

Pins:
  * the order: Backups, the file history, the queue, then the transfer
    server is let go (after the queue, so a promoted transfer keeps it up);
  * a transfer queued for the same folder starts only after the history has
    read it, and each of two transfers in a row is recorded with its own files;
  * the folder is freed even when the history fails;
  * a pause frees the folder at once and records nothing.
"""

import os
import sys
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import services.media_files as media_files  # noqa: E402
from models.media_file import KIND_ARRIVED, KIND_REPLACED, MediaFileStore  # noqa: E402
from services.media_files.service import MediaFilesService  # noqa: E402
from services.transfer_coordinator import TransferCoordinator  # noqa: E402
from tests.test_test_mode_sync_paths import REMOTE_TV, RealCoordinatorTestCase  # noqa: E402

SHOW = 'Example Show (2020)'
EP1 = 'Example Show - S01E01 - Pilot.mkv'
EP2 = 'Example Show - S01E02 - Second.mkv'


class CompletionOrderTests(RealCoordinatorTestCase):

    def setUp(self):
        super().setUp()
        self.dest = self.tv_dest(SHOW, 'Season 01')
        os.makedirs(self.dest)
        self.queue = self.coordinator.queue_manager
        self.order = []
        # The real writer, recording for real: the coordinator under test
        # runs in test mode only so that no rsync is ever launched.
        self.files = MediaFilesService(self.db, self.config, test_mode=lambda: False)
        self.store = MediaFileStore(self.db)
        media_files.configure(self.files)
        self.addCleanup(media_files.configure, None)

        settle = self.coordinator.backup_engine.settle_transfer
        record = self.files.transfer_finished
        free = self.queue.unregister_transfer

        def settle_transfer(transfer_id, *args, **kwargs):
            self.order.append(('backups', transfer_id, self.folder_is_held()))
            return settle(transfer_id, *args, **kwargs)

        def transfer_finished(transfer, *args, **kwargs):
            self.order.append(('history', transfer['transfer_id'], self.folder_is_held()))
            return record(transfer, *args, **kwargs)

        def unregister_transfer(transfer_id, *args, **kwargs):
            self.order.append(('queue', transfer_id))
            return free(transfer_id, *args, **kwargs)

        for target, name, replacement in (
                (self.coordinator.backup_engine, 'settle_transfer', settle_transfer),
                (self.files, 'transfer_finished', transfer_finished),
                (self.queue, 'unregister_transfer', unregister_transfer),
                (self.coordinator, '_release_fast_route',
                 lambda: self.order.append(('transfer server',)))):
            patcher = patch.object(target, name, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    # -- helpers -------------------------------------------------------------

    def folder_is_held(self):
        return self.queue.check_duplicate_destination(self.dest, 'someone-else')[0]

    def transfer(self, transfer_id, status):
        self.coordinator.transfer_model.create({
            'transfer_id': transfer_id, 'media_type': 'tvshows', 'folder_name': SHOW,
            'season_name': 'Season 01', 'source_path': f'{REMOTE_TV}/{SHOW}/Season 01',
            'dest_path': self.dest, 'operation_type': 'folder', 'status': status,
            'queue_reason': 'path' if status == 'queued' else None})

    def write(self, name, data):
        with open(os.path.join(self.dest, name), 'wb') as handle:
            handle.write(data)

    def finished(self, transfer_id, names):
        """rsync ended: these files were copied during the run."""
        self.coordinator.transfer_model.update(transfer_id, {
            'status': 'completed', 'logs': ['sending incremental file list', *names],
            'start_time': (datetime.now() - timedelta(seconds=60)).isoformat()})

    def complete(self, transfer_id):
        """The completion watcher, as it runs once the transfer has ended."""
        TransferCoordinator._post_transfer_completion(self.coordinator, transfer_id)

    def kinds(self, name):
        row = self.store.get_by_path('tvshows', f'{SHOW}/Season 01/{name}')
        if row is None:
            return None
        return [(e['kind'], e['transfer_id']) for e in reversed(self.store.events(row['id']))]

    # -- tests ---------------------------------------------------------------

    def test_backups_and_history_come_before_the_folder_is_freed(self):
        self.transfer('first', 'running')
        self.assertEqual(self.queue.register_transfer('first', self.dest), (True, 'running'))
        self.write(EP1, b'from the first')
        self.finished('first', [EP1])

        self.complete('first')
        self.assertEqual(self.order, [('backups', 'first', True), ('history', 'first', True),
                                      ('queue', 'first'), ('transfer server',)])
        self.assertFalse(self.folder_is_held())
        self.assertEqual(self.kinds(EP1), [(KIND_ARRIVED, 'first')])

    def test_the_next_transfer_for_the_folder_waits_for_the_history(self):
        self.transfer('first', 'running')
        self.assertEqual(self.queue.register_transfer('first', self.dest), (True, 'running'))
        self.transfer('second', 'queued')
        self.write(EP1, b'from the first')
        self.finished('first', [EP1])
        started = threading.Event()

        def start_queued_transfer(transfer_id):
            # The queue has let the second through: it writes at once, over
            # the file the first one brought and a new one beside it.
            self.order.append(('started', transfer_id))
            self.write(EP1, b'from the second, a longer copy')
            self.write(EP2, b'only the second brought this')
            self.finished(transfer_id, [EP1, EP2])
            started.set()
            return True

        with patch.object(self.coordinator, 'start_queued_transfer', start_queued_transfer):
            self.complete('first')
            self.assertTrue(started.wait(10), 'the queue promoted the waiting transfer')
        self.assertLess(self.order.index(('history', 'first', True)),
                        self.order.index(('started', 'second')))
        self.assertEqual(self.kinds(EP1), [(KIND_ARRIVED, 'first')])
        self.assertIsNone(self.kinds(EP2), 'not there yet when the first was read')

        self.complete('second')
        self.assertEqual(self.kinds(EP1), [(KIND_ARRIVED, 'first'), (KIND_REPLACED, 'second')])
        self.assertEqual(self.kinds(EP2), [(KIND_ARRIVED, 'second')])
        self.assertFalse(self.folder_is_held())

    def test_the_folder_is_freed_when_the_history_fails(self):
        self.transfer('first', 'running')
        self.queue.register_transfer('first', self.dest)
        self.finished('first', [EP1])
        with patch.object(self.files, 'transfer_finished', side_effect=RuntimeError('made up')), \
                patch.object(self.coordinator.backup_engine, 'settle_transfer',
                             side_effect=RuntimeError('made up')):
            self.complete('first')
        self.assertFalse(self.folder_is_held(), 'a sync is never left holding its folder')
        self.assertEqual(self.order, [('queue', 'first'), ('transfer server',)])

    def test_a_failed_transfer_sorts_backups_and_records_no_files(self):
        self.transfer('first', 'running')
        self.queue.register_transfer('first', self.dest)
        self.coordinator.transfer_model.update('first', {'status': 'failed'})
        self.complete('first')
        self.assertEqual(self.order, [('backups', 'first', True), ('queue', 'first'),
                                      ('transfer server',)])

    def test_a_pause_frees_the_folder_and_records_nothing(self):
        self.transfer('first', 'running')
        self.queue.register_transfer('first', self.dest)
        self.write(EP1, b'half of the first')
        self.coordinator.transfer_model.update('first', {'status': 'paused'})
        self.complete('first')
        self.assertEqual(self.order, [('queue', 'first'), ('transfer server',)])
        self.assertIsNone(self.kinds(EP1))


if __name__ == '__main__':
    unittest.main()
