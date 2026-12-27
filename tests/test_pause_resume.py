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
  * a half-copied file is never put in place unchecked: it is finished by a
    pass of its own that rsync verifies, before the transfer's ordinary
    command runs, and no other file is compared any differently for it;
  * the half-copied pieces survive a failed or cancelled copy, are never
    indexed as backups, and are removed when nobody comes back for them;
  * a failure says why, in rsync's words.
"""

import os
import shutil
import signal
import sqlite3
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
from services.transfer_service import (  # noqa: E402
    SSH, CopyAttempt, TransferRoute, TransferService)
from tests.test_test_mode_sync_paths import REMOTE_TV, RealCoordinatorTestCase  # noqa: E402
from services.sync_engine import stages as S  # noqa: E402
from services.sync_engine.engine import SyncRequest  # noqa: E402

SHOW = 'Example Show (2020)'
EPISODE = 'Example Show - S01E01 - Pilot.mkv'

# The real one: tests patch `subprocess.Popen` where the service looks it up.
REAL_POPEN = subprocess.Popen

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


def rsync_left_running(folder, transfer_id):
    """A process that is called rsync and names a transfer's tray, not ours to wait for."""
    program = os.path.join(folder, 'rsync')
    with open(program, 'w', encoding='utf-8') as handle:
        handle.write('#!/bin/sh\necho copying\nsleep 30\nexit 0\n')
    os.chmod(program, 0o755)
    process = subprocess.Popen([program, '--backup-dir', f'/tmp/staging/{transfer_id}'],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True, bufsize=1)
    process.stdout.readline()        # the program has been read; its file may go
    return process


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
        with tempfile.TemporaryDirectory() as folder:
            process = rsync_left_running(folder, 't1')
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


class AProcessIdFromBeforeARebootTests(ServiceCase):
    """The number in the row can belong to another program by now."""

    def left_running(self, transfer_id):
        with tempfile.TemporaryDirectory() as folder:
            process = rsync_left_running(folder, transfer_id)
        self.processes.append(process)
        return process

    def test_only_this_transfers_own_rsync_counts(self):
        ours, other = self.left_running('t1'), self.left_running('t2')
        stranger = sh('sleep 30 # t1')
        self.processes.append(stranger)
        self.assertTrue(self.service._is_process_running(ours.pid, 't1'))
        self.assertFalse(self.service._is_process_running(other.pid, 't1'))
        self.assertFalse(self.service._is_process_running(stranger.pid, 't1'))
        self.assertFalse(self.service._is_process_running(4_194_305, 't1'))

    def test_a_cancel_does_not_stop_a_stranger(self):
        stranger = sh('sleep 30')
        self.processes.append(stranger)
        self.model.update('t1', {'status': 'running', 'rsync_process_id': stranger.pid})
        self.assertTrue(self.service.cancel_transfer('t1'))
        self.assertIsNone(stranger.poll())
        self.assertEqual(self.model.row['status'], 'cancelled')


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

        # The first run was a plain copy. Each resume began with a pass that
        # continues the kept file and verifies it; the last one, which was not
        # paused, then ran the plain copy again for everything else.
        plain = self.commands[0]
        self.assertIn('--whole-file', plain)
        self.assertIn('--size-only', plain)
        self.assertNotIn('--copy-dest', plain)
        self.assertEqual(len(self.commands), 5, self.commands)
        for command in self.commands[1:4]:
            self.assertNotIn('--whole-file', command)
            self.assertNotIn('--size-only', command)
            self.assertIn('--no-whole-file', command)
            self.assertIn('--ignore-times', command)
            self.assertIn('--files-from', command)
            self.assertEqual(command[command.index('--copy-dest') + 1],
                             transfer_resume.resume_dir(self.staging))
        self.assertEqual(self.commands[4], plain)

        with open(os.path.join(self.source, EPISODE), 'rb') as a, \
                open(os.path.join(self.dest, EPISODE), 'rb') as b:
            self.assertEqual(a.read(), b.read())

        logs = self.model.row['logs']
        self.assertEqual(sum('Continuing 1 half-copied file' in line for line in logs), 3)
        self.assertEqual(sum('Half-copied files finished and checked' in line
                             for line in logs), 1)
        matched = [line for line in logs if line.startswith('Matched data:')]
        # The last resume pass reused what was here; the plain copy after it
        # had nothing left to send.
        self.assertEqual(len(matched), 2, matched)
        self.assertFalse(matched[0].startswith('Matched data: 0 '), matched)
        # rsync never had to throw its work away.
        self.assertFalse(any('failed verification' in line for line in logs))


@unittest.skipUnless(shutil.which('rsync'), 'rsync is not installed')
class AHalfCopiedFileIsNeverTheFinishedOneTests(unittest.TestCase):
    """
    The remote file changed between two attempts, and is now exactly as long
    as the piece that was kept. Given a basis folder and a comparison by size,
    rsync takes the piece for the finished file: it copies it into the library
    unchecked, names it nowhere and exits 0.

    So the half-copied files get a pass of their own, which rsync verifies,
    and the ordinary command never sees a basis folder. Real rsync, real
    bytes, and the service's own commands. Wherever it says "nobody watching",
    the command is run by itself: nothing of DragonCP reads its output, waits
    for it or tidies up after it.
    """

    KEPT = 1024 * 1024          # what the half-copied piece holds
    SECOND = 'Example Show - S01E02 - Second.mkv'
    THIRD = 'Example Show - S01E03 - Third.mkv'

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
        self.service, self.model = self.a_service()

    @staticmethod
    def a_service():
        model = FakeModel(status='pending', is_simulation=1, simulation_bwlimit=100000)
        return TransferService(FakeConfig(), MagicMock(), model, None, None), model

    def half_copied(self, data, name=EPISODE, staging=None):
        folder = transfer_resume.partial_dir(staging or self.staging)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name), 'wb') as handle:
            handle.write(data)

    def remote(self, data, name=EPISODE, when=None):
        path = os.path.join(self.source, name)
        with open(path, 'wb') as handle:
            handle.write(data)
        if when:
            os.utime(path, (when, when))

    def here(self, data, name, when=None):
        path = os.path.join(self.dest, name)
        with open(path, 'wb') as handle:
            handle.write(data)
        if when:
            os.utime(path, (when, when))

    def arrived(self, name=EPISODE):
        path = os.path.join(self.dest, name)
        if not os.path.exists(path):
            return None
        with open(path, 'rb') as handle:
            return handle.read()

    def planned(self, staging=None):
        """What the service starts for this transfer, and what it runs after:
        (first command, the rest or None). Nothing is run."""
        service, model = self.a_service()
        process = MagicMock()
        process.pid = 4242
        process.poll.return_value = None
        with patch('services.transfer_service.subprocess.Popen', return_value=process) as popen, \
                patch('services.transfer_service.threading.Thread'):
            self.assertTrue(service.start_rsync_process(
                't1', self.source, self.dest, 'folder', staging or self.staging))
        self.logged = list(model.row['logs'])
        return popen.call_args[0][0], service.current_attempt('t1').rest

    @staticmethod
    def alone(command):
        """Run one command with nobody watching it."""
        return subprocess.run(command, capture_output=True, text=True)

    @staticmethod
    def reused(result):
        """How many bytes rsync took from what was already here."""
        line = [line for line in result.stdout.splitlines()
                if line.startswith('Matched data:')][0]
        figure = line.split()[2].replace(',', '')
        scale = {'K': 1000, 'M': 1000 ** 2, 'G': 1000 ** 3}.get(figure[-1])
        return int(float(figure[:-1]) * scale) if scale else int(figure)

    def copy(self):
        """The whole transfer through the service, to its end."""
        self.model.update('t1', {'status': 'pending'})
        self.assertTrue(self.service.start_rsync_process(
            't1', self.source, self.dest, 'folder', self.staging))
        attempt = self.service.current_attempt('t1')
        self.assertTrue(attempt.done.wait(60), 'the copy did not end')
        return attempt

    def old_style(self, *flags):
        """A basis folder on a command that compares by size: what 2.4.5 ran first."""
        return ['rsync', '-av', '--backup', '--backup-dir', self.staging, '--update',
                '--partial', '--partial-dir', transfer_resume.partial_dir(self.staging),
                '--size-only', '--no-checksum', '--no-whole-file', '--copy-dest',
                transfer_resume.resume_dir(self.staging), '--stats', '--no-motd', *flags,
                self.source + '/', self.dest + '/']

    # ---- the hazard, so that what follows is not testing a guess -------------

    def test_rsync_given_a_basis_folder_and_size_only_installs_the_piece(self):
        self.half_copied(b'A' * self.KEPT)
        new = os.urandom(self.KEPT)
        self.remote(new)
        transfer_resume.adopt_partials(self.staging, [], self.dest)
        result = self.alone(self.old_style())
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self.arrived(), b'A' * self.KEPT)    # the wrong bytes, exit 0
        self.assertNotIn(EPISODE, result.stdout)              # and not a word about it
        # --ignore-times does not help while --size-only is there.
        os.unlink(os.path.join(self.dest, EPISODE))
        self.alone(self.old_style('--ignore-times'))
        self.assertEqual(self.arrived(), b'A' * self.KEPT)

    def test_such_a_command_is_refused_before_it_is_run(self):
        for command in (self.old_style(), self.old_style('--ignore-times'),
                        ['rsync', '-av', '--copy-dest', 'x', 'a/', 'b/'],
                        ['rsync', '-av', '--ignore-times', '--checksum', '--copy-dest=x', 'a/', 'b/'],
                        ['rsync', '-av', '--ignore-times', '--whole-file', '--copy-dest', 'x',
                         'a/', 'b/']):
            with self.assertRaises(transfer_resume.NotVerified, msg=command):
                transfer_resume.check_verified(command)
        # A command with no basis folder is none of its business.
        transfer_resume.check_verified(['rsync', '-av', '--size-only', '--whole-file', 'a/', 'b/'])

    # ---- the service's own command, with nobody watching ---------------------

    def test_the_right_bytes_are_in_place_when_rsync_exits(self):
        # The piece one byte longer than, as long as, and shorter than the new
        # remote file, and once with the same date as well as the same length.
        for extra, same_date in ((1, False), (0, False), (-1, False), (0, True)):
            with self.subTest(extra=extra, same_date=same_date):
                shutil.rmtree(self.staging, ignore_errors=True)
                shutil.rmtree(self.dest)
                os.makedirs(self.dest)
                self.half_copied(b'A' * (self.KEPT + extra))
                new = os.urandom(self.KEPT)
                self.remote(new)
                if same_date:
                    piece = os.path.join(transfer_resume.partial_dir(self.staging), EPISODE)
                    stamp = os.stat(piece).st_mtime_ns
                    os.utime(os.path.join(self.source, EPISODE), ns=(stamp, stamp))
                first, rest = self.planned()
                self.assertIsNotNone(rest)
                result = self.alone(first)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.arrived(), new)

    def test_dragoncp_gone_before_the_copy_ended_then_a_fresh_sync(self):
        # The reviewer's case: rsync finishes with DragonCP not there to see
        # it, the transfer is never retried, and a later sync of the folder,
        # with its own staging folder, is the next thing to look at the file.
        self.half_copied(b'A' * (self.KEPT + 1))
        new = os.urandom(self.KEPT)
        self.remote(new)
        first, _rest = self.planned()
        self.assertEqual(self.alone(first).returncode, 0)
        self.assertEqual(self.arrived(), new, 'right already, with nothing to undo')

        other_staging = os.path.join(self.root, 'staging', 't2')
        fresh, nothing_after = self.planned(other_staging)
        self.assertIsNone(nothing_after)
        self.assertNotIn('--copy-dest', fresh)
        self.assertEqual(self.alone(fresh).returncode, 0)
        self.assertEqual(self.arrived(), new)
        # And a size-only look finds nothing to do, this time rightly.
        look = self.alone(['rsync', '-ani', '--size-only', self.source + '/', self.dest + '/'])
        self.assertEqual([line for line in look.stdout.splitlines() if line.startswith('>f')], [])

    def test_the_pass_names_only_the_half_copied_files(self):
        self.half_copied(b'A' * self.KEPT)
        self.remote(os.urandom(self.KEPT))
        self.remote(os.urandom(5000), self.SECOND)
        first, rest = self.planned()
        with open(first[first.index('--files-from') + 1], encoding='utf-8') as handle:
            self.assertEqual(handle.read().splitlines(), [EPISODE])
        for flag in ('--ignore-times', '--no-whole-file', '--copy-dest', '--ignore-missing-args'):
            self.assertIn(flag, first)
        for flag in ('--size-only', '--whole-file'):
            self.assertNotIn(flag, first)
        # What follows is the transfer's ordinary command, as if nothing had
        # been half-copied.
        plain, plain_fallback = rest
        self.assertIsNone(plain_fallback)
        for flag in ('--size-only', '--whole-file', '--update'):
            self.assertIn(flag, plain)
        for flag in ('--copy-dest', '--ignore-times', '--files-from', '--no-whole-file'):
            self.assertNotIn(flag, plain)
        self.assertTrue(any('Continuing 1 half-copied file' in line for line in self.logged))

    def test_a_normal_resume_still_reuses_what_arrived(self):
        # The same remote file, 6 MB of its 8 MB already here: all 6 MB are
        # reused, 2 MB are fetched, and the result is verified.
        whole = os.urandom(8 * 1024 * 1024)
        self.remote(whole)
        self.half_copied(whole[:6 * 1024 * 1024])
        first, _rest = self.planned()
        result = self.alone(first)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.arrived(), whole)
        self.assertGreaterEqual(self.reused(result), 6 * 1024 * 1024 - 65536, result.stdout)

    def test_a_piece_that_was_already_the_whole_file_is_verified_too(self):
        whole = os.urandom(self.KEPT)
        self.remote(whole)
        self.half_copied(whole)
        first, _rest = self.planned()
        self.assertEqual(self.alone(first).returncode, 0)
        self.assertEqual(self.arrived(), whole)

    # ---- the whole transfer, through the service ------------------------------

    def test_the_transfer_completes_with_the_remote_files_bytes(self):
        self.half_copied(b'A' * (self.KEPT + 1))
        new = os.urandom(self.KEPT)
        self.remote(new)
        second = os.urandom(70000)
        self.remote(second, self.SECOND)
        attempt = self.copy()
        self.assertEqual(attempt.outcome, 'completed')
        self.assertEqual(self.model.row['status'], 'completed')
        self.assertEqual(self.arrived(), new)
        self.assertEqual(self.arrived(self.SECOND), second, 'the rest was copied after it')
        logs = self.model.row['logs']
        self.assertTrue(any('Continuing 1 half-copied file' in line for line in logs))
        self.assertTrue(any('Half-copied files finished and checked' in line for line in logs))
        self.assertFalse(any('failed verification' in line for line in logs))

    def test_no_other_file_in_the_folder_is_treated_any_differently(self):
        self.half_copied(b'A' * self.KEPT)
        new = os.urandom(self.KEPT)
        self.remote(new)
        # The same length here as on the remote server, other bytes, and the
        # remote one is newer: a folder sync has always left that alone.
        self.remote(b'R' * 5000, self.SECOND, when=1_700_000_000)
        self.here(b'L' * 5000, self.SECOND, when=1_600_000_000)
        # Edited here: shorter and newer. Kept, as --update always has.
        self.remote(b'R' * 5000, self.THIRD, when=1_600_000_000)
        self.here(b'E' * 4000, self.THIRD, when=1_700_000_000)

        # The same folder, synced by a transfer that had nothing half-copied.
        control = os.path.join(self.root, 'control')
        shutil.copytree(self.dest, control, copy_function=shutil.copy2)
        plain, nothing_after = self.planned(os.path.join(self.root, 'staging', 't2'))
        self.assertIsNone(nothing_after)
        plain[-1] = control + '/'
        self.assertEqual(self.alone(plain).returncode, 0)

        attempt = self.copy()
        self.assertEqual(attempt.outcome, 'completed')
        self.assertEqual(self.arrived(), new)
        self.assertEqual(self.arrived(self.SECOND), b'L' * 5000)
        self.assertEqual(self.arrived(self.THIRD), b'E' * 4000)
        for name in (self.SECOND, self.THIRD):
            ours, theirs = (os.stat(os.path.join(folder, name))
                            for folder in (self.dest, control))
            self.assertEqual((ours.st_size, ours.st_mtime), (theirs.st_size, theirs.st_mtime),
                             f"{name}: exactly what a sync with nothing half-copied leaves")
        displaced = [name for name in os.listdir(self.staging)
                     if name not in transfer_resume.FRAGMENT_DIRS]
        self.assertEqual(displaced, [], 'and nothing was set aside for Backups')

    def test_a_half_copied_file_the_remote_server_no_longer_has_is_passed_over(self):
        self.half_copied(b'A' * self.KEPT)
        second = os.urandom(70000)
        self.remote(second, self.SECOND)
        attempt = self.copy()
        self.assertEqual(attempt.outcome, 'completed', self.model.row['logs'][-12:])
        self.assertIsNone(self.arrived())
        self.assertEqual(self.arrived(self.SECOND), second)

    def test_when_the_pass_cannot_be_prepared_the_files_are_copied_whole(self):
        self.half_copied(b'A' * (self.KEPT + 1))
        new = os.urandom(self.KEPT)
        self.remote(new)
        with patch('services.transfer_resume.resume_command',
                   side_effect=transfer_resume.NotVerified('a basis folder with --size-only')):
            first, rest = self.planned()
        self.assertIsNone(rest)
        self.assertNotIn('--copy-dest', first)
        self.assertIn('--whole-file', first)
        self.assertTrue(any('copying them whole' in line for line in self.logged))
        self.assertEqual(self.alone(first).returncode, 0)
        self.assertEqual(self.arrived(), new)

    # ---- an Explore plan's command --------------------------------------------

    def explore(self, names):
        work = os.path.join(self.root, 'work')
        os.makedirs(work, exist_ok=True)
        files_from = os.path.join(work, 'files.txt')
        with open(files_from, 'w', encoding='utf-8') as handle:
            handle.write(''.join(f"{name}\n" for name in names))
        return self.service.build_explore_rsync_command(
            self.source, self.dest, self.staging, files_from, 'sync',
            TransferRoute(SSH, self.source + '/', []))

    def test_an_explore_plan_is_finished_the_same_way(self):
        # No --size-only there: rsync wants the same date as well as the same
        # length before it takes the piece for the file. Given both, it does.
        self.half_copied(b'A' * self.KEPT)
        new = os.urandom(self.KEPT)
        self.remote(new)
        self.remote(os.urandom(5000), self.SECOND)
        self.remote(os.urandom(5000), self.THIRD)        # not in the plan
        files = transfer_resume.adopt_partials(self.staging, [], self.dest)
        basis = os.path.join(transfer_resume.resume_dir(self.staging), EPISODE)
        stamp = os.stat(basis).st_mtime_ns
        os.utime(os.path.join(self.source, EPISODE), ns=(stamp, stamp))

        plan = self.explore([EPISODE, self.SECOND])
        first = transfer_resume.resume_command(plan, self.staging, files)
        self.assertEqual(first.count('--files-from'), 1)
        with open(first[first.index('--files-from') + 1], encoding='utf-8') as handle:
            self.assertEqual(handle.read().splitlines(), [EPISODE])
        self.assertEqual(self.alone(first).returncode, 0)
        self.assertEqual(self.arrived(), new)
        self.assertIsNone(self.arrived(self.SECOND), 'the plan itself runs after it')
        self.assertEqual(self.alone(plan).returncode, 0)
        self.assertIsNotNone(self.arrived(self.SECOND))
        self.assertIsNone(self.arrived(self.THIRD))

    def test_a_piece_the_plan_does_not_list_is_not_added_to_it(self):
        self.half_copied(b'A' * self.KEPT, self.THIRD)
        self.remote(os.urandom(self.KEPT), self.THIRD)
        files = transfer_resume.adopt_partials(self.staging, [], self.dest)
        self.assertIsNone(transfer_resume.resume_command(
            self.explore([EPISODE, self.SECOND]), self.staging, files))

    def test_the_fast_routes_list_entries_are_kept_as_they_are(self):
        # On the fast route a plan's list is read from the library root:
        # `folder/./name`. The starting point is filed under `name`.
        whole = os.urandom(8 * 1024 * 1024)
        season = os.path.join(self.source, 'Example Show', 'Season 01')
        os.makedirs(season)
        with open(os.path.join(season, EPISODE), 'wb') as handle:
            handle.write(whole)
        self.half_copied(whole[:6 * 1024 * 1024])
        files = transfer_resume.adopt_partials(self.staging, [], self.dest)
        listed = os.path.join(self.root, 'fast.txt')
        with open(listed, 'w', encoding='utf-8') as handle:
            handle.write(f"Example Show/Season 01/./{EPISODE}\n"
                         f"Example Show/Season 01/./{self.SECOND}\n")
        first = transfer_resume.resume_command(
            ['rsync', '-av', f'--files-from={listed}', '--whole-file', '--stats', '--no-motd',
             self.source + '/', self.dest + '/'], self.staging, files)
        with open(first[first.index('--files-from') + 1], encoding='utf-8') as handle:
            self.assertEqual(handle.read().splitlines(), [f"Example Show/Season 01/./{EPISODE}"])
        result = self.alone(first)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.arrived(), whole)
        self.assertGreaterEqual(self.reused(result), 6 * 1024 * 1024 - 65536, result.stdout)

    def test_a_folder_copy_on_the_fast_route_reads_its_list_from_the_root(self):
        # The folder's own command, given the library root to read from. The
        # same file lands in the same place, continued from the same piece.
        whole = os.urandom(8 * 1024 * 1024)
        season = os.path.join(self.source, 'Example Show', 'Season 01')
        os.makedirs(season)
        with open(os.path.join(season, EPISODE), 'wb') as handle:
            handle.write(whole)
        self.half_copied(whole[:6 * 1024 * 1024])
        files = transfer_resume.adopt_partials(self.staging, [], self.dest)
        first = transfer_resume.resume_command(
            ['rsync', '-av', '--size-only', '--whole-file', '--stats', '--no-motd',
             season + '/', self.dest + '/'],
            self.staging, files, root=(self.source + '/', 'Example Show/Season 01'))
        self.assertEqual(first[-2:], [self.source + '/', self.dest + '/'])
        with open(first[first.index('--files-from') + 1], encoding='utf-8') as handle:
            self.assertEqual(handle.read().splitlines(), [f"Example Show/Season 01/./{EPISODE}"])
        result = self.alone(first)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.arrived(), whole)
        self.assertEqual(os.listdir(self.dest), [EPISODE], 'no folder of the root came with it')
        self.assertGreaterEqual(self.reused(result), 6 * 1024 * 1024 - 65536, result.stdout)

    def test_a_copy_of_one_named_file_is_its_own_pass(self):
        self.half_copied(b'A' * self.KEPT)
        new = os.urandom(self.KEPT)
        self.remote(new)
        files = transfer_resume.adopt_partials(self.staging, [], self.dest)
        first = transfer_resume.resume_command(
            ['rsync', '-av', '--size-only', '--whole-file', '--no-motd',
             os.path.join(self.source, EPISODE), self.dest + '/'],
            self.staging, files, listed=False)
        self.assertNotIn('--files-from', first)
        self.assertNotIn('--size-only', first)
        self.assertEqual(self.alone(first).returncode, 0)
        self.assertEqual(self.arrived(), new)


class TheRestRunsOnlyAfterAGoodFirstPassTests(ServiceCase):
    """
    A run that continues half-copied files is two rsyncs. Exit 0 from the
    first is not the transfer completing, and the second starts only then.
    """

    REST = ['rsync', '-av', '--size-only', '--whole-file', 'a/', 'b/']
    REST_SSH = ['rsync', '-av', '--size-only', '--whole-file', '-e', 'ssh', 'a/', 'b/']

    def first_pass(self, script, rest=None, **attempt_fields):
        attempt = self.service._begin_attempt('t1')
        attempt.rest = rest or (self.REST, None)
        for name, value in attempt_fields.items():
            setattr(attempt, name, value)
        return attempt, sh(script)

    def watch(self, attempt, process, following=None, **popen):
        started = []
        # Made before Popen is patched: `sh` uses it.
        ready = sh(following) if following is not None else None
        if ready is not None:
            self.processes.append(ready)

        def start(command, **_kwargs):
            started.append(list(command))
            if ready is None:
                raise AssertionError('nothing may be started here')
            return ready

        with patch('services.transfer_service.subprocess.Popen',
                   **(popen or {'side_effect': start})):
            _attempt, thread = self.run_in_background(process, attempt)
            thread.join(15)
        self.assertFalse(thread.is_alive())
        return started

    def test_a_good_first_pass_is_followed_by_the_rest(self):
        attempt, process = self.first_pass('echo first; exit 0')
        started = self.watch(attempt, process, following='echo the rest; exit 0')
        self.assertEqual(started, [self.REST])
        self.assertEqual(attempt.outcome, 'completed')
        self.assertEqual(self.model.row['status'], 'completed')
        self.assertEqual([done['status'] for done in self.completions()], ['completed'])
        logs = self.model.row['logs']
        self.assertLess(logs.index('first'),
                        logs.index('Half-copied files finished and checked. Copying the rest.'))
        self.assertIn('the rest', logs)
        self.assertIsNone(attempt.rest)

    def test_a_failed_first_pass_fails_the_transfer_and_starts_nothing(self):
        attempt, process = self.first_pass('echo "rsync error: some files (code 23)"; exit 23')
        self.assertEqual(self.watch(attempt, process), [])
        self.assertEqual(attempt.outcome, 'failed')
        self.assertNotIn('completed', self.model.statuses())

    def test_the_rest_failing_fails_the_transfer(self):
        attempt, process = self.first_pass('exit 0')
        self.watch(attempt, process, following='exit 12')
        self.assertEqual(attempt.outcome, 'failed')
        self.assertIn('exit code: 12', self.model.row['progress'])
        self.assertNotIn('completed', self.model.statuses())

    def test_a_pause_during_the_first_pass_starts_nothing(self):
        attempt, process = self.first_pass('exit 0', stop='paused')
        self.assertEqual(self.watch(attempt, process), [])
        self.assertEqual(attempt.outcome, 'paused')
        self.assertNotIn('completed', self.model.statuses())

    def test_the_rest_that_cannot_be_started_is_not_a_success(self):
        attempt, process = self.first_pass('exit 0')
        self.watch(attempt, process, side_effect=OSError('no rsync'))
        self.assertEqual(attempt.outcome, 'failed')
        self.assertEqual(self.model.row['status'], 'failed')
        self.assertNotIn('completed', self.model.statuses())

    def test_a_transfer_no_longer_running_is_not_completed_by_its_first_pass(self):
        attempt, process = self.first_pass('sleep 0.3; exit 0')
        self.processes.append(process)
        with patch('services.transfer_service.subprocess.Popen') as popen:
            _attempt, thread = self.run_in_background(process, attempt)
            self.model.update('t1', {'status': 'queued'})     # something else took it
            thread.join(15)
        popen.assert_not_called()
        self.assertEqual(attempt.outcome, 'failed')
        self.assertIn('before copying the rest', attempt.message)
        self.assertNotIn('completed', self.model.statuses())

    def test_after_a_move_to_ssh_the_rest_runs_over_ssh_with_no_second_fallback(self):
        attempt, process = self.first_pass('exit 0', rest=(self.REST, self.REST_SSH),
                                           fell_back=True)
        started = self.watch(attempt, process, following='exit 0')
        self.assertEqual(started, [self.REST_SSH])
        self.assertIsNone(attempt.ssh_fallback)
        self.assertEqual(attempt.outcome, 'completed')

    def test_on_the_fast_route_the_rest_keeps_its_own_fallback(self):
        attempt, process = self.first_pass('exit 0', rest=(self.REST, self.REST_SSH))
        started = self.watch(attempt, process, following='exit 0')
        self.assertEqual(started, [self.REST])
        self.assertEqual(attempt.outcome, 'completed')

    def test_the_rest_is_never_given_a_basis_folder(self):
        attempt, process = self.first_pass(
            'exit 0', rest=(['rsync', '-av', '--size-only', '--copy-dest', 'x', 'a/', 'b/'], None))
        self.assertEqual(self.watch(attempt, process), [])
        self.assertEqual(attempt.outcome, 'failed')
        self.assertNotIn('completed', self.model.statuses())

    def test_a_copy_that_survived_a_restart_is_not_completed_on_one_exit(self):
        # After a restart rsync is not this process's child, and which of the
        # two passes it is cannot be told. Starting points still in staging
        # say the run had two.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        staging = os.path.join(tmp.name, 't1')
        os.makedirs(transfer_resume.resume_dir(staging))
        with open(os.path.join(transfer_resume.resume_dir(staging), EPISODE), 'wb') as handle:
            handle.write(b'x' * 1000)
        self.service.staging_dir_of = lambda transfer_id: staging
        process = sh('exit 0')
        self.processes.append(process)
        self.model.update('t1', {'status': 'running', 'rsync_process_id': process.pid})
        attempt = self.service._begin_attempt('t1')
        self.service._resume_transfer_monitoring('t1', attempt)
        self.assertEqual(attempt.outcome, 'failed')
        self.assertEqual(self.model.row['progress'], transfer_service.UNKNOWN_RESULT_MESSAGE)
        self.assertNotIn('completed', self.model.statuses())


SLEEPER = [sys.executable, '-c', 'import time; time.sleep(30)']


class FlakyModel(FakeModel):
    """A row whose write fails once, for the update that carries `progress`."""

    def __init__(self, **fields):
        super().__init__(**fields)
        self.fail_on = None          # the `progress` whose write fails
        self.answer = None           # an exception to raise, or False to return
        self.seen = None             # called with nothing at the failing write

    def update(self, transfer_id, fields):
        if self.fail_on is not None and fields.get('progress') == self.fail_on:
            self.fail_on = None
            if self.seen is not None:
                self.seen()
            if isinstance(self.answer, BaseException):
                raise self.answer
            return self.answer
        return super().update(transfer_id, fields)


class ACopyIsNotLetGoWhileItRunsTests(ServiceCase):
    """
    A copy that was started but could not be written onto its transfer is
    stopped, and the run ends only once it has gone. Otherwise the slot and
    the folder go to the next transfer under an rsync that is still writing.
    """

    LOCKED = 'database is locked'

    def setUp(self):
        super().setUp()
        self.model = FlakyModel()
        self.service.transfer_model = self.model
        self.started = []
        self.at_failure = {}

    def break_write(self, progress, answer):
        self.model.fail_on = progress
        self.model.answer = answer

        def seen():
            process = self.service.transfers.get('t1')
            self.at_failure.update(process=process,
                                   running=process is not None and process.poll() is None)
        self.model.seen = seen

    def popen(self, command, **kwargs):
        process = REAL_POPEN(SLEEPER, **kwargs)
        self.started.append(process)
        self.processes.append(process)
        return process

    def assert_gone_before_the_run_ended(self, attempt):
        self.assertTrue(self.at_failure.get('running'), 'the copy was running when the write failed')
        self.assertTrue(attempt.done.is_set())
        for process in self.started:
            self.assertIsNotNone(process.poll(), 'the copy outlived its run')
        self.assertNotIn('t1', self.service.transfers)
        self.assertFalse(self.service.copy_alive('t1'))

    # -- the second command of a resumed run ---------------------------------

    def the_rest_not_recorded(self, answer):
        self.break_write('Copying the rest', answer)
        attempt = self.service._begin_attempt('t1')
        attempt.rest = (['rsync', '-av', '--size-only', 'a/', 'b/'], None)
        first = sh('exit 0')
        ended = []
        # What the coordinator does: it frees the slot when the run has ended.
        with patch('services.transfer_service.subprocess.Popen', side_effect=self.popen):
            _attempt, thread = self.run_in_background(first, attempt)
            waiter = threading.Thread(
                target=lambda: (attempt.done.wait(20),
                                ended.append([p.poll() for p in self.started])),
                daemon=True)
            waiter.start()
            thread.join(20)
            waiter.join(20)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(self.started), 1)
        self.assertNotIn(None, ended[0], 'the slot was freed under a running copy')
        self.assert_gone_before_the_run_ended(attempt)
        self.assertEqual(attempt.outcome, 'failed')
        self.assertEqual(self.model.row['status'], 'failed')
        self.assertNotIn('completed', self.model.statuses())
        self.assertIn('stopped', self.model.row['progress'])
        return attempt

    def test_the_rest_whose_write_raises_is_stopped_before_the_run_ends(self):
        self.the_rest_not_recorded(sqlite3.OperationalError(self.LOCKED))
        self.assertIn(self.LOCKED, self.model.row['progress'])

    def test_the_rest_whose_write_changes_nothing_is_stopped_too(self):
        self.the_rest_not_recorded(False)

    def test_a_retry_after_it_does_not_overlap(self):
        attempt = self.the_rest_not_recorded(sqlite3.OperationalError(self.LOCKED))
        # The next run starts only now, and nothing of the last one is alive.
        self.assertTrue(self.service.wait_until_stopped('t1', 0))
        following = REAL_POPEN(SLEEPER, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True, bufsize=1)
        self.processes.append(following)
        newer = self.service._publish_run('t1', following, False)
        self.assertIsNot(newer, attempt)
        alive = [p for p in self.started + [following] if p.poll() is None]
        self.assertEqual(alive, [following])
        following.terminate()
        self.assertTrue(newer.done.wait(10))

    # -- the move to SSH ------------------------------------------------------

    def test_an_ssh_copy_that_cannot_be_recorded_is_stopped(self):
        self.break_write('Running again over SSH after the transfer server failed',
                         sqlite3.OperationalError(self.LOCKED))
        attempt = self.service._begin_attempt('t1')
        attempt.ssh_fallback = ['rsync', '-av', '-e', 'ssh', 'a/', 'b/']
        first = sh('echo "rsync error: error in socket IO (code 10)"; exit 10')
        with patch('services.transfer_service.subprocess.Popen', side_effect=self.popen):
            _attempt, thread = self.run_in_background(first, attempt)
            thread.join(20)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(self.started), 1)
        self.assert_gone_before_the_run_ended(attempt)
        self.assertEqual(attempt.outcome, 'failed')
        self.assertEqual(self.model.row['status'], 'failed')

    # -- the start of a run ---------------------------------------------------

    def start_not_recorded(self, answer):
        self.break_write('Transfer started...', answer)
        process = self.popen(SLEEPER, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             universal_newlines=True, bufsize=1)
        with self.assertRaises(transfer_service.CopyNotRecorded):
            self.service._publish_run('t1', process, False)
        # Back from the start: the caller frees the slot straight away.
        self.assertIsNotNone(process.poll(), 'the start failed with its copy running')
        attempt = self.service.current_attempt('t1')
        self.assert_gone_before_the_run_ended(attempt)
        self.assertEqual(attempt.outcome, 'failed')

    def test_a_start_whose_write_raises_leaves_no_copy(self):
        self.start_not_recorded(sqlite3.OperationalError(self.LOCKED))

    def test_a_start_whose_write_changes_nothing_leaves_no_copy(self):
        self.start_not_recorded(False)

    def test_a_database_that_stays_locked_still_ends_the_run_without_a_copy(self):
        # The write that says "failed" fails as well. The run is over all the
        # same, with its outcome on the attempt, and no rsync is left.
        self.break_write('Copying the rest', sqlite3.OperationalError(self.LOCKED))
        real_update = self.model.update

        def update(transfer_id, fields):
            if fields.get('status') == 'failed':
                raise sqlite3.OperationalError(self.LOCKED)
            return real_update(transfer_id, fields)

        self.model.update = update
        attempt = self.service._begin_attempt('t1')
        attempt.rest = (['rsync', '-av', '--size-only', 'a/', 'b/'], None)
        first = sh('exit 0')      # made before Popen is patched: `sh` uses it
        with patch('services.transfer_service.subprocess.Popen', side_effect=self.popen):
            _attempt, thread = self.run_in_background(first, attempt)
            thread.join(20)
        self.assertFalse(thread.is_alive())
        self.assert_gone_before_the_run_ended(attempt)
        self.assertEqual(attempt.outcome, 'failed')
        self.assertIn('could not be recorded', attempt.message)

    def test_saying_a_start_failed_never_raises(self):
        self.model.update = MagicMock(side_effect=sqlite3.OperationalError(self.LOCKED))
        self.service._say_start_failed('t1', RuntimeError('no'))
        self.model.update.assert_called_once()

    # -- while it copies ------------------------------------------------------

    def test_a_watch_that_breaks_mid_copy_stops_the_copy(self):
        process = slow_to_stop(linger=0.2)
        attempt = self.service._begin_attempt('t1')
        broke = []

        def add_log(transfer_id, line, stats=None, replace_last=False):
            if not broke and '10%' in line:
                broke.append(process.poll())
                raise sqlite3.OperationalError(self.LOCKED)
            return FakeModel.add_log(self.model, transfer_id, line, stats, replace_last)

        self.model.add_log = add_log
        _attempt, thread = self.run_in_background(process, attempt)
        thread.join(20)
        self.assertFalse(thread.is_alive())
        self.assertEqual(broke, [None], 'the copy was running when the watch broke')
        self.assertIsNotNone(process.poll())
        self.assertTrue(attempt.done.is_set())
        self.assertEqual(attempt.outcome, 'failed')
        self.assertIn('stopped', self.model.row['progress'])

    def test_a_copy_that_ignores_being_asked_is_killed(self):
        stubborn = REAL_POPEN(
            [sys.executable, '-c',
             'import signal, time\n'
             'signal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
             'print("ready", flush=True)\n'
             'time.sleep(30)'],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, bufsize=1)
        self.processes.append(stubborn)
        self.assertEqual(stubborn.stdout.readline().strip(), 'ready')
        with patch.object(transfer_service, 'STOP_TERM_SECONDS', 0.3):
            self.assertTrue(self.service._stop_and_reap(stubborn))
        self.assertEqual(stubborn.poll(), -signal.SIGKILL)

    def test_a_copy_that_has_ended_is_left_alone(self):
        ended = sh('exit 3')
        self.processes.append(ended)
        ended.wait()
        self.assertFalse(self.service._stop_and_reap(ended))
        self.assertFalse(self.service._stop_and_reap(None))
        self.assertEqual(ended.returncode, 3)


class AdoptPartialsTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.staging = os.path.join(tmp.name, 't1')
        os.makedirs(transfer_resume.partial_dir(self.staging))

    def partial(self, name, size):
        with open(os.path.join(transfer_resume.partial_dir(self.staging), name), 'wb') as handle:
            handle.write(b'x' * size)

    def test_a_half_copied_file_is_moved_as_it_is(self):
        self.partial(EPISODE, 1000)
        files = transfer_resume.adopt_partials(self.staging, ['sending incremental file list',
                                                              EPISODE])
        self.assertEqual([(f.relative_path, f.size) for f in files], [(EPISODE, 1000)])
        self.assertEqual(os.listdir(transfer_resume.partial_dir(self.staging)), [])
        with open(os.path.join(transfer_resume.resume_dir(self.staging), EPISODE), 'rb') as handle:
            self.assertEqual(handle.read(), b'x' * 1000)

    def test_an_empty_piece_is_not_kept(self):
        self.partial(EPISODE, 0)
        self.assertEqual(transfer_resume.adopt_partials(self.staging, []), [])
        self.assertEqual(os.listdir(transfer_resume.partial_dir(self.staging)), [])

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
        self.assertEqual(files[0].size, 1000)
        self.partial(EPISODE, 5000)  # and one that got further
        files = transfer_resume.adopt_partials(self.staging, [])
        self.assertEqual(files[0].size, 5000)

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

    def test_preparing_never_touches_the_destination(self):
        # Whatever is in the library and however it compares to a piece:
        # the same length, the same bytes, the same ending. Nothing here
        # removes or changes a library file.
        dest = os.path.join(os.path.dirname(self.staging), 'dest')
        os.makedirs(dest)
        with open(os.path.join(dest, EPISODE), 'wb') as handle:
            handle.write(b'x' * 1000)
        before = os.stat(os.path.join(dest, EPISODE))
        time.sleep(0.02)
        self.partial(EPISODE, 1000)
        for _again in range(2):
            transfer_resume.adopt_partials(self.staging, [], dest)
        after = os.stat(os.path.join(dest, EPISODE))
        self.assertEqual((before.st_ino, before.st_size, before.st_mtime_ns),
                         (after.st_ino, after.st_size, after.st_mtime_ns))

    def test_with_nothing_to_continue_there_is_no_pass(self):
        command = ['rsync', '-av', '--whole-file', '--preallocate', 'a/', 'b/']
        self.assertIsNone(transfer_resume.resume_command(command, self.staging, []))
        self.assertEqual(transfer_resume.adopt_partials(self.staging, []), [])

    def test_the_pass_is_the_command_with_the_basis_and_no_quick_check(self):
        self.partial(EPISODE, 1000)
        files = transfer_resume.adopt_partials(self.staging, [])
        original = ['rsync', '-av', '--size-only', '--whole-file', '--preallocate', 'a/', 'b/']
        command = transfer_resume.resume_command(list(original), self.staging, files)
        listed = command[command.index('--files-from') + 1]
        self.assertEqual(command, [
            'rsync', '--ignore-times', '--no-whole-file', '--copy-dest',
            transfer_resume.resume_dir(self.staging), '--files-from', listed,
            '--ignore-missing-args', '-av', '--preallocate', 'a/', 'b/'])
        self.assertEqual(os.path.dirname(listed),
                         os.path.join(self.staging, transfer_resume.LIST_DIR))
        self.assertEqual(original, ['rsync', '-av', '--size-only', '--whole-file',
                                    '--preallocate', 'a/', 'b/'], 'the caller keeps its own')

    def test_the_lists_are_cleared_by_the_next_attempt_and_are_not_pieces(self):
        self.partial(EPISODE, 1000)
        files = transfer_resume.adopt_partials(self.staging, [])
        transfer_resume.resume_command(['rsync', '-av', 'a/', 'b/'], self.staging, files)
        lists = os.path.join(self.staging, transfer_resume.LIST_DIR)
        self.assertEqual(len(os.listdir(lists)), 1)
        self.assertIn(transfer_resume.LIST_DIR, transfer_resume.FRAGMENT_DIRS)
        os.unlink(os.path.join(transfer_resume.resume_dir(self.staging), EPISODE))
        self.assertFalse(transfer_resume.has_fragments(self.staging),
                         'a list alone is nothing to come back for')
        transfer_resume.adopt_partials(self.staging, [])
        self.assertFalse(os.path.exists(lists))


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

        # Once it has gone, the same resume starts a new run. This one goes on
        # copying: the fixture's own watcher ends a run at once, and the slot
        # would be free again before it is looked at.
        self.end(attempt, 'paused')
        self.assertTrue(attempt.settled.wait(5))
        with patch.object(TransferService, '_monitor_transfer', lambda *_a, **_k: None):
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

    def test_a_paused_copys_files_go_back_before_the_folder_is_given_on(self):
        # The next copy for the folder starts the moment it is free, and would
        # find the old files being put back under it.
        attempt = self.running()
        self.coordinator.transfer_model.update('t1', {'status': 'paused'})
        self.end(attempt, 'paused')
        self.assertTrue(attempt.settled.wait(5))
        self.queue.active_destinations[self.queue._normalize_path(self.dest)] = 't1'
        taken = []
        with patch.object(self.coordinator, '_settle_backups', side_effect=lambda *_: taken.append(
                self.queue.check_duplicate_destination(self.dest, 'someone-else')[0])):
            self.assertTrue(self.coordinator.cancel_transfer('t1'))
        self.assertEqual(taken, [True])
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


class PiecesGoWithTheirRowsTests(RealCoordinatorTestCase):
    """Deleting a transfer's record takes its half-copied pieces along."""

    def setUp(self):
        super().setUp()
        self.model = self.coordinator.transfer_model
        patcher = patch.object(transfer_coordinator, 'test_mode_enabled', lambda: False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tray(self, transfer_id, row=True, displaced=False):
        if row:
            self.model.create({
                'transfer_id': transfer_id, 'media_type': 'tvshows', 'folder_name': SHOW,
                'source_path': f'{REMOTE_TV}/{SHOW}', 'dest_path': self.tv_dest(SHOW, 'Season 01'),
                'operation_type': 'folder', 'status': 'failed'})
        staging = self.coordinator.backups.layout.staging_dir(transfer_id)
        os.makedirs(os.path.join(staging, transfer_resume.PARTIAL_DIR))
        with open(os.path.join(staging, transfer_resume.PARTIAL_DIR, EPISODE), 'wb') as handle:
            handle.write(b'half')
        if displaced:
            with open(os.path.join(staging, EPISODE), 'wb') as handle:
                handle.write(b'the old version')
        return staging

    def test_only_the_deleted_rows_pieces_go(self):
        gone, kept, foreign = self.tray('gone'), self.tray('kept'), self.tray('foreign', row=False)
        with self.coordinator.pieces_go_with_their_rows():
            self.model.delete('gone')
        self.assertFalse(os.path.exists(gone))
        self.assertTrue(transfer_resume.has_fragments(kept))
        # No row here: it may be the other instance's copy.
        self.assertTrue(transfer_resume.has_fragments(foreign))

    def test_a_library_file_in_the_tray_stays(self):
        staging = self.tray('gone', displaced=True)
        with self.coordinator.pieces_go_with_their_rows():
            self.model.delete('gone')
        self.assertFalse(transfer_resume.has_fragments(staging))
        self.assertTrue(os.path.exists(os.path.join(staging, EPISODE)))

    def test_nothing_goes_in_test_mode(self):
        staging = self.tray('gone')
        with patch.object(transfer_coordinator, 'test_mode_enabled', lambda: True), \
                self.coordinator.pieces_go_with_their_rows():
            self.model.delete('gone')
        self.assertTrue(transfer_resume.has_fragments(staging))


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


class AFailedStartDoesNotBlockTheNextOneTests(RealCoordinatorTestCase):
    """
    A start that failed after rsync was running has no watcher, and the
    watcher is what says "tidied up after". Such a run is settled by the
    coordinator once it has freed the slot, or no Retry or Resume of that
    transfer would ever get past it.
    """

    LOCKED = 'database is locked'

    def setUp(self):
        super().setUp()
        self.service = self.coordinator.transfer_service
        self.queue = self.coordinator.queue_manager
        self.model = self.coordinator.transfer_model
        self.spawned = []
        real_update = self.model.update
        self.break_next_start = False

        def update(transfer_id, fields):
            if self.break_next_start and fields.get('progress') == 'Transfer started...':
                self.break_next_start = False
                answer = self.answer
                if isinstance(answer, BaseException):
                    raise answer
                return answer
            return real_update(transfer_id, fields)

        patcher = patch.object(self.model, 'update', side_effect=update)
        patcher.start()
        self.addCleanup(patcher.stop)

        # A copy that keeps running until it is stopped, so "gone" means something.
        def popen(args, **kwargs):
            self.launched.append(list(args))
            process = REAL_POPEN(SLEEPER, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 universal_newlines=True, bufsize=1)
            self.spawned.append(process)
            return process

        patcher = patch('services.transfer_service.subprocess.Popen', side_effect=popen)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.kill_all)

    def kill_all(self):
        for process in self.spawned:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()

    def submit(self):
        dest = self.tv_dest(SHOW, 'Season 01')
        run = self.engine.submit(SyncRequest(
            kind=S.MANUAL, source='manual', media_type='tvshows',
            source_path=f"{REMOTE_TV}/{SHOW}/Season 01", dest_path=dest,
            folder_name=SHOW, season_name='Season 01', title='Example Show'))
        return run.run_id, self.engine.store.get(run.run_id)['transfer_id']

    def assert_nothing_left(self, transfer_id):
        self.assertTrue(all(process.poll() is not None for process in self.spawned),
                        'a copy outlived its failed start')
        self.assertNotIn(transfer_id, self.queue.running_transfers)
        self.assertFalse(self.service.copy_alive(transfer_id))
        self.assertTrue(self.coordinator._previous_copy_gone(transfer_id, 0),
                        'the failed start still blocks the next one')

    def a_start_that_failed(self, answer):
        self.answer = answer
        self.break_next_start = True
        run_id, transfer_id = self.submit()
        self.assertEqual(self.model.get(transfer_id)['status'], 'failed')
        self.assertEqual(self.run_state(run_id), S.FAILED)
        self.assertEqual(len(self.spawned), 1)
        self.assert_nothing_left(transfer_id)
        return run_id, transfer_id

    def test_a_retry_gets_through_after_a_start_whose_write_raised(self):
        _run, transfer_id = self.a_start_that_failed(sqlite3.OperationalError(self.LOCKED))
        started = time.monotonic()
        retry = self.engine.restart_transfer(transfer_id)
        self.assertLess(time.monotonic() - started, 3.0, 'the retry waited for nothing')
        self.assertTrue(retry.ok, retry.message)
        self.assertEqual(self.run_state(retry.run_id), S.TRANSFERRING)
        self.assertEqual(self.model.get(transfer_id)['status'], 'running')
        self.assertIn(transfer_id, self.queue.running_transfers)
        self.assertEqual(len(self.spawned), 2)
        self.assertIsNotNone(self.spawned[0].poll())

    def test_a_retry_gets_through_after_a_start_whose_write_changed_nothing(self):
        _run, transfer_id = self.a_start_that_failed(False)
        retry = self.engine.restart_transfer(transfer_id)
        self.assertTrue(retry.ok, retry.message)
        self.assertEqual(self.model.get(transfer_id)['status'], 'running')

    def test_a_resume_that_failed_to_start_can_be_resumed_again(self):
        _run, transfer_id = self.submit()
        self.assertEqual(self.model.get(transfer_id)['status'], 'running')
        ok, message = self.coordinator.pause_transfer(transfer_id)
        self.assertTrue(ok, message)

        self.answer = sqlite3.OperationalError(self.LOCKED)
        self.break_next_start = True
        ok, message = self.coordinator.resume_transfer(transfer_id)
        self.assertFalse(ok, message)
        self.assertEqual(self.model.get(transfer_id)['status'], 'paused')
        self.assertEqual(len(self.spawned), 2)
        self.assert_nothing_left(transfer_id)

        ok, message = self.coordinator.resume_transfer(transfer_id)
        self.assertTrue(ok, message)
        self.assertEqual(self.model.get(transfer_id)['status'], 'running')
        self.assertIn(transfer_id, self.queue.running_transfers)
        self.assertEqual(len(self.spawned), 3)

    def test_a_start_from_the_queue_that_failed_can_be_retried(self):
        dest = self.tv_dest(SHOW, 'Season 01')
        self.model.create({
            'transfer_id': 'q1', 'media_type': 'tvshows', 'folder_name': SHOW,
            'season_name': 'Season 01', 'source_path': f'{REMOTE_TV}/{SHOW}/Season 01',
            'dest_path': dest, 'operation_type': 'folder', 'status': 'queued'})
        self.answer = sqlite3.OperationalError(self.LOCKED)
        self.break_next_start = True
        self.assertFalse(self.coordinator.start_queued_transfer('q1'))
        self.assertEqual(self.model.get('q1')['status'], 'failed')
        self.assert_nothing_left('q1')
        ok, message = self.coordinator.requeue_transfer('q1')
        self.assertTrue(ok, message)

    def test_a_run_that_is_watched_is_still_settled_only_by_its_watcher(self):
        # The gate is not loosened for a run that did start.
        _run, transfer_id = self.submit()
        attempt = self.service.current_attempt(transfer_id)
        self.assertIsNotNone(attempt)
        attempt.settled.clear()
        attempt.done.clear()
        self.assertFalse(self.service.settle_failed_start(transfer_id))
        self.assertFalse(self.coordinator._previous_copy_gone(transfer_id, 0))
        attempt.done.set()
        self.assertFalse(self.service.settle_failed_start(transfer_id))
        self.assertFalse(self.coordinator._previous_copy_gone(transfer_id, 0))


class TheWatcherThatCannotStartTests(ServiceCase):
    """rsync is running and its row is written, and then no thread can watch it."""

    def test_the_copy_is_stopped_and_the_start_fails(self):
        process = REAL_POPEN(SLEEPER, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             universal_newlines=True, bufsize=1)
        self.processes.append(process)
        thread = MagicMock()
        thread.start.side_effect = RuntimeError("can't start new thread")
        with patch('services.transfer_service.threading.Thread', return_value=thread):
            with self.assertRaises(RuntimeError):
                self.service._publish_run('t1', process, False)
        self.assertIsNotNone(process.poll(), 'the start failed with its copy running')
        attempt = self.service.current_attempt('t1')
        self.assertTrue(attempt.done.is_set())
        self.assertEqual(attempt.outcome, 'failed')
        self.assertNotIn('t1', self.service.transfers)
        self.assertFalse(self.service.copy_alive('t1'))
        # And the caller's clean-up lets the next start in.
        self.assertTrue(self.service.settle_failed_start('t1'))
        self.assertIsNone(self.service.current_attempt('t1'))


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
