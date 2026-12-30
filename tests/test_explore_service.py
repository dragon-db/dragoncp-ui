#!/usr/bin/env python3
"""
End-to-end backend test: remote listing -> comparison -> plan -> execution.

The remote side is faked at the ssh boundary (one command in, one listing out),
the local side is a real directory on disk, and the transfer pipeline is faked
at the coordinator boundary — so everything in between is the real code.
"""

import json
import os
import shlex
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from datetime import datetime, timedelta

from models.database import DatabaseManager
from models.media_title import MediaTitleStore
from models.webhook import SeriesWebhookNotification, WebhookNotification
from services.explore.store import ExploreStore
from services.explore.service import ExploreError, ExploreService
from services.title_folders import TitleFolders

MB = 1024 * 1024


class FakeSSH:
    """Answers the one `find` command RemoteInventory issues."""

    def __init__(self, rows, directories=(), connected=True):
        self.rows = rows
        self.directories = list(directories)
        self.connected = connected
        self.commands = []

    @staticmethod
    def _quote_remote_path(path):
        return shlex.quote(path)

    def execute_command(self, command):
        self.commands.append(command)
        if not self.connected:
            return 1, '', 'Not connected'
        payload = ''
        for directory in self.directories:
            payload += f"D\t0\t0\t{directory}\0"
        for rel, size, mtime in self.rows:
            payload += f"F\t{size}\t{mtime}\t{rel}\0"
        return 0, payload, ''


class FakeCoordinator:
    """
    The coordinator as Explore sees it: a queue that takes or refuses a copy,
    and a real Backup Engine over the test's temp folders.
    """

    def __init__(self, backup_root, succeed=True, config=None):
        from tests.test_backup_engine import Queue, Stack
        self.calls = []
        self.succeed = succeed
        # What the repair guard reads. Set to raise to test the "cannot tell"
        # branch, which has to refuse rather than proceed.
        self.active = []
        self.queue_manager = Queue()
        self.stack = Stack(tempfile.mkdtemp(dir=os.path.dirname(backup_root)),
                           libraries=config or FakeConfig({'BACKUP_PATH': backup_root}),
                           coordinator=self).attach(self)

    def get_active_transfers(self):
        if isinstance(self.active, Exception):
            raise self.active
        return list(self.active)

    def start_transfer(self, transfer_id, source_path, dest_path, operation_type='folder',
                       media_type='', folder_name='', season_name=None,
                       is_simulation=False, simulation_bwlimit=None, extra_fields=None):
        call = {
            'transfer_id': transfer_id,
            'source_path': source_path,
            'dest_path': dest_path,
            'operation_type': operation_type,
            'media_type': media_type,
            'folder_name': folder_name,
            'season_name': season_name,
            'extra_fields': extra_fields or {},
        }
        self.calls.append(call)
        if self.succeed:
            self.stack.transfers.create(dict(
                call, status='running', **(extra_fields or {})))
        return (True, 'running') if self.succeed else (False, 'failed')

    def copy_ended(self, transfer_id=None, status='completed'):
        """The copy ended: the Backup Engine settles it, as the coordinator does."""
        transfer_id = transfer_id or self.calls[-1]['transfer_id']
        self.stack.transfers.update(transfer_id, {'status': status})
        return self.backup_engine.settle_transfer(transfer_id, status)


class FakeConfig:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=''):
        return self.values.get(key, default)

    def get_destination_paths(self):
        return [v for k, v in self.values.items() if k.endswith('_DEST_PATH') and v]

    def get_all_allowed_paths(self):
        """The same seven keys the real config treats as the security boundary."""
        keys = ('MOVIE_PATH', 'TVSHOW_PATH', 'ANIME_PATH', 'MOVIE_DEST_PATH',
                'TVSHOW_DEST_PATH', 'ANIME_DEST_PATH', 'BACKUP_PATH')
        return [self.values[k] for k in keys if self.values.get(k)]


def in_each_library(test):
    """The test for a show, an anime and a film, in one library each."""
    def each(self):
        for media_type in ('tvshows', 'anime', 'movies'):
            with self.subTest(media_type):
                test(self, media_type, self.library(media_type))
    return each


def ep(series, folder, code, quality='WEBDL-1080p', group='HONE'):
    return f"{series}/{folder}/{series} - {code} - Title [{quality}][{group}-Dragon DB].mkv"


class ExploreServiceCase(unittest.TestCase):
    SERIES = 'Test Show (2024)'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

        self.local_root = os.path.join(self.tmp.name, 'tv_shows')
        self.backup_root = os.path.join(self.tmp.name, 'backup')
        os.makedirs(self.local_root)
        os.makedirs(self.backup_root)

        self.config = FakeConfig({
            'TVSHOW_PATH': '/remote/TV Shows',
            'TVSHOW_DEST_PATH': self.local_root,
            'MOVIE_PATH': '/remote/Movies',
            'MOVIE_DEST_PATH': os.path.join(self.tmp.name, 'movies'),
            'ANIME_PATH': '/remote/Anime',
            'ANIME_DEST_PATH': os.path.join(self.tmp.name, 'anime'),
            'BACKUP_PATH': self.backup_root,
        })

        self.db = DatabaseManager(os.path.join(self.tmp.name, 'explore_test.db'))
        self.coordinator = FakeCoordinator(self.backup_root, config=self.config)

    # ---- helpers ----------------------------------------------------------

    def write_local(self, rel, size=10 * MB):
        path = os.path.join(self.local_root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as handle:
            handle.write(b'\0' * size)
        return path

    def service(self, remote_rows, directories=()):
        ssh = FakeSSH(remote_rows, directories)
        return ExploreService(self.config, self.db, self.coordinator, ssh)


class ExploreServiceTests(ExploreServiceCase):

    # ---- reads ------------------------------------------------------------

    def test_tree_reports_status_and_caches_the_result(self):
        remote = [(ep(self.SERIES, 'Season 01', f'S01E{i:02d}'), 10 * MB, 100) for i in range(1, 6)]
        self.write_local(ep(self.SERIES, 'Season 01', 'S01E01'))
        self.write_local(ep(self.SERIES, 'Season 01', 'S01E02'))

        service = self.service(remote)
        tree = service.tree('tvshows', refresh=True)

        self.assertEqual(len(tree['series']), 1)
        entry = tree['series'][0]
        self.assertEqual(entry['name'], self.SERIES)
        self.assertEqual(entry['status'], 'PARTIAL_SYNC')
        self.assertEqual(entry['counts']['in_sync'], 2)
        self.assertEqual(entry['counts']['missing'], 3)

        # Second read comes from the snapshot without touching the remote.
        service.ssh_manager.commands.clear()
        cached = service.tree('tvshows')
        self.assertTrue(cached['stale'])
        self.assertEqual(cached['series'][0]['counts']['missing'], 3)
        self.assertEqual(service.ssh_manager.commands, [])

    def test_no_browse_session_is_a_409_not_an_empty_library(self):
        service = ExploreService(self.config, self.db, self.coordinator,
                                 FakeSSH([], connected=False))
        with self.assertRaises(ExploreError) as caught:
            service.tree('tvshows', refresh=True)
        self.assertEqual(caught.exception.status, 409)

    def test_unknown_library_is_a_404(self):
        service = self.service([])
        with self.assertRaises(ExploreError) as caught:
            service.tree('podcasts', refresh=True)
        self.assertEqual(caught.exception.status, 404)

    def test_season_view_lists_episodes_with_labels(self):
        remote = [(ep(self.SERIES, 'Season 01', f'S01E{i:02d}'), 10 * MB, 100) for i in range(1, 4)]
        self.write_local(ep(self.SERIES, 'Season 01', 'S01E01'))
        season = self.service(remote).season('tvshows', self.SERIES, 'Season 01')

        labels = {e['code']: e['label'] for e in season['episodes']}
        self.assertEqual(labels['S01E01'], 'IN_SYNC')
        self.assertEqual(labels['S01E02'], 'MISSING')
        self.assertEqual(labels['S01E03'], 'MISSING')

    # ---- planning ---------------------------------------------------------

    def test_season_sync_plan_downloads_what_is_missing(self):
        remote = [(ep(self.SERIES, 'Season 01', f'S01E{i:02d}'), 10 * MB, 100) for i in range(1, 6)]
        for i in range(1, 3):
            self.write_local(ep(self.SERIES, 'Season 01', f'S01E{i:02d}'))

        plan = self.service(remote).plan(
            'tvshows', 'sync_season', self.SERIES, season_label='Season 01')

        self.assertEqual(plan['counts']['fetch'], 3)
        self.assertNotIn('remove', plan['counts'])
        self.assertTrue(plan['safe'])
        self.assertIn('plan_id', plan)
        self.assertIn('downloads 3', plan['verdict'])

    def test_a_cleaned_up_remote_leaves_the_local_copies_alone(self):
        # The remote holds 2 of the 10 episodes kept here. Nothing to do, and
        # nothing to approve: the media server keeps what the remote dropped.
        remote = [(ep(self.SERIES, 'Season 01', f'S01E{i:02d}'), 10 * MB, 100) for i in range(1, 3)]
        kept = [self.write_local(ep(self.SERIES, 'Season 01', f'S01E{i:02d}'))
                for i in range(1, 11)]

        service = self.service(remote)
        plan = service.plan('tvshows', 'sync_season', self.SERIES, season_label='Season 01')

        self.assertTrue(plan['is_empty'])
        self.assertTrue(plan['safe'])
        self.assertFalse(plan['requires_override'])
        self.assertFalse(plan['is_destructive'])
        self.assertEqual(plan['kept_here'], 8)
        self.assertEqual(plan['groups'], [])
        self.assertIn('8 files kept only here are left as they are', plan['verdict'])

        with self.assertRaises(ExploreError) as caught:
            service.execute(plan['plan_id'])
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(self.coordinator.calls, [])
        self.assertTrue(all(os.path.isfile(path) for path in kept))

    def test_a_sync_fetches_the_new_episode_and_keeps_the_ones_only_here(self):
        remote = [(ep(self.SERIES, 'Season 01', f'S01E{i:02d}'), 10 * MB, 100) for i in (4, 5)]
        kept = [self.write_local(ep(self.SERIES, 'Season 01', f'S01E{i:02d}'))
                for i in range(1, 5)]

        service = self.service(remote)
        plan = service.plan('tvshows', 'sync_season', self.SERIES, season_label='Season 01')
        self.assertEqual(plan['counts'], {
            'fetch': 1, 'supersede': 0,
            'incoming_bytes': 10 * MB, 'backup_bytes': 0})
        self.assertEqual(plan['kept_here'], 3)

        service.execute(plan['plan_id'])

        with open(self.coordinator.calls[0]['extra_fields']['explore_files_from']) as handle:
            listed = [line for line in handle.read().split('\n') if line]
        self.assertEqual(listed, [os.path.basename(ep(self.SERIES, 'Season 01', 'S01E05'))])
        self.assertTrue(all(os.path.isfile(path) for path in kept))
        backed_up = [name for _root, _dirs, files in os.walk(self.backup_root)
                     for name in files if name.endswith('.mkv')]
        self.assertEqual(backed_up, [])

    def test_a_plan_saved_before_this_rule_cannot_remove_a_file(self):
        # A plan lives 15 minutes, so one stored by the previous version, with
        # a removal in it, can still be approved just after an update.
        remote = [(ep(self.SERIES, 'Season 01', 'S01E02'), 10 * MB, 100)]
        only_here = self.write_local(ep(self.SERIES, 'Season 01', 'S01E01'))

        service = self.service(remote)
        plan = service.plan('tvshows', 'sync_season', self.SERIES, season_label='Season 01')
        with self.db.get_connection() as conn:
            row = conn.execute('SELECT payload FROM explore_plan WHERE plan_id = ?',
                               (plan['plan_id'],)).fetchone()
            payload = json.loads(row['payload'])
            payload['exec']['units'][0]['backups'].append({
                'action': 'remove', 'rel': '',
                'local_rel': os.path.basename(only_here), 'local_size': 10 * MB,
                'code': 'S01E01', 'season_label': 'Season 01'})
            conn.execute('UPDATE explore_plan SET payload = ? WHERE plan_id = ?',
                         (json.dumps(payload), plan['plan_id']))
            conn.commit()

        service.execute(plan['plan_id'])

        self.assertEqual(len(self.coordinator.calls), 1)
        self.assertTrue(os.path.isfile(only_here))

    # ---- execution --------------------------------------------------------

    def test_execute_writes_the_file_list_and_starts_a_transfer(self):
        remote = [(ep(self.SERIES, 'Season 01', f'S01E{i:02d}'), 10 * MB, 100) for i in range(1, 4)]
        self.write_local(ep(self.SERIES, 'Season 01', 'S01E01'))

        service = self.service(remote)
        plan = service.plan('tvshows', 'sync_season', self.SERIES, season_label='Season 01')
        result = service.execute(plan['plan_id'])

        self.assertEqual(len(self.coordinator.calls), 1)
        call = self.coordinator.calls[0]
        self.assertEqual(call['operation_type'], 'explore_sync')
        self.assertEqual(call['folder_name'], self.SERIES)
        self.assertTrue(call['dest_path'].endswith('Season 01'))

        files_from = call['extra_fields']['explore_files_from']
        self.assertTrue(os.path.isfile(files_from))
        with open(files_from) as handle:
            listed = handle.read().strip().split('\n')
        self.assertEqual(len(listed), 2)                      # E02 and E03
        self.assertTrue(all('/' not in name for name in listed))
        self.assertEqual(call['extra_fields']['explore_mode'], 'sync')
        self.assertIsNotNone(result['transfer_id'])

    def test_a_title_spelled_differently_here_is_synced_into_its_own_folder(self):
        theirs, ours = 'Test Show (2024)', 'Test Show'
        self.write_local(ep(ours, 'Season 1', 'S01E01'))
        service = self.service([(ep(theirs, 'Season 01', code), 10 * MB, 100)
                                for code in ('S01E01', 'S01E02')])
        [series] = service.tree('tvshows')['series']
        self.assertEqual((series['name'], series['local_name']), (theirs, ours))
        self.assertEqual(series['counts']['missing'], 1)

        plan = service.plan('tvshows', 'sync_season', theirs, season_label='Season 01')
        self.assertTrue(any(ours in warning for warning in plan['warnings']))
        service.execute(plan['plan_id'])

        call = self.coordinator.calls[0]
        self.assertEqual(call['dest_path'].rstrip('/'),
                         os.path.join(self.local_root, ours, 'Season 1'))
        self.assertIn(theirs, call['source_path'])
        self.assertEqual(call['folder_name'], ours)
        self.assertEqual(os.listdir(self.local_root), [ours])

    def test_a_folder_that_could_be_two_titles_is_given_to_neither(self):
        self.write_local(ep('Test Show', 'Season 01', 'S01E01'))
        rows = [(ep(title, 'Season 01', 'S01E01'), 10 * MB, 100)
                for title in ('Test Show (2019)', 'Test Show (2024)')]
        names = {s['name']: s['local_name'] for s in self.service(rows).tree('tvshows')['series']}
        self.assertEqual(names['Test Show (2019)'], 'Test Show (2019)')
        self.assertEqual(names['Test Show (2024)'], 'Test Show (2024)')

    def test_a_plan_warns_about_a_second_copy_here(self):
        old = [ep(self.SERIES, 'Season 01', 'S01E01', quality) for quality in ('HDTV-720p', 'SDTV')]
        for rel in old:
            self.write_local(rel, size=2 * MB)
        service = self.service([(ep(self.SERIES, 'Season 01', 'S01E01'), 10 * MB, 100)])
        plan = service.plan('tvshows', 'sync_season', self.SERIES, season_label='Season 01')
        self.assertEqual(plan['counts']['supersede'], 1)
        [warning] = plan['warnings']
        self.assertIn('S01E01 will have 2 files here', warning)

    def test_an_upgrade_keeps_the_old_file_once_the_new_one_has_arrived(self):
        # The anti-duplicate rule, end to end: same episode, different filename.
        # New file first, old file after: nothing leaves the library until the
        # copy has ended and the replacement is on disk.
        old = ep(self.SERIES, 'Season 01', 'S01E01', 'WEBDL-1080p', 'OLD')
        new = ep(self.SERIES, 'Season 01', 'S01E01', 'Bluray-2160p', 'NEW')
        local_path = self.write_local(old, size=5 * MB)

        service = self.service([(new, 20 * MB, 200)])
        plan = service.plan('tvshows', 'sync_season', self.SERIES, season_label='Season 01')
        self.assertEqual(plan['counts']['supersede'], 1)

        service.execute(plan['plan_id'])

        # Only the new file is queued to arrive, and the old one is still here.
        with open(self.coordinator.calls[0]['extra_fields']['explore_files_from']) as handle:
            listed = handle.read().split('\n')
        self.assertIn(os.path.basename(new), [line for line in listed if line])
        self.assertTrue(os.path.exists(local_path), 'nothing moves before the copy')
        self.assertEqual(self.coordinator.stack.versions(), [])
        self.assertEqual([run['state'] for run in self.coordinator.stack.runs('explore')],
                         ['waiting'])

        # The copy ends with the new file in place: now the old one is kept.
        self.write_local(new, size=20 * MB)
        result = self.coordinator.copy_ended()

        self.assertEqual(len(result['moved']), 1)
        self.assertFalse(os.path.exists(local_path))
        self.assertEqual(self.coordinator.stack.kept_files(),
                         [os.path.relpath(local_path, self.local_root)])
        self.assertEqual([run['state'] for run in self.coordinator.stack.runs('explore')],
                         ['completed'])

    def test_an_upgrade_whose_copy_failed_leaves_the_old_file_in_the_library(self):
        old = ep(self.SERIES, 'Season 01', 'S01E01', 'WEBDL-1080p', 'OLD')
        new = ep(self.SERIES, 'Season 01', 'S01E01', 'Bluray-2160p', 'NEW')
        local_path = self.write_local(old, size=5 * MB)

        service = self.service([(new, 20 * MB, 200)])
        plan = service.plan('tvshows', 'sync_season', self.SERIES, season_label='Season 01')
        service.execute(plan['plan_id'])

        # The copy failed and the new file never came.
        result = self.coordinator.copy_ended(status='failed')

        self.assertEqual(result['moved'], [])
        self.assertEqual(len(result['left']), 1)
        self.assertTrue(os.path.exists(local_path))
        self.assertEqual(self.coordinator.stack.versions(), [])

    def test_download_never_removes_and_uses_ignore_existing_mode(self):
        remote = [(ep(self.SERIES, 'Season 01', f'S01E{i:02d}'), 10 * MB, 100) for i in range(1, 4)]
        self.write_local(ep(self.SERIES, 'Season 01', 'S01E01'))

        service = self.service(remote)
        plan = service.plan('tvshows', 'download', self.SERIES,
                            season_label='Season 01', codes=['S01E02'])
        self.assertEqual(plan['counts']['fetch'], 1)
        self.assertEqual(plan['counts']['supersede'], 0)

        service.execute(plan['plan_id'])
        self.assertEqual(self.coordinator.calls[0]['extra_fields']['explore_mode'], 'download')

    def test_replace_leaves_the_rest_of_the_season_alone(self):
        old = ep(self.SERIES, 'Season 01', 'S01E23', 'WEBDL-1080p', 'OLD')
        new = ep(self.SERIES, 'Season 01', 'S01E23', 'Bluray-2160p', 'NEW')
        for i in range(1, 23):
            self.write_local(ep(self.SERIES, 'Season 01', f'S01E{i:02d}'))
        self.write_local(old, size=5 * MB)

        service = self.service([(new, 20 * MB, 200)])
        plan = service.plan('tvshows', 'replace', self.SERIES,
                            season_label='Season 01', codes=['S01E23'])

        self.assertEqual(plan['counts']['supersede'], 1)
        self.assertEqual(plan['counts']['backup_bytes'], 5 * MB)
        self.assertTrue(plan['safe'])

        service.execute(plan['plan_id'])
        self.write_local(new, size=20 * MB)
        self.coordinator.copy_ended()

        remaining = os.listdir(os.path.join(self.local_root, self.SERIES, 'Season 01'))
        self.assertEqual(len(remaining), 23)   # the 22 untouched episodes and the new one
        self.assertNotIn(os.path.basename(old), remaining)
        self.assertEqual(len(self.coordinator.stack.kept_files()), 1)

    def test_replacing_a_nested_copy_clears_the_folder_it_was_stranded_in(self):
        # The remote file lands under the very name the wrapper folder had, so
        # the folder has to be gone before the copy starts.
        name = os.path.basename(ep(self.SERIES, 'Season 01', 'S01E14'))
        season_dir = os.path.join(self.local_root, self.SERIES, 'Season 01')
        self.write_local(f'{self.SERIES}/Season 01/{name}/{name}')
        self.write_local(ep(self.SERIES, 'Season 01', 'S01E13'))

        service = self.service([(f'{self.SERIES}/Season 01/{name}', 10 * MB, 100)])
        tree = service.tree('tvshows', refresh=True)
        self.assertEqual(tree['series'][0]['status'], 'NEEDS_REPAIR')

        plan = service.plan('tvshows', 'replace', self.SERIES,
                            season_label='Season 01', codes=['S01E14'])
        self.assertEqual(plan['counts']['supersede'], 1)
        service.execute(plan['plan_id'])

        self.assertFalse(os.path.exists(os.path.join(season_dir, name)),
                         'the wrapper folder is gone')
        self.assertTrue(os.path.isdir(season_dir), 'the season folder stays')
        self.assertEqual(len(os.listdir(season_dir)), 1)   # S01E13, untouched

    def test_a_wrapper_holding_anything_else_is_left_in_place(self):
        name = os.path.basename(ep(self.SERIES, 'Season 01', 'S01E14'))
        self.write_local(f'{self.SERIES}/Season 01/{name}/{name}')
        keep = self.write_local(f'{self.SERIES}/Season 01/{name}/notes.nfo', size=10)

        service = self.service([(f'{self.SERIES}/Season 01/{name}', 10 * MB, 100)])
        plan = service.plan('tvshows', 'replace', self.SERIES,
                            season_label='Season 01', codes=['S01E14'])
        service.execute(plan['plan_id'])

        self.assertTrue(os.path.exists(keep))

    def test_a_failed_start_puts_a_nested_copy_back_where_it_was(self):
        name = os.path.basename(ep(self.SERIES, 'Season 01', 'S01E14'))
        stranded = self.write_local(f'{self.SERIES}/Season 01/{name}/{name}')

        self.coordinator.succeed = False
        service = self.service([(f'{self.SERIES}/Season 01/{name}', 10 * MB, 100)])
        plan = service.plan('tvshows', 'replace', self.SERIES,
                            season_label='Season 01', codes=['S01E14'])
        with self.assertRaises(ExploreError):
            service.execute(plan['plan_id'])

        self.assertTrue(os.path.isfile(stranded))
        self.assertEqual(self.coordinator.stack.versions(), [])
        self.assertNotIn('waiting',
                         [run['state'] for run in self.coordinator.stack.runs()])

    # ---- the plan gate ----------------------------------------------------

    def test_a_plan_can_only_be_executed_once(self):
        remote = [(ep(self.SERIES, 'Season 01', 'S01E01'), 10 * MB, 100)]
        service = self.service(remote)
        plan = service.plan('tvshows', 'sync_season', self.SERIES, season_label='Season 01')

        service.execute(plan['plan_id'])
        with self.assertRaises(ExploreError) as caught:
            service.execute(plan['plan_id'])
        self.assertEqual(caught.exception.status, 409)

    def test_an_unsafe_plan_needs_an_override_and_the_typed_name(self):
        # No room for what would arrive: the plan is stopped for a person.
        remote = [(ep(self.SERIES, 'Season 01', 'S01E01'), 10 * MB, 100)]
        service = self.service(remote)

        def plan():
            with unittest.mock.patch('services.explore.planner._free_bytes', return_value=0):
                return service.plan('tvshows', 'sync_season', self.SERIES,
                                    season_label='Season 01')

        first = plan()
        self.assertFalse(first['safe'])
        self.assertTrue(first['requires_override'])
        self.assertEqual([c['id'] for c in first['checks'] if not c['passed']], ['free_space'])

        with self.assertRaises(ExploreError) as caught:
            service.execute(first['plan_id'])
        self.assertEqual(caught.exception.status, 422)

        with self.assertRaises(ExploreError):
            service.execute(plan()['plan_id'], override=True, confirm_text='wrong')

        result = service.execute(plan()['plan_id'], override=True, confirm_text='Season 01')
        self.assertIsNotNone(result)

    def test_a_failed_start_rolls_the_backup_moves_back(self):
        old = ep(self.SERIES, 'Season 01', 'S01E01', 'WEBDL-1080p', 'OLD')
        new = ep(self.SERIES, 'Season 01', 'S01E01', 'Bluray-2160p', 'NEW')
        local_path = self.write_local(old, size=5 * MB)

        self.coordinator.succeed = False
        service = self.service([(new, 20 * MB, 200)])
        plan = service.plan('tvshows', 'sync_season', self.SERIES, season_label='Season 01')

        with self.assertRaises(ExploreError):
            service.execute(plan['plan_id'])

        # Nothing was lost: the library is exactly as it was.
        self.assertTrue(os.path.exists(local_path))

    # ---- test mode --------------------------------------------------------

    def test_test_mode_does_not_move_local_files(self):
        """
        TEST_MODE puts rsync into --dry-run. The backup moves have to be
        skipped too, or a rehearsal deletes the local file and never fetches
        its replacement.
        """
        old = ep(self.SERIES, 'Season 01', 'S01E01', 'WEBDL-1080p', 'OLD')
        new = ep(self.SERIES, 'Season 01', 'S01E01', 'Bluray-2160p', 'NEW')
        local_path = self.write_local(old, size=5 * MB)

        service = self.service([(new, 20 * MB, 200)])
        plan = service.plan('tvshows', 'sync_season', self.SERIES, season_label='Season 01')
        self.assertEqual(plan['counts']['supersede'], 1)

        with unittest.mock.patch.dict(os.environ, {'TEST_MODE': '1'}):
            service.execute(plan['plan_id'])

        # The local file is exactly where it was.
        self.assertTrue(os.path.exists(local_path))
        self.assertEqual(os.path.getsize(local_path), 5 * MB)

    # ---- history ----------------------------------------------------------

    def test_history_records_what_a_run_did_file_by_file(self):
        remote = [(ep(self.SERIES, 'Season 01', f'S01E{i:02d}'), 10 * MB, 100) for i in range(1, 3)]
        service = self.service(remote)
        plan = service.plan('tvshows', 'sync_season', self.SERIES, season_label='Season 01')
        result = service.execute(plan['plan_id'])

        files = service.store.files_for(result['transfer_id'])
        self.assertEqual(len(files), 2)
        self.assertTrue(all(f['action'] == 'fetch' for f in files))




class OldPlanTests(ExploreServiceCase):
    """A plan the version before 2.4.7 saved: it has no folder name in its parts."""

    def saved_by_the_old_version(self, service, parts):
        """A plan for two seasons, with the old shape in the parts named."""
        plan = service.plan('tvshows', 'sync_series', self.SERIES)
        with self.db.get_connection() as conn:
            payload = json.loads(conn.execute(
                'SELECT payload FROM explore_plan WHERE plan_id = ?',
                (plan['plan_id'],)).fetchone()['payload'])
            units = payload['exec']['units']
            self.assertEqual(len(units), 2)
            for part in parts:
                del units[part]['folder_name']
            conn.execute('UPDATE explore_plan SET payload = ? WHERE plan_id = ?',
                         (json.dumps(payload), plan['plan_id']))
            conn.commit()
        return plan['plan_id']

    def test_it_is_refused_whole_before_anything_happens(self):
        old = self.write_local(ep(self.SERIES, 'Season 01', 'S01E01', group='OLD'), size=5 * MB)
        service = self.service([(ep(self.SERIES, f'Season 0{n}', f'S0{n}E01'), 20 * MB, 100)
                                for n in (1, 2)])
        for parts in ((0, 1), (0,), (1,)):
            with self.subTest(parts=parts):
                plan_id = self.saved_by_the_old_version(service, parts)
                for use in (service.execute, service.dry_run, service.execute):
                    with self.assertRaises(ExploreError) as raised:
                        use(plan_id)
                    self.assertEqual(raised.exception.status, 409)
                    self.assertIn('make the plan again', str(raised.exception))
                self.assertIsNotNone(service.store.peek_plan(plan_id), 'not used up')
                self.assertEqual(self.coordinator.calls, [])
                self.assertTrue(os.path.isfile(old))
                self.assertEqual(
                    [name for _d, _s, names in os.walk(self.backup_root) for name in names], [])

        # Made again, the same plan runs.
        plan = service.plan('tvshows', 'sync_series', self.SERIES)
        service.execute(plan['plan_id'])
        self.assertEqual(len(self.coordinator.calls), 2)


class SameNameFolderTests(ExploreServiceCase):
    """Two titles with one name: which folder here a remote folder means."""

    THEIRS, FIRST, SECOND = 'Example Show', 'Example Show (2001)', 'Example Show (2019)'

    def setUp(self):
        super().setUp()
        for key in ('MOVIE_DEST_PATH', 'ANIME_DEST_PATH'):
            os.makedirs(self.config.get(key))

    def library(self, media_type):
        """Both titles, as Sonarr or Radarr know them, each with its folder here."""
        root = self.config.get({'movies': 'MOVIE_DEST_PATH', 'anime': 'ANIME_DEST_PATH',
                                'tvshows': 'TVSHOW_DEST_PATH'}[media_type])
        titles = MediaTitleStore(self.db)
        source = 'radarr' if media_type == 'movies' else 'sonarr'
        for external_id, folder, year in (('900', self.FIRST, 2001), ('100', self.SECOND, 2019)):
            os.makedirs(os.path.join(root, folder))
            titles.upsert(source, external_id, title='Example Show', year=year,
                          media_type=media_type, local_folder=folder)
        return root

    def arrives(self, media_type, title_id, path):
        self.count = getattr(self, 'count', 0) + 1
        said = {'notification_id': f'n{self.count}', 'media_type': media_type,
                'title': 'Example Show', 'series_title': 'Example Show', 'year': None,
                'folder_path': path, 'series_path': path, 'season_path': path, 'file_path': path,
                'tmdb_id': title_id, 'tvdb_id': title_id}
        model = WebhookNotification if media_type == 'movies' else SeriesWebhookNotification
        model(self.db).create(said)

    def folder(self, media_type, root, **kw):
        return TitleFolders(self.db, media_type, root).settle(self.THEIRS, **kw).folder_name

    @in_each_library
    def test_a_folder_used_again_is_the_newest_titles_whatever_the_ids(self, media_type, root):
        path = f"/remote/{media_type}/{self.THEIRS}"
        self.arrives(media_type, 900, path)
        self.arrives(media_type, 100, path + '/')
        self.assertEqual(self.folder(media_type, root), self.SECOND)
        # And back again: the last arrival, not the highest or lowest id.
        self.arrives(media_type, 900, path)
        self.assertEqual(self.folder(media_type, root), self.FIRST)

    @in_each_library
    def test_one_folder_name_in_two_places_is_not_guessed(self, media_type, root):
        self.arrives(media_type, 900, f"/remote/one/{self.THEIRS}")
        self.arrives(media_type, 100, f"/remote/two/{self.THEIRS}")
        self.assertEqual(self.folder(media_type, root), self.THEIRS)
        # Not by its name either, when one folder here that is nobody's looks like it.
        os.makedirs(os.path.join(root, self.THEIRS.upper()))
        self.assertEqual(self.folder(media_type, root), self.THEIRS)
        # An id settles it, and so does a folder with exactly that name.
        self.assertEqual(self.folder(media_type, root, external_id=100), self.SECOND)
        os.makedirs(os.path.join(root, self.THEIRS, 'Season 1'))
        if media_type != 'movies':
            unit = TitleFolders(self.db, media_type, root).settle(self.THEIRS, 'Season 01')
            self.assertEqual(unit.dest_path, os.path.join(root, self.THEIRS, 'Season 1'))

    @in_each_library
    def test_an_id_decides_before_what_arrived_last(self, media_type, root):
        self.arrives(media_type, 100, f"/remote/{media_type}/{self.THEIRS}")
        folders = TitleFolders(self.db, media_type, root)
        # One lookup answers for both ids, and the first answer does not stick.
        self.assertEqual([folders.settle(self.THEIRS, external_id=i).folder_name
                          for i in (900, 100, None)],
                         [self.FIRST, self.SECOND, self.SECOND])

    def test_a_name_that_stands_for_two_does_not_cost_the_others_their_folder(self):
        self.library('tvshows')
        self.arrives('tvshows', 900, f"/remote/one/{self.THEIRS}")
        self.arrives('tvshows', 100, f"/remote/two/{self.THEIRS}")
        self.write_local(ep('Test Show', 'Season 01', 'S01E01'))
        service = self.service([(ep(name, 'Season 01', 'S01E01'), 10 * MB, 100)
                                for name in (self.THEIRS, self.SERIES)])
        with unittest.mock.patch('services.title_folders.os.listdir', side_effect=OSError):
            names = {s['name']: s['local_name'] for s in service.tree('tvshows')['series']}
        self.assertEqual(names[self.SERIES], 'Test Show')
        self.assertEqual(names[self.THEIRS], self.THEIRS)

    def test_a_plan_for_a_reused_folder_replaces_only_the_right_shows_file(self):
        root = self.library('tvshows')
        path = f"/remote/TV Shows/{self.THEIRS}"
        self.arrives('tvshows', 900, path)
        self.arrives('tvshows', 100, path)
        for folder in (self.FIRST, self.SECOND):
            self.write_local(ep(folder, 'Season 01', 'S01E01', group='OLD'), size=5 * MB)
        service = self.service([(ep(self.THEIRS, 'Season 01', 'S01E01'), 20 * MB, 100)])
        plan = service.plan('tvshows', 'sync_season', self.THEIRS, season_label='Season 01')
        [unit] = service.store.peek_plan(plan['plan_id'])['exec']['units']
        self.assertEqual(unit['dest_root'].rstrip('/'),
                         os.path.join(root, self.SECOND, 'Season 01'))
        self.assertEqual([os.path.basename(b['local_rel'])[:19] for b in unit['backups']],
                         [self.SECOND])


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class _Session:
    """Stands in for RemoteSession: hands out a manager, can lose it, counts reconnects."""

    def __init__(self, manager, auto=True):
        self.manager = manager
        self.auto = auto
        self.reconnects = 0
        self.next_manager = None

    def alive(self):
        return bool(self.manager and self.manager.connected)

    def ensure(self):
        from services.remote_session import SessionUnavailable
        if self.alive():
            return self.manager
        if not self.auto:
            raise SessionUnavailable('Not connected. Auto-connect is off.', 'off')
        if self.next_manager is None:
            raise SessionUnavailable('Could not reach the remote server (timed out).', 'waiting')
        self.reconnects += 1
        self.manager, self.next_manager = self.next_manager, None
        return self.manager

    def status(self):
        return {'connected': self.alive(), 'auto_connect': self.auto}


class FreshnessTests(unittest.TestCase):
    """Opening Explore checks the remote, without walking it on every open (2026-10-20)."""

    SERIES = ExploreServiceCase.SERIES
    setUp = ExploreServiceCase.setUp
    write_local = ExploreServiceCase.write_local

    def walks(self):
        return len([c for c in self.ssh.commands if c.startswith('find ')])

    def fresh_service(self, remote_rows):
        from services.explore.service import ExploreService as Service
        self.ssh = FakeSSH(remote_rows)
        self.session = _Session(self.ssh)
        self.clock = _Clock()
        return Service(self.config, self.db, self.coordinator, session=self.session,
                       clock=self.clock)

    def remote(self, count=3):
        return [(ep(self.SERIES, 'Season 01', f'S01E{i:02d}'), 10 * MB, 100)
                for i in range(1, count + 1)]

    def import_webhook(self, nid='n1'):
        with self.db.get_connection() as conn:
            conn.execute(
                "INSERT INTO sonarr_webhook (notification_id, media_type, series_title, "
                "series_path, season_path) VALUES (?, 'tvshows', 'x', '/r/x', '/r/x/S1')", (nid,))
            conn.commit()

    def test_an_open_within_two_minutes_reuses_the_last_walk(self):
        from services.explore.service import FRESH_FOR
        service = self.fresh_service(self.remote())
        self.assertTrue(service.tree('tvshows', check='auto')['walked'])
        self.clock.now += FRESH_FOR - 1
        again = service.tree('tvshows', check='auto')
        self.assertFalse(again['walked'])
        self.assertFalse(again['stale'])
        self.assertEqual(self.walks(), 1)
        self.clock.now += 2
        self.assertTrue(service.tree('tvshows', check='auto')['walked'])
        self.assertEqual(self.walks(), 2)

    def test_an_import_since_the_walk_means_walk_again(self):
        from services.explore.service import MIN_WALK_GAP
        service = self.fresh_service(self.remote())
        service.tree('tvshows', check='auto')
        self.import_webhook()
        self.clock.now += MIN_WALK_GAP - 1
        self.assertFalse(service.tree('tvshows', check='auto')['walked'],
                         'a burst of webhooks does not turn every click into a walk')
        self.clock.now += 2
        self.assertTrue(service.tree('tvshows', check='auto')['walked'])

    def test_an_anime_import_does_not_mark_tv_as_changed(self):
        from services.explore.service import MIN_WALK_GAP
        service = self.fresh_service(self.remote())
        service.tree('tvshows', check='auto')
        with self.db.get_connection() as conn:
            conn.execute(
                "INSERT INTO sonarr_webhook (notification_id, media_type, series_title, "
                "series_path, season_path) VALUES ('a1', 'anime', 'x', '/r/x', '/r/x/S1')")
            conn.commit()
        self.clock.now += MIN_WALK_GAP + 1
        self.assertFalse(service.tree('tvshows', check='auto')['walked'])

    def test_recheck_walks_unless_one_just_finished(self):
        from services.explore.service import RECHECK_REUSE
        service = self.fresh_service(self.remote())
        service.tree('tvshows', check='auto')
        self.clock.now += RECHECK_REUSE - 1
        self.assertFalse(service.tree('tvshows', refresh=True)['walked'])
        self.clock.now += 2
        self.assertTrue(service.tree('tvshows', refresh=True)['walked'])

    def test_a_season_view_uses_the_walk_and_reads_this_disk_again(self):
        service = self.fresh_service(self.remote())
        service.tree('tvshows', check='auto')
        before = service.season('tvshows', self.SERIES, 'Season 01')
        self.write_local(ep(self.SERIES, 'Season 01', 'S01E01'))
        after = service.season('tvshows', self.SERIES, 'Season 01')
        self.assertEqual(self.walks(), 1, 'a season view does not walk the remote again')
        self.assertEqual(before['counts']['in_sync'], 0)
        self.assertEqual(after['counts']['in_sync'], 1, 'a finished copy shows at once')
        self.assertIn('checked_at', after)

    def test_a_plan_always_walks(self):
        service = self.fresh_service(self.remote())
        service.tree('tvshows', check='auto')
        service.plan('tvshows', 'sync_season', self.SERIES, 'Season 01')
        self.assertEqual(self.walks(), 2)

    def test_unreachable_remote_shows_the_saved_result_and_why(self):
        from services.explore.service import FRESH_FOR
        service = self.fresh_service(self.remote())
        first = service.tree('tvshows', check='auto')
        self.ssh.connected = False
        self.clock.now += FRESH_FOR + 1
        offline = service.tree('tvshows', check='auto')
        self.assertTrue(offline['stale'])
        self.assertIn('Could not reach', offline['remote_error'])
        self.assertEqual(len(offline['series']), len(first['series']))

    def test_unreachable_with_nothing_saved_is_an_error(self):
        service = self.fresh_service(self.remote())
        self.ssh.connected = False
        with self.assertRaises(ExploreError) as caught:
            service.tree('tvshows', check='auto')
        self.assertEqual(caught.exception.status, 409)

    def test_a_session_that_dies_under_the_walk_is_reopened_once(self):
        service = self.fresh_service(self.remote())

        class Dropping(FakeSSH):
            def execute_command(inner, command):
                inner.commands.append(command)
                inner.connected = False
                return 1, '', 'Socket exception: Connection reset by peer (104)'

        dead = Dropping([])
        self.session.manager = dead
        self.session.next_manager = self.ssh
        tree = service.tree('tvshows', check='auto')
        self.assertTrue(tree['walked'])
        self.assertEqual(self.session.reconnects, 1)
        self.assertEqual(len(tree['series']), 1)

    def test_auto_connect_off_says_so(self):
        service = self.fresh_service(self.remote())
        self.ssh.connected = False
        self.session.auto = False
        with self.assertRaises(ExploreError) as caught:
            service.season('tvshows', self.SERIES, 'Season 01')
        self.assertEqual(caught.exception.status, 409)
        self.assertIn('Auto-connect is off', caught.exception.message)


class PlanHousekeepingTests(unittest.TestCase):
    """Approved plans are single-use and short-lived; their rows should not
    accumulate for the life of the install."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = DatabaseManager(os.path.join(self.tmp.name, 'plans.db'))
        self.store = ExploreStore(self.db)

    def _insert(self, plan_id, expires_at):
        with self.db.get_connection() as conn:
            conn.execute(
                '''INSERT INTO explore_plan (plan_id, media_type, operation, series,
                       season_label, payload, safe, consumed, created_by, expires_at)
                   VALUES (?, 'tvshows', 'sync_season', 'Show', 'Season 01', '{}', 1, 0, NULL, ?)''',
                (plan_id, expires_at),
            )
            conn.commit()

    def _count(self):
        with self.db.get_connection() as conn:
            return conn.execute('SELECT COUNT(*) FROM explore_plan').fetchone()[0]

    def test_saving_a_plan_clears_out_the_expired_ones(self):
        self._insert('stale', (datetime.now() - timedelta(hours=2)).isoformat())
        self._insert('fresh', (datetime.now() + timedelta(minutes=10)).isoformat())
        self.assertEqual(self._count(), 2)

        self.store.save_plan(_FakePlan(), {'transfers': []}, created_by='admin')

        with self.db.get_connection() as conn:
            remaining = {row[0] for row in conn.execute('SELECT plan_id FROM explore_plan')}
        self.assertNotIn('stale', remaining)
        self.assertIn('fresh', remaining, 'a plan still inside its window must survive')
        self.assertEqual(len(remaining), 2, 'the fresh one plus the new one')

    def test_an_expired_plan_cannot_be_used_even_before_it_is_purged(self):
        self._insert('stale', (datetime.now() - timedelta(hours=2)).isoformat())
        self.assertIsNone(self.store.take_plan('stale'))
        self.assertIsNone(self.store.peek_plan('stale'))


class _FakePlan:
    media_type = 'tvshows'
    operation = 'sync_season'
    series = 'Show'
    season_label = 'Season 01'
    safe = True

    def to_dict(self):
        return {}


class FakeTransferService:
    """Stands in for rsync. Records what it was asked, answers what it is told."""

    def __init__(self, output='', ok=True, exit_code=0, error=None):
        self.calls = []
        self.output = output
        self.ok = ok
        self.exit_code = exit_code
        self.error = error

    def run_explore_dry_run(self, source_root, dest_root, files_from, mode, timeout=120):
        with open(files_from, encoding='utf-8') as handle:
            listed = [line.strip() for line in handle if line.strip()]
        self.calls.append({'source_root': source_root, 'dest_root': dest_root,
                           'mode': mode, 'files_from': files_from, 'listed': listed})
        out = self.output(len(self.calls)) if callable(self.output) else self.output
        return self.ok, self.exit_code, out, self.error


class DryRunTests(unittest.TestCase):
    """
    A plan runs as one transfer per season, so it is rehearsed the same way —
    rsync asked once per season, against that season's own pair of folders.
    """

    SERIES = 'Show'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.local_root = os.path.join(self.tmp.name, 'tv_shows')
        self.backup_root = os.path.join(self.tmp.name, 'backup')
        os.makedirs(self.local_root)
        os.makedirs(self.backup_root)
        self.config = FakeConfig({
            'TVSHOW_PATH': '/remote/TV Shows',
            'TVSHOW_DEST_PATH': self.local_root,
            'BACKUP_PATH': self.backup_root,
        })
        self.db = DatabaseManager(os.path.join(self.tmp.name, 'dryrun.db'))
        self.coordinator = FakeCoordinator(self.backup_root, config=self.config)
        self.rsync = FakeTransferService()
        self.coordinator.transfer_service = self.rsync

        remote = [
            (ep(self.SERIES, 'Season 01', 'S01E01'), 10 * MB, 100),
            (ep(self.SERIES, 'Season 02', 'S02E01'), 20 * MB, 100),
        ]
        self.service = ExploreService(self.config, self.db, self.coordinator,
                                      FakeSSH(remote))

    def _plan(self, operation, **kw):
        return self.service.plan(media_type='tvshows', operation=operation,
                                 folder=self.SERIES, **kw)['plan_id']

    def test_a_series_plan_asks_rsync_once_per_season(self):
        result = self.service.dry_run(self._plan('sync_series'))

        self.assertEqual(len(self.rsync.calls), 2)
        self.assertEqual([c['source_root'].split('/')[-1] for c in self.rsync.calls],
                         ['Season 01', 'Season 02'])
        self.assertTrue(result['report']['ok'])

    def test_each_season_gets_its_own_file_list(self):
        self.service.dry_run(self._plan('sync_series'))

        lists = [c['files_from'] for c in self.rsync.calls]
        self.assertEqual(len(set(lists)), 2, 'a shared name would reuse one season list')
        for call in self.rsync.calls:
            self.assertTrue(all('/' not in rel for rel in call['listed']),
                            'paths are relative to the season folder')

    def test_a_single_season_plan_asks_once(self):
        self.service.dry_run(self._plan('sync_season', season_label='Season 01'))

        self.assertEqual(len(self.rsync.calls), 1)
        self.assertTrue(self.rsync.calls[0]['dest_root'].endswith('Season 01'))

    def test_the_season_is_kept_on_each_path_when_there_is_more_than_one(self):
        self.rsync.output = lambda n: f'>f+++++++++|100|file{n}.mkv'
        result = self.service.dry_run(self._plan('sync_series'))

        rels = [f['rel'] for f in result['report']['files']]
        self.assertTrue(any(r.startswith('Season 01/') for r in rels), rels)
        self.assertTrue(any(r.startswith('Season 02/') for r in rels), rels)

    def test_one_season_failing_fails_the_whole_report(self):
        self.rsync.ok = False
        self.rsync.exit_code = 23
        self.rsync.error = 'rsync exited with code 23'

        report = self.service.dry_run(self._plan('sync_series'))['report']

        self.assertFalse(report['ok'])
        self.assertIn('23', report['error'])

    def test_rehearsing_does_not_spend_the_plan(self):
        plan_id = self._plan('sync_series')
        self.service.dry_run(plan_id)
        self.service.dry_run(plan_id)

        self.assertEqual(len(self.rsync.calls), 4, 'both rehearsals ran')
        self.assertIsNotNone(self.service.store.peek_plan(plan_id),
                             'and the plan is still there to approve')

    def test_an_empty_plan_never_reaches_rsync(self):
        local = os.path.join(self.local_root, ep(self.SERIES, 'Season 03', 'S03E01'))
        os.makedirs(os.path.dirname(local), exist_ok=True)
        with open(local, 'wb') as handle:
            handle.write(b'\0' * MB)

        plan_id = self.service.plan(media_type='tvshows', operation='sync_season',
                                    folder=self.SERIES, season_label='Season 03')['plan_id']
        report = self.service.dry_run(plan_id)['report']

        self.assertEqual(self.rsync.calls, [])
        self.assertFalse(report['ran'])
        self.assertIn('rsync was not run', ' '.join(report['warnings']))
        self.assertNotIn('removals', report)
        self.assertTrue(os.path.isfile(local), 'the season kept only here is untouched')

if __name__ == '__main__':
    unittest.main()
