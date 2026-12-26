#!/usr/bin/env python3
"""
The Backups HTTP layer, end to end.

Real engine, real index, real files on a temp disk — only auth and the
transfer queue are stood in for. Mounted on a bare Flask app so the test never
touches the live database or starts the transfer pipeline.

This is the layer where the two selection rules matter, and they differ on
purpose: sending no `files` key means "everything", while sending an empty list
means "you ticked nothing" and is refused. The previous plan endpoint treated
`[]` as falsy and planned a restore of every file in the backup, which is the
opposite of what ticking nothing asks for.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import auth
import routes.backups as backup_routes
from models.backup_capture import BackupCapture
from models.backup_run import BackupRunStore
from models.database import DatabaseManager
from models.settings import AppSettings
from services.backup_engine.engine import BackupEngine
from services.backups.service import BackupsService
from services.settings_service import SettingsService

#: One signed-in administrator, as require_auth sees them.
SIGNED_IN_PAYLOAD = {'sub': 'tester', 'uid': 1, 'tv': 1, 'src': 'db', 'type': 'access'}
SIGNED_IN_IDENTITY = {
    'account_id': 1,
    'username': 'tester',
    'role': 'admin',
    'token_version': 1,
    'must_change_password': False,
    'source': 'db',
}

SHOW = 'Example Show (2024)'


class Config:
    def __init__(self, values):
        self.values = dict(values)

    def get(self, key, default=''):
        return self.values.get(key, default)

    def get_destination_paths(self):
        return [v for k, v in self.values.items() if k.endswith('_DEST_PATH') and v]


class Queue:
    """The folder lock a restore takes."""

    def __init__(self):
        self.busy = None

    def hold_folder(self, hold_id, dest_path):
        return (False, self.busy) if self.busy else (True, None)

    def unregister_transfer(self, transfer_id, dest_path=None):
        pass


class Coordinator:
    def __init__(self):
        self.queue_manager = Queue()


class Transfers:
    def __init__(self):
        self.rows = {}

    def create(self, data):
        self.rows[data['transfer_id']] = dict(data)

    def get(self, transfer_id):
        return self.rows.get(transfer_id)

    def update(self, transfer_id, updates):
        self.rows.setdefault(transfer_id, {}).update(updates)
        return True

    def add_log(self, transfer_id, message):
        pass

    def get_active(self):
        return []


class BackupRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

        self.backup_root = os.path.join(self.tmp.name, 'backup')
        self.tv_root = os.path.join(self.tmp.name, 'tvshows')
        os.makedirs(self.backup_root)
        self.season_dir = os.path.join(self.tv_root, SHOW, 'Season 01')
        os.makedirs(self.season_dir)

        self.config = Config({
            'BACKUP_PATH': self.backup_root,
            'TVSHOW_DEST_PATH': self.tv_root,
        })
        self.db = DatabaseManager(os.path.join(self.tmp.name, 'routes_test.db'))
        self.captures = BackupCapture(self.db)
        self.transfers = Transfers()
        # Never the real thing: the engine only rehearses in test mode, and
        # these tests are about what really happens.
        env = patch.dict(os.environ, {'TEST_MODE': '0'})
        env.start()
        self.addCleanup(env.stop)

        self.coordinator = Coordinator()
        settings = SettingsService(self.config, AppSettings(self.db))
        self.service = BackupsService(
            self.config, self.db, self.captures, self.transfers,
            coordinator=self.coordinator,
            # The real resolver over a real table — a stand-in here previously
            # answered a method the resolver does not have and hid a crash.
            settings=settings,
        )
        self.engine = BackupEngine(BackupRunStore(self.db), self.service, self.config,
                                   coordinator=self.coordinator, settings=settings,
                                   db_manager=self.db)

        backup_routes.init_backup_routes(
            _CoordinatorShim(self.service, self.engine, self.captures))

        app = Flask(__name__)
        app.register_blueprint(backup_routes.backups_bp, url_prefix='/api')
        self.client = app.test_client()

        # A valid token is no longer enough on its own: the account behind it is
        # looked up on every request, so the identity has to be stubbed too.
        patcher_token = patch('auth.get_token_from_request', return_value='token')
        patcher_valid = patch('auth.validate_token', return_value=SIGNED_IN_PAYLOAD)
        patcher_identity = patch(
            'auth.resolve_identity',
            return_value=(SIGNED_IN_IDENTITY, auth.REASON_OK),
        )
        self.addCleanup(patcher_token.stop)
        self.addCleanup(patcher_valid.stop)
        self.addCleanup(patcher_identity.stop)
        self.token = patcher_token.start()
        patcher_valid.start()
        patcher_identity.start()

    # ---- fixtures ----

    def seen(self, *versions):
        """What the screen shows for these versions right now, as a delete sends it."""
        ids = [v['capture_id'] if isinstance(v, dict) else v for v in versions]
        return {capture_id: self.engine.link_of(self.captures.get(capture_id))['state']
                for capture_id in ids}

    def delete_one(self, version, **more):
        capture_id = version['capture_id'] if isinstance(version, dict) else version
        return self.client.post(f"/api/backups/captures/{capture_id}/delete",
                                json=dict({'seen_link': self.seen(capture_id)[capture_id]},
                                          **more))

    def displace(self, filename, transfer_id='transfer_1', size=1024):  # noqa: D401
        """Put a file where rsync would, then settle the copy the way the
        transfer pipeline does."""
        tray = self.engine.tray(transfer_id)
        os.makedirs(tray, exist_ok=True)
        with open(os.path.join(tray, filename), 'wb') as handle:
            handle.write(b'\0' * size)
        self.transfers.create({
            'transfer_id': transfer_id, 'media_type': 'tvshows',
            'dest_path': self.season_dir, 'status': 'completed',
        })
        result = self.engine.settle_transfer(transfer_id, 'completed')
        self.assertEqual(result['versions'], 1, result)
        return self.captures.recent()[0]

    def library_file(self, filename, size=2048):
        path = os.path.join(self.season_dir, filename)
        with open(path, 'wb') as handle:
            handle.write(b'X' * size)
        return path

    # ---- auth ----

    def test_every_endpoint_requires_a_session(self):
        self.token.return_value = None
        for path in ('/api/backups/overview', '/api/backups/titles',
                     '/api/backups/slots', '/api/backups/unsorted'):
            self.assertEqual(self.client.get(path).status_code, 401, path)
        for path in ('/api/backups/runs', '/api/backups/runs/x', '/api/backups/engine',
                     '/api/backups/engine/coverage', '/api/backups/retention',
                     '/api/backups/for-media?media_type=tvshows&folder=x'):
            self.assertEqual(self.client.get(path).status_code, 401, path)
        for path in ('/api/backups/rebuild', '/api/backups/captures/x/restore',
                     '/api/backups/restore', '/api/backups/restore/plan',
                     '/api/backups/runs/x/undo', '/api/backups/delete',
                     '/api/backups/retention/apply'):
            self.assertEqual(self.client.post(path, json={}).status_code, 401, path)

    # ---- browsing ----

    def test_overview_reports_configuration_and_totals(self):
        self.displace(f"{SHOW} - S01E01 - Old.mkv")
        body = self.client.get('/api/backups/overview').get_json()

        self.assertEqual(body['status'], 'success')
        self.assertTrue(body['configured'])
        self.assertEqual(body['totals']['capture_count'], 1)
        self.assertEqual(body['totals']['slot_count'], 1)
        self.assertEqual(body['retention']['keep'], 2)
        self.assertTrue(body['retention']['in_words'])
        self.assertEqual(body['breakdown']['by_library'][0]['library'], 'shows')
        self.assertEqual(body['breakdown']['by_reason'][0]['reason'], 'sync_replace')
        self.assertIn('sync_replace', body['reasons'])

    def test_the_old_addresses_are_gone(self):
        """The retired page's addresses answer 404, not a compatibility shape."""
        self.assertEqual(self.client.get('/api/backups').status_code, 404)
        self.assertEqual(self.client.post('/api/backups/reindex').status_code, 404)
        self.assertEqual(self.client.post('/api/backups/migration/plan').status_code, 404)
        overview = self.client.get('/api/backups/overview').get_json()
        self.assertNotIn('legacy_folders', overview)

    def test_titles_and_slots_narrow_together(self):
        self.displace(f"{SHOW} - S01E01 - A.mkv", 'transfer_1')
        self.displace(f"{SHOW} - S01E02 - B.mkv", 'transfer_2')

        titles = self.client.get('/api/backups/titles?library=shows').get_json()['titles']
        self.assertEqual(len(titles), 1)
        self.assertEqual(titles[0]['title'], SHOW)

        slots = self.client.get(
            f"/api/backups/slots?library=shows&title={SHOW}"
        ).get_json()
        self.assertEqual(slots['total'], 2)
        self.assertTrue(all(s['display'].startswith(SHOW) for s in slots['slots']))

    def test_a_slot_returns_its_versions_and_what_is_current(self):
        capture = self.displace(f"{SHOW} - S01E01 - Old.mkv")
        self.library_file(f"{SHOW} - S01E01 - New.mkv")

        body = self.client.get(
            f"/api/backups/slot?slot_key={capture['slot_key']}"
        ).get_json()
        self.assertEqual(len(body['captures']), 1)
        self.assertEqual(body['current']['name'], f"{SHOW} - S01E01 - New.mkv")

    def test_an_unknown_slot_is_404(self):
        response = self.client.get('/api/backups/slot?slot_key=shows|nothing|S01E01')
        self.assertEqual(response.status_code, 404)

    def test_a_slot_key_is_required(self):
        self.assertEqual(self.client.get('/api/backups/slot').status_code, 400)

    # ---- planning ----

    def test_the_plan_names_what_it_would_replace(self):
        capture = self.displace(f"{SHOW} - S01E01 - Old.mkv")
        current = self.library_file(f"{SHOW} - S01E01 - New.mkv")

        plan = self.client.post(
            f"/api/backups/captures/{capture['capture_id']}/plan", json={}
        ).get_json()['plan']

        self.assertIsNone(plan['blocked'])
        self.assertEqual(len(plan['operations']), 1)
        self.assertEqual(plan['operations'][0]['replaces'], current)
        self.assertEqual(plan['replaces_count'], 1)

    def test_an_empty_selection_is_refused_rather_than_meaning_everything(self):
        capture = self.displace(f"{SHOW} - S01E01 - Old.mkv")
        for endpoint in ('plan', 'restore'):
            response = self.client.post(
                f"/api/backups/captures/{capture['capture_id']}/{endpoint}",
                json={'files': []},
            )
            self.assertEqual(response.status_code, 400, endpoint)

    def test_a_traversal_path_in_the_selection_is_rejected(self):
        capture = self.displace(f"{SHOW} - S01E01 - Old.mkv")
        response = self.client.post(
            f"/api/backups/captures/{capture['capture_id']}/plan",
            json={'files': ['../../etc/passwd']},
        )
        self.assertEqual(response.status_code, 400)

    def test_planning_an_unknown_backup_says_so(self):
        plan = self.client.post('/api/backups/captures/nope/plan', json={}).get_json()['plan']
        self.assertIsNotNone(plan['blocked'])

    def test_a_plan_for_several_versions(self):
        one = self.displace(f"{SHOW} - S01E01 - Old.mkv", 'transfer_1')
        two = self.displace(f"{SHOW} - S01E02 - Old.mkv", 'transfer_2')
        body = self.client.post('/api/backups/restore/plan', json={
            'capture_ids': [one['capture_id'], two['capture_id']]}).get_json()
        self.assertEqual(body['status'], 'success')
        self.assertEqual(len(body['plan']['versions']), 2)
        self.assertEqual(len(body['plan']['operations']), 2)
        self.assertEqual(
            self.client.post('/api/backups/restore/plan', json={}).status_code, 400)

    # ---- restoring ----

    def restore(self, capture, **body):
        return self.client.post(
            f"/api/backups/captures/{capture['capture_id']}/restore", json=body)

    def test_a_restore_swaps_the_files_and_names_its_run(self):
        capture = self.displace(f"{SHOW} - S01E01 - Old.mkv")
        self.library_file(f"{SHOW} - S01E01 - New.mkv")
        response = self.restore(capture)
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body['status'], 'success')
        self.assertEqual(body['state'], 'completed')
        self.assertTrue(body['undo']['available'])
        self.assertEqual(os.listdir(self.season_dir), [f"{SHOW} - S01E01 - Old.mkv"])

        # The run is listed, with its seven stages and both files.
        listed = self.client.get('/api/backups/runs?kind=restore').get_json()
        self.assertEqual(listed['total'], 1)
        self.assertEqual(listed['runs'][0]['run_id'], body['run_id'])
        run = self.client.get(f"/api/backups/runs/{body['run_id']}").get_json()['run']
        self.assertEqual(len(run['stages']), 7)
        self.assertEqual(len(run['items']), 2)
        self.assertEqual(run['events'][-1]['event'], 'run.closed')
        self.assertEqual(self.client.get('/api/backups/runs/nope').status_code, 404)

        # The version that was swapped out says which runs touched it.
        detail = self.client.get(
            f"/api/backups/captures/{body['swapped_into'][0]}").get_json()['capture']
        self.assertEqual(detail['reason_label'], 'Swapped out by a restore')
        self.assertEqual([entry['kind'] for entry in detail['runs']], ['restore'])

    def test_an_undo_puts_the_newer_file_back(self):
        capture = self.displace(f"{SHOW} - S01E01 - Old.mkv")
        self.library_file(f"{SHOW} - S01E01 - New.mkv")
        run_id = self.restore(capture).get_json()['run_id']

        response = self.client.post(f"/api/backups/runs/{run_id}/undo", json={})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(os.listdir(self.season_dir), [f"{SHOW} - S01E01 - New.mkv"])
        self.assertIsNotNone(self.captures.get(capture['capture_id']))

        again = self.client.post(f"/api/backups/runs/{run_id}/undo", json={})
        self.assertEqual(again.status_code, 400)
        self.assertIn('already undone', again.get_json()['message'])
        self.assertEqual(
            self.client.post('/api/backups/runs/nope/undo', json={}).status_code, 400)

    def test_several_versions_restore_as_one_run(self):
        one = self.displace(f"{SHOW} - S01E01 - Old.mkv", 'transfer_1')
        two = self.displace(f"{SHOW} - S01E02 - Old.mkv", 'transfer_2')
        response = self.client.post('/api/backups/restore', json={
            'capture_ids': [one['capture_id'], two['capture_id']]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(sorted(os.listdir(self.season_dir)),
                         [f"{SHOW} - S01E01 - Old.mkv", f"{SHOW} - S01E02 - Old.mkv"])
        self.assertEqual(self.client.get('/api/backups/runs?kind=restore').get_json()['total'], 1)
        self.assertEqual(self.client.post('/api/backups/restore', json={}).status_code, 400)
        self.assertEqual(self.client.post('/api/backups/restore',
                                          json={'capture_ids': 'x'}).status_code, 400)

    def test_a_restore_refused_for_a_viewer_says_so_and_can_be_sent_again(self):
        capture = self.displace(f"{SHOW} - S01E01 - Old.mkv")
        url = f"/api/backups/captures/{capture['capture_id']}/restore"
        calls = []

        def restore(capture_ids, files, ignore_playback=False):
            calls.append(ignore_playback)
            if ignore_playback:
                return True, 'Restored', {'run_id': 'run_1'}
            return False, 'Not restored: it is being watched.', {
                'run_id': 'run_0', 'playback': 'watched', 'watching': [{'user': 'alex'}]}

        with patch.object(self.engine, 'restore', side_effect=restore):
            refused = self.client.post(url, json={})
            self.assertEqual(refused.status_code, 400)
            self.assertEqual(refused.get_json()['plan']['playback'], 'watched')
            self.assertEqual(refused.get_json()['run_id'], 'run_0')
            # Only a plain `true` means "anyway": nothing else switches the check off.
            self.client.post(url, json={'ignore_playback': 'yes'})
            self.client.post(url, json={'ignore_playback': 1})
            self.assertEqual(self.client.post(url, json={'ignore_playback': True}).status_code, 200)
        self.assertEqual(calls, [False, False, False, True])

    def test_restoring_twice_at_once_is_refused(self):
        capture = self.displace(f"{SHOW} - S01E01 - Old.mkv")
        self.engine._claim([capture['capture_id']], 'another-run')
        response = self.restore(capture)
        self.assertEqual(response.status_code, 400)
        self.assertIn('already being restored', response.get_json()['message'])

    def test_a_restore_into_a_busy_folder_is_refused(self):
        capture = self.displace(f"{SHOW} - S01E01 - Old.mkv")
        self.coordinator.queue_manager.busy = 'transfer_9'
        response = self.restore(capture)
        self.assertEqual(response.status_code, 400)
        self.assertIn('transfer_9', response.get_json()['message'])
        self.assertEqual(os.listdir(self.season_dir), [])

    def test_test_mode_rehearses_a_restore_and_a_delete(self):
        capture = self.displace(f"{SHOW} - S01E01 - Old.mkv")
        with patch.dict(os.environ, {'TEST_MODE': '1'}):
            restored = self.restore(capture).get_json()
            deleted = self.client.post('/api/backups/delete', json={
                'capture_ids': [capture['capture_id']],
                'seen_links': self.seen(capture)}).get_json()
            single = self.delete_one(capture).get_json()
        self.assertTrue(restored['rehearsed'])
        self.assertEqual(os.listdir(self.season_dir), [])
        for body in (deleted, single):
            self.assertTrue(body['rehearsed'])
            self.assertIn('nothing was deleted', body['message'])
        self.assertIsNotNone(self.captures.get(capture['capture_id']))

    def test_a_version_in_use_is_not_deleted_and_the_answer_says_why(self):
        capture = self.displace(f"{SHOW} - S01E01 - Old.mkv")
        capture_id = capture['capture_id']
        seen = self.seen(capture_id)
        self.engine._claim([capture_id], 'another-run')
        many = self.client.post('/api/backups/delete', json={'capture_ids': [capture_id],
                                                             'seen_links': seen})
        self.assertEqual(many.status_code, 200)
        self.assertEqual(many.get_json()['deleted'], [])
        self.assertEqual(many.get_json()['held_back'][0]['capture_id'], capture_id)
        self.assertIn('being restored', many.get_json()['message'])
        single = self.client.post(f"/api/backups/captures/{capture_id}/delete",
                                  json={'seen_link': seen[capture_id]})
        self.assertEqual(single.status_code, 400)
        self.assertIn('being restored', single.get_json()['message'])
        self.assertIsNotNone(self.captures.get(capture_id))

    # ---- what Explore asks ----

    def test_the_run_list_says_which_episode_a_restore_put_back(self):
        capture = self.displace(f"{SHOW} - S01E01 - Old.mkv")
        self.restore(capture)
        run = self.client.get('/api/backups/runs?kind=restore').get_json()['runs'][0]
        self.assertEqual([v['wheres'] for v in run['restored']], [['S01E01']])
        self.assertNotIn('consumed', run['options'])

    def test_the_kept_versions_of_one_title(self):
        self.displace(f"{SHOW} - S01E01 - v1.mkv", 'transfer_1')
        self.displace(f"{SHOW} - S01E01 - v2.mkv", 'transfer_2')
        self.displace(f"{SHOW} - S01E02 - v1.mkv", 'transfer_3')
        body = self.client.get(
            f"/api/backups/for-media?media_type=tvshows&folder={SHOW}").get_json()
        self.assertEqual(body['status'], 'success')
        self.assertEqual(body['total'], 3)
        self.assertEqual(body['episodes']['S01E01']['versions'], 2)
        self.assertEqual(self.client.get(
            f"/api/backups/for-media?media_type=tvshows&folder={SHOW}&season=3"
        ).get_json()['total'], 0)
        for bad in ('?media_type=tvshows', f"?folder={SHOW}",
                    '?media_type=tvshows&folder=../x'):
            self.assertEqual(self.client.get('/api/backups/for-media' + bad).status_code, 400)

    def test_the_engine_describes_its_own_flow(self):
        self.displace(f"{SHOW} - S01E01 - Old.mkv")
        flow = self.client.get('/api/backups/engine').get_json()
        self.assertEqual([s['id'] for s in flow['stages']],
                         ['receive', 'identify', 'guard', 'move', 'file', 'verify', 'finish'])
        coverage = self.client.get('/api/backups/engine/coverage').get_json()
        self.assertEqual(coverage['status'], 'success')
        self.assertTrue(any(e['name'] == 'run.closed' and e['runs'] for e in coverage['events']))
        runs = self.client.get('/api/backups/runs?kind=sync&state=completed').get_json()
        self.assertEqual(runs['total'], 1)
        self.assertEqual(self.client.get('/api/backups/runs?kind=restore').get_json()['total'], 0)

    # ---- managing ----

    def test_pinning_round_trips(self):
        capture = self.displace(f"{SHOW} - S01E01 - A.mkv")
        path = f"/api/backups/captures/{capture['capture_id']}/pin"

        self.assertEqual(self.client.post(path, json={'pinned': True}).status_code, 200)
        self.assertEqual(self.captures.get(capture['capture_id'])['pinned'], 1)
        self.assertEqual(self.client.post(path, json={'pinned': False}).status_code, 200)
        self.assertEqual(self.captures.get(capture['capture_id'])['pinned'], 0)

    def test_pinning_something_that_is_gone_is_404(self):
        response = self.client.post('/api/backups/captures/nope/pin', json={'pinned': True})
        self.assertEqual(response.status_code, 404)

    def test_deleting_removes_the_files_and_the_entry(self):
        capture = self.displace(f"{SHOW} - S01E01 - A.mkv")
        response = self.delete_one(capture)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(self.captures.get(capture['capture_id']))

    def test_deleting_something_that_is_gone_is_404(self):
        """Matching the pin and detail routes, which already answer 404."""
        response = self.client.post('/api/backups/captures/nope/delete',
                                    json={'seen_link': 'library_empty'})
        self.assertEqual(response.status_code, 404)

    def test_the_entry_cannot_be_dropped_while_the_files_stay(self):
        """
        Asking for a record-only delete deletes the files too.

        The index is derived from the tree, so a row removed on its own frees
        no space and comes straight back at the next rebuild — the version
        looks deleted right up until it silently is not.
        """
        layout = self.service.layout

        current = self.displace(f"{SHOW} - S01E01 - A.mkv")
        where = layout.absolute(current['capture_path'])
        self.delete_one(current, delete_files=False)
        self.assertFalse(os.path.exists(where), 'the files went too')
        self.assertIsNone(self.captures.get(current['capture_id']))

        self.assertEqual(self.engine.rebuild_index()['indexed'], 0,
                         'nothing comes back at the next rebuild')

    # ---- reclaiming space ----

    def test_delete_preview_reads_only(self):
        capture = self.displace(f"{SHOW} - S01E01 - A.mkv", size=4096)
        body = self.client.post(
            '/api/backups/delete/preview', json={'capture_ids': [capture['capture_id']]}
        ).get_json()

        self.assertEqual(body['status'], 'success')
        self.assertEqual(body['count'], 1)
        self.assertEqual(body['total_size'], 4096)
        self.assertIsNotNone(self.captures.get(capture['capture_id']))

    def test_bulk_delete_frees_the_space(self):
        first = self.displace(f"{SHOW} - S01E01 - A.mkv", 'transfer_1', size=1000)
        second = self.displace(f"{SHOW} - S01E02 - B.mkv", 'transfer_2', size=2000)

        body = self.client.post('/api/backups/delete', json={
            'capture_ids': [first['capture_id'], second['capture_id']],
            'seen_links': self.seen(first, second),
        }).get_json()
        self.assertEqual(body['deleted_count'], 2)
        self.assertEqual(body['reclaimed'], 3000)
        self.assertEqual(self.captures.totals()['capture_count'], 0)

    def test_a_delete_by_slot_is_gone_and_cannot_push_out_the_only_video(self):
        """
        The old "delete by episode, keep the newest N" counted any version:
        two newer subtitle or info-file versions pushed out the only video.
        Both delete routes take ids only now.
        """
        self.engine.save_auto_delete(enabled=False)
        video = self.displace(f"{SHOW} - S01E01 - Only.mkv", 'transfer_1')
        self.displace(f"{SHOW} - S01E01 - Only.en.srt", 'transfer_2')
        self.displace(f"{SHOW} - S01E01 - Only.nfo", 'transfer_3')
        slot_key = video['slot_key']
        for path in ('/api/backups/delete', '/api/backups/delete/preview'):
            for body in ({'slot_keys': [slot_key], 'keep_newest': 2},
                         {'slot_keys': [slot_key]}):
                answer = self.client.post(path, json=body)
                self.assertEqual(answer.status_code, 400, (path, body))
        self.assertEqual(self.captures.totals()['capture_count'], 3)
        self.assertIsNotNone(self.captures.get(video['capture_id']))

    def test_keep_newest_over_http_previews_then_removes_the_list_it_showed(self):
        self.engine.save_auto_delete(enabled=False)
        rows = [self.displace(f"{SHOW} - S01E01 - v{index}.mkv", f"transfer_{index}")
                for index in range(3)]
        ids = [row['capture_id'] for row in rows]
        asked = {'capture_ids': ids, 'keep': 1}
        preview = self.client.post('/api/backups/keep-newest/preview', json=asked).get_json()
        approved = [entry['capture_id'] for entry in preview['candidates']]
        self.assertEqual(sorted(approved), sorted(ids[:2]))
        self.assertEqual((preview['selected'], preview['staying']), (3, 1))
        self.assertEqual(self.captures.totals()['capture_count'], 3)          # reads only

        refused = self.client.post('/api/backups/keep-newest/apply', json=asked)
        self.assertEqual(refused.status_code, 400)
        self.assertIn('Preview', refused.get_json()['message'])
        body = self.client.post('/api/backups/keep-newest/apply',
                                json=dict(asked, approved=approved)).get_json()
        self.assertEqual(sorted(body['deleted']), sorted(approved))
        self.assertEqual([row['capture_id'] for row in self.captures.recent()], [ids[2]])

    def test_keep_newest_does_not_let_side_files_push_out_the_only_video(self):
        self.engine.save_auto_delete(enabled=False)
        rows = [self.displace(name, f"transfer_{index}") for index, name in enumerate((
            f"{SHOW} - S01E01 - Only.mkv", f"{SHOW} - S01E01 - Only.en.srt",
            f"{SHOW} - S01E01 - Only.nfo"))]
        asked = {'capture_ids': [row['capture_id'] for row in rows], 'keep': 1}
        preview = self.client.post('/api/backups/keep-newest/preview', json=asked).get_json()
        self.assertEqual(preview['candidates'], [])

    def test_keep_newest_refuses_what_it_cannot_read(self):
        row = self.displace(f"{SHOW} - S01E01 - A.mkv")
        good = [row['capture_id']]
        for path in ('/api/backups/keep-newest/preview', '/api/backups/keep-newest/apply'):
            for body in ({}, {'keep': 1}, {'capture_ids': [], 'keep': 1},
                         {'capture_ids': 'all', 'keep': 1}, {'capture_ids': [7], 'keep': 1},
                         {'capture_ids': good}, {'capture_ids': good, 'keep': 0},
                         {'capture_ids': good, 'keep': '1'}, {'capture_ids': good, 'keep': True},
                         {'capture_ids': good, 'keep': 51}, [good], 'all', 7, None):
                answer = self.client.post(path, json=body)
                self.assertEqual(answer.status_code, 400, (path, body))
            answer = self.client.post(path, data='not json', content_type='application/json')
            self.assertEqual(answer.status_code, 400, path)
        self.assertEqual(self.captures.totals()['capture_count'], 1)

    def test_the_delete_routes_refuse_a_body_that_is_not_an_object(self):
        for path in ('/api/backups/delete', '/api/backups/delete/preview'):
            for body in ([], ['x'], 'all', 7):
                self.assertEqual(self.client.post(path, json=body).status_code, 400, (path, body))

    def test_a_pinned_version_is_reported_not_silently_kept(self):
        capture = self.displace(f"{SHOW} - S01E01 - A.mkv")
        self.client.post(f"/api/backups/captures/{capture['capture_id']}/pin",
                         json={'pinned': True})

        body = self.client.post('/api/backups/delete', json={
            'capture_ids': [capture['capture_id']], 'seen_links': self.seen(capture),
        }).get_json()
        self.assertEqual(body['deleted_count'], 0)
        self.assertEqual(body['skipped_pinned'], 1)
        self.assertIn('pinned', body['message'])

    def test_deleting_nothing_is_refused(self):
        self.assertEqual(self.client.post('/api/backups/delete', json={}).status_code, 400)
        self.assertEqual(
            self.client.post('/api/backups/delete', json={'capture_ids': []}).status_code, 400
        )

    def test_there_is_no_clear_everything_unidentified(self):
        for body in ({}, {'confirm': True}):
            answer = self.client.post('/api/backups/unsorted/delete', json=body)
            self.assertIn(answer.status_code, (404, 405), body)

    def test_sorting_by_size_puts_the_biggest_first(self):
        self.displace(f"{SHOW} - S01E01 - small.mkv", 'transfer_1', size=100)
        self.displace(f"{SHOW} - S01E02 - big.mkv", 'transfer_2', size=9000)

        by_size = self.client.get('/api/backups/slots?sort=size').get_json()
        self.assertEqual(by_size['sort'], 'size')
        self.assertEqual(by_size['slots'][0]['total_size'], 9000)

    # ---- settings ----

    def test_retention_saves_to_the_database(self):
        body = self.client.post('/api/backups/retention',
                                json={'keep': 4, 'grace_hours': 6}).get_json()
        self.assertEqual(body['status'], 'success')
        self.assertEqual(body['retention']['keep'], 4)

        # And it is visible immediately, without a restart.
        again = self.client.get('/api/backups/retention').get_json()
        self.assertEqual(again['retention']['keep'], 4)

    def test_a_bad_retention_value_is_rejected(self):
        self.assertEqual(
            self.client.post('/api/backups/retention', json={'keep': 'lots'}).status_code, 400
        )

    # ---- housekeeping ----

    def test_rebuild_reports_what_it_indexed(self):
        self.displace(f"{SHOW} - S01E01 - A.mkv")
        self.captures.clear()

        body = self.client.post('/api/backups/rebuild').get_json()
        self.assertEqual(body['status'], 'success')
        self.assertEqual(body['indexed'], 1)
        self.assertEqual(self.captures.totals()['capture_count'], 1)

    def test_retention_preview_does_not_delete(self):
        self.displace(f"{SHOW} - S01E01 - A.mkv")
        body = self.client.post(
            '/api/backups/retention/preview', json={'keep': 1, 'grace_hours': 0}
        ).get_json()
        self.assertEqual(body['status'], 'success')
        self.assertEqual(body['candidate_count'], 0)
        self.assertEqual(self.captures.totals()['capture_count'], 1)
        self.assertEqual(self.client.post('/api/backups/retention/preview',
                                          json={'keep': 'lots'}).status_code, 400)

    def test_running_the_rule_by_hand_removes_what_it_selects(self):
        for index in range(3):
            self.displace(f"{SHOW} - S01E01 - v{index}.mkv", f"transfer_{index}")
        self.assertEqual(self.captures.totals()['capture_count'], 3)   # all inside the grace

        preview = self.client.post('/api/backups/retention/preview',
                                   json={'keep': 1, 'grace_hours': 0}).get_json()
        self.assertEqual(preview['candidate_count'], 2)
        self.assertEqual(self.captures.totals()['capture_count'], 3)

        approved = [entry['capture_id'] for entry in preview['candidates']]
        body = self.client.post('/api/backups/retention/apply',
                                json={'keep': 1, 'grace_hours': 0,
                                      'approved': approved}).get_json()
        self.assertEqual(body['status'], 'success')
        self.assertEqual(body['deleted_count'], 2)
        self.assertEqual(self.captures.totals()['capture_count'], 1)
        run = self.client.get(f"/api/backups/runs/{body['run_id']}").get_json()['run']
        self.assertEqual((run['kind'], run['requested_by_kind']), ('auto_delete', 'admin'))

        # Nothing left to remove is an answer, not an error.
        again = self.client.post('/api/backups/retention/apply',
                                 json={'keep': 1, 'grace_hours': 0, 'approved': approved})
        self.assertEqual(again.status_code, 200)
        self.assertIn('Nothing was removed', again.get_json()['message'])

    def test_the_queue_is_the_rules_own_answer(self):
        self.engine.save_auto_delete(enabled=False)      # or the next sync removes it
        for index in range(3):
            row = self.displace(f"{SHOW} - S01E01 - v{index}.mkv", f"transfer_{index}")
            with self.db.get_connection() as conn:
                conn.execute('UPDATE backup_capture SET captured_at = ? WHERE capture_id = ?',
                             (f"2026-01-0{index + 1}T00:00:00Z", row['capture_id']))
                conn.commit()
        self.engine.save_auto_delete(enabled=True)
        body = self.client.get('/api/backups/retention/queue?days=0').get_json()
        self.assertEqual(body['status'], 'success')
        preview = self.client.post('/api/backups/retention/preview', json={}).get_json()
        self.assertEqual([item['version']['capture_id'] for item in body['items']],
                         [entry['capture_id'] for entry in preview['candidates']])
        self.assertEqual(body['due_now_count'], 1)
        self.assertIn('link', body['items'][0]['version'])
        self.assertEqual(self.captures.totals()['capture_count'], 3)        # reads only
        self.assertEqual(self.client.get('/api/backups/retention/queue').get_json()['days'], 7)
        self.assertEqual(
            self.client.get('/api/backups/retention/queue?days=soon').status_code, 400)

    def test_run_now_removes_only_what_the_preview_listed(self):
        """Another version is kept between the preview and the press of the button."""
        for index in range(2):
            self.displace(f"{SHOW} - S01E01 - v{index}.mkv", f"transfer_{index}")
        rule = {'keep': 1, 'grace_hours': 0}
        preview = self.client.post('/api/backups/retention/preview', json=rule).get_json()
        approved = [entry['capture_id'] for entry in preview['candidates']]
        self.assertEqual(len(approved), 1)

        self.displace(f"{SHOW} - S01E01 - v2.mkv", 'transfer_2')
        body = self.client.post('/api/backups/retention/apply',
                                json=dict(rule, approved=approved)).get_json()
        self.assertEqual(body['deleted'], approved)
        self.assertEqual(len(body['not_previewed']), 1)
        self.assertIn('1 more', body['message'])
        self.assertIn('preview again', body['message'])
        self.assertEqual(self.captures.totals()['capture_count'], 2)
        self.assertIsNotNone(self.captures.get(body['not_previewed'][0]))

    def test_run_now_without_a_previewed_list_is_refused(self):
        for index in range(3):
            self.displace(f"{SHOW} - S01E01 - v{index}.mkv", f"transfer_{index}")
        for body in ({'keep': 1, 'grace_hours': 0},
                     {'keep': 1, 'grace_hours': 0, 'approved': 'all'},
                     {'keep': 1, 'grace_hours': 0, 'approved': [1, 2]}):
            answer = self.client.post('/api/backups/retention/apply', json=body)
            self.assertEqual(answer.status_code, 400, body)
            self.assertIn('Preview', answer.get_json()['message'])
        self.assertEqual(self.captures.totals()['capture_count'], 3)

    def test_run_now_leaves_a_listed_version_the_rule_no_longer_chooses(self):
        for index in range(2):
            self.displace(f"{SHOW} - S01E01 - v{index}.mkv", f"transfer_{index}")
        rule = {'keep': 1, 'grace_hours': 0}
        preview = self.client.post('/api/backups/retention/preview', json=rule).get_json()
        approved = [entry['capture_id'] for entry in preview['candidates']]
        self.client.post(f"/api/backups/captures/{approved[0]}/pin", json={'pinned': True})
        body = self.client.post('/api/backups/retention/apply',
                                json=dict(rule, approved=approved)).get_json()
        self.assertEqual(body['deleted'], [])
        self.assertEqual(body['no_longer_chosen'], approved)
        self.assertEqual(self.captures.totals()['capture_count'], 2)

    def test_a_delete_by_id_needs_what_the_screen_showed(self):
        """From every screen: the list, the review list and the details pop-up."""
        capture = self.displace(f"{SHOW} - S01E01 - A.mkv")
        capture_id = capture['capture_id']
        other = self.displace(f"{SHOW} - S01E02 - B.mkv", 'transfer_2')
        refused = [
            self.client.post('/api/backups/delete', json={'capture_ids': [capture_id]}),
            self.client.post('/api/backups/delete', json={
                'capture_ids': [capture_id, other['capture_id']],
                'seen_links': self.seen(other)}),
            self.client.post(f"/api/backups/captures/{capture_id}/delete", json={}),
            self.client.post(f"/api/backups/captures/{capture_id}/delete",
                             json={'seen_link': 7}),
        ]
        for answer in refused:
            self.assertEqual(answer.status_code, 400)
            self.assertIn('what the list showed', answer.get_json()['message'])
        self.assertEqual(self.captures.totals()['capture_count'], 2)

    def test_the_details_delete_is_held_back_when_the_library_copy_went_away(self):
        capture = self.displace(f"{SHOW} - S01E01 - A.mkv")
        current = self.library_file(f"{SHOW} - S01E01 - Now.mkv")
        seen = self.seen(capture)[capture['capture_id']]
        os.unlink(current)
        answer = self.client.post(f"/api/backups/captures/{capture['capture_id']}/delete",
                                  json={'seen_link': seen})
        self.assertEqual(answer.status_code, 400)
        self.assertIn('changed since the list was shown', answer.get_json()['message'])
        self.assertIsNotNone(self.captures.get(capture['capture_id']))

    def test_the_new_parts_of_the_rule_save_and_read_back(self):
        body = self.client.post('/api/backups/retention', json={
            'keep_movies': 3, 'max_age_days': 90, 'extras_days': 30,
            'unidentified_days': 14, 'max_gb': 500, 'daily': True}).get_json()
        self.assertEqual(body['status'], 'success')
        rule = self.client.get('/api/backups/retention').get_json()['retention']
        self.assertEqual((rule['keep_movies'], rule['max_age_days'], rule['extras_days'],
                          rule['unidentified_days'], rule['max_gb'], rule['daily']),
                         (3, 90, 30, 14, 500, True))
        self.assertEqual((rule['keep'], rule['grace_hours'], rule['enabled']), (2, 168, True))

    def loose(self, name):
        """A file nothing can place, kept in the Unidentified area."""
        tray = self.engine.tray(name)
        os.makedirs(tray)
        with open(os.path.join(tray, f'{name}.bin'), 'wb') as handle:
            handle.write(b'?' * 10)
        self.transfers.create({'transfer_id': name, 'media_type': 'tvshows',
                               'dest_path': os.path.join(self.tmp.name, 'elsewhere'),
                               'status': 'completed'})
        self.engine.settle_transfer(name, 'completed')

    def test_unidentified_files_are_deleted_by_id_after_a_preview(self):
        """Only what was listed goes: one that arrives after the list stays."""
        self.loose('first')
        shown = [c['capture_id'] for c in
                 self.client.get('/api/backups/unsorted').get_json()['captures']]
        self.assertEqual(len(shown), 1)
        preview = self.client.post('/api/backups/delete/preview',
                                   json={'capture_ids': shown}).get_json()
        self.assertEqual([c['capture_id'] for c in preview['captures']], shown)
        seen = self.seen(*shown)
        self.assertEqual(list(seen.values()), ['unidentified'])

        self.loose('second')                    # after the list was drawn
        refused = self.client.post('/api/backups/delete', json={'capture_ids': shown})
        self.assertEqual(refused.status_code, 400, 'not without what the screen showed')
        body = self.client.post('/api/backups/delete',
                                json={'capture_ids': shown, 'seen_links': seen}).get_json()
        self.assertEqual(body['deleted'], shown)
        left = [c['capture_id'] for c in
                self.client.get('/api/backups/unsorted').get_json()['captures']]
        self.assertEqual(len(left), 1)
        self.assertNotIn(left[0], shown)


class _CoordinatorShim:
    """What routes/backups.py reaches for on the coordinator."""

    def __init__(self, service, engine, capture_model):
        self.backups = service
        self.backup_engine = engine
        self.capture_model = capture_model

if __name__ == '__main__':
    unittest.main()
