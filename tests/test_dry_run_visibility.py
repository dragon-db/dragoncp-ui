#!/usr/bin/env python3
"""
Saying what actually happened.

Three separate things were reporting success for work that had not been done,
and each was only discoverable by opening a log:

  * A restore in test mode answered "Restored 2 file(s)" and wrote nothing.
  * A transfer in test mode recorded "completed successfully" and moved nothing,
    so the history could not tell a rehearsal from a real run a week later.
  * The version a restore displaced — the one to restore in order to undo that
    restore — was labelled as though an ordinary sync had displaced it.

None of these is a crash, which is why they survived. A success message that is
not true is worse than no message, because it is acted on: a restore that
appears to have worked is one nobody checks.
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from services.backups.indexer import (
    DEFAULT_REASON,
    RESTORE_REASON,
    reason_from,
)
from services.backups.layout import CaptureLocation


def location(source_ref):
    return CaptureLocation(
        path='/backups/movies/Example Film (2024)/20260101T000000.000Z__x',
        relative_path='movies/Example Film (2024)/20260101T000000.000Z__x',
        capture_id='20260101T000000.000Z__x',
        library='movies',
        title='Example Film (2024)',
        season=None,
        episode=None,
        captured_at=None,
        source_ref=source_ref,
        kind='movie',
    )


class WhyAVersionExistsTests(unittest.TestCase):
    """
    Worked out from the folder name, not remembered in a column.

    The tree is the source of truth and the database is an index over it, so a
    reason held only in a row is invented afresh on every rebuild — which is
    exactly what was happening: every capture came back as "replaced by a sync",
    including the ones a restore had created.
    """

    def test_a_restore_capture_is_labelled_as_one(self):
        self.assertEqual(reason_from(location('restore')), RESTORE_REASON)

    def test_an_ordinary_sync_capture_keeps_the_default(self):
        # Anything else puts a transfer id there.
        self.assertEqual(reason_from(location('56548077')), DEFAULT_REASON)
        self.assertEqual(reason_from(location(None)), DEFAULT_REASON)
        self.assertEqual(reason_from(location('')), DEFAULT_REASON)

    def test_it_survives_a_rebuild_because_it_is_read_from_disk(self):
        # The point of deriving it: a rebuild walks the tree with no rows to
        # carry anything forward, and must still get this right.
        self.assertEqual(reason_from(location('RESTORE')), RESTORE_REASON)

    def test_the_interface_has_a_label_for_every_reason_produced(self):
        # A reason with no label falls back to "Kept by DragonCP", which says
        # nothing about why the version is there.
        from services.backup_engine import stages as backup_stages
        from services.backups.indexer import (
            FILE_MANAGER_REASON, REPAIR_REASON, TRACK_EDIT_REASON,
        )
        labels = (REPO_ROOT / 'frontend' / 'src' / 'lib' / 'backup-types.ts').read_text()
        produced = {DEFAULT_REASON, RESTORE_REASON, FILE_MANAGER_REASON, REPAIR_REASON,
                    TRACK_EDIT_REASON, *backup_stages.REASON_FOR_KIND.values()}
        for reason in produced:
            self.assertIn(reason, backup_stages.REASON_LABELS,
                          f'{reason} has no label on the server')
            self.assertIn(f'{reason}:', labels, f'{reason} has no label in the interface')


class TestModeIsVisibleTests(unittest.TestCase):
    def test_a_rehearsed_restore_does_not_claim_to_have_restored(self):
        source = (REPO_ROOT / 'services' / 'backup_engine' / 'swap.py').read_text()
        restore = source.split('    def restore(')[1].split('\n    def _claim(')[0]
        # The rehearsal answers and returns inside the Guard stage, before any
        # lock is taken and before the swap, so it can never fall through to
        # "Restored ...".
        said = 'Test mode: rehearsed a restore of'
        self.assertIn(said, restore)
        self.assertLess(restore.index(said), restore.index('self._claim(ids'),
                        'the rehearsal must answer before anything is claimed or moved')
        self.assertLess(restore.index(said), restore.index('self._swap_in('))
        self.assertIn('rehearsed=True, dry_run=True', restore)
        swap_in = source.split('    def _swap_in(')[1].split('\n    def _take_back(')[0]
        self.assertIn('f"Restored {plan.label}."', swap_in)
        self.assertNotIn('Test mode', swap_in)

    def test_a_rehearsed_transfer_says_so_in_its_own_row(self):
        source = (REPO_ROOT / 'services' / 'transfer_service.py').read_text()
        self.assertIn('Test mode: nothing was transferred', source)

    def test_a_simulation_is_not_called_a_rehearsal(self):
        # Simulations move real bytes between local fixture files even in test
        # mode, so claiming nothing was transferred would be its own lie.
        source = (REPO_ROOT / 'services' / 'transfer_service.py').read_text()
        monitor = source.split('def _monitor_transfer')[1]
        self.assertIn('is_simulation = bool(existing.get', monitor,
                      'the monitor must read is_simulation; it is not in scope otherwise')
        self.assertIn('test_mode_enabled() and not is_simulation', monitor)

    def test_the_server_reports_test_mode_at_the_top_level(self):
        source = (REPO_ROOT / 'routes' / 'debug.py').read_text()
        self.assertIn('"test_mode": bool(socketio_runtime_info.get', source)

    def test_the_header_shows_it(self):
        navbar = (REPO_ROOT / 'frontend' / 'src' / 'components' / 'layout'
                  / 'app-navbar.tsx').read_text()
        self.assertIn('useTestMode', navbar, 'the header never asks whether test mode is on')
        self.assertIn('{testMode && (', navbar, 'the header never renders it')

    def test_the_header_badge_is_not_hidden_on_small_screens(self):
        # The version badge beside it IS hidden below sm. This one must not be:
        # a phone is exactly where somebody checks whether a sync worked, so a
        # badge that vanished at that width would be worse than none.
        import re

        navbar = (REPO_ROOT / 'frontend' / 'src' / 'components' / 'layout'
                  / 'app-navbar.tsx').read_text()
        badge = navbar.split('{testMode && (')[1].split(')}')[0]
        # Only the style classes; `aria-hidden` is an accessibility attribute on
        # the icon and has nothing to do with the breakpoint.
        classes = ' '.join(re.findall(r'className="([^"]*)"', badge)).split()
        self.assertNotIn('hidden', classes)
        self.assertNotIn('sm:inline-flex', classes)

    def test_a_rehearsed_restore_is_not_toasted_as_a_success(self):
        pop = (REPO_ROOT / 'frontend' / 'src' / 'components' / 'backups'
               / 'restore-dialog.tsx').read_text()
        # A rehearsal is a warning, in words that say nothing moved.
        self.assertIn('if (result.rehearsed) toast.warning(', pop)


class DryRunThatDidNotFinishTests(unittest.TestCase):
    """
    A dry run that could not run is not a dry run that found nothing.

    The safety check reads rsync's list of what would change. When rsync never
    reached the media server, or the folder was missing, that list is empty —
    and an empty list used to read as "nothing to delete, safe to sync".
    """

    def setUp(self):
        import subprocess
        import tempfile
        from tests.test_transfer_routing import build_service
        from services.transfer_service import TransferService

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = tmp.name
        patcher = patch.object(TransferService, '_build_ssh_host_key_options',
                               return_value=['-o', 'StrictHostKeyChecking=accept-new'])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.service = build_service()
        self.completed = subprocess.CompletedProcess

    def dry_run(self, code, stderr=''):
        answer = self.completed(args=[], returncode=code, stdout='', stderr=stderr)
        with patch('services.transfer_service.subprocess.run', return_value=answer):
            return self.service.perform_dry_run_rsync('/remote/tv/Example Show (2020)/Season 01',
                                                      self.dest)

    def test_an_unreachable_media_server_is_not_safe(self):
        result = self.dry_run(255, 'ssh: connect to host remote.example port 22: '
                                   'Connection refused\n')
        self.assertFalse(result['safe_to_sync'])
        self.assertIn('did not finish (rsync exit 255)', result['reason'])
        self.assertIn('Connection refused', result['reason'])

    def test_the_reason_names_the_cause_not_the_exit_code(self):
        result = self.dry_run(255, "Warning: Permanently added 'remote.example' to the list of known hosts.\n"
                                   "ssh: Could not resolve hostname remote.example: Name or service not known\n"
                                   "rsync: connection unexpectedly closed (0 bytes received so far) [Receiver]\n"
                                   "rsync error: unexplained error (code 255) at io.c(232) [Receiver=3.2.7]\n")
        self.assertIn('Could not resolve hostname', result['reason'])

    def test_a_missing_folder_is_not_safe(self):
        result = self.dry_run(23, 'rsync: change_dir failed: No such file or directory (2)\n')
        self.assertFalse(result['safe_to_sync'])
        self.assertEqual(result['rsync_exit_code'], 23)

    def test_files_vanishing_mid_scan_is_still_an_answer(self):
        result = self.dry_run(24, 'file has vanished: "a.mkv"\n')
        self.assertTrue(result['safe_to_sync'], result['reason'])


if __name__ == '__main__':
    unittest.main()
