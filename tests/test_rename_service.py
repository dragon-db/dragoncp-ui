#!/usr/bin/env python3

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from models.database import DatabaseManager
from models.media_title import MediaTitleStore
from models.webhook import RenameNotification
from services.rename_service import RenameService


class RenameServiceTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)

        self.anime_dest = os.path.join(self.tempdir.name, 'anime')
        os.makedirs(self.anime_dest, exist_ok=True)

        db_path = os.path.join(self.tempdir.name, 'rename_service_test.db')
        self.db = DatabaseManager(db_path)
        self.rename_model = RenameNotification(self.db)
        self.service = RenameService(
            {
                'ANIME_DEST_PATH': self.anime_dest,
                'TVSHOW_DEST_PATH': os.path.join(self.tempdir.name, 'tvshows'),
            },
            self.rename_model,
        )

        self.series_folder = 'Alpha Bravo of the Delta\'s (2025)'
        self.series_path = f'/remote/anime/{self.series_folder}'
        self.previous_relative_path = (
            'Season 01/Alpha Bravo of the Delta\'s (2025) - '
            'S01E09 - 009 - An Episode Title Here [WEBDL-1080p][JA+EN][VARYG-Dragon DB].mkv'
        )
        self.new_relative_path = (
            'Season 01/Alpha Bravo of the Delta\'s (2025) - '
            'S01E09 - 009 - An Episode Title Here [Anime Dual-Audio WEBDL-1080p][JA+EN][VARYG-Dragon DB].mkv'
        )
        self.previous_local_path = os.path.join(self.anime_dest, self.series_folder, self.previous_relative_path)
        self.new_local_path = os.path.join(self.anime_dest, self.series_folder, self.new_relative_path)
        os.makedirs(os.path.dirname(self.previous_local_path), exist_ok=True)
        with open(self.previous_local_path, 'w', encoding='utf-8') as handle:
            handle.write('test payload')

        self.webhook_data = {
            'eventType': 'Rename',
            'series': {
                'id': 277,
                'title': self.series_folder,
                'path': self.series_path,
            },
            'renamedEpisodeFiles': [
                {
                    'id': 9,
                    'previousPath': f'{self.series_path}/{self.previous_relative_path}',
                    'previousRelativePath': self.previous_relative_path,
                    'path': f'{self.series_path}/{self.new_relative_path}',
                    'relativePath': self.new_relative_path,
                }
            ],
        }

    def test_test_mode_does_not_touch_the_file(self):
        """
        Renaming is an irreversible change to someone's media library, so it is
        gated like every other write. It was not: the rename service had no
        notion of test mode at all, and a Sonarr rename webhook arriving at a
        test installation renamed real files while the UI said test mode.
        """
        with patch.dict(os.environ, {'TEST_MODE': '1'}):
            success, result = self.service.process_rename_webhook(self.webhook_data, 'anime')

        self.assertTrue(success)
        self.assertTrue(os.path.exists(self.previous_local_path),
                        "the original file must still be there")
        self.assertFalse(os.path.exists(self.new_local_path),
                         "no renamed file should have appeared")
        self.assertEqual(result.get('success_count'), 1,
                         "the flow still reports a success, the way a skipped delete does")
        self.assertIn('dry run', str(result.get('files', result)).lower())

    def test_without_test_mode_the_file_is_actually_renamed(self):
        """The counterpart, so the gate cannot pass by doing nothing at all."""
        with patch.dict(os.environ, {'TEST_MODE': '0'}):
            success, result = self.service.process_rename_webhook(self.webhook_data, 'anime')

        self.assertTrue(success)
        self.assertFalse(os.path.exists(self.previous_local_path))
        self.assertTrue(os.path.exists(self.new_local_path))
        self.assertEqual(result.get('success_count'), 1)

    def test_a_new_title_that_starts_with_a_number_still_finds_its_file(self):
        """The file is here under a name Sonarr does not remember, so it is
        found by its episode. A new title "12 Examples" is not episode 12."""
        folder = os.path.dirname(self.previous_local_path)
        os.remove(self.previous_local_path)
        here = os.path.join(folder, 'Example Show - S01E01 - TBA [WEBDL-1080p].mkv')
        with open(here, 'w', encoding='utf-8') as handle:
            handle.write('test payload')
        new_relative = 'Season 01/Example Show - S01E01 - 12 Examples [WEBDL-1080p].mkv'
        entry = self.webhook_data['renamedEpisodeFiles'][0]
        entry['previousRelativePath'] = 'Season 01/Example Show - S01E01 [WEBDL-1080p].mkv'
        entry['previousPath'] = f"{self.series_path}/{entry['previousRelativePath']}"
        entry['relativePath'] = new_relative
        entry['path'] = f"{self.series_path}/{new_relative}"

        with patch.dict(os.environ, {'TEST_MODE': '0'}):
            success, result = self.service.process_rename_webhook(self.webhook_data, 'anime')

        self.assertTrue(success)
        self.assertFalse(os.path.exists(here))
        self.assertTrue(os.path.exists(
            os.path.join(self.anime_dest, self.series_folder, new_relative)))
        self.assertEqual(result.get('success_count'), 1)

    def test_the_file_is_found_in_a_folder_spelled_differently_here(self):
        """Sonarr's "Alpha Bravo … (2025)/Season 01" is "Alpha Bravo …/Season 1" here."""
        ours = os.path.join(self.anime_dest, self.series_folder.replace(' (2025)', ''))
        os.rename(os.path.join(self.anime_dest, self.series_folder), ours)
        os.rename(os.path.join(ours, 'Season 01'), os.path.join(ours, 'Season 1'))

        with patch.dict(os.environ, {'TEST_MODE': '0'}):
            success, result = self.service.process_rename_webhook(self.webhook_data, 'anime')

        self.assertTrue(success)
        self.assertEqual((result['status'], result['success_count']), ('completed', 1))
        self.assertEqual(os.listdir(os.path.join(ours, 'Season 1')),
                         [os.path.basename(self.new_relative_path)])
        self.assertEqual(os.listdir(self.anime_dest), [os.path.basename(ours)])

    def test_the_folder_is_known_by_the_series_id_when_the_names_differ(self):
        ours = os.path.join(self.anime_dest, 'Another Name Entirely')
        os.rename(os.path.join(self.anime_dest, self.series_folder), ours)
        MediaTitleStore(self.db).upsert('sonarr', 4711, media_type='anime',
                                        title=self.series_folder,
                                        local_folder='Another Name Entirely')
        self.webhook_data['series']['tvdbId'] = 4711

        with patch.dict(os.environ, {'TEST_MODE': '0'}):
            success, result = self.service.process_rename_webhook(self.webhook_data, 'anime')

        self.assertTrue(success)
        self.assertEqual(result['success_count'], 1)
        self.assertTrue(os.path.exists(os.path.join(ours, self.new_relative_path)))

    def test_a_series_with_no_folder_here_does_not_read_completed(self):
        os.remove(self.previous_local_path)
        shutil.rmtree(os.path.join(self.anime_dest, self.series_folder))

        success, result = self.service.process_rename_webhook(self.webhook_data, 'anime')

        self.assertTrue(success, 'Sonarr is not told of an error: it was never synced here')
        self.assertEqual(result['status'], 'not_here')
        self.assertEqual(self.rename_model.get(result['notification_id'])['status'], 'not_here')
        self.assertEqual(os.listdir(self.anime_dest), [])

    def test_process_rename_webhook_persists_completed_at(self):
        success, result = self.service.process_rename_webhook(self.webhook_data, 'anime')

        self.assertTrue(success)
        self.assertEqual(result['status'], 'completed')
        self.assertIsNotNone(result.get('completed_at'))

        saved_notification = self.rename_model.get(result['notification_id'])
        self.assertIsNotNone(saved_notification)
        self.assertEqual(saved_notification['status'], 'completed')
        self.assertEqual(saved_notification['success_count'], 1)
        self.assertEqual(saved_notification['failed_count'], 0)
        self.assertIsNotNone(saved_notification.get('completed_at'))
        self.assertEqual(saved_notification['renamed_files'][0]['status'], 'success')
        self.assertFalse(os.path.exists(self.previous_local_path))
        self.assertTrue(os.path.exists(saved_notification['renamed_files'][0]['local_new_path']))

    def test_verify_rename_notification_checks_expected_target_path(self):
        success, result = self.service.process_rename_webhook(self.webhook_data, 'anime')
        self.assertTrue(success)

        verified, verify_result = self.service.verify_rename_notification(result['notification_id'])

        self.assertTrue(verified)
        self.assertEqual(verify_result['status'], 'verified')
        self.assertEqual(verify_result['verified_count'], 1)
        self.assertEqual(verify_result['failed_count'], 0)
        self.assertEqual(verify_result['files'][0]['status'], 'verified')
        self.assertIn('Expected renamed file exists locally', verify_result['files'][0]['message'])

    def test_process_rename_webhook_reports_persistence_failure_after_rename(self):
        self.service.socketio = MagicMock()
        self.service.notification_service = MagicMock()
        with patch.object(self.rename_model, 'update', return_value=False) as mocked_update:
            success, result = self.service.process_rename_webhook(self.webhook_data, 'anime')

        self.assertFalse(success)
        # The files changed, so open pages and Discord still hear of it.
        self.assertIn('rename_completed',
                      [call.args[0] for call in self.service.socketio.emit.call_args_list])
        self.service.notification_service.send_rename_discord_notification.assert_called_once()
        self.assertTrue(result['persistence_error'])
        self.assertTrue(mocked_update.called)
        self.assertFalse(os.path.exists(self.previous_local_path))
        self.assertTrue(os.path.exists(self.new_local_path))

if __name__ == '__main__':
    unittest.main()
