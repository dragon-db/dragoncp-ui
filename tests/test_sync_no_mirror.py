#!/usr/bin/env python3
"""
A folder sync adds and upgrades; it never mirrors (2.4.2).

The remote server is a staging box and the media server keeps everything. So:

- the real copy runs without `--delete`;
- the only files that leave a folder are the old versions of what arrived,
  and they leave after the copy succeeded, into Backups;
- a file that is only here, with nothing arriving for it, is never touched;
- a webhook copies into the folder this disk already keeps the title in;
- only an import starts a sync: other Sonarr / Radarr events are recorded.

The middle of this file runs real rsync between two temporary folders, with
the exact commands the transfer service builds, so the rule is pinned against
what rsync really prints and really does.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from flask import Flask

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from models.media_title import MediaTitleStore
from services import transfer_resume
from services.notification_service import REPLACED_PREFIX
from services.sync_engine import stages as S
from services.sync_engine.engine import SETTLE_SECONDS, SyncRequest
from services.sync_engine.replacements import inherit, plan
from services.sync_engine.units import Unit, settle_destination
from services.transfer_coordinator import TransferCoordinator
from services.transfer_service import SSH, TransferRoute, TransferService
from tests.test_backup_engine import Stack
from tests.test_pause_resume import FakeModel
from tests.test_sync_engine import REMOTE_MOVIES, REMOTE_TV, EngineTestCase
from tests.test_transfer_routing import FakeConfig as TransferConfig

OLD_E01 = 'Example Show - S01E01 - Alpha [WEBDL-1080p].mkv'
NEW_E01 = 'Example Show - S01E01 - Alpha [Bluray-1080p].mkv'
OLD_E02 = 'Example Show - S01E02 - Bravo [WEBDL-1080p].mkv'
NEW_E02 = 'Example Show - S01E02 - Bravo [Bluray-1080p].mkv'
E02 = 'Example Show - S01E02 - Bravo [WEBDL-1080p].mkv'
E11 = 'Example Show - S01E11 - Kilo [WEBDL-1080p].mkv'


def write(path, text='x'):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write(text)
    return path


def names(folder):
    found = []
    for root, _dirs, files in os.walk(folder):
        for name in files:
            found.append(os.path.relpath(os.path.join(root, name), folder))
    return sorted(found)


class PlanTests(unittest.TestCase):
    def series(self, incoming, local_only, **kwargs):
        return plan(incoming, local_only, media_type='tvshows',
                    dest_path='/library/tv/Example Show/Season 01', **kwargs)

    def test_an_upgrade_replaces_the_old_file_of_that_episode(self):
        result = self.series([NEW_E01], [OLD_E01])
        self.assertEqual(result['replaced'],
                         [{'old': OLD_E01, 'by': [NEW_E01], 'sidecars': []}])
        self.assertEqual(result['kept'], [])

    def test_files_the_remote_server_cleaned_up_are_kept(self):
        # The case that started this: episode 11 arrives after the remote
        # server dropped episodes 1 and 2. Nothing arrives for them.
        result = self.series([E11], [OLD_E01, E02])
        self.assertEqual(result['replaced'], [])
        self.assertEqual(result['kept'], [OLD_E01, E02])

    def test_nothing_arriving_replaces_nothing(self):
        result = self.series([], [OLD_E01, E02])
        self.assertEqual(result['replaced'], [])
        self.assertEqual(len(result['kept']), 2)

    def test_a_double_episode_replaces_both_halves(self):
        double = 'Example Show - S01E01-E02 - Alpha + Bravo [Bluray-1080p].mkv'
        result = self.series([double], [OLD_E01, E02])
        self.assertEqual([item['old'] for item in result['replaced']], [OLD_E01, E02])

    def test_a_title_that_starts_with_a_number_is_one_episode(self):
        # "S01E01 - 12 Examples" arriving is episode 1. The library's episode
        # 12 is not replaced by it.
        new = 'Example Show - S01E01 - 12 Examples [Bluray-1080p].mkv'
        e12 = 'Example Show - S01E12 - Lima [WEBDL-1080p].mkv'
        result = self.series([new], [OLD_E01, e12])
        self.assertEqual([item['old'] for item in result['replaced']], [OLD_E01])
        self.assertEqual(result['kept'], [e12])

    def test_an_old_file_whose_title_starts_with_a_number_is_replaced(self):
        # Read as episodes 1 and 12, it was never covered by a new episode 1
        # and stayed beside it: two files of one episode.
        old = 'Example Show - S01E01 - 12 Examples [WEBDL-720p].mkv'
        result = self.series([NEW_E01], [old])
        self.assertEqual([item['old'] for item in result['replaced']], [old])
        self.assertEqual(result['kept'], [])

    def test_a_range_replaces_the_episode_in_its_middle(self):
        triple = 'Example Show - S01E01-E03 - Alpha + Bravo + Charlie [Bluray-1080p].mkv'
        e03 = 'Example Show - S01E03 - Charlie [WEBDL-1080p].mkv'
        result = self.series([triple], [OLD_E01, E02, e03, E11])
        self.assertEqual([item['old'] for item in result['replaced']], [OLD_E01, E02, e03])
        self.assertEqual(result['kept'], [E11])

    def test_a_code_the_title_quotes_replaces_nothing_more(self):
        new = 'Example Show - S01E02 - S01E11 Commentary [Bluray-1080p].mkv'
        result = self.series([new], [E02, E11])
        self.assertEqual([item['old'] for item in result['replaced']], [E02])
        self.assertEqual(result['kept'], [E11])

    def test_a_retry_drops_a_line_planned_when_names_were_read_differently(self):
        # Before 2.4.6 "S01E01 - 11 Examples" counted as episode 11 too, and a
        # failed sync may have that on record. Its retry reads the names again.
        new = 'Example Show - S01E01 - 11 Examples [Bluray-1080p].mkv'
        earlier = self.series([new], [OLD_E01])
        earlier['replaced'].append({'old': E11, 'by': [new], 'sidecars': []})
        retry = self.series([], [OLD_E01, E11])

        result = inherit(retry, earlier)

        self.assertEqual([item['old'] for item in result['replaced']], [OLD_E01])
        self.assertEqual(result['kept'], [E11])

    def test_one_half_arriving_does_not_replace_a_double_episode(self):
        double = 'Example Show - S01E01-E02 - Alpha + Bravo [WEBDL-1080p].mkv'
        result = self.series([NEW_E01], [double])
        self.assertEqual(result['replaced'], [], 'episode 2 would be left without a file')
        self.assertEqual(result['kept'], [double])

    def test_a_file_with_no_episode_code_is_never_replaced(self):
        result = self.series([NEW_E01], ['Example Show - Behind the Scenes.mkv'])
        self.assertEqual(result['replaced'], [])

    def test_subtitles_and_nfo_go_with_the_old_file_only(self):
        stem = os.path.splitext(OLD_E01)[0]
        other = os.path.splitext(E02)[0]
        result = self.series([NEW_E01], [
            OLD_E01, f"{stem}.en.srt", f"{stem}.nfo", f"{stem}-thumb.jpg",
            E02, f"{other}.nfo", 'season01-poster.jpg'])
        self.assertEqual(result['replaced'][0]['sidecars'],
                         [f"{stem}.en.srt", f"{stem}.nfo", f"{stem}-thumb.jpg"])
        self.assertEqual(result['kept'], [E02])
        self.assertEqual(result['kept_other_count'], 2)

    def test_a_sidecar_belongs_to_the_longer_name(self):
        result = self.series(
            ['Show.S01E01.2160p.mkv'],
            ['Show.S01E01.mkv', 'Show.S01E01.nfo', 'Show.S01E01.1080p.nfo'],
            remote_videos=['Show.S01E01.1080p.mkv', 'Show.S01E01.2160p.mkv'])
        self.assertEqual(result['replaced'][0]['sidecars'], ['Show.S01E01.nfo'],
                         'the .nfo of a file the remote server still has stays')

    def test_an_episodes_extra_is_not_its_old_version(self):
        # An extra named after the episode carries the same episode code.
        extra = 'Example Show - S01E01-deleted.mkv'
        result = self.series([NEW_E01], [OLD_E01, extra])
        self.assertEqual([item['old'] for item in result['replaced']], [OLD_E01])
        self.assertEqual(result['kept'], [extra])

    def test_an_extra_arriving_replaces_nothing(self):
        result = self.series(['Example Show - S01E01-trailer.mkv'], [OLD_E01])
        self.assertEqual(result['replaced'], [])
        self.assertEqual(result['kept'], [OLD_E01])

    def test_an_episode_never_replaces_a_file_in_another_folder(self):
        making_of = 'Extras/Example Show - S01E01 - Making Of.mkv'
        other_season = f"Season 1/{OLD_E01}"
        result = plan([f"Season 01/{NEW_E01}"],
                      [f"Season 01/{OLD_E01}", making_of, other_season],
                      media_type='tvshows', dest_path='/library/tv/Example Show')
        self.assertEqual([item['old'] for item in result['replaced']], [f"Season 01/{OLD_E01}"])
        self.assertEqual(result['kept'], [making_of, other_season])

    def test_files_inside_an_extras_folder_are_left_alone(self):
        old = 'Extras/Example Show - S01E01 - Making Of [720p].mkv'
        new = 'Extras/Example Show - S01E01 - Making Of [1080p].mkv'
        result = plan([new], [old], media_type='tvshows', dest_path='/library/tv/Example Show')
        self.assertEqual(result['replaced'], [])
        self.assertEqual(result['kept'], [old])

    def test_the_same_name_in_a_new_container_keeps_the_subtitles(self):
        # .mp4 becomes .mkv: the subtitles are named after the new file too.
        result = self.series(
            ['Example Show - S01E01.mkv'],
            ['Example Show - S01E01.mp4', 'Example Show - S01E01.en.srt',
             'Example Show - S01E01.nfo'])
        self.assertEqual(result['replaced'], [{
            'old': 'Example Show - S01E01.mp4', 'by': ['Example Show - S01E01.mkv'],
            'sidecars': []}])
        self.assertEqual(result['kept_other_count'], 2)

    def test_a_whole_series_sync_matches_inside_season_folders(self):
        result = plan([f"Season 01/{NEW_E01}"], [f"Season 01/{OLD_E01}", f"Season 02/{E02}"],
                      media_type='tvshows', dest_path='/library/tv/Example Show')
        self.assertEqual([item['old'] for item in result['replaced']], [f"Season 01/{OLD_E01}"])
        self.assertEqual(result['kept'], [f"Season 02/{E02}"])

    def test_a_new_film_file_replaces_the_old_main_file_and_keeps_extras(self):
        result = plan(
            ['Example Film (2024) [Bluray-2160p].mkv'],
            ['Example Film (2024) [WEBDL-1080p].mkv', 'Example Film (2024)-trailer.mkv',
             'Extras/Making Of.mkv', 'Example Film (2024) [WEBDL-1080p].en.srt'],
            media_type='movies', dest_path='/library/movies/Example Film (2024)')
        self.assertEqual(result['replaced'], [{
            'old': 'Example Film (2024) [WEBDL-1080p].mkv',
            'by': ['Example Film (2024) [Bluray-2160p].mkv'],
            'sidecars': ['Example Film (2024) [WEBDL-1080p].en.srt']}])
        self.assertEqual(result['kept'],
                         ['Example Film (2024)-trailer.mkv', 'Extras/Making Of.mkv'])

    def test_a_film_with_only_an_extra_arriving_replaces_nothing(self):
        result = plan(['Example Film (2024)-trailer.mkv'], ['Example Film (2024).mkv'],
                      media_type='movies', dest_path='/library/movies/Example Film (2024)')
        self.assertEqual(result['replaced'], [])

    def test_paths_that_climb_out_of_the_folder_are_dropped(self):
        result = self.series([NEW_E01], ['../../etc/Example Show - S01E01.mkv', OLD_E01])
        self.assertEqual([item['old'] for item in result['replaced']], [OLD_E01])
        self.assertEqual(result['kept'], [])


@unittest.skipUnless(shutil.which('rsync'), 'rsync is not installed')
class RealRsyncTests(unittest.TestCase):
    """The transfer service's own commands, run between two local folders."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = self.tmp.name
        self.remote = os.path.join(root, 'remote', 'Example Show', 'Season 01')
        self.dest = os.path.join(root, 'tv', 'Example Show', 'Season 01')
        self.staging = os.path.join(root, 'backups', '.staging', 't1')
        # The remote server upgraded episode 1, dropped episode 2, added 11.
        write(os.path.join(self.remote, NEW_E01), 'new episode one, bigger')
        write(os.path.join(self.remote, E11), 'episode eleven')
        # This disk still has the old episode 1 and episode 2, with their extras.
        write(os.path.join(self.dest, OLD_E01), 'old one')
        write(os.path.join(self.dest, OLD_E01[:-4] + '.en.srt'), 'subs')
        write(os.path.join(self.dest, E02), 'episode two')
        write(os.path.join(self.dest, E02[:-4] + '.nfo'), 'nfo')

        model = MagicMock()
        model.get.return_value = {'transfer_id': 't1', 'operation_type': 'folder',
                                  'is_simulation': 0}
        self.service = TransferService(
            TransferConfig({'TVSHOW_DEST_PATH': os.path.join(root, 'tv'),
                            'MOVIE_DEST_PATH': os.path.join(root, 'movies')}),
            MagicMock(), model, None, None)
        # The "remote server" is a local folder, so no SSH is involved.
        self.service.resolve_route = lambda source, trailing_slash=True: TransferRoute(
            SSH, source.rstrip('/') + ('/' if trailing_slash else ''), [])

    def dry_run(self):
        return self.service.perform_dry_run_rsync(self.remote, self.dest)

    def copy_command(self):
        process = MagicMock()
        process.poll.return_value = None
        process.pid = 4242
        with patch('services.transfer_service.subprocess.Popen', return_value=process) as popen, \
                patch('services.transfer_service.threading.Thread'), \
                patch('services.transfer_service.test_mode_enabled', return_value=False):
            self.assertTrue(self.service.start_rsync_process(
                't1', self.remote, self.dest, 'folder', self.staging))
        return popen.call_args[0][0]

    def test_the_real_copy_never_deletes(self):
        command = self.copy_command()
        self.assertFalse([flag for flag in command if flag.startswith('--delete')], command)
        self.assertNotIn('--remove-source-files', command)
        self.assertIn('--backup', command)

    def test_the_dry_run_sorts_what_is_only_here(self):
        result = self.dry_run()
        self.assertTrue(result['safe_to_sync'], result['reason'])
        self.assertEqual(sorted(result['incoming_files']), sorted([NEW_E01, E11]))
        self.assertEqual(result['replaced_files'], [OLD_E01])
        self.assertEqual(result['deleted_files'], [OLD_E01], 'the old name for the same list')
        self.assertEqual(result['kept_files'], [E02])
        self.assertEqual(result['replace_plan']['replaced'][0]['sidecars'],
                         [OLD_E01[:-4] + '.en.srt'])
        # The dry run wrote nothing.
        self.assertEqual(len(names(self.dest)), 4)

    def test_an_m2ts_file_counts_as_a_video(self):
        remux = 'Example Show - S01E02 - Bravo [Remux-1080p].m2ts'
        write(os.path.join(self.remote, remux), 'episode two, remux')
        result = self.dry_run()
        self.assertIn(remux, result['incoming_files'])
        self.assertIn(E02, result['replaced_files'])
        self.assertEqual(result['server_file_count'], 3)

    def test_fewer_files_on_the_remote_server_no_longer_stops_the_sync(self):
        # Until 2.4.2 this refused: "the remote server has fewer media files".
        os.remove(os.path.join(self.remote, NEW_E01))
        result = self.dry_run()
        self.assertEqual(result['server_file_count'], 1)
        self.assertEqual(result['local_file_count'], 2)
        self.assertTrue(result['safe_to_sync'])
        self.assertEqual(result['replaced_files'], [])
        self.assertEqual(sorted(result['kept_files']), sorted([OLD_E01, E02]))

    def test_a_dry_run_that_cannot_finish_is_unsafe_and_plans_nothing(self):
        shutil.rmtree(self.remote)
        result = self.dry_run()
        self.assertFalse(result['safe_to_sync'])
        self.assertIn('did not finish', result['reason'])
        self.assertIsNone(result['replace_plan'])

    def settle(self, replace_plan):
        """What the Backup Engine does once the copy has ended."""
        transfers = MagicMock()
        transfers.get.return_value = {
            'transfer_id': 't1', 'status': 'completed', 'dest_path': self.dest,
            'media_type': 'tvshows', 'folder_name': 'Example Show',
            'season_name': 'Season 01', 'operation_type': 'folder', 'is_simulation': 0}
        stack = Stack(self.tmp.name, transfers,
                      {'TVSHOW_DEST_PATH': os.path.join(self.tmp.name, 'tv')},
                      os.path.join(self.tmp.name, 'backups'))
        with patch.dict(os.environ, {'TEST_MODE': '0'}):
            return stack, stack.engine.settle_transfer('t1', 'completed',
                                                       replace_plan=replace_plan)

    def test_end_to_end_only_the_upgraded_episode_is_replaced(self):
        result = self.dry_run()
        done = subprocess.run(self.copy_command(), capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)

        # After the copy alone nothing has left the folder: both episode ones.
        self.assertIn(OLD_E01, names(self.dest))
        self.assertIn(NEW_E01, names(self.dest))
        self.assertIn(E02, names(self.dest))

        stack, moved = self.settle(result['replace_plan'])
        self.assertEqual(moved['moved'], [OLD_E01])
        self.assertEqual(names(self.dest),
                         sorted([NEW_E01, E11, E02, E02[:-4] + '.nfo']))
        self.assertEqual(stack.kept_files(), sorted(
            f"Example Show/Season 01/{name}"
            for name in (OLD_E01, OLD_E01[:-4] + '.en.srt')))

    def test_a_copy_that_fails_leaves_every_file_in_place(self):
        result = self.dry_run()
        # The copy never ran: nothing arrived.
        stack, moved = self.settle(result['replace_plan'])
        self.assertEqual(moved['moved'], [])
        self.assertEqual(len(names(self.dest)), 4)
        self.assertEqual(stack.kept_files(), [])


class EnginePlanTests(EngineTestCase):
    def checked_run(self, **result):
        dest = f"{self.config.get('TVSHOW_DEST_PATH')}/Example Show (2020)/Season 01"
        replace_plan = plan([NEW_E01, E11], [OLD_E01, E02], media_type='tvshows',
                            dest_path=dest)
        self.coordinator.transfer_service.result.update(
            incoming_count=2, incoming_files=[NEW_E01, E11], replace_plan=replace_plan,
            replaced_count=1, replaced_files=[OLD_E01], kept_count=1, kept_files=[E02],
            deleted_count=1, deleted_files=[OLD_E01], server_file_count=2,
            local_file_count=2)
        self.coordinator.transfer_service.result.update(result)
        run = self.sonarr(self.series_webhook('e1', 1))
        self.clock.advance(SETTLE_SECONDS)
        self.tick()
        return run.run_id

    def test_the_safety_check_keeps_the_plan_and_says_what_it_will_do(self):
        run_id = self.checked_run()
        run = self.get_run(run_id)
        self.assertEqual(run['state'], S.TRANSFERRING)
        stage = self.stage(run_id, S.SAFETY)
        self.assertIn('1 old version(s) to replace', stage['summary'])
        self.assertIn('1 only here and left alone', stage['summary'])
        self.assertEqual(stage['detail']['replaced_files'], [OLD_E01])
        self.assertEqual(stage['detail']['kept_files'], [E02])
        transfer = self.coordinator.transfer_model.get(run['transfer_id'])
        found = self.engine.replace_plan_for(transfer)
        self.assertEqual([item['old'] for item in found['replaced']], [OLD_E01])

    def test_a_check_that_failed_leaves_no_plan_even_when_an_admin_goes_ahead(self):
        run_id = self.checked_run(safe_to_sync=False,
                                  reason='The dry run did not finish (rsync exit 255): ssh')
        self.assertEqual(self.get_run(run_id)['state'], S.REFUSED_STATE)
        self.assertTrue(self.engine.sync_anyway(run_id).ok)
        run = self.get_run(run_id)
        self.assertEqual(run['state'], S.TRANSFERRING)
        transfer = self.coordinator.transfer_model.get(run['transfer_id'])
        self.assertIsNone(self.engine.replace_plan_for(transfer),
                          'with no plan the copy only adds files')

    def test_a_retry_does_not_inherit_the_first_tries_plan(self):
        run_id = self.checked_run()
        transfer_id = self.get_run(run_id)['transfer_id']
        self.coordinator.finish(transfer_id, 'failed', 'rsync: connection reset')
        # The retry's own check finds nothing left to replace.
        self.coordinator.transfer_service.result.update(replace_plan=plan(
            [], [E02], media_type='tvshows', dest_path='/x'))
        retry = self.engine.restart_transfer(transfer_id)
        self.assertTrue(retry.ok, retry.message)
        transfer = self.coordinator.transfer_model.get(transfer_id)
        self.assertEqual(transfer['sync_run_id'], retry.run_id)
        self.assertEqual(self.engine.replace_plan_for(transfer)['replaced'], [],
                         'the retry carries out its own plan, not the first try\'s')

    def test_a_retry_finishes_a_replacement_whose_new_file_already_arrived(self):
        # Try one brought the new episode 1 in, then failed on episode 11.
        run_id = self.checked_run()
        first = self.get_run(run_id)
        first_plan = first['options']['replace_plan']
        self.coordinator.finish(first['transfer_id'], 'failed', 'rsync: connection reset')
        # The retry's dry run: only episode 11 still arrives, so on its own it
        # would keep the old episode 1 for good.
        dest = first_plan['dest_path']
        self.coordinator.transfer_service.result.update(
            incoming_count=1, incoming_files=[E11], replace_plan=plan(
                [E11], [OLD_E01, E02], media_type='tvshows', dest_path=dest),
            kept_count=2, kept_files=[OLD_E01, E02])
        with patch.object(self.engine, '_store_dry_run',
                          wraps=self.engine._store_dry_run) as stored:
            retry = self.engine.restart_transfer(first['transfer_id'])
        self.assertTrue(retry.ok, retry.message)
        saved = stored.call_args[0][1]
        self.assertEqual((saved['replaced_files'], saved['deleted_files'], saved['kept_files']),
                         ([OLD_E01], [OLD_E01], [E02]), 'the saved report matches the plan')
        self.assertEqual((saved['replaced_count'], saved['kept_count']), (1, 1))
        transfer = self.coordinator.transfer_model.get(first['transfer_id'])
        found = self.engine.replace_plan_for(transfer)
        self.assertEqual([item['old'] for item in found['replaced']], [OLD_E01])
        self.assertEqual(found['replaced'][0]['since'], first_plan['planned_at'],
                         'proof is asked from when the first try began')
        self.assertEqual(found['kept'], [E02])
        self.assertEqual(self.stage(retry.run_id, S.SAFETY)['detail']['kept_files'], [E02])

    def test_a_retry_that_takes_over_the_only_file_here_lists_it_once(self):
        run_id = self.checked_run()
        first = self.get_run(run_id)
        dest = first['options']['replace_plan']['dest_path']
        self.coordinator.finish(first['transfer_id'], 'failed', 'rsync: connection reset')
        # Episode 2 is on the remote server again, so the old episode 1 is the
        # only file that is only here, and the retry takes it over.
        self.coordinator.transfer_service.result.update(
            incoming_count=1, incoming_files=[E11], replace_plan=plan(
                [E11], [OLD_E01], media_type='tvshows', dest_path=dest),
            kept_count=1, kept_files=[OLD_E01])
        with patch.object(self.engine, '_store_dry_run',
                          wraps=self.engine._store_dry_run) as stored:
            retry = self.engine.restart_transfer(first['transfer_id'])
        self.assertTrue(retry.ok, retry.message)
        detail = self.stage(retry.run_id, S.SAFETY)['detail']
        self.assertEqual((detail['replaced_files'], detail['kept_files'], detail['kept_count']),
                         ([OLD_E01], [], 0))
        saved = stored.call_args[0][1]
        self.assertEqual((saved['replaced_files'], saved['kept_files'], saved['kept_count']),
                         ([OLD_E01], [], 0))

    def test_what_was_moved_is_written_on_the_sync(self):
        run_id = self.checked_run()
        transfer = self.coordinator.transfer_model.get(self.get_run(run_id)['transfer_id'])
        self.engine.note_replacements(transfer, {'moved': [OLD_E01], 'left': [], 'errors': []})
        self.coordinator.finish(transfer['transfer_id'], 'completed')
        self.assertEqual(self.get_run(run_id)['options']['replaced_done']['moved_count'], 1)
        events = [e['message'] for e in self.store.events(run_id)]
        self.assertIn(f"Old version moved to Backups: {OLD_E01}", events)


class CoordinatorStepTests(unittest.TestCase):
    """`_settle_backups`, the handshake between the two engines once a copy has ended."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tv = os.path.join(self.tmp.name, 'tv')
        self.dest = os.path.join(self.tv, 'Example Show', 'Season 01')
        self.staging = os.path.join(self.tmp.name, 'backups', '.staging', 't1')
        write(os.path.join(self.dest, OLD_E01), 'old')
        self.plan = plan([NEW_E01], [OLD_E01], media_type='tvshows', dest_path=self.dest)
        self.plan['planned_at'] = time.time() - 60
        write(os.path.join(self.dest, NEW_E01), 'new')
        self.transfer = {'transfer_id': 't1', 'status': 'completed', 'dest_path': self.dest,
                         'media_type': 'tvshows', 'folder_name': 'Example Show',
                         'season_name': 'Season 01',
                         'operation_type': 'folder', 'is_simulation': 0}
        self.me = MagicMock()
        self.me.transfer_model.get.side_effect = lambda _id: dict(self.transfer)
        self.me.sync_engine.replace_plan_for.return_value = self.plan
        self.me._result_line = TransferCoordinator._result_line
        # The Backup Engine is the real one: it is what moves the files.
        self.stack = Stack(self.tmp.name, self.me.transfer_model,
                           {'TVSHOW_DEST_PATH': self.tv},
                           os.path.join(self.tmp.name, 'backups'))
        self.me.backup_engine = self.stack.engine

    def run_step(self, test_mode=False):
        with patch('services.transfer_coordinator.test_mode_enabled', return_value=test_mode), \
                patch.dict(os.environ, {'TEST_MODE': '1' if test_mode else '0'}):
            return TransferCoordinator._settle_backups(self.me, 't1', self.transfer['status'])

    def test_a_completed_folder_sync_moves_the_old_version(self):
        result = self.run_step()
        self.assertEqual(result['moved'], [OLD_E01])
        self.assertEqual(names(self.dest), [NEW_E01])
        self.me.transfer_model.add_log.assert_called_once_with('t1', REPLACED_PREFIX + OLD_E01)
        self.me.sync_engine.note_replacements.assert_called_once()
        # Kept as a version that knows the path it had, not left in the tray.
        self.assertEqual(self.stack.kept_files(), [f"Example Show/Season 01/{OLD_E01}"])
        self.assertFalse(os.path.exists(self.staging))

    # -- the transfer's last message (2.4.5) ---------------------------------
    # Each "Old version moved to Backups: <file>" line is written through the
    # transfer's log, which made the last of them the transfer's final message
    # and, from there, the result of the whole sync.

    def last_message(self):
        updates = [call.args[1] for call in self.me.transfer_model.update.call_args_list
                   if 'progress' in call.args[1]]
        self.assertTrue(updates, 'the final message was never set')
        return updates[-1]['progress']

    def test_an_upgrade_ends_with_a_result_not_with_its_last_step(self):
        self.transfer['progress'] = 'Transfer completed successfully!'
        self.run_step()
        self.assertEqual(self.last_message(),
                         'Transfer completed. 1 old version moved to Backups.')

    def test_the_result_counts_every_old_version_moved(self):
        write(os.path.join(self.dest, OLD_E02), 'old')
        self.plan = plan([NEW_E01, NEW_E02], [OLD_E01, OLD_E02], media_type='tvshows',
                         dest_path=self.dest)
        self.plan['planned_at'] = time.time() - 60
        self.me.sync_engine.replace_plan_for.return_value = self.plan
        write(os.path.join(self.dest, NEW_E02), 'new')
        self.transfer['progress'] = 'Transfer completed successfully!'
        self.run_step()
        self.assertEqual(self.last_message(),
                         'Transfer completed. 2 old versions moved to Backups.')

    def test_an_old_version_left_behind_is_in_the_result(self):
        # The plan paired it with a file that never arrived.
        os.remove(os.path.join(self.dest, NEW_E01))
        self.transfer['progress'] = 'Transfer completed successfully!'
        self.run_step()
        self.assertEqual(self.last_message(),
                         'Transfer completed. 1 old version left in place.')

    def test_the_file_lines_stay_in_the_log(self):
        self.transfer['progress'] = 'Transfer completed successfully!'
        self.run_step()
        self.me.transfer_model.add_log.assert_called_once_with('t1', REPLACED_PREFIX + OLD_E01)

    def test_a_rehearsal_keeps_saying_it_was_a_rehearsal(self):
        said = 'Test mode: nothing was transferred (rsync ran as a dry run)'
        self.transfer['progress'] = said
        self.run_step(test_mode=True)
        self.assertEqual(self.last_message(), said)

    def test_a_sync_with_nothing_to_replace_keeps_its_own_message(self):
        self.me.sync_engine.replace_plan_for.return_value = None
        self.transfer['progress'] = 'Transfer completed successfully!'
        self.run_step()
        self.me.transfer_model.update.assert_not_called()

    def assert_untouched(self):
        self.assertEqual(names(self.dest), sorted([OLD_E01, NEW_E01]))
        self.assertFalse(os.path.exists(self.staging))

    def test_a_failed_copy_moves_nothing(self):
        self.transfer['status'] = 'failed'
        self.run_step()
        self.assert_untouched()

    def test_test_mode_moves_nothing(self):
        self.run_step(test_mode=True)
        self.assert_untouched()

    def test_test_mode_says_what_would_move_though_nothing_was_copied(self):
        # In test mode the copy itself is a dry run, so the new file is absent.
        os.remove(os.path.join(self.dest, NEW_E01))
        result = self.run_step(test_mode=True)
        self.assertEqual(result['left'], [])
        self.me.transfer_model.add_log.assert_called_once_with(
            't1', f"🧪 Would move the old version to Backups: {OLD_E01}")
        self.assertEqual(names(self.dest), [OLD_E01])

    def test_no_backup_folder_means_nothing_leaves_the_library(self):
        self.stack.config.values['BACKUP_PATH'] = ''
        result = self.run_step()
        self.assertEqual(result['moved'], [])
        self.assert_untouched()

    def test_explore_single_file_and_simulation_copies_are_left_alone(self):
        for change in ({'explore_files_from': '/tmp/list.txt'}, {'operation_type': 'file'},
                       {'is_simulation': 1}):
            with self.subTest(change=change):
                saved = dict(self.transfer)
                self.transfer.update(change)
                self.run_step()
                self.assert_untouched()
                self.transfer = saved


class LocalFolderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, 'tv')
        os.makedirs(self.root)

    def unit(self, folder='Example Show (2019)', season='Season 01'):
        return Unit(media_type='tvshows',
                    source_path=f"{REMOTE_TV}/{folder}/{season}",
                    dest_path=os.path.join(self.root, folder, season),
                    folder_name=folder, season_name=season, season_number=1)

    def folder(self, *parts):
        os.makedirs(os.path.join(self.root, *parts), exist_ok=True)

    def test_a_new_title_gets_the_remote_name(self):
        unit = settle_destination(self.unit(), self.root)
        self.assertEqual(unit.dest_path, os.path.join(self.root, 'Example Show (2019)',
                                                      'Season 01'))
        self.assertEqual(unit.note, '')

    def test_the_folder_the_index_knows_wins(self):
        self.folder('Example Show')
        self.folder('Example Show (2019)')  # already split: the index decides
        unit = settle_destination(self.unit(), self.root, known_folder='Example Show')
        self.assertEqual(unit.dest_path, os.path.join(self.root, 'Example Show', 'Season 01'))
        self.assertEqual(unit.folder_name, 'Example Show')
        self.assertEqual(unit.source_path, f"{REMOTE_TV}/Example Show (2019)/Season 01",
                         'the source is never changed')
        self.assertIn('Sonarr id', unit.note)

    def test_an_index_folder_that_is_not_on_disk_is_ignored(self):
        unit = settle_destination(self.unit(), self.root, known_folder='Example Show')
        self.assertEqual(unit.folder_name, 'Example Show (2019)')

    def test_an_exact_folder_is_used_as_before(self):
        self.folder('Example Show (2019)')
        self.folder('example show')
        unit = settle_destination(self.unit(), self.root)
        self.assertEqual(unit.folder_name, 'Example Show (2019)')
        self.assertEqual(unit.note, '')

    def test_case_and_a_missing_year_do_not_make_a_second_folder(self):
        for existing in ('Example Show', 'EXAMPLE SHOW (2019)', 'Example  Show'):
            with self.subTest(existing=existing):
                shutil.rmtree(self.root)
                os.makedirs(self.root)
                self.folder(existing)
                unit = settle_destination(self.unit(), self.root)
                self.assertEqual(unit.folder_name, existing)
                self.assertIn('no second folder', unit.note)

    def test_a_different_year_is_a_different_show(self):
        self.folder('Example Show (2005)')
        unit = settle_destination(self.unit(), self.root)
        self.assertEqual(unit.folder_name, 'Example Show (2019)')

    def test_a_folder_another_title_holds_is_not_taken(self):
        self.folder('Example Show')
        unit = settle_destination(self.unit(), self.root, claimed=lambda: ['Example Show'])
        self.assertEqual(unit.folder_name, 'Example Show (2019)')

    def test_two_possible_folders_means_no_guess(self):
        self.folder('Example Show')
        self.folder('example show')
        unit = settle_destination(self.unit(), self.root)
        self.assertEqual(unit.folder_name, 'Example Show (2019)')

    def test_the_season_folder_this_disk_has_is_reused(self):
        self.folder('Example Show (2019)', 'Season 1')
        unit = settle_destination(self.unit(), self.root)
        self.assertEqual(unit.dest_path,
                         os.path.join(self.root, 'Example Show (2019)', 'Season 1'))
        self.assertEqual(unit.season_name, 'Season 1', 'the sync is labelled as it is stored')
        self.assertIn('Season 1', unit.note)
        self.assertIn('Season 01', unit.note)

    def test_a_film_folder_is_matched_the_same_way(self):
        movies = os.path.join(self.tmp.name, 'movies')
        os.makedirs(os.path.join(movies, 'Example Film'))
        unit = Unit(media_type='movies', source_path=f"{REMOTE_MOVIES}/Example Film (2024)",
                    dest_path=os.path.join(movies, 'Example Film (2024)'),
                    folder_name='Example Film (2024)')
        unit = settle_destination(unit, movies, known_folder='Example Film')
        self.assertEqual(unit.dest_path, os.path.join(movies, 'Example Film'))
        self.assertIn('Radarr id', unit.note)


class EngineLocalFolderTests(EngineTestCase):
    def setUp(self):
        super().setUp()
        self.titles = MediaTitleStore(self.db)
        self.index.store = self.titles
        self.tv = self.config.get('TVSHOW_DEST_PATH')

    def test_a_webhook_copies_into_the_folder_the_index_has_for_its_title(self):
        os.makedirs(os.path.join(self.tv, 'Example Show', 'Season 01'))
        self.titles.upsert('sonarr', '900001', title='Example Show', media_type='tvshows',
                           local_folder='Example Show')
        run = self.sonarr(self.series_webhook('e1', 1))
        row = self.get_run(run.run_id)
        self.assertEqual(row['dest_path'], os.path.join(self.tv, 'Example Show', 'Season 01'))
        self.assertEqual(row['source_path'], f"{REMOTE_TV}/Example Show (2020)/Season 01")
        self.assertIn('not into a second folder', self.stage(run.run_id, S.IDENTIFY)['summary'])

    def test_a_webhook_and_a_sync_of_the_local_folder_are_one_batch(self):
        # What the auto-scanner and the Library tab send: the local folder.
        os.makedirs(os.path.join(self.tv, 'Example Show', 'Season 01'))
        self.titles.upsert('sonarr', '900001', title='Example Show', media_type='tvshows',
                           local_folder='Example Show')
        first = self.sonarr(self.series_webhook('e1', 1))
        second = self.engine.submit(SyncRequest(
            kind=S.AUTO_SCANNER, source='sonarr', media_type='tvshows',
            source_path=f"{REMOTE_TV}/Example Show (2020)/Season 01",
            dest_path=os.path.join(self.tv, 'Example Show', 'Season 01'),
            folder_name='Example Show', season_name='Season 01'))
        self.assertEqual(second.run_id, first.run_id, 'the same folder, so the same batch')

    def test_a_title_the_index_does_not_know_still_syncs(self):
        run = self.sonarr(self.series_webhook('e1', 1))
        self.assertEqual(self.get_run(run.run_id)['dest_path'],
                         os.path.join(self.tv, 'Example Show (2020)', 'Season 01'))

    def test_a_folder_another_title_holds_is_not_taken_by_name(self):
        # "Example Show" is a different show's folder (another Sonarr id). The
        # index does not always know that title's library, so both are tried.
        for known_type in (None, 'tvshows'):
            with self.subTest(media_type=known_type):
                os.makedirs(os.path.join(self.tv, 'Example Show'), exist_ok=True)
                self.titles.upsert('sonarr', '555555', title='Example Show',
                                   media_type=known_type, local_folder='Example Show')
                self.assertEqual(self.titles.get('sonarr', '555555')['media_type'], known_type)
                unit = self.engine.unit_for_webhook(
                    'sonarr_webhook',
                    self.coordinator.series_webhook_model.get(
                        self.series_webhook(f"claimed-{known_type}", 1)))
                self.assertEqual(unit.folder_name, 'Example Show (2020)')
                self.assertEqual(unit.note, '')

    def test_a_film_webhook_uses_its_radarr_id(self):
        movies = self.config.get('MOVIE_DEST_PATH')
        os.makedirs(os.path.join(movies, 'Example Film'))
        self.titles.upsert('radarr', '900002', title='Example Film', media_type='movies',
                           local_folder='Example Film')
        unit = self.engine.unit_for_webhook(
            'radarr_webhook', self.coordinator.webhook_model.get(self.movie_webhook('m1')))
        self.assertEqual(unit.dest_path, os.path.join(movies, 'Example Film'))


class WebhookAllowlistTests(EngineTestCase):
    def setUp(self):
        super().setUp()
        import routes.webhooks as webhook_routes
        self.routes = webhook_routes
        self.coordinator.sync_engine = self.engine
        self.coordinator.settings_service = MagicMock()
        self.coordinator.parse_webhook_data = MagicMock(
            side_effect=AssertionError('an ignored event must not be parsed'))
        self.coordinator.parse_series_webhook_data = MagicMock(
            side_effect=AssertionError('an ignored event must not be parsed'))
        webhook_routes.init_webhook_routes(self.config, self.coordinator, MagicMock())
        self.addCleanup(webhook_routes.init_webhook_routes, None, None, None)
        app = Flask(__name__)
        app.register_blueprint(webhook_routes.webhooks_bp, url_prefix='/api')
        self.client = app.test_client()
        self.submitted = []
        patcher = patch.object(webhook_routes, '_submit_webhook',
                               side_effect=lambda *args: self.submitted.append(args))
        patcher.start()
        self.addCleanup(patcher.stop)
        for target in ('webhook_auth._get_webhook_config',):
            patcher = patch(target, return_value={'secret': None, 'allowed_ips_raw': None})
            patcher.start()
            self.addCleanup(patcher.stop)

    def post(self, endpoint, event):
        body = {'eventType': event,
                'movie': {'title': 'Example Film', 'folderPath': f"{REMOTE_MOVIES}/Example Film"},
                'series': {'title': 'Example Show', 'path': f"{REMOTE_TV}/Example Show"}}
        return self.client.post(f"/api/webhook/{endpoint}", json=body)

    def test_events_that_are_not_imports_start_nothing(self):
        events = ('Grab', 'EpisodeFileDelete', 'SeriesDelete', 'MovieFileDelete', 'MovieDelete',
                  'SeriesAdd', 'MovieAdded', 'Health', 'HealthRestored', 'ApplicationUpdate',
                  'ManualInteractionRequired', '')
        for endpoint in ('movies', 'series', 'anime'):
            for event in events:
                with self.subTest(endpoint=endpoint, event=event):
                    response = self.post(endpoint, event)
                    self.assertEqual(response.status_code, 200)
                    self.assertTrue(response.get_json()['ignored'])
        self.assertEqual(self.submitted, [], 'nothing reached the sync engine')
        self.assertEqual(self.store.list(), [])

    def test_only_a_download_is_an_import(self):
        self.assertEqual(self.routes.SYNC_EVENT_TYPES, frozenset({'Download'}))
        with self.client.application.test_request_context():
            self.assertIsNone(self.routes._not_a_download('Download', 'Example Show', 'tvshows'))


@unittest.skipUnless(shutil.which('rsync'), 'rsync is not installed')
class SecondPassTests(unittest.TestCase):
    """
    One Replace is often several rsync passes into one tray. Real rsync, real
    bytes: whatever the passes are, the tray ends with the ORIGINAL file and
    the library with the new one.
    """

    BIG = 12 * 1024 * 1024

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {'TEST_MODE': '0'})
        env.start()
        self.addCleanup(env.stop)
        self.remote = os.path.join(tmp.name, 'remote', 'Example Show', 'Season 01')
        self.dest = os.path.join(tmp.name, 'tv', 'Example Show', 'Season 01')
        self.tray = os.path.join(tmp.name, 'backups', '.staging', 't1')
        plan_dir = os.path.join(tmp.name, 'plan')
        for name in (OLD_E01, E02):
            write(os.path.join(self.remote, name), f"new {name}")
            write(os.path.join(self.dest, name), f"original {name}")
        # What Explore writes for "Replace": the list, and the mark that says
        # these files are fetched again over files of the same name.
        self.files_from = write(os.path.join(plan_dir, 'files.txt'), f"{OLD_E01}\n{E02}\n")
        write(os.path.join(plan_dir, 'refetch.txt'), f"{OLD_E01}\n{E02}\n")
        self.model = FakeModel(status='running', operation_type='explore_replace',
                               explore_files_from=self.files_from, explore_mode='replace')
        self.service = TransferService(TransferConfig({}), MagicMock(), self.model, None, None)
        self.flags = []
        self.service.resolve_route = lambda source, trailing_slash=True: TransferRoute(
            SSH, source.rstrip('/') + '/', list(self.flags))
        self.addCleanup(self.stop)

    def stop(self):
        process = self.service.transfers.get('t1')
        if process is not None and process.poll() is None:
            process.kill()

    def command(self):
        os.makedirs(self.tray, exist_ok=True)
        return self.service.build_explore_rsync_command(
            self.remote, self.dest, self.tray, self.files_from, 'replace',
            TransferRoute(SSH, self.remote + '/', []))

    def content(self, folder, name):
        with open(os.path.join(folder, name), encoding='utf-8', errors='replace') as handle:
            return handle.read(200)

    def assertOriginalsAreInTheTray(self, *names_):
        for name in names_:
            self.assertEqual(self.content(self.tray, name), f"original {name}")
            self.assertTrue(self.content(self.dest, name).startswith(f"new {name}"))

    def first_pass(self):
        command = self.command()
        subprocess.run(command, check=True, capture_output=True)
        self.assertOriginalsAreInTheTray(OLD_E01, E02)
        return command

    def test_a_second_pass_after_a_complete_one(self):
        command = self.first_pass()
        attempt = self.service._begin_attempt('t1')
        process = self.service._start_the_rest('t1', (command, None), attempt)
        output, _ = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 0, output)
        self.assertOriginalsAreInTheTray(OLD_E01, E02)

    def test_the_fallback_to_ssh_after_the_fast_route_failed(self):
        command = self.first_pass()
        attempt = self.service._begin_attempt('t1')
        process = self.service._fall_back_to_ssh('t1', command, 10, [], attempt)
        output, _ = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 0, output)
        self.assertOriginalsAreInTheTray(OLD_E01, E02)

    def test_a_pause_in_the_middle_of_a_file_then_a_resume(self):
        # Episode 1 lands at once. Episode 2 is slow, and is paused half-way.
        write(os.path.join(self.remote, E02), f"new {E02}" + 'x' * self.BIG)
        self.flags = ['--bwlimit=4000']
        self.model.update('t1', {'status': 'pending'})
        self.assertTrue(self.service.start_rsync_process(
            't1', self.remote, self.dest, 'explore_replace', self.tray))
        attempt = self.service.current_attempt('t1')
        deadline = time.monotonic() + 20
        while not os.path.isfile(os.path.join(self.tray, OLD_E01)):
            self.assertLess(time.monotonic(), deadline, 'episode 1 never landed')
            time.sleep(0.05)
        time.sleep(0.8)
        ok, message = self.service.pause_transfer('t1')
        self.assertTrue(ok, message)
        self.assertEqual(self.content(self.dest, E02), f"original {E02}", 'paused too late')
        self.assertOriginalsAreInTheTray(OLD_E01)

        # The resume finishes episode 2 in a pass of its own, then runs the
        # whole list again: both files, with --ignore-times.
        self.flags = []
        commands = []
        real = subprocess.Popen

        def popen(args, **kwargs):
            commands.append(list(args))
            return real(args, **kwargs)
        self.model.update('t1', {'status': 'pending'})
        with patch('services.transfer_service.subprocess.Popen', side_effect=popen):
            self.assertTrue(self.service.start_rsync_process(
                't1', self.remote, self.dest, 'explore_replace', self.tray))
            attempt = self.service.current_attempt('t1')
            self.assertTrue(attempt.done.wait(60), 'the resumed copy did not finish')
        self.assertEqual((attempt.outcome, len(commands)), ('completed', 2))
        self.assertOriginalsAreInTheTray(OLD_E01, E02)

    def test_names_that_look_like_patterns(self):
        odd = ['Example Show - S01E03 - [x] *.mkv', 'Example Show - S01E04 - a\\b?.mkv',
               'Example Show - S01E05 - d\\e.mkv']
        for name in odd:
            write(os.path.join(self.remote, name), f"new {name}")
            write(os.path.join(self.dest, name), f"original {name}")
        write(self.files_from, ''.join(f"{name}\n" for name in odd))
        command = self.command()
        for _pass in range(2):
            done = subprocess.run(transfer_resume.guard_tray(command), capture_output=True)
            self.assertEqual(done.returncode, 0, done.stderr)
        self.assertOriginalsAreInTheTray(*odd)

    def test_a_copy_to_the_tray_that_was_cut_off_is_not_the_original(self):
        # Backups on another disk: rsync was killed while copying the old file
        # over, so the library still has it whole and the tray holds a piece.
        os.makedirs(self.tray)
        original = os.path.join(self.dest, OLD_E01)
        time.sleep(0.01)
        piece = write(os.path.join(self.tray, OLD_E01), 'orig')
        later = os.stat(original).st_ctime + 60
        real = os.stat

        def stat(path, *args, **kwargs):
            found = real(path, *args, **kwargs)
            if path == piece:
                values = MagicMock(wraps=found, st_dev=found.st_dev, st_ino=found.st_ino,
                                   st_size=found.st_size, st_ctime=later, st_mode=found.st_mode)
                return values
            return found
        with patch('services.transfer_resume.os.stat', side_effect=stat):
            command = transfer_resume.guard_tray(self.command())
        self.assertEqual([arg for arg in command if arg.startswith('--exclude')], [])
        subprocess.run(command, check=True, capture_output=True)
        self.assertOriginalsAreInTheTray(OLD_E01)
        self.assertIn('orig', [self.content(self.tray, name) for name in os.listdir(self.tray)
                               if name.endswith('.dragoncp-part')])


class CrashBeforeTheSettleTests(unittest.TestCase):
    """DragonCP stopped between "completed" being saved and the old files moving."""

    setUp = CoordinatorStepTests.setUp

    def run_recovery(self, state):
        from services.sync_engine.recovery import recover_after_restart
        self.stack.engine.coordinator = self.me
        self.me.queue_manager = None
        self.me.settle_backups_again = \
            lambda transfer_id, status: TransferCoordinator._settle_backups(
                self.me, transfer_id, status)
        engine = MagicMock(coordinator=self.me)
        engine.store.in_states.side_effect = lambda states: [
            {'run_id': 'r1', 'transfer_id': 't1', 'state': state}] if state in states else []
        there = []
        engine.on_transfer_finished.side_effect = \
            lambda *_args: there.append(names(self.dest))
        with patch('services.transfer_coordinator.test_mode_enabled', return_value=False), \
                patch.dict(os.environ, {'TEST_MODE': '0'}):
            recover_after_restart(engine)
        return there

    def test_the_old_version_is_kept_before_the_sync_is_closed(self):
        self.transfer['end_time'] = datetime.now().isoformat()
        for state in (S.TRANSFERRING, S.QUEUED):
            self.assertEqual(self.run_recovery(state), [[NEW_E01]])
        self.assertEqual(self.stack.kept_files(), [f"Example Show/Season 01/{OLD_E01}"])
        run, = self.stack.runs()        # done once, and found done the second time
        self.assertEqual(run['state'], 'completed')

    def test_a_replacement_that_is_not_there_moves_nothing(self):
        os.remove(os.path.join(self.dest, NEW_E01))
        self.transfer['end_time'] = datetime.now().isoformat()
        self.assertEqual(self.run_recovery(S.FINISHING), [[OLD_E01]])
        self.assertEqual(self.stack.kept_files(), [])


if __name__ == '__main__':
    unittest.main()
