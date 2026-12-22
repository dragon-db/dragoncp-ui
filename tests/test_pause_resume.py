#!/usr/bin/env python3
"""
Pause and resume: each run of rsync owns its own state.

A transfer is copied more than once whenever it is paused and resumed, or fails
and is retried. Stopping rsync is a request, so the old run can still be going
when the next one starts. In November 2026 that cost a film: the old run's
monitor read its own deliberate stop as a failure, wrote `failed` onto the
transfer the new run was copying, and the completion watcher then gave the
queue slot away and stopped the transfer server under the live copy. The
half-copied file was thrown away twice over, once by `--whole-file` and once
by the clean-up that runs after a failure.

Pinned here:
  * the old run's late exit changes nothing about the run after it;
  * a pause waits for rsync to really stop, and a resume or retry is held back
    until it has;
  * the queue slot, the folder and the transfer server stay with a copy until
    its rsync has gone, and are released the moment it has;
  * a resumed or retried copy continues the half-copied file (with real rsync);
  * the half-copied pieces survive a failed or cancelled copy, are never
    indexed as backups, and are removed when nobody comes back for them;
  * a failure says why, in rsync's words.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import services.transfer_coordinator as transfer_coordinator  # noqa: E402
import services.transfer_service as transfer_service  # noqa: E402
from services import transfer_resume  # noqa: E402
from services.backups.layout import BackupLayout  # noqa: E402
from services.backups.sorter import BackupSorter  # noqa: E402
from services.simulation_service import simulation_root  # noqa: E402
from services.transfer_service import CopyAttempt, TransferService  # noqa: E402
from tests.test_test_mode_sync_paths import REMOTE_TV, RealCoordinatorTestCase  # noqa: E402
from services.sync_engine import stages as S  # noqa: E402
from services.sync_engine.engine import SyncRequest  # noqa: E402

SHOW = 'Example Show (2020)'
EPISODE = 'Example Show - S01E01 - Pilot.mkv'

# A stand-in rsync that takes a moment to go once it is told to stop, the way
# the real one does while it puts its half-copied file away.
SLOW_TO_STOP = r'''
import signal, sys, time
def stop(*_):
    time.sleep(%(linger)s)
    print("rsync error: received SIGINT, SIGTERM, or SIGHUP (code 20) at rsync.c(716) [sender=3.2.7]", flush=True)
    sys.exit(20)
signal.signal(signal.SIGTERM, stop)
print("sending incremental file list", flush=True)
print("%(name)s", flush=True)
while True:
    print("          1.00G  10%%   10.00MB/s    0:01:00", flush=True)
    time.sleep(0.05)
'''


def slow_to_stop(linger=0.4, name=EPISODE):
    return subprocess.Popen(
        [sys.executable, '-c', SLOW_TO_STOP % {'linger': linger, 'name': name}],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, bufsize=1)


def sh(script):
    return subprocess.Popen(['sh', '-c', script], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, universal_newlines=True, bufsize=1)


def wait_for(condition, timeout=10.0, message='condition'):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {message}")


class FakeConfig:
    def get(self, key, default=''):
        return {'REMOTE_USER': 'someone', 'REMOTE_IP': 'remote.example'}.get(key, default)


class FakeModel:
    """One row of the transfers table, with everything written to it kept."""

    def __init__(self, **fields):
        self.row = {'transfer_id': 't1', 'status': 'running', 'logs': [],
                    'operation_type': 'folder'}
        self.row.update(fields)
        self.updates = []
        self.lock = threading.Lock()

    def get(self, transfer_id):
        with self.lock:
            return dict(self.row, logs=list(self.row['logs']))

    def update(self, transfer_id, fields):
        with self.lock:
            self.updates.append(dict(fields))
            self.row.update(fields)
        return True

    def add_log(self, transfer_id, line, stats=None, replace_last=False):
        with self.lock:
            if replace_last and self.row['logs']:
                self.row['logs'][-1] = line
            else:
                self.row['logs'].append(line)
            self.row['progress'] = line
            self.row.update(stats or {})
        return True

    def statuses(self):
        return [u['status'] for u in self.updates if 'status' in u]


class ServiceCase(unittest.TestCase):
    def setUp(self):
        self.model = FakeModel()
        self.socket = MagicMock()
        self.service = TransferService(FakeConfig(), MagicMock(), self.model, self.socket, None)
        self.processes = []
        self.addCleanup(self.kill_all)

    def kill_all(self):
        for process in self.processes:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()

    def run_in_background(self, process, attempt=None):
        """Publish `process` as the transfer's run and watch it, as a start does."""
        self.processes.append(process)
        attempt = attempt or self.service._begin_attempt('t1')
        self.model.update('t1', {'status': 'running', 'rsync_process_id': process.pid})
        self.service.transfers['t1'] = process
        thread = threading.Thread(target=self.service._monitor_transfer,
                                  args=('t1', process, attempt), daemon=True)
        thread.start()
        return attempt, thread

    def completions(self):
        return [call.args[1] for call in self.socket.emit.call_args_list
                if call.args[0] == 'transfer_complete']


class TheOldRunCannotTouchTheNewOneTests(ServiceCase):
    """The incident itself: a paused run that exits after the resumed one began."""

    def test_the_old_runs_late_exit_does_not_fail_the_resumed_copy(self):
        first, first_thread = self.run_in_background(slow_to_stop(linger=0.6))
        wait_for(lambda: self.model.row['logs'], message='the first run to print')

        # Pause: asked to stop, and it takes its time going.
        with patch.object(transfer_service, 'STOP_WAIT_SECONDS', 0.05):
            ok, message = self.service.pause_transfer('t1')
        self.assertTrue(ok)
        self.assertIn('still stopping', message)
        self.assertTrue(first.alive)

        # Resume, the way it happened before the fix: a second rsync starts
        # while the first is still on its way out.
        second_process = slow_to_stop(linger=0.0)
        second, second_thread = self.run_in_background(second_process)
        wait_for(lambda: self.model.row['status'] == 'running')

        # The first run finally exits, non-zero, with nobody asking for it now.
        first_thread.join(timeout=10)
        self.assertFalse(first_thread.is_alive())
        self.assertEqual(first.outcome, 'paused')

        # It wrote nothing: the transfer is still copying, as its second run.
        time.sleep(0.2)
        self.assertEqual(self.model.row['status'], 'running')
        self.assertNotIn('failed', self.model.statuses())
        self.assertIs(self.service.current_attempt('t1'), second)
        self.assertIs(self.service.transfers['t1'], second_process)
        self.assertEqual(self.model.row['rsync_process_id'], second_process.pid)
        self.assertTrue(second.alive)
        # And told nobody that the transfer had ended.
        self.assertEqual(self.completions(), [])

        self.service.cancel_transfer('t1')
        second_thread.join(timeout=10)
        self.assertEqual(second.outcome, 'cancelled')

    def test_a_run_that_was_never_asked_to_stop_cannot_fail_a_newer_one(self):
        # Even with no pause on record (the pre-2.4.5 failure: the stop request
        # was cleared when the next run started), an old run has no say.
        first_process = sh('sleep 0.3; echo "rsync error: something (code 12)"; exit 12')
        first, first_thread = self.run_in_background(first_process)
        second_process = slow_to_stop(linger=0.0)
        second, second_thread = self.run_in_background(second_process)

        first_thread.join(timeout=10)
        self.assertEqual(first.outcome, 'failed')
        self.assertEqual(self.model.row['status'], 'running')
        self.assertNotIn('failed', self.model.statuses())
        self.assertNotIn('rsync error: something (code 12)', self.model.row['logs'])
        self.assertEqual(self.completions(), [])

        self.service.cancel_transfer('t1')
        second_thread.join(timeout=10)

    def test_a_stopped_run_stops_writing_its_output(self):
        attempt, thread = self.run_in_background(slow_to_stop(linger=0.4))
        wait_for(lambda: len(self.model.row['logs']) >= 2)
        ok, _ = self.service.pause_transfer('t1')
        self.assertTrue(ok)
        thread.join(timeout=10)
        # What the pause wrote is what the transfer shows, not rsync's last
        # words about being signalled.
        self.assertEqual(self.model.row['status'], 'paused')
        self.assertIn('Transfer paused', self.model.row['progress'])
        self.assertFalse(any('rsync error' in line for line in self.model.row['logs']))

    def test_the_old_runs_fallback_command_is_not_the_new_runs(self):
        self.service._set_ssh_fallback('t1', ['sh', '-c', 'exit 0'])
        first = self.service._begin_attempt('t1')
        second = self.service._begin_attempt('t1')
        self.assertIsNotNone(first.ssh_fallback)
        self.assertIsNone(second.ssh_fallback)


class PauseWaitsForTheCopyToStopTests(ServiceCase):

    def test_pause_answers_once_rsync_has_gone(self):
        attempt, thread = self.run_in_background(slow_to_stop(linger=0.5))
        wait_for(lambda: self.model.row['logs'])
        started = time.monotonic()
        ok, message = self.service.pause_transfer('t1')
        elapsed = time.monotonic() - started
        self.assertTrue(ok)
        self.assertEqual(message, 'Transfer paused')
        self.assertGreaterEqual(elapsed, 0.4)
        self.assertFalse(attempt.alive)
        self.assertFalse(self.service.copy_alive('t1'))
        self.assertNotIn('t1', self.service.transfers)

    def test_a_slow_stop_is_said_and_the_copy_still_counts_as_alive(self):
        attempt, thread = self.run_in_background(slow_to_stop(linger=0.8))
        wait_for(lambda: self.model.row['logs'])
        with patch.object(transfer_service, 'STOP_WAIT_SECONDS', 0.1):
            ok, message = self.service.pause_transfer('t1')
        self.assertTrue(ok)
        self.assertIn('still stopping', message)
        self.assertEqual(self.model.row['status'], 'paused')
        self.assertTrue(self.service.copy_alive('t1'))
        self.assertEqual(self.service.live_copies(), ['t1'])
        thread.join(timeout=10)
        self.assertFalse(self.service.copy_alive('t1'))
        self.assertEqual(self.model.row['status'], 'paused')

    def test_a_new_copy_is_not_started_while_the_old_one_is_still_stopping(self):
        attempt, thread = self.run_in_background(slow_to_stop(linger=1.0))
        wait_for(lambda: self.model.row['logs'])
        with patch.object(transfer_service, 'STOP_WAIT_SECONDS', 0.05):
            self.service.pause_transfer('t1')
        with patch.object(transfer_service, 'START_WAIT_SECONDS', 0.1), \
                patch('services.transfer_service.subprocess.Popen') as popen:
            started = self.service.start_rsync_process('t1', '/remote/x', '/tmp/x', 'folder',
                                                       '/tmp/staging/t1')
        self.assertFalse(started)
        popen.assert_not_called()
        self.assertIn('has not stopped yet', self.model.row['progress'])
        thread.join(timeout=10)

    def test_pausing_a_copy_that_survived_a_restart_is_not_written_over(self):
        # After a restart rsync is not this process's child: its monitor only
        # learns that it is gone. That used to overwrite a pause with "Result
        # unknown".
        process = slow_to_stop(linger=0.2)
        self.processes.append(process)
        self.model.update('t1', {'status': 'running', 'rsync_process_id': process.pid})
        attempt = self.service._begin_attempt('t1')
        thread = threading.Thread(target=self.service._resume_transfer_monitoring,
                                  args=('t1', attempt), daemon=True)
        thread.start()
        ok, message = self.service.pause_transfer('t1')
        self.assertTrue(ok)
        thread.join(timeout=10)
        self.assertEqual(attempt.outcome, 'paused')
        self.assertEqual(self.model.row['status'], 'paused')
        self.assertNotIn('failed', self.model.statuses())


class FailureReasonTests(ServiceCase):

    def test_a_failure_says_why_in_rsyncs_words(self):
        process = sh('echo "sending incremental file list"; '
                     'echo "          1.18G  13%   33.90MB/s    0:03:40"; '
                     'echo "rsync: [receiver] write failed on \\"x.mkv\\": No space left on device (28)"; '
                     'echo "rsync error: error in file IO (code 11) at receiver.c(380)"; exit 11')
        self.processes.append(process)
        status = self.service._monitor_transfer('t1', process)
        self.assertEqual(status, 'failed')
        progress = self.model.row['progress']
        self.assertIn('exit code: 11', progress)
        self.assertIn('No space left on device', progress)
        self.assertNotIn('33.90MB/s', progress)

    def test_the_reason_is_this_runs_and_not_an_earlier_runs(self):
        self.model.row['logs'] = ['rsync: [sender] an old problem from the run before (5)']
        process = sh('echo "sending incremental file list"; exit 12')
        self.processes.append(process)
        self.service._monitor_transfer('t1', process)
        self.assertEqual(self.model.row['progress'], 'Transfer failed with exit code: 12')


@unittest.skipUnless(shutil.which('rsync'), 'rsync is not installed')
class ResumeContinuesTheFileTests(unittest.TestCase):
    """Real rsync, real bytes, on this machine: the simulation's route."""

    SIZE = 32 * 1024 * 1024

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.source = os.path.join(self.root, 'source')
        self.dest = os.path.join(self.root, 'dest')
        self.staging = os.path.join(self.root, 'staging', 't1')
        os.makedirs(self.source)
        with open(os.path.join(self.source, EPISODE), 'wb') as handle:
            handle.write(os.urandom(self.SIZE))
        self.model = FakeModel(status='pending', is_simulation=1, simulation_bwlimit=4000)
        self.service = TransferService(FakeConfig(), MagicMock(), self.model, None, None)
        self.addCleanup(self.stop)

    def stop(self):
        process = self.service.transfers.get('t1')
        if process is not None and process.poll() is None:
            process.kill()

    def start(self):
        self.assertTrue(self.service.start_rsync_process(
            't1', self.source, self.dest, 'folder', self.staging))
        return self.service.current_attempt('t1')

    def partial_size(self):
        total = 0
        for name in transfer_resume.FRAGMENT_DIRS:
            for folder, _dirs, names in os.walk(os.path.join(self.staging, name)):
                total += sum(os.path.getsize(os.path.join(folder, n)) for n in names)
        return total

    def test_pause_and_resume_three_times_ends_with_the_right_file(self):
        self.commands = []
        real_popen = subprocess.Popen

        def popen(args, **kwargs):
            self.commands.append(list(args))
            return real_popen(args, **kwargs)

        kept = []
        with patch('services.transfer_service.subprocess.Popen', side_effect=popen):
            attempt = self.start()
            for _round in range(3):
                # Let some more of the file arrive (about 4 MB a second).
                time.sleep(1.2)
                self.assertTrue(attempt.alive, 'the copy ended before it could be paused')
                ok, message = self.service.pause_transfer('t1')
                self.assertTrue(ok, message)
                self.assertEqual(message, 'Transfer paused')
                self.assertFalse(attempt.alive)
                self.assertEqual(self.model.row['status'], 'paused')
                kept.append(self.partial_size())
                # Nothing half-written is left in the destination itself.
                self.assertEqual([n for n in os.listdir(self.dest) if not n.startswith('.')], [])
                self.model.update('t1', {'status': 'pending', 'bytes_transferred': 0})
                attempt = self.start()
            self.assertTrue(attempt.done.wait(60), 'the last run did not finish')

        self.assertEqual(attempt.outcome, 'completed')
        self.assertEqual(self.model.row['status'], 'completed')
        # Each pause kept more than the one before: the copy moved forward.
        self.assertGreater(kept[0], 1_000_000)
        self.assertGreater(kept[1], kept[0])
        self.assertGreater(kept[2], kept[1])

        # The first run was a plain copy; each resume continued the kept file.
        self.assertIn('--whole-file', self.commands[0])
        self.assertNotIn('--copy-dest', self.commands[0])
        for command in self.commands[1:]:
            self.assertNotIn('--whole-file', command)
            self.assertIn('--no-whole-file', command)
            self.assertEqual(command[command.index('--copy-dest') + 1],
                             transfer_resume.resume_dir(self.staging))

        with open(os.path.join(self.source, EPISODE), 'rb') as a, \
                open(os.path.join(self.dest, EPISODE), 'rb') as b:
            self.assertEqual(a.read(), b.read())

        logs = self.model.row['logs']
        self.assertEqual(sum('Continuing 1 half-copied file' in line for line in logs), 3)
        matched = [line for line in logs if line.startswith('Matched data:')]
        self.assertTrue(matched and not matched[-1].startswith('Matched data: 0 '), matched)
        # rsync never had to throw its work away.
        self.assertFalse(any('failed verification' in line for line in logs))


@unittest.skipUnless(shutil.which('rsync'), 'rsync is not installed')
class AHalfCopiedFileIsNeverTheFinishedOneTests(unittest.TestCase):
    """
    The remote file changed between two attempts, and is now exactly as long
    as the piece that was kept. rsync's quick check then takes the piece for
    the finished file: it copies it into the library unchecked, names it
    nowhere and exits 0. Real rsync, real bytes.
    """

    KEPT = 1024 * 1024          # what the starting point holds

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.source = os.path.join(self.root, 'source')
        self.dest = os.path.join(self.root, 'dest')
        self.staging = os.path.join(self.root, 'staging', 't1')
        os.makedirs(self.source)
        os.makedirs(self.dest)
        os.makedirs(transfer_resume.partial_dir(self.staging))
        self.model = FakeModel(status='pending', is_simulation=1, simulation_bwlimit=100000)
        self.service = TransferService(FakeConfig(), MagicMock(), self.model, None, None)

    def half_copied(self, data, name=EPISODE):
        with open(os.path.join(transfer_resume.partial_dir(self.staging), name), 'wb') as handle:
            handle.write(data)

    def remote(self, data, name=EPISODE):
        with open(os.path.join(self.source, name), 'wb') as handle:
            handle.write(data)

    def arrived(self, name=EPISODE):
        path = os.path.join(self.dest, name)
        if not os.path.exists(path):
            return None
        with open(path, 'rb') as handle:
            return handle.read()

    def copy(self):
        self.model.update('t1', {'status': 'pending'})
        self.assertTrue(self.service.start_rsync_process(
            't1', self.source, self.dest, 'folder', self.staging))
        attempt = self.service.current_attempt('t1')
        self.assertTrue(attempt.done.wait(60), 'the copy did not end')
        return attempt

    def rsync(self, *extra):
        """The folder sync's own flags, straight to rsync, with the resume applied."""
        files = transfer_resume.adopt_partials(self.staging, [], self.dest)
        command = ['rsync', '-av', '--backup', '--backup-dir', self.staging, '--update',
                   '--partial', '--partial-dir', transfer_resume.partial_dir(self.staging),
                   '--size-only', '--no-checksum', '--whole-file', '--stats', '--no-motd',
                   *extra]
        command = transfer_resume.apply_resume(command, self.staging, files)
        return subprocess.run(command + [self.source + '/', self.dest + '/'],
                              capture_output=True, text=True)

    def test_rsync_alone_installs_the_piece_and_it_is_recognised(self):
        # What rsync does, so the guard below is not testing a guess.
        self.half_copied(b'A' * (self.KEPT + 1))
        new = os.urandom(self.KEPT)
        self.remote(new)
        result = self.rsync()
        self.assertEqual(result.returncode, 0)
        self.assertNotEqual(self.arrived(), new)              # the wrong bytes, exit 0
        self.assertNotIn(EPISODE, result.stdout)              # and not a word about it
        self.assertEqual(transfer_resume.unverified_installs(self.staging, self.dest),
                         [EPISODE])
        self.assertEqual(transfer_resume.remove_unverified(self.staging, self.dest), [EPISODE])
        self.assertIsNone(self.arrived())
        self.assertEqual(transfer_resume.resume_files(self.staging), [])

    def test_the_copy_does_not_end_as_a_success_and_the_wrong_file_is_gone(self):
        self.half_copied(b'A' * (self.KEPT + 1))
        new = os.urandom(self.KEPT)
        self.remote(new)

        attempt = self.copy()
        self.assertEqual(attempt.outcome, 'failed')
        self.assertEqual(attempt.unverified, [EPISODE])
        self.assertEqual(self.model.row['status'], 'failed')
        self.assertEqual(self.model.row['progress'], transfer_service.UNVERIFIED_RESUME_MESSAGE)
        self.assertNotIn('completed', self.model.statuses())
        self.assertIsNone(self.arrived())                     # nothing wrong is left
        self.assertEqual(transfer_resume.resume_files(self.staging), [])
        self.assertTrue(any('put the half-copied file in place unchecked' in line
                            for line in self.model.row['logs']))

        # The retry has nothing to continue from and copies the file whole.
        attempt = self.copy()
        self.assertEqual(attempt.outcome, 'completed')
        self.assertEqual(self.arrived(), new)

    def test_one_left_behind_when_dragoncp_stopped_is_removed_by_the_next_attempt(self):
        # rsync put the piece in place, and DragonCP stopped before it could
        # take it out again. The file has the right length, so rsync alone
        # would skip it for good.
        self.half_copied(b'A' * (self.KEPT + 1))
        new = os.urandom(self.KEPT)
        self.remote(new)
        self.assertEqual(self.rsync().returncode, 0)
        self.assertNotEqual(self.arrived(), new)
        self.assertEqual(self.rsync().returncode, 0)
        self.assertEqual(self.arrived(), new, 'the next attempt removed it and copied it whole')
        self.assertEqual(transfer_resume.resume_files(self.staging), [])

    def test_the_service_does_the_same_after_a_restart(self):
        self.half_copied(b'A' * (self.KEPT + 1))
        new = os.urandom(self.KEPT)
        self.remote(new)
        self.assertEqual(self.rsync().returncode, 0)          # and then DragonCP stopped
        self.assertNotEqual(self.arrived(), new)
        attempt = self.copy()
        self.assertEqual(attempt.outcome, 'completed')
        self.assertEqual(self.arrived(), new)

    def test_one_that_cannot_be_removed_stops_the_copy_from_starting(self):
        self.half_copied(b'A' * (self.KEPT + 1))
        self.remote(os.urandom(self.KEPT))
        self.assertEqual(self.rsync().returncode, 0)
        wrong = self.arrived()
        self.model.update('t1', {'status': 'pending'})
        with patch('services.transfer_resume.os.unlink', side_effect=OSError('read-only')), \
                patch('services.transfer_service.subprocess.Popen') as popen:
            self.assertFalse(self.service.start_rsync_process(
                't1', self.source, self.dest, 'folder', self.staging))
        popen.assert_not_called()
        self.assertEqual(self.model.row['status'], 'failed')
        self.assertIn('could not be removed', self.model.row['progress'])
        self.assertEqual(self.arrived(), wrong, 'said, not hidden')

    def test_it_is_taken_out_while_the_copy_is_still_running(self):
        # A second, large file keeps rsync busy after the first was installed.
        self.half_copied(b'A' * (self.KEPT + 1))
        self.remote(os.urandom(self.KEPT))
        self.remote(os.urandom(24 * 1024 * 1024), 'Example Show - S01E02 - Second.mkv')
        self.model.update('t1', {'simulation_bwlimit': 4000})
        with patch.object(transfer_service, 'RESUME_CHECK_INTERVAL', 0.2):
            self.model.update('t1', {'status': 'pending'})
            self.assertTrue(self.service.start_rsync_process(
                't1', self.source, self.dest, 'folder', self.staging))
            attempt = self.service.current_attempt('t1')
            wait_for(lambda: attempt.unverified, timeout=20,
                     message='the unchecked file to be noticed')
            self.assertTrue(attempt.alive, 'noticed only when the copy had ended')
            self.assertIsNone(self.arrived())
            self.assertTrue(attempt.done.wait(60))
        self.assertEqual(attempt.outcome, 'failed')
        # The file that was copied properly is untouched.
        self.assertEqual(len(self.arrived('Example Show - S01E02 - Second.mkv')), 24 * 1024 * 1024)

    def test_a_pause_still_takes_it_out(self):
        self.half_copied(b'A' * (self.KEPT + 1))
        self.remote(os.urandom(self.KEPT))
        self.remote(os.urandom(24 * 1024 * 1024), 'Example Show - S01E02 - Second.mkv')
        self.model.update('t1', {'simulation_bwlimit': 2000, 'status': 'pending'})
        self.assertTrue(self.service.start_rsync_process(
            't1', self.source, self.dest, 'folder', self.staging))
        attempt = self.service.current_attempt('t1')
        wait_for(lambda: self.arrived() is not None, timeout=20, message='rsync to install it')
        ok, message = self.service.pause_transfer('t1')
        self.assertTrue(ok, message)
        self.assertEqual(attempt.outcome, 'paused')
        self.assertIsNone(self.arrived())

    def test_a_remote_file_of_any_other_length_is_rebuilt_and_checked(self):
        # One byte longer or shorter than the piece: rsync uses it only as a
        # starting point and verifies what it builds.
        for length in (self.KEPT - 1, self.KEPT + 1, self.KEPT * 2):
            with self.subTest(length=length):
                shutil.rmtree(self.dest)
                os.makedirs(self.dest)
                self.half_copied(b'A' * (self.KEPT + 1))
                new = os.urandom(length)
                self.remote(new)
                attempt = self.copy()
                self.assertEqual(attempt.outcome, 'completed')
                self.assertEqual(attempt.unverified, [])
                self.assertEqual(self.arrived(), new)

    def test_a_normal_resume_still_reuses_what_arrived(self):
        # The same remote file, 6 MB of its 8 MB already here. All of it is
        # reused but the marked last block; the rest is fetched.
        whole = os.urandom(8 * 1024 * 1024)
        self.remote(whole)
        self.half_copied(whole[:6 * 1024 * 1024])
        result = self.rsync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.arrived(), whole)
        matched = [line for line in result.stdout.splitlines()
                   if line.startswith('Matched data:')]
        reused = int(matched[0].split()[2].replace(',', ''))
        self.assertGreater(reused, 6 * 1024 * 1024 - 256 * 1024, matched)
        self.assertEqual(transfer_resume.unverified_installs(self.staging, self.dest), [])

    def test_an_explore_copy_is_guarded_too(self):
        # No --size-only there: rsync wants the same time as well as the same
        # length. Given both, it installs the piece just the same.
        self.half_copied(b'A' * (self.KEPT + 1))
        self.remote(os.urandom(self.KEPT))
        files = transfer_resume.adopt_partials(self.staging, [], self.dest)
        basis = os.path.join(transfer_resume.resume_dir(self.staging), files[0].relative_path)
        stamp = os.stat(basis).st_mtime_ns
        os.utime(os.path.join(self.source, EPISODE), ns=(stamp, stamp))
        command = transfer_resume.apply_resume(
            ['rsync', '-av', '--backup', '--backup-dir', self.staging, '--whole-file',
             '--no-perms', '--no-owner', '--no-group', '--no-motd'], self.staging, files)
        result = subprocess.run(command + [self.source + '/', self.dest + '/'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(transfer_resume.unverified_installs(self.staging, self.dest),
                         [EPISODE])

    def test_a_copy_that_survived_a_restart_is_guarded_too(self):
        # rsync is not this process's child after a restart: only its staging
        # folder says it was continuing a file.
        self.half_copied(b'A' * (self.KEPT + 1))
        self.remote(os.urandom(self.KEPT))
        self.assertEqual(self.rsync().returncode, 0)          # rsync, unwatched
        self.assertIsNotNone(self.arrived())
        self.service.staging_dir_of = lambda transfer_id: self.staging
        process = sh('exit 0')
        self.addCleanup(process.stdout.close)
        self.model.update('t1', {'status': 'running', 'rsync_process_id': process.pid,
                                 'dest_path': self.dest})
        attempt = self.service._begin_attempt('t1')
        self.service._resume_transfer_monitoring('t1', attempt)
        self.assertEqual(attempt.outcome, 'failed')
        self.assertIsNone(self.arrived())
        self.assertNotIn('completed', self.model.statuses())


class AdoptPartialsTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.staging = os.path.join(tmp.name, 't1')
        os.makedirs(transfer_resume.partial_dir(self.staging))

    def partial(self, name, size):
        with open(os.path.join(transfer_resume.partial_dir(self.staging), name), 'wb') as handle:
            handle.write(b'x' * size)

    def test_a_half_copied_file_is_moved_and_made_one_byte_shorter(self):
        self.partial(EPISODE, 1000)
        files = transfer_resume.adopt_partials(self.staging, ['sending incremental file list',
                                                              EPISODE])
        self.assertEqual([(f.relative_path, f.size) for f in files], [(EPISODE, 999)])
        self.assertEqual(os.listdir(transfer_resume.partial_dir(self.staging)), [])
        self.assertTrue(os.path.isfile(
            os.path.join(transfer_resume.resume_dir(self.staging), EPISODE)))

    def test_every_starting_point_ends_in_a_fresh_random_mark(self):
        self.partial(EPISODE, 1000)
        transfer_resume.adopt_partials(self.staging, [])
        basis = os.path.join(transfer_resume.resume_dir(self.staging), EPISODE)
        with open(basis, 'rb') as handle:
            first = handle.read()
        self.assertEqual(first[:999 - transfer_resume.MARK_BYTES],
                         b'x' * (999 - transfer_resume.MARK_BYTES))
        self.assertNotEqual(first[-transfer_resume.MARK_BYTES:],
                            b'x' * transfer_resume.MARK_BYTES)
        # Marked again by every attempt, so one left by anything else is too.
        transfer_resume.adopt_partials(self.staging, [])
        with open(basis, 'rb') as handle:
            second = handle.read()
        self.assertEqual(len(second), 999)
        self.assertNotEqual(first[-transfer_resume.MARK_BYTES:],
                            second[-transfer_resume.MARK_BYTES:])

    def test_a_piece_too_small_to_mark_is_not_kept(self):
        self.partial(EPISODE, transfer_resume.MARK_BYTES + 1)
        self.assertEqual(transfer_resume.adopt_partials(self.staging, []), [])
        self.assertEqual(os.listdir(transfer_resume.partial_dir(self.staging)), [])

    def test_a_starting_point_that_cannot_be_marked_is_not_handed_to_rsync(self):
        self.partial(EPISODE, 1000)
        with patch('services.transfer_resume.os.urandom', side_effect=OSError('no entropy')):
            self.assertEqual(transfer_resume.adopt_partials(self.staging, []), [])
        self.assertFalse(os.path.exists(
            os.path.join(transfer_resume.resume_dir(self.staging), EPISODE)))

    def test_only_an_exact_copy_of_a_starting_point_counts_as_unchecked(self):
        dest = os.path.join(os.path.dirname(self.staging), 'dest')
        os.makedirs(dest)
        self.partial(EPISODE, 1000)
        transfer_resume.adopt_partials(self.staging, [], dest)
        basis = os.path.join(transfer_resume.resume_dir(self.staging), EPISODE)
        arrived = os.path.join(dest, EPISODE)
        # Nothing there, a file of another length, a file of the same length
        # that was already in the library: none of them is the starting point.
        self.assertEqual(transfer_resume.unverified_installs(self.staging, dest), [])
        for content in (b'x' * 998, b'x' * 999, b'y' * 5000):
            with open(arrived, 'wb') as handle:
                handle.write(content)
            self.assertEqual(transfer_resume.unverified_installs(self.staging, dest), [])
        shutil.copyfile(basis, arrived)
        self.assertEqual(transfer_resume.unverified_installs(self.staging, dest), [EPISODE])

    def test_a_file_in_a_sub_folder_goes_back_under_it(self):
        self.partial(EPISODE, 500)
        files = transfer_resume.adopt_partials(
            self.staging, ['Season 01/', f'Season 01/{EPISODE}', '   1.00G  10%  1.00MB/s  0:01:00'])
        self.assertEqual(files[0].relative_path, f'Season 01/{EPISODE}')

    def test_a_log_line_that_points_outside_is_not_followed(self):
        self.partial(EPISODE, 500)
        for line in (f'../../etc/{EPISODE}', f'/abs/{EPISODE}', f'a/./{EPISODE}'):
            shutil.rmtree(transfer_resume.resume_dir(self.staging), ignore_errors=True)
            self.partial(EPISODE, 500)
            files = transfer_resume.adopt_partials(self.staging, [line])
            self.assertEqual(files[0].relative_path, EPISODE, line)

    def test_the_longer_starting_point_is_kept(self):
        self.partial(EPISODE, 1000)
        transfer_resume.adopt_partials(self.staging, [])
        self.partial(EPISODE, 400)   # a later attempt that got less far
        files = transfer_resume.adopt_partials(self.staging, [])
        self.assertEqual(files[0].size, 999)
        self.partial(EPISODE, 5000)  # and one that got further
        files = transfer_resume.adopt_partials(self.staging, [])
        self.assertEqual(files[0].size, 4999)

    def test_the_starting_point_of_a_file_that_has_arrived_is_dropped(self):
        # Two files, paused twice: the first finished in between. Its starting
        # point is as big as the file and is no longer "half-copied".
        dest = os.path.join(os.path.dirname(self.staging), 'dest')
        os.makedirs(dest)
        self.partial('Example Show - S01E01 - Pilot.mkv', 1000)
        self.partial('Example Show - S01E02 - Second.mkv', 600)
        transfer_resume.adopt_partials(self.staging, [], dest)
        time.sleep(0.02)
        with open(os.path.join(dest, 'Example Show - S01E01 - Pilot.mkv'), 'wb') as handle:
            handle.write(b'x' * 2000)   # rsync finished it
        files = transfer_resume.adopt_partials(self.staging, [], dest)
        self.assertEqual([f.relative_path for f in files],
                         ['Example Show - S01E02 - Second.mkv'])

    def test_the_version_being_replaced_does_not_count_as_arrived(self):
        # An upgrade keeps the file's name. The old version in the library was
        # there before the starting point was set aside, so the resume stands.
        dest = os.path.join(os.path.dirname(self.staging), 'dest')
        os.makedirs(dest)
        with open(os.path.join(dest, EPISODE), 'wb') as handle:
            handle.write(b'the old version')
        time.sleep(0.02)
        self.partial(EPISODE, 1000)
        files = transfer_resume.adopt_partials(self.staging, [], dest)
        self.assertEqual([f.relative_path for f in files], [EPISODE])
        self.assertEqual(len(transfer_resume.adopt_partials(self.staging, [], dest)), 1)

    def test_with_nothing_to_continue_the_command_is_untouched(self):
        command = ['rsync', '-av', '--whole-file', '--preallocate']
        self.assertEqual(transfer_resume.apply_resume(command, self.staging, []), command)
        self.assertEqual(transfer_resume.adopt_partials(self.staging, []), [])

    def test_with_a_file_to_continue_whole_file_gives_way(self):
        self.partial(EPISODE, 1000)
        files = transfer_resume.adopt_partials(self.staging, [])
        command = transfer_resume.apply_resume(
            ['rsync', '-av', '--whole-file', '--preallocate'], self.staging, files)
        self.assertEqual(command, ['rsync', '-av', '--no-whole-file', '--copy-dest',
                                   transfer_resume.resume_dir(self.staging), '--preallocate'])


class SweepTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.now = time.time()

    def staging(self, transfer_id, *relative_files, age_days=0):
        for relative in relative_files:
            path = os.path.join(self.root, transfer_id, relative)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'wb') as handle:
                handle.write(b'x' * 10)
            stamp = self.now - age_days * 86400
            os.utime(path, (stamp, stamp))
        return os.path.join(self.root, transfer_id)

    def sweep(self, active=()):
        return transfer_resume.sweep_stale(self.root, lambda tid: tid in active, now=self.now)

    def test_old_pieces_nobody_came_back_for_are_removed(self):
        old = self.staging('old', f'.rsync-partial/{EPISODE}', f'.resume/{EPISODE}', age_days=8)
        removed = self.sweep()
        self.assertEqual(removed, {'folders': 1, 'bytes': 20})
        self.assertFalse(os.path.exists(old))

    def test_recent_pieces_are_kept_for_a_retry(self):
        recent = self.staging('recent', f'.resume/{EPISODE}', age_days=6)
        self.assertEqual(self.sweep()['folders'], 0)
        self.assertTrue(os.path.exists(recent))

    def test_a_paused_or_waiting_transfer_keeps_its_pieces_however_old(self):
        paused = self.staging('paused', f'.resume/{EPISODE}', age_days=90)
        self.assertEqual(self.sweep(active={'paused'})['folders'], 0)
        self.assertTrue(os.path.exists(paused))

    def test_a_folder_holding_a_displaced_library_file_is_never_touched(self):
        mixed = self.staging('mixed', f'.resume/{EPISODE}', 'Old Version.mkv', age_days=90)
        self.assertEqual(self.sweep()['folders'], 0)
        self.assertTrue(os.path.exists(os.path.join(mixed, 'Old Version.mkv')))
        self.assertTrue(os.path.exists(os.path.join(mixed, '.resume', EPISODE)))


class SorterKeepsThePiecesTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.config = {'BACKUP_PATH': os.path.join(self.root, 'backups'),
                       'TVSHOW_DEST_PATH': os.path.join(self.root, 'tv')}
        os.makedirs(self.config['BACKUP_PATH'])
        self.layout = BackupLayout(self.config)
        self.sorter = BackupSorter(self.config, self.layout)
        self.transfer = {'transfer_id': 't1', 'media_type': 'tvshows',
                         'dest_path': os.path.join(self.config['TVSHOW_DEST_PATH'], SHOW,
                                                   'Season 01')}
        self.staging = self.layout.staging_dir('t1')
        for name in transfer_resume.FRAGMENT_DIRS:
            path = os.path.join(self.staging, name, EPISODE)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'wb') as handle:
                handle.write(b'half')

    def test_after_a_failed_copy_the_pieces_stay_for_the_retry(self):
        result = self.sorter.sort_transfer(self.transfer, keep_fragments=True)
        self.assertEqual(result.captures, [])
        self.assertTrue(transfer_resume.has_fragments(self.staging))

    def test_after_a_finished_copy_they_go_with_the_folder(self):
        result = self.sorter.sort_transfer(self.transfer)
        self.assertEqual(result.captures, [])
        self.assertFalse(os.path.exists(self.staging))

    def test_a_piece_is_never_filed_as_a_backup(self):
        # Beside the pieces, a real displaced file: only that one is a backup.
        with open(os.path.join(self.staging, 'Example Show - S01E02 - Old.mkv'), 'wb') as handle:
            handle.write(b'the old version')
        result = self.sorter.sort_transfer(self.transfer, keep_fragments=True)
        filed = [f['relative_path'] for capture in result.captures for f in capture.files]
        self.assertEqual(filed, ['Example Show - S01E02 - Old.mkv'])
        self.assertTrue(transfer_resume.has_fragments(self.staging))


class WatcherCase(RealCoordinatorTestCase):
    """The real coordinator and queue, with a run whose end the test decides."""

    def setUp(self):
        super().setUp()
        # The fixture replaces the watcher with nothing; these tests are about it.
        del self.coordinator._post_transfer_completion
        self.queue = self.coordinator.queue_manager
        self.service = self.coordinator.transfer_service
        self.dest = self.tv_dest(SHOW, 'Season 01')
        self.released = []
        patcher = patch.object(self.coordinator, '_release_fast_route',
                               lambda: self.released.append(time.monotonic()))
        patcher.start()
        self.addCleanup(patcher.stop)
        # Every watcher is finished before the database goes away with the test.
        self.watched = []
        real_watch = self.coordinator._watch

        def watch(transfer_id):
            self.watched.append(self.service.current_attempt(transfer_id))
            real_watch(transfer_id)

        self.coordinator._watch = watch
        self.addCleanup(self.finish_watchers)

    def finish_watchers(self):
        for attempt in self.watched:
            if attempt is None:
                continue
            if not attempt.done.is_set():
                attempt.outcome = attempt.outcome or 'cancelled'
                attempt.done.set()
        for thread in threading.enumerate():
            if '_post_transfer_completion' in thread.name:
                thread.join(5)

    def running(self, transfer_id='t1', dest=None):
        """A transfer that is copying: a row, a queue slot, a run and its watcher."""
        dest = dest or self.dest
        self.coordinator.transfer_model.create({
            'transfer_id': transfer_id, 'media_type': 'tvshows', 'folder_name': SHOW,
            'season_name': 'Season 01', 'source_path': f'{REMOTE_TV}/{SHOW}/Season 01',
            'dest_path': dest, 'operation_type': 'folder', 'status': 'running'})
        self.assertEqual(self.queue.register_transfer(transfer_id, dest), (True, 'running'))
        attempt = self.service._begin_attempt(transfer_id)
        self.coordinator._watch(transfer_id)
        return attempt

    def end(self, attempt, outcome):
        attempt.outcome = outcome
        attempt.done.set()

    def held(self, transfer_id='t1'):
        return transfer_id in self.queue.running_transfers

    def status(self, transfer_id='t1'):
        return self.coordinator.transfer_model.get(transfer_id)['status']


class SlotFollowsTheCopyTests(WatcherCase):

    def test_a_paused_copy_keeps_its_slot_until_rsync_has_gone(self):
        attempt = self.running()
        with patch.object(transfer_service, 'STOP_WAIT_SECONDS', 0.05), \
                patch.object(transfer_coordinator, 'SETTLE_WAIT_SECONDS', 0.05):
            ok, message = self.coordinator.pause_transfer('t1')
        self.assertTrue(ok)
        self.assertEqual(self.status(), 'paused')
        # Paused on screen, still copying underneath: the folder and the slot
        # are not anyone else's yet, and the transfer server is still needed.
        self.assertTrue(self.held())
        self.assertTrue(self.queue.check_duplicate_destination(self.dest, 'someone-else')[0])
        self.assertTrue(self.coordinator._transfers_still_active())
        self.assertEqual(self.released, [])

        self.end(attempt, 'paused')
        self.assertTrue(attempt.settled.wait(5))
        self.assertFalse(self.held())
        self.assertFalse(self.queue.check_duplicate_destination(self.dest, 'someone-else')[0])
        self.assertEqual(len(self.released), 1)
        self.assertFalse(self.coordinator._transfers_still_active())

    def test_the_watcher_wakes_when_the_copy_ends_not_five_seconds_later(self):
        attempt = self.running()
        self.coordinator.transfer_model.update('t1', {'status': 'completed'})
        started = time.monotonic()
        self.end(attempt, 'completed')
        self.assertTrue(attempt.settled.wait(5))
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertFalse(self.held())

    def test_a_resume_is_refused_while_the_old_copy_is_still_stopping(self):
        attempt = self.running()
        with patch.object(transfer_service, 'STOP_WAIT_SECONDS', 0.05), \
                patch.object(transfer_coordinator, 'SETTLE_WAIT_SECONDS', 0.05):
            self.coordinator.pause_transfer('t1')
            launched = len(self.launched)
            ok, message = self.coordinator.resume_transfer('t1')
        self.assertFalse(ok)
        self.assertIn('still stopping', message)
        self.assertEqual(self.status(), 'paused')
        self.assertEqual(len(self.launched), launched)
        self.assertIs(self.service.current_attempt('t1'), attempt)

        # Once it has gone, the same resume starts a new run.
        self.end(attempt, 'paused')
        self.assertTrue(attempt.settled.wait(5))
        ok, message = self.coordinator.resume_transfer('t1')
        self.assertTrue(ok, message)
        self.assertEqual(len(self.launched), launched + 1)
        self.assertTrue(self.held())
        self.assertIsNot(self.service.current_attempt('t1'), attempt)

    def test_a_retry_is_refused_while_a_cancelled_copy_is_still_stopping(self):
        attempt = self.running()
        self.assertTrue(self.coordinator.cancel_transfer('t1'))
        self.assertEqual(self.status(), 'cancelled')
        # Cancelled on screen; the slot goes when rsync does, not before.
        self.assertTrue(self.held())
        with patch.object(transfer_coordinator, 'SETTLE_WAIT_SECONDS', 0.05):
            self.assertEqual(self.coordinator.requeue_transfer('t1'), (False, 'still_stopping'))
        self.end(attempt, 'cancelled')
        self.assertTrue(attempt.settled.wait(5))
        self.assertFalse(self.held())
        started, state = self.coordinator.requeue_transfer('t1')
        self.assertTrue(started, state)

    def test_cancelling_something_that_is_not_copying_frees_it_at_once(self):
        self.coordinator.transfer_model.create({
            'transfer_id': 'q1', 'media_type': 'tvshows', 'folder_name': SHOW,
            'source_path': f'{REMOTE_TV}/{SHOW}', 'dest_path': self.dest,
            'operation_type': 'folder', 'status': 'queued', 'queue_reason': 'slot'})
        self.queue.active_destinations[self.queue._normalize_path(self.dest)] = 'q1'
        self.assertTrue(self.coordinator.cancel_transfer('q1'))
        self.assertFalse(self.queue.check_duplicate_destination(self.dest, 'someone-else')[0])

    def test_a_run_that_ended_after_a_newer_one_began_releases_nothing(self):
        # Cannot happen while a resume waits for the old run; if it ever does,
        # the old run's watcher must not give away what the new run holds.
        old = self.running()
        new = self.service._begin_attempt('t1')
        self.end(old, 'failed')
        self.assertTrue(old.settled.wait(5))
        self.assertTrue(self.held())
        self.assertEqual(self.released, [])
        self.assertIs(self.service.current_attempt('t1'), new)

    def test_pause_all_with_several_copies_releases_each_as_it_stops(self):
        first = self.running('a', self.tv_dest('Show A (2020)', 'Season 01'))
        second = self.running('b', self.tv_dest('Show B (2020)', 'Season 01'))
        third = self.running('c', self.tv_dest('Show C (2020)', 'Season 01'))
        with patch.object(transfer_service, 'STOP_WAIT_SECONDS', 0.02), \
                patch.object(transfer_coordinator, 'SETTLE_WAIT_SECONDS', 0.02):
            for transfer_id in ('a', 'b', 'c'):
                self.assertTrue(self.coordinator.pause_transfer(transfer_id)[0])
        self.assertEqual([self.held(t) for t in ('a', 'b', 'c')], [True, True, True])

        # They stop out of order; each frees its own slot and nobody else's.
        self.end(second, 'paused')
        self.assertTrue(second.settled.wait(5))
        self.assertEqual([self.held(t) for t in ('a', 'b', 'c')], [True, False, True])
        self.assertTrue(self.coordinator._transfers_still_active())
        self.end(third, 'paused')
        self.end(first, 'paused')
        self.assertTrue(first.settled.wait(5) and third.settled.wait(5))
        self.assertEqual([self.held(t) for t in ('a', 'b', 'c')], [False, False, False])
        self.assertFalse(self.coordinator._transfers_still_active())
        self.assertEqual([self.status(t) for t in ('a', 'b', 'c')], ['paused'] * 3)

    def test_a_simulation_stages_inside_its_own_sandbox(self):
        self.coordinator.transfer_model.create({
            'transfer_id': 'sim_1', 'media_type': 'tvshows', 'folder_name': 'x',
            'source_path': '/x', 'dest_path': '/y', 'operation_type': 'folder',
            'status': 'pending', 'is_simulation': 1})
        staging = self.coordinator._staging_dir('sim_1')
        self.assertTrue(staging.startswith(simulation_root() + os.sep))
        self.assertFalse(staging.startswith(self.config.get('BACKUP_PATH')))
        # A real transfer still stages in Backups.
        self.assertTrue(self.coordinator._staging_dir('t-real').startswith(
            self.config.get('BACKUP_PATH')))


class RetryStraightAfterCancelTests(RealCoordinatorTestCase):
    """
    Found on the test instance: Retry pressed within a second of Cancel.

    The retry waits for the cancelled copy to be gone, and holds the sync
    engine's lock on the folder while it does. The cancelled copy's clean-up
    used to tell the engine before it said "gone", and telling the engine needs
    that lock: each waited on the other until the retry gave up after ten
    seconds. Had it not, the cancelled copy's "cancelled" would have been
    applied to the retry's sync, which by then is the transfer's newest.
    """

    def setUp(self):
        super().setUp()
        del self.coordinator._post_transfer_completion   # the real watcher
        self.service = self.coordinator.transfer_service
        # rsync runs until the test says it has ended, and is never signalled.
        for name in ('_monitor_transfer', '_signal_stop'):
            patcher = patch.object(TransferService, name, lambda *args, **kwargs: None)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.finish_watchers)

    def finish_watchers(self):
        for attempt in list(self.service._attempts.values()):
            attempt.outcome = attempt.outcome or 'cancelled'
            attempt.done.set()
        for thread in threading.enumerate():
            if '_post_transfer_completion' in thread.name:
                thread.join(5)

    def copying(self):
        dest = self.tv_dest(SHOW, 'Season 01')
        run = self.engine.submit(SyncRequest(
            kind=S.MANUAL, source='manual', media_type='tvshows',
            source_path=f"{REMOTE_TV}/{SHOW}/Season 01", dest_path=dest,
            folder_name=SHOW, season_name='Season 01', title='Example Show'))
        self.assertEqual(self.run_state(run.run_id), S.TRANSFERRING)
        transfer_id = self.engine.store.get(run.run_id)['transfer_id']
        return run.run_id, transfer_id, self.service.current_attempt(transfer_id)

    def test_the_retry_starts_as_soon_as_the_cancelled_copy_has_gone(self):
        first_run, transfer_id, first = self.copying()
        self.assertTrue(self.coordinator.cancel_transfer(transfer_id))
        self.assertTrue(first.alive)

        answer = {}
        retry = threading.Thread(
            target=lambda: answer.update(result=self.engine.restart_transfer(transfer_id)))
        retry.start()
        time.sleep(0.3)                   # the retry is now waiting for the old copy
        self.assertTrue(retry.is_alive())
        launched = len(self.launched)

        started = time.monotonic()
        first.outcome = 'cancelled'       # rsync exits
        first.done.set()
        retry.join(5)
        self.assertFalse(retry.is_alive(), 'the retry and the clean-up waited on each other')
        self.assertLess(time.monotonic() - started, 2.0)

        result = answer['result']
        self.assertTrue(result.ok, result.message)
        self.assertNotEqual(result.run_id, first_run)
        self.assertEqual(len(self.launched), launched + 1)
        second = self.service.current_attempt(transfer_id)
        self.assertIsNot(second, first)
        self.assertTrue(second.alive)

        # The cancelled copy reports in after the retry began. It closes its
        # own sync and leaves the retry's copying.
        for thread in threading.enumerate():
            if '_post_transfer_completion' in thread.name and thread.is_alive():
                thread.join(0.5)
        self.assertEqual(self.run_state(first_run), S.CANCELLED)
        self.assertEqual(self.run_state(result.run_id), S.TRANSFERRING)
        self.assertEqual(self.coordinator.transfer_model.get(transfer_id)['status'], 'running')
        self.assertIn(transfer_id, self.coordinator.queue_manager.running_transfers)

    def test_an_outcome_is_applied_to_the_sync_it_belongs_to(self):
        first_run, transfer_id, first = self.copying()
        self.coordinator.cancel_transfer(transfer_id)
        first.outcome = 'cancelled'
        first.done.set()
        self.assertTrue(first.settled.wait(5))
        retry = self.engine.restart_transfer(transfer_id)
        self.assertTrue(retry.ok, retry.message)
        self.assertEqual(self.run_state(retry.run_id), S.TRANSFERRING)

        # Named, a late report of the first copy cannot reach the second sync.
        self.engine.on_transfer_finished(transfer_id, 'cancelled', first_run)
        self.assertEqual(self.run_state(retry.run_id), S.TRANSFERRING)
        self.engine.on_transfer_finished(transfer_id, 'failed', 'run_that_never_was')
        self.assertEqual(self.run_state(retry.run_id), S.TRANSFERRING)
        # Its own ending still closes it.
        self.engine.on_transfer_finished(transfer_id, 'completed', retry.run_id)
        self.assertEqual(self.run_state(retry.run_id), S.COMPLETED)


class ExploreCommandTests(unittest.TestCase):

    def test_an_explore_copy_reserves_the_file_like_a_folder_sync(self):
        service = TransferService(FakeConfig(), MagicMock(), MagicMock(), None, None)
        route = transfer_service.TransferRoute(transfer_service.SSH,
                                               'someone@remote.example:/remote/tv/x/', ['-e', 'ssh'])
        with tempfile.NamedTemporaryFile('w', suffix='.txt') as listing:
            listing.write('Season 01/a.mkv\n')
            listing.flush()
            command = service.build_explore_rsync_command(
                '/remote/tv/x', '/library/tv/x', '/backups/.staging/t1', listing.name,
                'sync', route)
        self.assertIn('--preallocate', command)
        self.assertIn('--whole-file', command)


class AttemptTests(unittest.TestCase):

    def test_each_run_has_its_own_number(self):
        first, second = CopyAttempt('t1'), CopyAttempt('t1')
        self.assertGreater(second.number, first.number)
        self.assertTrue(first.alive and second.alive)


if __name__ == '__main__':
    unittest.main()
