"""What syncs, the queue, backups and the file manager write down about themselves."""

import os
import unittest
from types import SimpleNamespace
from unittest import mock

import tests.test_auto_scanner as scanning
import tests.test_back_up_now as by_hand
import tests.test_local_files as files
import tests.test_login_hold as logins
import tests.test_sync_engine as syncs
from models.telemetry import TelemetryStore
from services.backup_engine import manual
from services.backup_engine import stages as B
from services.sync_engine import stages as S
from services.sync_engine.recovery import recover_after_restart
from telemetry import recorder
from telemetry.meters import Meters
from telemetry.recorder import Recorder
from tests.test_backup_engine import episode
from tests.test_service_records import Listening


class SyncTests(Listening, syncs.EngineTestCase):
    def refused_then_started(self):
        self.coordinator.transfer_service.result.update(
            safe_to_sync=False, reason='Would delete 40 media files', deleted_count=40)
        run = self.sonarr(self.series_webhook('e1', 1))
        self.clock.advance(syncs.SETTLE_SECONDS)
        self.tick()
        ok, message, _ = self.alerts.act(
            self.open_alerts('sync_refused')[0]['alert_id'], 'sync_anyway')
        self.assertTrue(ok, message)
        self.engine.on_transfer_finished(self.get_run(run.run_id)['transfer_id'], 'completed')
        return run.run_id

    def test_a_refused_sync_that_was_started_anyway_counts_once(self):
        store = TelemetryStore(self.db)
        writer = Recorder(store, '9.9.9', meters=Meters())
        recorder.configure(writer)
        run_id = self.refused_then_started()
        self.assertEqual(self.get_run(run_id)['state'], S.COMPLETED)
        self.assertTrue(writer.flush())
        self.assertEqual(store.rows("SELECT outcome, n FROM app_event_day "
                                    "WHERE event = 'sync.closed'"), [{'outcome': 'ok', 'n': 1}])
        self.assertEqual(store.rows("SELECT outcome, superseded FROM app_event WHERE "
                                    "event = 'sync.closed' ORDER BY id"),
                         [{'outcome': 'skipped', 'superseded': 1}, {'outcome': 'ok', 'superseded': 0}])

    def test_ending_a_sync_does_not_wait_for_its_record(self):
        """The copy that waits for this folder starts right after."""
        put = []
        recorder.configure(SimpleNamespace(put=put.append, clock=lambda: 0.0,
                                           row=self.written.row))
        with mock.patch.object(self.engine, '_what_it_came_to',
                               side_effect=AssertionError('asked too early')):
            self.refused_then_started()
        self.assertEqual(sum(1 for item in put
                             if item['event'] == 'sync.closed' and 'build' in item), 2)

    def test_a_paused_sync_is_named_after_a_restart(self):
        result = self.engine.submit(syncs.LateAnswerTests.manual(self))
        transfer_id = self.get_run(result.run_id)['transfer_id']
        self.coordinator.transfer_model.update(transfer_id, {'status': 'paused'})
        self.engine._set_state(result.run_id, S.PAUSED)
        found = recover_after_restart(self.engine)
        self.assertEqual((found['still_paused'], found['interrupted']), (1, 0))
        self.assertEqual(self.get_run(result.run_id)['state'], S.PAUSED)


class QueueTests(Listening, logins.LoginHoldCase):
    def test_a_copy_that_waits_for_a_login_says_so_and_not_slot(self):
        self.refuse_logins()
        self.queue.say_waits('copy_1', 'slot')
        self.queue.say_waits('copy_2', 'folder')
        self.queue._say_promoted({'transfer_id': 'copy_1', 'queue_reason': 'slot'}, 'a slot is free')
        self.queue._say_promoted({'transfer_id': 'copy_2', 'queue_reason': 'path'}, 'it is free')
        waits = [(row['facts']['for'], row['code']) for row in self.written.rows
                 if row['event'] == 'queue.waits' and row['job'] in ('copy_1', 'copy_2')]
        self.assertEqual(waits, [('login', 'waits_for_login'), ('folder', 'waits_for_folder')])
        turns = [(row['facts']['waited_for'], row['facts']['waited_seconds'])
                 for row in self.written.rows if row['event'] == 'queue.promoted']
        self.assertEqual(turns, [('login', None), ('path', None)], 'no time known, none claimed')


class ScannerTests(Listening, scanning.ScannerTestCase):
    def test_a_find_that_was_seen_before_is_linked_to_what_was_done(self):
        self.series_webhook('e1', 1)
        self.sonarr('e1')
        self.library.items = [scanning.show()]
        self.arr.records = [scanning.imported()]
        self.scan()
        row = [row for row in self.written.rows if row['event'].startswith('scanner.')
               and (row.get('facts') or {}).get('run_id')][-1]
        self.assertEqual((row['outcome'], row['code'], row['reason']),
                         ('skipped', 'already_on_its_way', 'Already on its way'))


class BackupTests(Listening, by_hand.ManualCase):
    def ended(self, *names):
        _ok, _message, run = self.press(*names)
        entry, = self.activity.query(action='backup.manual', limit=5)['entries']
        closed = [row for row in self.written.rows if row['event'] == 'run.closed'][-1]
        self.assertEqual(closed['once'], run['run_id'])
        return run, entry, closed

    def test_the_activity_page_does_not_call_partly_done_done(self):
        self.lib(episode(1), text='one')
        other = f'{by_hand.SHOW}/Season 02/{by_hand.SHOW} - S02E01.mkv'
        by_hand.touch(os.path.join(self.tv_root, other), text='other season')
        self.queue.busy[self.queue._normalize_path(self.season_dir)] = 'a-sync'
        run, entry, closed = self.ended(episode(1), other)
        self.assertEqual((run['state'], entry['outcome']), (B.PARTIAL, 'failed'))
        self.assertEqual([entry['detail'][name] for name in
                          ('files_done', 'files_failed', 'files_left')], [1, 0, 1])
        self.assertEqual(closed['facts']['bytes'], len('other season'))

    def test_every_end_has_its_word_there(self):
        self.assertEqual({state: manual.told_as(state) for state in (
            B.COMPLETED, B.REHEARSED, B.PARTIAL, B.FAILED_STATE, B.REFUSED_STATE)}, {
                B.COMPLETED: 'ok', B.REHEARSED: 'ok', B.PARTIAL: 'failed',
                B.FAILED_STATE: 'failed', B.REFUSED_STATE: 'refused'})

    def test_an_activity_entry_that_was_not_saved_is_not_called_written(self):
        for number, (saved, outcome) in enumerate(
                ((False, 'failed'), (None, 'skipped'), (True, 'ok')), start=1):
            self.lib(episode(number), text=f'episode {number}')
            with self.subTest(saved=saved), mock.patch.object(manual, 'activity', return_value=saved):
                _ok, _message, run = self.press(episode(number))
                self.assertEqual(self.event(run['run_id'], 'finish.told')['outcome'], outcome)


class FileManagerTests(Listening, files.Base):
    def test_a_step_the_plan_left_out_is_written_like_any_other(self):
        self.put(self.tv, 'Alpha/a.mkv', 'aaaa')
        self.put(self.tv, 'Bravo/b.mkv', 'bbbb')
        self.put(self.anime, 'Alpha/a.mkv', 'there already')
        service = self.service()
        body = dict(action='move', library='tvshows', items=['Alpha', 'Bravo'],
                    to_library='anime', to_path='')
        plan = service.review(body)['plan']
        self.assertEqual(sorted(step['state'] == 'ready' for step in plan['steps']), [False, True])
        job = self.run_it(service, **body)
        self.assertEqual(sorted(step['status'] for step in job['steps']), ['done', 'skipped'])
        steps = [row for row in self.written.rows if row['event'] == 'files.step']
        self.assertEqual(sorted(row['outcome'] for row in steps), ['ok', 'skipped'])
        self.assertTrue(all(row['reason'] for row in steps if row['outcome'] == 'skipped'))


if __name__ == '__main__':
    unittest.main()
