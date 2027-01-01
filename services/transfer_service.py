#!/usr/bin/env python3
"""
DragonCP Transfer Service
Handles rsync process lifecycle: start, monitor, cancel, restart
"""

import itertools
import logging
import os
import subprocess
import threading
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Optional, List, Tuple
from env_flags import test_mode_enabled
from services.explore.identity import is_media_file
from services.remote_daemon.layout import split_daemon_source
from services.sync_engine.replacements import plan as plan_replacements
from services import edited_ledger, transfer_resume
import telemetry
from services import transfer_records
from services.transfer_records import for_copy
from telemetry import afresh, carry
from telemetry.meters import logged_in
from ssh import FAILED_AUTH, FAILED_HOST_KEY

logger = logging.getLogger(__name__)


# How a transfer reaches the remote host. Stored on the transfer so history,
# a restart and the interface can all say which one ran — a transfer that was
# slow because it fell back is a different fact from one that was simply slow,
# and without this they look identical afterwards.
DAEMON = 'daemon'
SSH = 'ssh'
# Started on the transfer server, failed there, and was run again over SSH. Kept
# apart from SSH so a broken fast route shows up in the history instead of
# looking like a transfer that never had a faster option.
SSH_FALLBACK = 'ssh_fallback'

# rsync exit codes that mean it was stopped from outside — a signal, the
# service shutting down — rather than that the route failed. Running the copy
# again over SSH would be acting against whoever stopped it.
_STOPPED_FROM_OUTSIDE = (19, 20)


# A line of rsync's --itemize-changes output for something it would bring
# over or create: a file, folder, link or device. Unchanged items start with
# ".", and "*deleting" is not a transfer.
_ITEM_ARRIVES = re.compile(r'^[<>ch][fdLDS][.+?cstpoguaxn]{9} ')
# What rsync prints for a file `--update` skips because the one here is newer.
_IS_NEWER = ' is newer'


def route_failed(return_code: int) -> bool:
    """Whether a run on the fast route ended in a way SSH might not."""
    return return_code > 0 and return_code not in _STOPPED_FROM_OUTSIDE


@dataclass
class TransferRoute:
    """
    One decision about how to reach the remote host, and what rsync needs to
    act on it.

    Everything that differs between the two routes is here and nowhere else:
    the source address, and the arguments that get it there. Every other flag
    on a transfer command is identical either way, which is the whole reason
    this change is small — the backups, the deletions, the progress output and
    the dry-run parser do not know or care which one was chosen.
    """
    kind: str
    source: str
    args: List[str] = field(default_factory=list)

    @property
    def is_daemon(self) -> bool:
        return self.kind == DAEMON

    @property
    def label(self) -> str:
        return 'transfer server' if self.is_daemon else 'SSH'


# How often a superseding progress line is allowed to reach the database. The
# UI is told about every one over the socket; this only bounds writes.
PROGRESS_WRITE_INTERVAL = 1.0

# How long an rsync that has to be stopped is given to go on its own before it
# is killed. It puts its half-copied file away first, which takes a moment.
STOP_TERM_SECONDS = 10.0
# After a kill, how often to say that it is still there.
STOP_KILL_SECONDS = 5.0


class CopyNotRecorded(RuntimeError):
    """
    rsync was started but could not be written onto its transfer.

    Its PID is how a pause, a cancel and a restart find it, so a copy that is
    not on the row cannot be kept: it is stopped, and the run fails.
    """


# Said when DragonCP restarted during a copy and could not read how it ended.
# Starts with the prefix the sync engine looks for (`UNKNOWN_RESULT_PREFIX`).
UNKNOWN_RESULT_MESSAGE = ('Result unknown: DragonCP restarted while this was copying and '
                          'could not read how rsync finished. Check the folder, then retry '
                          'or mark it done.')

# How many trailing lines ride along on a progress event.
SOCKET_LOG_TAIL = 100

# How long a pause waits for rsync to really stop before it answers. rsync
# normally goes within a second; the wait only bounds the request. A copy that
# is still stopping after it keeps its queue slot and its folder until it has.
STOP_WAIT_SECONDS = 15.0

# How long a new copy of a transfer waits for the one before it to be gone.
START_WAIT_SECONDS = 10.0

# Default speed ceiling for simulation transfers, in KB/s. A local copy would
# otherwise finish before the UI could show anything.
SIMULATION_BWLIMIT_KBPS = 4000


# rsync -h reports sizes in powers of 1000 (a bare -h, not -hh).
_SIZE_UNITS = {'': 1, 'K': 1000, 'M': 1000 ** 2, 'G': 1000 ** 3,
               'T': 1000 ** 4, 'P': 1000 ** 5}

# A progress line from rsync's --info=progress2 output, e.g.
#   "          2.70G  64%  142.31MB/s    0:00:11"
# Without --human-readable the byte count is comma grouped ("2,834,567,890"),
# and some rsync builds omit the ETA field, so both forms have to parse.
_PROGRESS_LINE_RE = re.compile(
    r'^\s*([\d,]+(?:\.\d+)?)\s*([KMGTPkmgtp]?)\s+(\d{1,3})%\s+'
    r'([\d,]+(?:\.\d+)?)\s*([KMGTPkmgtp]?)B/s'
    r'(?:\s+(\d+):(\d{2}):(\d{2}))?'
)

# The --stats summary line, which carries the exact total for the transfer set:
#   "total size is 4.21G  speedup is 1.00"
_TOTAL_SIZE_RE = re.compile(
    r'total size is\s+([\d,]+(?:\.\d+)?)\s*([KMGTPkmgtp]?)', re.IGNORECASE
)


def _rsync_reason(lines: List[str]) -> str:
    """
    The line in rsync's output that names why it failed, or ''.

    Prefers a cause ("file has vanished: …", "@ERROR: …") over rsync's closing
    "rsync error: … (code N)", which only restates the exit code.
    """
    causes = [line for line in lines
              if line.startswith(('@ERROR', 'rsync:', 'file has vanished'))
              or 'connection unexpectedly closed' in line]
    closing = [line for line in lines if line.startswith(('rsync error:', 'rsync warning:'))]
    found = (causes or closing or [''])[-1].strip()
    return found[:300]


#: What ssh says when it gives up on signing in. Whole lines: a copy's output
#: also names every file, and "Permission denied (13)" is a file rsync may not
#: read, which says nothing about the login.
_LOGIN_REFUSED = re.compile(r'^\S+@\S+: (Permission denied \([a-z,-]+\))\.?$|'
                            r'^Received disconnect from \S+ .*: (Too many authentication failures)$')
_HOST_KEY_REFUSED = re.compile(r'^(Host key verification failed)\.?$')


def login_failure(lines: List[str]) -> Optional[Tuple[str, str]]:
    """(kind, what ssh said) when rsync's output shows our login was refused."""
    for line in lines:
        for kind, pattern in ((FAILED_AUTH, _LOGIN_REFUSED), (FAILED_HOST_KEY, _HOST_KEY_REFUSED)):
            found = pattern.match(line.strip())
            if found:
                return kind, next(part for part in found.groups() if part)
    return None


def _to_bytes(number: str, unit: str) -> int:
    """Convert an rsync size token (e.g. "2.70", "G") to a byte count"""
    try:
        return int(float(number.replace(',', '')) * _SIZE_UNITS[unit.upper()])
    except (ValueError, KeyError):
        return 0


def parse_rsync_progress(line: str) -> Optional[Dict]:
    """
    Parse one rsync progress line into structured stats.

    Returns None for any line that is not a progress line (file names, the
    --stats block, warnings), so callers can pass every log line through.
    """
    match = _PROGRESS_LINE_RE.match(line)
    if not match:
        return None

    done_num, done_unit, percent, speed_num, speed_unit, hours, minutes, seconds = match.groups()

    stats = {
        'bytes_transferred': _to_bytes(done_num, done_unit),
        'progress_percent': max(0, min(100, int(percent))),
        'speed_bps': _to_bytes(speed_num, speed_unit),
    }

    if hours is not None:
        stats['eta_seconds'] = int(hours) * 3600 + int(minutes) * 60 + int(seconds)

    return stats


def parse_rsync_total_size(line: str) -> Optional[int]:
    """Extract the exact transfer-set size from the rsync --stats summary"""
    match = _TOTAL_SIZE_RE.search(line)
    if not match:
        return None
    total = _to_bytes(match.group(1), match.group(2))
    return total or None


def _known(stats: Dict) -> Dict:
    """Drop unknown figures so a write never clears a column it has no value for."""
    return {key: value for key, value in stats.items() if value is not None}


def build_progress_stats(transfer: Dict) -> Dict:
    """Pull the structured progress columns off a transfer row for API/socket use"""
    return {
        'progress_percent': transfer.get('progress_percent'),
        'bytes_transferred': transfer.get('bytes_transferred'),
        'total_bytes': transfer.get('total_bytes'),
        'speed_bps': transfer.get('speed_bps'),
        'eta_seconds': transfer.get('eta_seconds'),
    }


class CopyAttempt:
    """
    One run of rsync for a transfer, and everything that belongs to that run.

    A transfer is copied more than once whenever it is paused and resumed, or
    fails and is retried, and the runs overlap: stopping rsync is a request,
    and the old one can take a while to go while the next is already copying.
    Until 2.4.5 the facts about a run were kept by transfer id, so the two
    shared them. The old run's monitor found the new run's state, read its own
    deliberate stop as a failure and wrote `failed` onto a transfer that was
    copying; the completion watcher believed it, gave the queue slot away and
    stopped the transfer server under the live copy.

    Each run now has one of these. Its monitor writes only while the attempt is
    still the transfer's current one (`TransferService._owns`) and reads its
    stop request from here, and the watcher that tidies up afterwards waits for
    `done`, not for a status somebody else may have written.

      stop      None, or why this run was stopped on purpose: 'paused' or
                'cancelled'. rsync exits non-zero when it is signalled, and this
                is what tells that apart from a failure.
      outcome   how the run ended, set by its monitor.
      done      set when rsync has exited and its monitor has finished.
      settled   set when the completion watcher has finished tidying up after
                this run: the queue slot is released and what it displaced is
                filed. Nothing starts the next run before this.
    """

    _numbers = itertools.count(1)

    def __init__(self, transfer_id: str, is_simulation: bool = False):
        self.transfer_id = transfer_id
        self.number = next(self._numbers)
        self.is_simulation = is_simulation
        self.stop: Optional[str] = None
        self.outcome: Optional[str] = None
        self.message: str = ''
        self.ssh_fallback: Optional[List[str]] = None
        # Set while this run is finishing half-copied files, which is a pass of
        # its own (services/transfer_resume.py): the transfer's ordinary
        # command and its SSH fallback, to run once that pass has ended well.
        self.rest: Optional[Tuple[List[str], Optional[List[str]]]] = None
        # Whether this run has already moved from the fast route to SSH.
        self.fell_back = False
        # The rsync this run started last. A run has one at a time (the fast
        # route, then SSH; the half-copied files, then the rest), and it does
        # not end while that one is alive.
        self.process = None
        # A run whose start failed after rsync was running: it was stopped and
        # nothing watches it, so no watcher will ever mark it `settled`. The
        # coordinator does, once it has freed what the start had taken
        # (`settle_failed_start`).
        self.start_failed = False
        # For the record of how it ended (services/transfer_records.py).
        self.started_at = time.time()
        self.asked_at: Optional[str] = None
        self.route: Optional[str] = None
        self.passes: List[transfer_records.Pass] = []
        self.bytes_before_restart: Optional[int] = None
        self.exit_codes: List[int] = []
        self.found_running = False
        self.done = threading.Event()
        self.settled = threading.Event()

    @property
    def alive(self) -> bool:
        return not self.done.is_set()

    def __repr__(self) -> str:
        state = self.outcome or ('stopping' if self.stop else 'running')
        return f"<CopyAttempt {self.transfer_id}#{self.number} {state}>"


class TransferService:
    """Service for rsync process management and monitoring"""

    def __init__(self, config, db_manager, transfer_model, socketio=None, queue_manager=None,
                 remote_daemon=None):
        self.config = config
        self.db = db_manager
        self.transfer_model = transfer_model
        self.socketio = socketio
        self.queue_manager = queue_manager
        # The transfer server on the remote host, or None where there is none.
        # Optional so every existing construction of this service keeps working
        # and simply never takes the fast route.
        self.remote_daemon = remote_daemon
        #: The app's RemoteSession: whether a login is allowed now, and who is
        #: told when one is refused. None in tests.
        self.remote_logins = None
        self.transfers = {}  # Active transfer processes: {transfer_id: process}

        # The current run of rsync for each transfer: {transfer_id: CopyAttempt}.
        # A finished attempt stays here until the next one starts, so a resume
        # can tell whether the copy before it has really gone.
        self._attempts: Dict[str, CopyAttempt] = {}
        self._stops_lock = threading.Lock()

        # The SSH command to run if a transfer on the fast route fails, waiting
        # for the attempt that is about to start: {transfer_id: rsync command}.
        # The attempt takes it when it begins and uses it at most once, so a
        # transfer falls back once and an SSH failure is final.
        self._ssh_fallbacks = {}
        # The same, for what a run that first finishes half-copied files runs
        # afterwards: {transfer_id: (rsync command, its SSH fallback)}.
        self._rests = {}

        # Held while a cancel or pause finds a transfer's rsync and signals it,
        # and while a fallback swaps that rsync for the SSH one. Without it a
        # stop can read the old, finished rsync, signal nothing, and report
        # success while the new one keeps writing into a folder the queue has
        # already handed to the next transfer.
        self._process_lock = threading.RLock()

        # Told when a transfer falls back, so the coordinator can open an alert
        # and the sync engine can say how the copy is now running. Never
        # required: (transfer_id, rsync exit code, rsync's own reason).
        self.on_route_fallback = None
        # Set by the coordinator: where a transfer's staging folder is. Only
        # needed for a copy that was already running when DragonCP started.
        self.staging_dir_of = None

        # Locked-in total size per transfer, so the derived total does not
        # jitter as the reported percentage ticks up.
        self._total_estimates = {}

    # ---- attempts: one per run of rsync ------------------------------------

    def _begin_attempt(self, transfer_id: str, is_simulation: bool = False) -> CopyAttempt:
        """Start a new run for a transfer. It replaces the one before it."""
        attempt = CopyAttempt(transfer_id, is_simulation=is_simulation)
        with self._stops_lock:
            attempt.ssh_fallback = self._ssh_fallbacks.pop(transfer_id, None)
            attempt.rest = self._rests.pop(transfer_id, None)
            self._attempts[transfer_id] = attempt
        return attempt

    def current_attempt(self, transfer_id: str) -> Optional[CopyAttempt]:
        with self._stops_lock:
            return self._attempts.get(transfer_id)

    def _live_attempt(self, transfer_id: str) -> Optional[CopyAttempt]:
        """The run that is copying or still stopping, or None."""
        attempt = self.current_attempt(transfer_id)
        return attempt if attempt is not None and attempt.alive else None

    def _owns(self, attempt: CopyAttempt) -> bool:
        """Whether `attempt` is still its transfer's current run."""
        with self._stops_lock:
            return self._attempts.get(attempt.transfer_id) is attempt

    def _may_write(self, attempt: CopyAttempt) -> bool:
        """
        Whether a monitor may still write its run's output onto the transfer.

        Not once a newer run has started, and not once this one was asked to
        stop: the pause or cancel has already written what the transfer shows,
        and the last lines of an rsync that is being stopped are not news.
        """
        return attempt.stop is None and self._owns(attempt)

    def copy_alive(self, transfer_id: str) -> bool:
        """Whether an rsync for this transfer is copying or still stopping."""
        return self._live_attempt(transfer_id) is not None

    def live_copies(self, include_simulations: bool = False) -> List[str]:
        """Transfers whose rsync has not exited yet, whatever their row says."""
        with self._stops_lock:
            return [transfer_id for transfer_id, attempt in self._attempts.items()
                    if attempt.alive and (include_simulations or not attempt.is_simulation)]

    def settle(self, attempt: Optional[CopyAttempt]) -> None:
        """The watcher has finished with a run; the next one may start."""
        if attempt is None:
            return
        attempt.settled.set()
        # A finished, tidied-up attempt has nothing left to say.
        with self._stops_lock:
            if self._attempts.get(attempt.transfer_id) is attempt and not attempt.alive:
                del self._attempts[attempt.transfer_id]

    def settle_failed_start(self, transfer_id: str) -> bool:
        """
        Let the next run of a transfer in after a start that failed with rsync
        already running. True when there was such a run to settle.

        Called by whoever asked for the start, after it has freed the slot and
        the folder: that is the tidying-up a watcher does for a run that did
        start, and no watcher exists for this one. Only a run marked
        `start_failed` and already over is settled here. Any other run keeps
        waiting for its own watcher.
        """
        attempt = self.current_attempt(transfer_id)
        if attempt is None or not attempt.start_failed or attempt.alive:
            return False
        self.settle(attempt)
        return True

    def wait_until_stopped(self, transfer_id: str, timeout: float) -> bool:
        """Wait for this transfer's rsync to be gone. True when it is."""
        attempt = self.current_attempt(transfer_id)
        if attempt is None:
            return True
        return attempt.done.wait(timeout)

    def _record_copy(self, transfer_id: str, process, fields: Dict) -> None:
        """
        Write a just-started rsync onto its transfer.

        Raises `CopyNotRecorded` when the write fails or changes no row. rsync
        is asked to stop here, at once; whoever started it waits for it to go
        (`_stop_and_reap`) before the run ends, outside the stop lock.
        """
        try:
            written = self.transfer_model.update(transfer_id, fields)
            reason = 'the transfer is no longer in the database'
        except Exception as error:  # noqa: BLE001 - whatever it is, rsync is not recorded
            written, reason = False, str(error)
        if written is not False:
            return
        try:
            process.terminate()
        except Exception:  # noqa: BLE001 - `_stop_and_reap` follows
            pass
        raise CopyNotRecorded(
            f"the copy was started but could not be recorded ({reason}), so it was "
            f"stopped. Retry carries on.")

    def _stop_and_reap(self, process) -> bool:
        """
        Make sure an rsync this service started has gone. Returns only then.

        Asked first, so it puts its half-copied file away; killed when it has
        not gone in `STOP_TERM_SECONDS`; and waited for however long that
        takes, because the slot and the folder are handed on when this
        returns. True when there was a live rsync to stop. Never called under
        the stop lock.
        """
        if process is None:
            return False
        try:
            if process.poll() is not None:
                return False
        except Exception:  # noqa: BLE001 - not a process that can be asked
            return False
        logger.info(f"Stopping rsync (PID: {getattr(process, 'pid', '?')}) that its run can no "
              f"longer answer for")
        for ask, patience in ((process.terminate, STOP_TERM_SECONDS),
                              (process.kill, STOP_KILL_SECONDS)):
            try:
                ask()
            except Exception as error:  # noqa: BLE001 - gone already, or the wait says
                logger.warning(f"Could not signal rsync: {error}")
            try:
                process.wait(timeout=patience)
                return True
            except subprocess.TimeoutExpired:
                continue
        while True:
            logger.warning(f"rsync (PID: {getattr(process, 'pid', '?')}) is still there after a "
                  f"kill; its slot stays taken until it has gone")
            try:
                process.wait(timeout=60)
                return True
            except subprocess.TimeoutExpired:
                continue

    def _set_ssh_fallback(self, transfer_id: str, command: Optional[List[str]]):
        with self._stops_lock:
            if command:
                self._ssh_fallbacks[transfer_id] = command
            else:
                self._ssh_fallbacks.pop(transfer_id, None)

    def _set_rest(self, transfer_id: str,
                  rest: Optional[Tuple[List[str], Optional[List[str]]]]) -> None:
        with self._stops_lock:
            if rest:
                self._rests[transfer_id] = rest
            else:
                self._rests.pop(transfer_id, None)

    def _with_resume(self, transfer_id: str, command: List[str],
                     ssh_fallback: Optional[List[str]], staging: str,
                     resume_from: List[transfer_resume.ResumeFile], listed: bool = True,
                     root: Optional[Tuple[str, str]] = None
                     ) -> Tuple[List[str], Optional[List[str]],
                                Optional[Tuple[List[str], Optional[List[str]]]]]:
        """
        What a run starts with when it has half-copied files to continue.

        Returns (the command to start, its SSH fallback, what runs after it).
        With nothing to continue that is the transfer's own command and
        nothing after it. Otherwise the first command finishes the half-copied
        files and nothing else, verified (`transfer_resume.resume_command`),
        and the transfer's own command follows, untouched. `listed=False` is a
        copy of one named file: its resume pass is the whole copy. `root` is
        where a fast-route folder copy reads its file list from (see
        `resume_command`); the SSH fallback has no need of it.

        A resume pass that cannot be built is not a reason to fail: the
        transfer's own command runs alone and sends those files whole.
        """
        if not resume_from:
            return command, ssh_fallback, None
        try:
            first = transfer_resume.resume_command(
                command, staging, resume_from, listed, root)
            first_fallback = (transfer_resume.resume_command(
                ssh_fallback, staging, resume_from, listed) if ssh_fallback else None)
        except Exception as error:  # noqa: BLE001 - whole is slower, never wrong
            line = (f"Could not prepare the half-copied files for continuing ({error}); "
                    f"copying them whole.")
            logger.warning(f"{transfer_id}: {line}")
            try:
                self.transfer_model.add_log(transfer_id, f"⚠️ {line}")
            except Exception:  # noqa: BLE001 - a note, not the transfer
                pass
            return command, ssh_fallback, None
        if first is None:
            return command, ssh_fallback, None
        return first, first_fallback, ((command, ssh_fallback) if listed else None)

    def _emit_logs(self, transfer_id: str, tail: List[str], log_count: int, status: str):
        """
        Send a transfer's log tail to the clients watching that transfer.

        Skipped entirely when nobody is subscribed, which is the usual case -
        an operator has at most one row open. That check is the point of the
        exercise: an unwatched transfer costs a ~300 byte broadcast per tick
        instead of ~4.4 KB to every connected client.
        """
        if not self.socketio:
            return
        try:
            from websocket import has_log_subscribers, transfer_log_room
        except ImportError:
            return

        if not has_log_subscribers(transfer_id):
            return

        self.socketio.emit('transfer_logs', {
            'transfer_id': transfer_id,
            'logs': tail,
            'log_count': log_count,
            'status': status,
        }, to=transfer_log_room(transfer_id))

    def _progress_updates(self, transfer_id: str, line: str) -> Optional[Dict]:
        """
        Build the column updates for one rsync output line, or None if the line
        carries no progress information.
        """
        total = parse_rsync_total_size(line)
        if total:
            # The --stats summary is authoritative; replace the estimate.
            self._total_estimates[transfer_id] = total
            return {'total_bytes': total}

        stats = parse_rsync_progress(line)
        if not stats:
            return None

        estimated_total = self._estimate_total_bytes(transfer_id, stats)
        if estimated_total:
            stats['total_bytes'] = estimated_total

        return stats

    def _estimate_total_bytes(self, transfer_id: str, stats: Dict) -> Optional[int]:
        """
        Derive the transfer-set size from bytes-done and percent-done.

        Below 5% the derived value swings wildly (1% of granularity is a huge
        relative error), so hold off until the percentage is meaningful, then
        keep the first estimate stable for the rest of the run.
        """
        cached = self._total_estimates.get(transfer_id)
        if cached:
            return cached

        percent = stats.get('progress_percent') or 0
        done = stats.get('bytes_transferred') or 0

        if percent >= 5 and done > 0:
            total = int(done * 100 / percent)
            self._total_estimates[transfer_id] = total
            return total

        return None

    def _build_ssh_host_key_options(self) -> List[str]:
        """
        SECURITY (SEC-07): Build rsync's `ssh -o ...` host-key options from the
        configured policy, mirroring the paramiko path in ssh.py so both agree.

        - strict     -> StrictHostKeyChecking=yes + managed UserKnownHostsFile
        - accept-new -> StrictHostKeyChecking=accept-new + managed UserKnownHostsFile
                        (trust-on-first-use; a changed key is rejected)
        - no         -> StrictHostKeyChecking=no (legacy insecure)
        """
        # Imported here to avoid any import-order coupling at module load.
        from ssh import (
            normalize_host_key_policy,
            resolve_known_hosts_file,
            _ensure_known_hosts_file,
        )

        policy = normalize_host_key_policy(self.config.get("SSH_HOST_KEY_CHECKING"))
        if policy == "no":
            logger.warning("SSH host-key verification DISABLED for rsync (SSH_HOST_KEY_CHECKING=no) "
                  "- vulnerable to MITM")
            return ["-o", "StrictHostKeyChecking=no"]

        known_hosts = resolve_known_hosts_file(self.config.get("SSH_KNOWN_HOSTS_FILE"))
        # Ensure the managed known_hosts file (and its parent) exist so rsync's
        # ssh can read it (strict) and persist first-seen keys (accept-new). This
        # is the SAME file the paramiko browse path loads, keeping both consistent.
        if not _ensure_known_hosts_file(known_hosts):
            logger.warning(f"Could not prepare known_hosts file {known_hosts}; "
                  "rsync host-key verification may be unreliable")
        strict_val = "yes" if policy == "strict" else "accept-new"
        # NOTE: the path is embedded in rsync's single -e string (space-split by
        # rsync), so it must not contain spaces. The default app-dir path is safe.
        return ["-o", f"StrictHostKeyChecking={strict_val}",
                "-o", f"UserKnownHostsFile={known_hosts}"]


    def resolve_route(self, source_path: str, trailing_slash: bool = True,
                      allow_daemon: bool = True) -> 'TransferRoute':
        """
        Decide how one transfer reaches the remote host, and build its address.

        Asked once, at the moment rsync is about to run — not when a transfer is
        queued. A transfer can sit in the queue for hours, and the answer to "is
        the fast route available" is only worth having at the moment it is used.
        Every launch path goes through here, including a promotion from the
        queue and a restart, so none of them can quietly disagree.

        Falls back to SSH for every reason the fast route is not available, and
        the fallback is silent by design: the panel explains why the fast route
        is unavailable, and a transfer's job is to run.

        `allow_daemon=False` is for a simulation, which copies fixture files on
        this machine and never touches the remote host at all.
        """
        if allow_daemon and self.remote_daemon is not None:
            try:
                planned = self.remote_daemon.route_for(source_path, trailing_slash)
            except Exception as error:  # noqa: BLE001 - never block a transfer
                logger.warning(f"Could not check the transfer server, using SSH: {error}")
                planned = None
            if planned is not None:
                source, args = planned
                logger.info(f"Using the transfer server for {source_path}")
                return TransferRoute(DAEMON, source, args)

        return self._ssh_route(source_path, trailing_slash)

    def _ssh_route(self, source_path: str, trailing_slash: bool = True) -> 'TransferRoute':
        """The SSH route, asked for directly: the fallback when the fast one fails."""
        return TransferRoute(SSH, self._ssh_source(source_path, trailing_slash),
                             self._ssh_args())

    def logins_on_hold(self) -> str:
        """Why rsync may not log in to the remote server now, or ''."""
        return self.remote_logins.logins_on_hold() if self.remote_logins is not None else ''

    def _note_login(self, return_code: int, lines: List[str], started: float,
                    what: str = 'copy', copied: bool = False) -> None:
        """rsync ended: when its login was refused, stop all logins.

        `what` is the work that logged in over SSH, '' for the fast route.
        """
        refused = login_failure(lines) if return_code != 0 else None
        if what:
            logged_in(what, transfer_records.login_answer(
                return_code, lines, bool(refused), copied))
        if refused and self.remote_logins is not None:
            self.remote_logins.login_refused(*refused, started, by_sync=True)

    def _route_for_copy(self, source_path: str, trailing_slash: bool = True) -> 'TransferRoute':
        """The route of a copy that starts now. Raises when it would need a refused login.

        The sync looked before it came here, so this is the login that starts
        the transfer server having been refused a moment ago.
        """
        route = self.resolve_route(source_path, trailing_slash=trailing_slash)
        held = '' if route.is_daemon else self.logins_on_hold()
        if held:
            raise RuntimeError(held)
        return route

    def _daemon_still_needed(self) -> bool:
        """Whether a real transfer is using the server right now."""
        coordinator = getattr(self.queue_manager, 'coordinator', None)
        checker = getattr(coordinator, '_transfers_still_active', None)
        if callable(checker):
            return bool(checker())
        try:
            active = self.transfer_model.get_all(
                statuses=['running', 'queued', 'pending'], include_logs=False)
        except Exception:  # noqa: BLE001 - unsure means leave it running
            return True
        return any(not row.get('is_simulation') for row in active)

    def _ssh_args(self) -> List[str]:
        """The `-e ssh ...` argument pair the SSH route needs."""
        ssh_key_path = self._resolved_key_path()
        # SECURITY (SEC-07): host-key verification per configured policy
        options = self._build_ssh_host_key_options() + ["-o", "Compression=no"]
        if ssh_key_path:
            options.extend(["-i", ssh_key_path])
        return ["-e", f"ssh {' '.join(options)}"]

    def _ssh_source(self, source_path: str, trailing_slash: bool) -> str:
        user = self.config.get("REMOTE_USER")
        host = self.config.get("REMOTE_IP")
        suffix = '/' if trailing_slash and not source_path.endswith('/') else ''
        return f"{user}@{host}:{source_path}{suffix}"

    def _record_route(self, transfer_id: str, route: Optional['TransferRoute']) -> None:
        """
        Write down which route a transfer took.

        Without this, a transfer that fell back to SSH and one that never had a
        faster option look identical afterwards — both simply slow. This is what
        lets the interface say which one happened, and it is why the column is
        written at launch rather than derived later: the answer depends on
        conditions at that moment and cannot be reconstructed.
        """
        try:
            self.transfer_model.update(
                transfer_id, {'transport': route.kind if route else None})
        except Exception as error:  # noqa: BLE001 - bookkeeping, not the transfer
            logger.warning(f"Could not record the route for {transfer_id}: {error}")

    def _resolved_key_path(self) -> str:
        """The configured SSH key as an absolute path, or '' when there is none."""
        ssh_key_path = self.config.get("SSH_KEY_PATH", "")
        if not ssh_key_path:
            return ""
        if not os.path.isabs(ssh_key_path):
            script_dir = os.path.dirname(os.path.abspath(__file__))
            ssh_key_path = os.path.join(os.path.dirname(script_dir), ssh_key_path)
        return ssh_key_path if os.path.exists(ssh_key_path) else ""

    def _dry_run_with_fallback(self, label: str, build, route: 'TransferRoute',
                               source_path: str, ok_codes: Tuple[int, ...], **run_kwargs):
        """
        Run a dry run, and run it once more over SSH if the fast route could
        not finish it.

        `build(route)` returns the command for a route. A safety check that
        fails because the transfer server is down or broken would otherwise
        refuse the sync outright — worse than the slow route it exists to beat.
        A timeout on SSH still raises, exactly as before.

        While logins are on hold nothing is run over SSH: the answer is a dry
        run that failed, with the reason.
        """
        def over_ssh(command):
            held = self.logins_on_hold()
            if held:
                together = run_kwargs.get('stderr') is subprocess.STDOUT
                return subprocess.CompletedProcess(command, 255, held if together else '', held)
            started = time.time()
            answer = subprocess.run(command, **run_kwargs)
            said = f"{answer.stderr or ''}\n{answer.stdout or ''}" if answer.returncode else ''
            self._note_login(answer.returncode, said.splitlines(), started, 'dry run')
            return answer

        began = time.time()

        def say(outcome: str, reason: Optional[str], code: Optional[int], fell_back: bool) -> None:
            telemetry.event(
                logger, 'copy.dry_run', f'{label}: {outcome}', outcome, reason=reason,
                level=logging.WARNING if outcome == telemetry.FAILED else None,
                facts={'route': 'ssh' if fell_back else route.kind, 'fell_back_to_ssh': fell_back,
                       'exit_code': code, 'took_ms': round(1000 * (time.time() - began))})

        command = build(route)
        fell_back = False
        logger.info(f"{label}: {' '.join(command)}")
        try:
            result = subprocess.run(command, **run_kwargs) if route.is_daemon \
                else over_ssh(command)
        except subprocess.TimeoutExpired:
            if not route.is_daemon:
                say(telemetry.FAILED, 'No answer in time', None, False)
                raise
            result = None

        if route.is_daemon and (result is None or (
                result.returncode not in ok_codes and route_failed(result.returncode))):
            why = 'it did not answer in time' if result is None \
                else f"rsync exit {result.returncode}"
            logger.warning(f"The dry run failed on the transfer server ({why}); "
                  f"running it again over SSH")
            fell_back = True
            command = build(self._ssh_route(source_path, trailing_slash=True))
            logger.info(f"{label} (SSH): {' '.join(command)}")
            try:
                result = over_ssh(command)
            except subprocess.TimeoutExpired:
                say(telemetry.FAILED, 'No answer in time', None, True)
                raise
        good = result.returncode in ok_codes
        say(telemetry.OK if good else telemetry.FAILED,
            None if good else _rsync_reason(
                f"{result.stderr or ''}\n{result.stdout or ''}".splitlines()[-40:])
            or f'rsync exit {result.returncode}', result.returncode, fell_back)
        return result

    def perform_dry_run_rsync(self, source_path: str, dest_path: str,
                              media_type: Optional[str] = None) -> Dict:
        """
        Ask rsync what a folder sync would change, and plan what it replaces.

        The dry run keeps `--delete` so rsync lists every file that is here and
        not on the remote server; the real copy runs without it. Each of those
        files is then sorted (`services/sync_engine/replacements.py`):

        - replaced: a new file for the same episode or film is arriving. It is
          moved to Backups after the copy, once its replacement is here.
        - kept: nothing arrives for it, so it stays where it is.

        Returns the counts and lists of both, the files to copy, how many
        media files each side holds, the plan itself (`replace_plan`) and the
        verdict. `deleted_count` / `deleted_files` are the replaced files,
        under the names older stored results and clients read.

        The verdict no longer counts files: a sync that removes nothing but
        what it replaces cannot empty a folder. It is unsafe only when the dry
        run itself did not finish.
        """
        try:
            logger.info("Starting dry-run validation")
            logger.debug(f"Source: {source_path}")
            logger.debug(f"Dest: {dest_path}")
            
            if not self.config.get("REMOTE_USER") or not self.config.get("REMOTE_IP"):
                return {
                    'safe_to_sync': False,
                    'reason': 'SSH credentials not configured',
                    'deleted_count': 0,
                    'incoming_count': 0,
                    'server_file_count': 0,
                    'local_file_count': 0,
                    'deleted_files': [],
                    'incoming_files': []
                }

            # A dry run moves no media, so which route it takes changes nothing
            # about safety — but it must take the SAME one the real transfer
            # will, or it is rehearsing a different command. IMPORTANT: trailing
            # slash on the source, so this compares folder CONTENTS and the
            # itemised output lines up with what the transfer would do.
            route = self.resolve_route(source_path, trailing_slash=True)

            def build(chosen: 'TransferRoute') -> List[str]:
                # Note: Using -avv (double verbose) to get ALL files in itemize-changes output,
                # including unchanged files (.f notation), not just transferred files (>f notation)
                return [
                    "rsync", "-avv",
                    "--dry-run",
                    "--stats",
                    "--itemize-changes",
                    "--delete",
                    "--exclude", ".*",
                    "--exclude", "*.tmp",
                    "--exclude", "*.log",
                    "--size-only",
                    "--no-perms",
                    "--no-owner",
                    "--no-group",
                    *chosen.args,
                    chosen.source, f"{dest_path}/",
                ]

            # 24 is files vanishing mid-scan, which the verdict below accepts.
            result = self._dry_run_with_fallback(
                '🔄 Executing dry-run', build, route, source_path, ok_codes=(0, 24),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=300  # 5 minute timeout
            )

            # Parse output with destination path for local file counting
            validation_result = self._parse_dry_run_output(
                result.stdout, result.stderr, dest_path,
                media_type=media_type or self._library_of(dest_path))
            validation_result['rsync_exit_code'] = result.returncode

            # rsync's own verdict comes first. A dry run that could not finish —
            # the remote server unreachable, the folder missing — lists nothing,
            # and nothing listed would otherwise read as "nothing to change".
            # 24 is files vanishing mid-scan (Sonarr moving an import), which is
            # still a complete answer.
            if result.returncode not in (0, 24):
                # The first line that names a cause: "ssh: Could not resolve
                # hostname …", "rsync: change_dir … No such file or directory".
                # rsync's closing "rsync error: … (code N)" line only restates
                # the exit code, and ssh's host-key notices are not the problem.
                lines = [line.strip() for line in (result.stderr or '').splitlines()
                         if line.strip()]
                causes = [line for line in lines
                          if not line.startswith(('rsync error:', 'Warning:'))]
                why = (causes or lines or ['rsync gave no error output'])[0]
                validation_result['safe_to_sync'] = False
                validation_result['reason'] = (
                    f"The dry run did not finish (rsync exit {result.returncode}): {why}")
                # A plan from half an answer is not a plan.
                validation_result['replace_plan'] = None
                return validation_result

            # An edited file is listed as arriving because its size differs.
            # Whether the copy keeps it depends on which side is newer, and
            # only rsync knows the remote file's time: it is asked.
            if validation_result.get('edited_files'):
                kept, overwritten, sure = self._sort_edited(
                    build, route, source_path, validation_result['edited_files'])
                validation_result.update(
                    edited_files=kept, edited_count=len(kept),
                    edited_replaced_files=overwritten,
                    edited_replaced_count=len(overwritten),
                    edited_replaced_sure=sure)

            # Until 2.4.2 the sync was also stopped when it would delete more
            # than it brought in, or when the remote server held fewer files
            # than this disk. Both guarded the mirror: the real copy ran with
            # --delete. It no longer does, the remote server being cleaned up
            # is the normal case, and the only files that leave the folder are
            # the ones the plan pairs with a replacement.
            validation_result['safe_to_sync'] = True
            validation_result['reason'] = "All safety checks passed"

            logger.debug(f"Server files: {validation_result['server_file_count']}")
            logger.debug(f"Local files: {validation_result['local_file_count']}")
            logger.debug(f"Incoming: {validation_result['incoming_count']}")
            logger.debug(f"Replaced (old versions to Backups): {validation_result['replaced_count']}")
            logger.debug(f"Only here, kept: {validation_result['kept_count']}")

            return validation_result
            
        except subprocess.TimeoutExpired:
            return {
                'safe_to_sync': False,
                'reason': 'Dry-run operation timed out',
                'deleted_count': 0,
                'incoming_count': 0,
                'server_file_count': 0,
                'local_file_count': 0,
                'deleted_files': [],
                'incoming_files': []
            }
        except Exception as e:
            logger.exception(f"Error during dry-run: {e}")
            return {
                'safe_to_sync': False,
                'reason': f'Dry-run execution error: {str(e)}',
                'deleted_count': 0,
                'incoming_count': 0,
                'server_file_count': 0,
                'local_file_count': 0,
                'deleted_files': [],
                'incoming_files': []
            }
        finally:
            # This dry run may have started the transfer server, and it owns no
            # completion watcher to stop it again. Released on every path out,
            # including the timeout and error returns above — a check that fails
            # is exactly when nothing follows to clean up after it.
            self._release_short_lived_route()

    def _sort_edited(self, build, route: 'TransferRoute', source_path: str,
                     edited: List[str]) -> Tuple[List[str], List[str], bool]:
        """
        Which files edited here the copy keeps, and which it writes over.

        The safety dry run compares sizes only, so it lists every edited file
        as arriving. The real copy also runs with `--update`: it leaves a file
        alone when the copy here is newer than the remote one, which is the
        usual case for an edit. But when the remote file is the newer one (the
        same name, downloaded again after the edit), the copy writes over the
        edited file. The time of the remote file is rsync's to know, so the
        same dry run is run once more with `--update`: what it still lists is
        what the copy will write over.

        "Kept" is only what rsync says outright. For a file it skips because
        the one here is newer it prints `<name> is newer` (the dry run is
        `-avv`), and only a file with that line is reported as kept. A file
        that is merely absent from the listing is not: the remote file may
        have been missing for that moment (rsync exit 24, or gone between the
        two listings) and be back, and newer, when the copy runs. A sync
        closes without a copy on the strength of "kept", and a viewer of that
        file is not asked about, so it has to be rsync's word.

        Only asked when the first dry run listed an edited file. Returns
        (kept, written over, sure). Every file rsync did not place is reported
        as written over and `sure` is False: a warning that turns out to be
        unneeded, never a promise that is not kept. That is all of them when
        the listing did not finish cleanly, exit 24 included.
        """
        def with_update(chosen: 'TransferRoute') -> List[str]:
            command = build(chosen)
            return command[:2] + ['--update'] + command[2:]

        try:
            result = self._dry_run_with_fallback(
                'Asking which edited files the copy would write over',
                with_update, route, source_path, ok_codes=(0, 24),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                universal_newlines=True, timeout=300)
        except Exception as error:  # noqa: BLE001 - the first dry run stands
            logger.warning(f"Could not ask which edited files the copy keeps: {error}")
            return [], list(edited), False
        # 24 is accepted by the first dry run, which only has to plan. Here a
        # file missing from the listing would read as "kept".
        if result is None or result.returncode != 0:
            logger.warning("Could not ask which edited files the copy keeps: rsync did not "
                  "finish cleanly")
            return [], list(edited), False

        arriving, newer_here = set(), set()
        for line in (result.stdout or '').split('\n'):
            line = line.strip()
            if len(line) > 11 and line[0] == '>' and line[1] == 'f':
                arriving.add(line[11:].strip())
            elif line.endswith(_IS_NEWER):
                newer_here.add(line[:-len(_IS_NEWER)])
        kept = [name for name in edited if name in newer_here and name not in arriving]
        # Arriving, or not placed at all: neither is promised as kept.
        overwritten = [name for name in edited if name not in kept]
        sure = all(name in arriving for name in overwritten)
        if not sure:
            logger.warning("rsync did not say what the copy does with "
                  f"{sum(1 for name in overwritten if name not in arriving)} edited file(s)")
        return kept, overwritten, sure

    def _release_short_lived_route(self) -> None:
        """Let the transfer server go after a job that owns no watcher."""
        if self.remote_daemon is None:
            return
        try:
            self.remote_daemon.release(self._daemon_still_needed)
        except Exception as error:  # noqa: BLE001 - housekeeping only
            logger.warning(f"Could not release the transfer server: {error}")

    def _count_local_media_files(self, dest_path: str) -> int:
        """Count media files in the local destination directory"""
        # Check if destination exists
        if not os.path.exists(dest_path):
            return 0
        
        count = 0
        try:
            for root, dirs, files in os.walk(dest_path):
                for file in files:
                    if is_media_file(file):
                        count += 1
        except Exception as e:
            logger.warning(f"Error counting local media files in {dest_path}: {e}")
            return 0
        
        return count
    
    def _library_of(self, dest_path: str) -> str:
        """Which library a destination is in, for the replace rule ('' when unknown)."""
        target = os.path.normpath(dest_path or '')
        for media_type, key in (('movies', 'MOVIE_DEST_PATH'), ('tvshows', 'TVSHOW_DEST_PATH'),
                                ('anime', 'ANIME_DEST_PATH')):
            base = self.config.get(key)
            if base and (target + os.sep).startswith(os.path.normpath(base) + os.sep):
                return media_type
        return ''

    def _parse_dry_run_output(self, stdout: str, stderr: str, dest_path: str = None,
                              media_type: str = '') -> Dict:
        """Parse rsync dry-run output to extract file counts, lists and the replace plan"""

        local_only_media = []    # video files here that the remote server lacks
        local_only_files = []    # every such file: subtitles and .nfo travel with a video
        incoming_files = []
        server_media_files = []  # Track all media files on server
        # Everything rsync says it would bring or create, of any kind: a
        # subtitle, an .nfo, a new folder. Zero means the copy has nothing to do.
        change_count = 0
        
        # Parse itemize-changes output to count server media files accurately
        for line in stdout.split('\n'):
            line = line.strip()
            
            # *deleting marks a file that is here and not on the remote server.
            # Only the dry run asks rsync for these; the real copy deletes nothing.
            if _ITEM_ARRIVES.match(line):
                change_count += 1

            if line.startswith('*deleting'):
                file_path = line.replace('*deleting', '', 1).strip()
                if not file_path or file_path.endswith('/'):
                    continue  # a folder
                local_only_files.append(file_path)
                # Only count media files
                if is_media_file(file_path):
                    local_only_media.append(file_path)
            
            # Parse itemize-changes format: XYZcstpoguax path
            # X = file type: '.' = unchanged, '>' = transferred, 'c' = created, '*' = message
            # First character tells us about the file:
            # - '>f' = file being transferred (new or changed)
            # - '.f' = file exists and is unchanged
            # - 'cf' = file being created
            elif len(line) > 11 and line[0] in ('>', '.', 'c') and line[1] == 'f':
                # Extract filename (after the 11-character itemize prefix)
                file_path = line[11:].strip()
                
                # Check if it's a media file (the same list the replace plan uses)
                if is_media_file(file_path):
                    # Add to server media files (these exist on server)
                    if file_path not in server_media_files:
                        server_media_files.append(file_path)
                    
                    # If it's being transferred (new or changed), add to incoming
                    if line[0] == '>':
                        incoming_files.append(file_path)
        
        # Server media file count is based on itemize-changes parsing (accurate)
        server_file_count = len(server_media_files)
        
        # Count actual local media files from filesystem
        local_file_count = 0
        if dest_path:
            local_file_count = self._count_local_media_files(dest_path)
            logger.info(f"Local media file count in {dest_path}: {local_file_count}")
        
        # Listed as arriving, but really a file whose tracks were edited here:
        # its size differs from the remote copy, which is all this dry run
        # compares. The real copy runs with --update and leaves it alone when
        # the edited file is the newer one, which `perform_dry_run_rsync` then
        # asks rsync about (`_sort_edited`): the ones a newer remote file
        # writes over are taken out of this list there (2.4.5).
        edited_files = edited_ledger.edited_among(dest_path, incoming_files) \
            if dest_path else []

        replace_plan = plan_replacements(
            incoming_files, local_only_files, media_type=media_type or '',
            dest_path=dest_path or '', remote_videos=server_media_files)
        replaced_files = [item['old'] for item in replace_plan['replaced']]
        kept_files = list(replace_plan['kept'])

        logger.info(f"Server media file count from itemize-changes: {server_file_count}")
        logger.debug(f"- Files to transfer/update: {len(incoming_files)}")
        logger.debug(f"- Only here: {len(local_only_media)} "
              f"({len(replaced_files)} replaced, {len(kept_files)} kept)")

        return {
            # The files that leave the folder: old versions, to Backups. Named
            # "deleted" since before 2.4.2, when they were everything only here.
            'deleted_count': len(replaced_files),
            'deleted_files': replaced_files,
            'replaced_count': len(replaced_files),
            'replaced_files': replaced_files,
            'kept_count': len(kept_files),
            'kept_files': kept_files,
            'incoming_count': len(incoming_files),
            'change_count': change_count,
            'server_file_count': server_file_count,
            'local_file_count': local_file_count,
            'incoming_files': incoming_files,  # Store full list of files to be transferred
            # Those of `incoming_files` that are edited here and will be kept,
            # and those a newer remote file of the same name writes over
            # (filled in by `perform_dry_run_rsync`).
            'edited_count': len(edited_files),
            'edited_files': edited_files,
            'edited_replaced_count': 0,
            'edited_replaced_files': [],
            'edited_replaced_sure': True,
            'replace_plan': replace_plan,
            'raw_output': stdout  # Store full output for complete log display
        }
    
    def start_rsync_process(self, transfer_id: str, source_path: str, dest_path: str, operation_type: str, backup_dir: str) -> bool:
        """Start the rsync process"""
        try:
            logger.info(f"Starting transfer {transfer_id}")
            logger.debug(f"Source: {source_path}")
            logger.debug(f"Destination: {dest_path}")
            logger.debug(f"Type: {operation_type}")

            # Never two rsyncs for one transfer. The coordinator already holds
            # a resume or a retry back until the copy before it is gone; this is
            # the same rule for every other way of getting here.
            if not self.wait_until_stopped(transfer_id, START_WAIT_SECONDS):
                transfer_records.could_not_start(
                    transfer_id, 'The copy before this one has not stopped yet')
                self.transfer_model.update(transfer_id, {
                    'status': 'failed',
                    'progress': ('The earlier copy of this transfer has not stopped yet. '
                                 'Retry in a moment.'),
                    'end_time': datetime.now().isoformat()
                })
                return False

            # A resumed or restarted run re-derives its own totals.
            self._total_estimates.pop(transfer_id, None)

            # Create destination directory
            try:
                # Check TEST_MODE before creating destination directory
                if test_mode_enabled():
                    logger.info(f"TEST_MODE: Would create destination directory: {dest_path}")
                else:
                    os.makedirs(dest_path, exist_ok=True)
                    logger.info(f"Created destination directory: {dest_path}")
            except Exception as e:
                transfer_records.could_not_start(transfer_id, f'No destination folder: {e}')
                self.transfer_model.update(transfer_id, {
                    'status': 'failed',
                    'progress': f'Failed to create destination: {e}',
                    'end_time': datetime.now().isoformat()
                })
                return False
            
            # A simulation copies fixture files that live on this machine, so it
            # runs rsync locally instead of over SSH. Everything downstream -
            # the monitor, progress parsing, queueing, pause and resume - is the
            # same code the real transfers use, which is the point of it.
            transfer_row = self.transfer_model.get(transfer_id) or {}
            is_simulation = bool(transfer_row.get('is_simulation'))

            # Get SSH connection details
            ssh_user = self.config.get("REMOTE_USER")
            ssh_host = self.config.get("REMOTE_IP")
            ssh_key_path = self.config.get("SSH_KEY_PATH", "")

            if is_simulation:
                logger.info("Simulation transfer - running rsync locally, no SSH")
            logger.debug(f"SSH User: {ssh_user}")
            logger.debug(f"SSH Host: {ssh_host}")
            logger.debug(f"SSH Key Path: {ssh_key_path}")
            
            if not is_simulation and (not ssh_user or not ssh_host):
                transfer_records.could_not_start(transfer_id, 'No SSH login is set up')
                self.transfer_model.update(transfer_id, {
                    'status': 'failed',
                    'progress': 'SSH credentials not configured',
                    'end_time': datetime.now().isoformat()
                })
                return False
            
            # Resolve SSH key path to absolute path if it exists
            if ssh_key_path:
                if not os.path.isabs(ssh_key_path):
                    # If relative path, make it absolute relative to the app directory
                    script_dir = os.path.dirname(os.path.abspath(__file__))
                    ssh_key_path = os.path.join(os.path.dirname(script_dir), ssh_key_path)
                
                if not os.path.exists(ssh_key_path):
                    logger.warning(f"SSH key file not found: {ssh_key_path}")
                    ssh_key_path = ""
                else:
                    logger.debug(f"SSH key found: {ssh_key_path}")
            
            # Ensure backup directory exists, and line up whatever an earlier
            # attempt left half-copied so this one continues from it. A test
            # mode rehearsal writes nothing, so it prepares nothing; a
            # simulation copies real bytes inside its own sandbox, and does.
            resume_from: List[transfer_resume.ResumeFile] = []
            try:
                if test_mode_enabled() and not is_simulation:
                    logger.info(f"TEST_MODE: Would create backup directories: {backup_dir}")
                else:
                    os.makedirs(backup_dir, exist_ok=True)
                    resume_from = transfer_resume.adopt_partials(
                        backup_dir, transfer_row.get('logs') or [], dest_path)
                    os.makedirs(transfer_resume.partial_dir(backup_dir), exist_ok=True)
            except Exception as e:
                logger.warning(f"Could not prepare dynamic backup directory: {e}")
            self._say_resuming(transfer_id, resume_from)

            # An Explore run carries an explicit file list. It is a different
            # command shape entirely — no --delete (the plan already decided
            # what goes, and the Backup Engine moves those files once their
            # replacements have landed), and no --update/--size-only, which
            # would silently skip an upgrade whose local copy is newer or the
            # same size.
            explore_files_from = transfer_row.get('explore_files_from')
            if explore_files_from:
                return self._start_explore_rsync(
                    transfer_id, source_path, dest_path, backup_dir,
                    explore_files_from, transfer_row.get('explore_mode') or 'sync',
                    resume_from=resume_from,
                )

            # Build rsync command with SSH connection
            rsync_cmd = [
                "rsync", "-av",
                "--progress",
                # progress2 reports percent/bytes/speed/ETA for the WHOLE
                # transfer instead of the current file, which is what the UI
                # shows. Keep --progress before it so -v still names each file.
                "--info=progress2",
                # No --delete: a folder sync adds and upgrades, and removes
                # nothing. The old version of an upgraded episode is moved to
                # Backups after this copy succeeds, from the plan the safety
                # check made (`services/sync_engine/replacements.py`). Until
                # 2.4.2 this mirrored the remote folder, so a file the remote
                # server had cleaned up was taken out of the library too.
                "--backup",
                "--backup-dir", backup_dir,
                "--update",
                "--exclude", ".*",
                "--exclude", "*.tmp",
                "--exclude", "*.log",
                "--stats",
                "--human-readable",
                "--bwlimit=0",
                "--block-size=65536",
                "--no-compress",
                "--partial",
                "--partial-dir", f"{backup_dir}/.rsync-partial",
                "--timeout=300",
                "--size-only",
                "--no-perms",
                "--no-owner",
                "--no-group",
                "--no-checksum",
                "--whole-file",
                "--preallocate",
                "--no-motd"
            ]
            # Add --dry-run flag when TEST_MODE is enabled. A simulation is
            # exempt: it copies its own fixture files, so it has to actually
            # move bytes for the progress figures to mean anything.
            if test_mode_enabled() and not is_simulation:
                rsync_cmd.append("--dry-run")
                logger.info("TEST_MODE enabled - rsync will run in dry-run mode (no actual file transfers)")

            route = None
            ssh_fallback = None
            list_root = None
            if is_simulation:
                # Hold the copy to a realistic speed so progress, ETA and the
                # queue behave the way they do against a remote server, rather
                # than finishing instantly at local disk speed.
                bwlimit = transfer_row.get('simulation_bwlimit') or SIMULATION_BWLIMIT_KBPS
                rsync_cmd = [arg for arg in rsync_cmd if not arg.startswith("--bwlimit")]
                rsync_cmd.append(f"--bwlimit={int(bwlimit)}")
                rsync_cmd.extend([f"{source_path}/", f"{dest_path}/"])
            else:
                # IMPORTANT: trailing slash means "the CONTENTS of this folder".
                # A 'file' transfer names one file and must not have one, or
                # rsync is asked for the contents of something that is not a
                # directory. Both routes obey the same rule.
                trailing_slash = operation_type != "file"
                route = self._route_for_copy(source_path, trailing_slash)
                if route.is_daemon:
                    ssh = self._ssh_route(source_path, trailing_slash)
                    ssh_fallback = rsync_cmd + ssh.args + [ssh.source, f"{dest_path}/"]
                    address, within = split_daemon_source(route.source)
                    if within:
                        list_root = (address, within)
                rsync_cmd.extend(route.args)
                rsync_cmd.extend([route.source, f"{dest_path}/"])

            # Half-copied files are finished first, by a command of their own
            # that verifies each one. See services/transfer_resume.py.
            rsync_cmd, ssh_fallback, rest = self._with_resume(
                transfer_id, rsync_cmd, ssh_fallback, backup_dir, resume_from,
                listed=operation_type != "file", root=list_root)
            self._set_ssh_fallback(transfer_id, ssh_fallback)
            self._set_rest(transfer_id, rest)
            self._record_route(transfer_id, route)
            logger.info(f"Starting rsync: {' '.join(rsync_cmd)}")
            
            # Start transfer in background
            process = subprocess.Popen(
                transfer_resume.guard_tray(rsync_cmd),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                universal_newlines=True,
                bufsize=1,
                env=os.environ.copy()
            )
            
            # An rsync that has already exited is not treated as failing to
            # start: the monitor reads its exit code like any other, so a fast
            # route failure still falls back and a quick success is a success.
            logger.info(f"rsync process started successfully (PID: {process.pid})")

            attempt = self._publish_run(transfer_id, process, is_simulation)
            transfer_records.started(transfer_id, attempt, route.kind if route else 'local',
                                     continued=len(resume_from), kind=operation_type)
            return True
            
        except Exception as e:
            logger.exception(f"Transfer start failed: {e}")
            transfer_records.could_not_start(transfer_id, str(e))
            self._set_ssh_fallback(transfer_id, None)
            self._set_rest(transfer_id, None)
            self._say_start_failed(transfer_id, e)
            return False
    
    def _publish_run(self, transfer_id: str, process, is_simulation: bool) -> CopyAttempt:
        """
        Make a started rsync the transfer's current run, and watch it.

        Under the stop lock, so a pause or cancel either lands before this and
        finds no run to stop, or waits and finds this one with its row written.

        Raises when the row cannot be written (`CopyNotRecorded`) or the
        watching thread cannot be started. rsync has been stopped and has gone
        by then, and the run is over and marked `start_failed`: the caller
        settles it once it has freed the slot (`settle_failed_start`).
        """
        attempt = None
        try:
            with self._process_lock:
                attempt = self._begin_attempt(transfer_id, is_simulation)
                attempt.process = process
                self.transfers[transfer_id] = process
                # Stats are zeroed so a resumed run does not display the previous
                # run's speed/ETA until rsync emits its first progress line.
                self._record_copy(transfer_id, process, {
                    'status': 'running',
                    'rsync_process_id': process.pid,
                    'progress': 'Transfer started...',
                    'progress_percent': 0,
                    'bytes_transferred': 0,
                    'total_bytes': None,
                    'speed_bps': 0,
                    'eta_seconds': None,
                    'paused_at': None
                })
            threading.Thread(target=carry(self._monitor_transfer),
                             args=(transfer_id, process, attempt), daemon=True).start()
        except Exception as error:
            # Not recorded, or no thread to watch it. Either way nothing
            # watches this rsync, and the caller frees the slot as soon as the
            # start is reported failed: it has to be gone first.
            self._stop_and_reap(process)
            with self._process_lock:
                if self.transfers.get(transfer_id) is process:
                    self.transfers.pop(transfer_id, None)
            if attempt is not None:
                attempt.outcome = 'failed'
                attempt.message = (f'Transfer failed: {error}'
                                   if isinstance(error, CopyNotRecorded)
                                   else f'Transfer start failed: {error}')
                attempt.start_failed = True
                attempt.done.set()
            raise
        return attempt

    def _say_start_failed(self, transfer_id: str, error: Exception) -> None:
        """
        Write that a start failed. Never raises: the caller frees the slot on
        the answer it gets back, and a start that failed because the database
        could not be written may not be able to write this either.
        """
        try:
            self.transfer_model.update(transfer_id, {
                'status': 'failed',
                'progress': f'Transfer start failed: {error}',
                'end_time': datetime.now().isoformat()
            })
        except Exception as again:  # noqa: BLE001
            logger.warning(f"Could not record the failed start of {transfer_id}: {again}")

    def _say_resuming(self, transfer_id: str,
                      resume_from: List[transfer_resume.ResumeFile]) -> None:
        """Write into the transfer's log that this run continues an earlier one."""
        if not resume_from:
            return
        line = transfer_resume.describe(resume_from)
        logger.info(f"{transfer_id}: {line}")
        try:
            self.transfer_model.add_log(transfer_id, line)
        except Exception as error:  # noqa: BLE001 - a note, not the transfer
            logger.warning(f"Could not log the resume for {transfer_id}: {error}")

    def build_explore_rsync_command(self, source_path: str, dest_path: str,
                                    backup_dir: str, files_from: str, mode: str,
                                    route: Optional['TransferRoute'] = None) -> List[str]:
        """
        The command an Explore plan runs as.

        Built in one place so a dry run can be the same command with
        `--dry-run` in front of it. A rehearsal that differs from the run it is
        rehearsing is worse than no rehearsal — and that now includes the route:
        the caller resolves it once and passes it to both, so a plan cannot be
        rehearsed over one and carried out over the other.

        On the fast route the list is read from the library ROOT, with each line
        marked where the plan's folder starts (`folder/./name`). The transfer
        server fails every file of a list read from inside the library — see
        `layout.split_daemon_source`. The `/./` marker keeps what lands, and
        what a dry run prints, exactly what it is on SSH.
        """
        if route is None:
            route = self.resolve_route(source_path, trailing_slash=True)

        # Files fetched again over a file of the same name (2.4.6). The old
        # file now stays in the library until the new one lands, and rsync
        # skips a file whose size and time already match: without this a
        # "fetch again" of an unchanged file would copy nothing. Explore writes
        # the marker beside the approved list (`executor.REFETCH_LIST`).
        refetch = os.path.isfile(os.path.join(os.path.dirname(files_from), 'refetch.txt'))

        source = route.source
        if route.is_daemon:
            source, within = split_daemon_source(route.source)
            if within:
                files_from = self._list_from_library_root(files_from, within)

        rsync_cmd = [
            "rsync", "-av",
            "--progress",
            "--info=progress2",
            "--files-from", files_from,
            "--backup",
            "--backup-dir", backup_dir,
            "--stats",
            "--human-readable",
            "--partial",
            "--partial-dir", f"{backup_dir}/.rsync-partial",
            "--timeout=300",
            "--no-perms",
            "--no-owner",
            "--no-group",
            "--whole-file",
            # The same as a folder sync: reserve the file's full size up front,
            # so a large file is written in one piece on the media disk.
            "--preallocate",
            "--no-motd",
        ]

        if mode == 'download':
            rsync_cmd.append("--ignore-existing")
        elif refetch:
            rsync_cmd.append("--ignore-times")

        rsync_cmd.extend(route.args)
        # With --files-from the source is the ROOT the list is relative to.
        rsync_cmd.extend([source, f"{dest_path}/"])
        return rsync_cmd

    @staticmethod
    def _list_from_library_root(files_from: str, within: str) -> str:
        """
        Write the fast-route copy of an Explore file list and return its path.

        `Season 01/Example Show - S01E01.mkv` read against
        `Example Show/` becomes `Example Show/./Season 01/Example Show - S01E01.mkv`
        read against the library root. rsync drops everything before `/./`
        when it names the file at the destination, so both lists put the file
        in the same place. Written beside the original, fresh on every build,
        so a dry run and the real run each read their own.
        """
        stem, extension = os.path.splitext(files_from)
        path = f"{stem}.fast-route{extension or '.txt'}"
        with open(files_from, 'r', encoding='utf-8') as source:
            names = [line.rstrip('\n') for line in source if line.strip()]
        with open(path, 'w', encoding='utf-8') as handle:
            for name in names:
                handle.write(f"{within}/./{name}\n")
        return path

    def run_explore_dry_run(self, source_path: str, dest_path: str,
                            files_from: str, mode: str,
                            timeout: int = 120) -> Tuple[bool, int, str, Optional[str]]:
        """
        Ask rsync what this plan would do, without doing any of it.

        Runs to completion and returns its output, so the caller can turn it
        into a report. Returns (ok, exit_code, output, error).

        `--itemize-changes` via `--out-format` replaces the progress output: a
        dry run has no progress worth streaming, and one line per file is what
        the report is built from.
        """
        if not self.config.get("REMOTE_USER") or not self.config.get("REMOTE_IP"):
            return False, -1, '', 'No remote host is configured'

        if not os.path.exists(files_from):
            return False, -1, '', 'The file list for this plan is no longer available'

        # The backup directory is never written during a dry run; it only has to
        # be a path rsync will accept.
        backup_dir = os.path.join(self.config.get('BACKUP_PATH') or '/tmp', '.explore-dryrun')

        def build(route: 'TransferRoute') -> List[str]:
            cmd = self.build_explore_rsync_command(
                source_path, dest_path, backup_dir, files_from, mode, route,
            )
            # Drop the progress flags — they fight with a per-file report — and
            # put --dry-run first so it is impossible to miss when reading a log.
            cmd = [arg for arg in cmd if arg not in ("--progress", "--info=progress2")]
            cmd.insert(1, "--dry-run")
            cmd.insert(2, "--out-format=%i|%l|%n")
            return cmd

        try:
            result = self._dry_run_with_fallback(
                f"Explore dry run ({mode})", build,
                self.resolve_route(source_path, trailing_slash=True),
                source_path, ok_codes=(0,),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                universal_newlines=True,
                timeout=timeout,
                env=os.environ.copy(),
            )
        except subprocess.TimeoutExpired:
            return False, -1, '', f"The dry run took longer than {timeout}s and was stopped"
        except OSError as error:
            return False, -1, '', f"Could not run rsync: {error}"

        finally:
            # Same as the safety dry run: this can start the transfer server and
            # has no watcher of its own to stop it.
            self._release_short_lived_route()

        output = result.stdout or ''
        if result.returncode != 0:
            return False, result.returncode, output, f"rsync exited with code {result.returncode}"
        return True, 0, output, None

    def _start_explore_rsync(self, transfer_id: str, source_path: str, dest_path: str,
                             backup_dir: str, files_from: str, mode: str,
                             resume_from: Optional[List[transfer_resume.ResumeFile]] = None
                             ) -> bool:
        """
        Run one Explore plan.

        The plan already decided exactly which files move, and the Backup Engine
        moves each replaced file to Backups after the copy, once the new one is
        proven on disk. So rsync is handed a literal file list and is
        deliberately NOT given:

          --delete       the plan owns removals; rsync must not invent any
          --update       an upgrade whose local copy has a newer mtime would
                         otherwise be silently skipped
          --size-only    a same-size re-encode would otherwise be skipped

        `download` mode adds --ignore-existing so it can never overwrite a file
        that is already there — replacing is a separate, explicit operation.
        """
        try:
            if not os.path.exists(files_from):
                transfer_records.could_not_start(
                    transfer_id, 'The approved list of files is gone')
                self.transfer_model.update(transfer_id, {
                    'status': 'failed',
                    'progress': 'The approved file list is no longer available',
                    'end_time': datetime.now().isoformat(),
                })
                return False

            route = self._route_for_copy(source_path)
            rsync_cmd = self.build_explore_rsync_command(
                source_path, dest_path, backup_dir, files_from, mode, route,
            )
            ssh_fallback = None
            if route.is_daemon:
                ssh_fallback = self.build_explore_rsync_command(
                    source_path, dest_path, backup_dir, files_from, mode,
                    self._ssh_route(source_path, trailing_slash=True),
                )
            self._record_route(transfer_id, route)

            if test_mode_enabled():
                rsync_cmd.insert(1, "--dry-run")
                if ssh_fallback:
                    ssh_fallback.insert(1, "--dry-run")
                logger.info("TEST_MODE enabled - Explore rsync runs as a dry-run")
            # Half-copied files first, verified, and only those of the plan's
            # own list. A rehearsal has none: it prepares nothing.
            rsync_cmd, ssh_fallback, rest = self._with_resume(
                transfer_id, rsync_cmd, ssh_fallback, backup_dir, resume_from or [])
            self._set_ssh_fallback(transfer_id, ssh_fallback)
            self._set_rest(transfer_id, rest)

            logger.info(f"Starting Explore rsync ({mode}): {' '.join(rsync_cmd)}")

            process = subprocess.Popen(
                transfer_resume.guard_tray(rsync_cmd),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                universal_newlines=True,
                bufsize=1,
                env=os.environ.copy(),
            )

            # Already exited or not, the monitor reads the outcome — see
            # start_rsync_process.
            attempt = self._publish_run(transfer_id, process, False)
            transfer_records.started(transfer_id, attempt, route.kind,
                                     continued=len(resume_from or []), kind=f'explore {mode}')
            return True

        except Exception as e:
            logger.exception(f"Explore transfer start failed: {e}")
            transfer_records.could_not_start(transfer_id, str(e))
            self._set_ssh_fallback(transfer_id, None)
            self._set_rest(transfer_id, None)
            self._say_start_failed(transfer_id, e)
            return False

    def _fall_back_to_ssh(self, transfer_id: str, command: List[str], return_code: int,
                          tail: List[str], attempt: CopyAttempt
                          ) -> Optional[subprocess.Popen]:
        """
        Start a transfer that failed on the fast route again, over SSH.

        Same transfer, same flags, same backup and partial folders, so files
        already copied are skipped and a half-copied one carries on. Returns the
        new rsync, or None to let the failure stand.
        """
        # Under the stop lock: a cancel or pause either lands first and is seen
        # here, or waits and then finds the SSH rsync this publishes.
        with self._process_lock:
            row = self.transfer_model.get(transfer_id) or {}
            if row.get('status') != 'running' or not self._may_write(attempt):
                # Cancelled or paused while rsync was exiting, or no longer
                # this transfer's current run.
                return None

            held = self.logins_on_hold()
            if held:
                telemetry.event(logger, 'copy.not_moved_to_ssh', 'Not run again over SSH',
                                telemetry.SKIPPED, reason=held, job=transfer_id)
                return None

            reason = _rsync_reason(tail)
            line = (f"⚠️ The transfer server failed (rsync exit {return_code}"
                    f"{': ' + reason if reason else ''}). Running this again over SSH — "
                    f"files already copied are kept.")
            telemetry.event(logger, 'copy.moved_to_ssh', 'The copy goes on over SSH',
                            level=logging.WARNING, job=transfer_id, reason=(
                                f"rsync exit {return_code}{': ' + reason if reason else ''}"),
                            facts={'exit_code': return_code})
            try:
                self.transfer_model.add_log(transfer_id, line)
            except Exception as error:  # noqa: BLE001 - the retry matters more than the note
                logger.warning(f"Could not log the fallback for {transfer_id}: {error}")

            logger.info(f"Starting rsync over SSH: {' '.join(command)}")
            try:
                process = subprocess.Popen(
                    transfer_resume.guard_tray(command),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    universal_newlines=True,
                    bufsize=1,
                    env=os.environ.copy(),
                )
            except OSError as error:
                telemetry.event(logger, 'copy.not_moved_to_ssh', 'Not run again over SSH',
                                telemetry.FAILED, reason=str(error), job=transfer_id)
                return None
            # Not checked for having exited already: one that has is watched
            # like any other, so a quick success is recorded as one.

            attempt.fell_back = True
            attempt.process = process
            self.transfers[transfer_id] = process
            # Not written: `CopyNotRecorded`, and the watcher stops this rsync
            # and waits for it before the run ends.
            self._record_copy(transfer_id, process, {
                'transport': SSH_FALLBACK,
                'rsync_process_id': process.pid,
                'progress': 'Running again over SSH after the transfer server failed',
                'progress_percent': 0,
                'bytes_transferred': 0,
                'total_bytes': None,
                'speed_bps': 0,
                'eta_seconds': None,
            })

        # A stop that arrives from here signals this rsync itself. One already
        # pending is honoured, and a stopped transfer gets no fallback notice.
        stopping = attempt.stop is not None
        if stopping:
            try:
                process.terminate()
            except Exception:  # noqa: BLE001 - it had already ended
                pass
        elif callable(self.on_route_fallback):
            try:
                self.on_route_fallback(transfer_id, return_code, reason)
            except Exception as error:  # noqa: BLE001 - bookkeeping, not the transfer
                logger.warning(f"Fallback notice failed for {transfer_id}: {error}")
        return process

    def _start_the_rest(self, transfer_id: str,
                        rest: Tuple[List[str], Optional[List[str]]],
                        attempt: CopyAttempt) -> Optional[subprocess.Popen]:
        """
        The half-copied files are finished and verified: run the transfer's
        ordinary command, which copies everything else.

        Same transfer, same run. Over SSH when this run already had to leave
        the fast route, with no second fallback. Returns the new rsync, or
        None when the run was stopped in the meantime. Raises when rsync
        cannot be started, or was started and could not be recorded: the run
        must not end as a success with only its half-copied files done.
        """
        command, ssh_fallback = rest
        if attempt.fell_back and ssh_fallback:
            command, ssh_fallback = ssh_fallback, None
        elif attempt.fell_back:
            ssh_fallback = None
        # A basis folder never rides along with the ordinary command.
        transfer_resume.check_verified(command)

        # Under the stop lock: a cancel or pause either lands first and is seen
        # here, or waits and then finds the rsync this publishes.
        with self._process_lock:
            row = self.transfer_model.get(transfer_id) or {}
            if row.get('status') != 'running' or not self._may_write(attempt):
                return None
            line = 'Half-copied files finished and checked. Copying the rest.'
            telemetry.event(logger, 'copy.second_pass', line, job=transfer_id)
            try:
                self.transfer_model.add_log(transfer_id, line)
            except Exception as error:  # noqa: BLE001 - a note, not the transfer
                logger.warning(f"Could not log the second pass for {transfer_id}: {error}")
            logger.info(f"Starting rsync: {' '.join(command)}")
            process = subprocess.Popen(
                transfer_resume.guard_tray(command),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                universal_newlines=True,
                bufsize=1,
                env=os.environ.copy(),
            )
            attempt.ssh_fallback = ssh_fallback
            attempt.process = process
            self.transfers[transfer_id] = process
            # Not written: `CopyNotRecorded`, and the watcher stops this rsync
            # and waits for it before the run ends.
            self._record_copy(transfer_id, process, {
                'rsync_process_id': process.pid,
                'progress': 'Copying the rest',
                'progress_percent': 0,
                'bytes_transferred': 0,
                'total_bytes': None,
                'speed_bps': 0,
                'eta_seconds': None,
            })

        # A stop that arrived meanwhile is honoured on this rsync itself.
        if attempt.stop is not None:
            try:
                process.terminate()
            except Exception:  # noqa: BLE001 - it had already ended
                pass
        return process

    def _monitor_transfer(self, transfer_id: str, process,
                          attempt: Optional[CopyAttempt] = None):
        """
        Watch one run of rsync to its end and record how it ended.

        Everything written here is this run's alone. Once the transfer has a
        newer run, or this one was asked to stop, the monitor keeps reading
        rsync's output (so rsync can exit) but writes none of it, and at the
        end it sets `attempt.outcome` and `attempt.done` instead of a status a
        newer run would have to live with.
        """
        if attempt is None:
            # Called directly, without a run having been published first.
            attempt = self._live_attempt(transfer_id) or self._begin_attempt(transfer_id)
        if attempt.process is None:
            attempt.process = process
        status = 'failed'
        try:
            status = self._watch_run(transfer_id, process, attempt)
            return status
        finally:
            # However the watch ended, the run does not end over a live rsync:
            # `done` is what frees the slot and the folder and lets a Retry in.
            self._stop_and_reap(attempt.process)
            if attempt.outcome is None:
                attempt.outcome = status
            transfer_records.ended(attempt)
            with self._process_lock:
                # Only this run's own entry: a newer run has put its rsync here.
                if self._owns(attempt):
                    self.transfers.pop(transfer_id, None)
            attempt.done.set()

    def _watch_run(self, transfer_id: str, process, attempt: CopyAttempt) -> str:
        """Read rsync's output until it exits. Returns the run's outcome."""
        logger.info(f"Starting monitoring for transfer {transfer_id} (PID: {process.pid})")
        started = time.time()

        try:
            # Use the socketio instance passed to the constructor
            socketio = self.socketio

            # The log tail is tracked here rather than re-read per line. Building
            # the socket payload used to cost a second full-row read for every
            # line rsync printed.
            existing = self.transfer_model.get(transfer_id) or {}
            tail = list(existing.get('logs') or [])
            log_count = len(tail)
            del tail[:-SOCKET_LOG_TAIL]

            # A simulation moves real bytes between local fixture files even in
            # test mode, so its completion message must not claim otherwise.
            is_simulation = bool(existing.get('is_simulation'))

            attempt.asked_at = existing.get('created_at')
            heard = transfer_records.Pass(
                'local' if attempt.is_simulation else existing.get('transport'))
            attempt.passes.append(heard)

            # Whether the last line actually WRITTEN is a progress line. This
            # has to track the database, not the in-memory tail: when the write
            # interval skips a tick the two diverge, and replacing based on the
            # tail would overwrite a real log line with a progress line.
            db_last_was_progress = bool(tail) and parse_rsync_progress(tail[-1]) is not None
            last_line_was_progress = db_last_was_progress
            last_progress_write = 0.0

            # Latest parsed figures, so a throttled tick still reports live
            # numbers to the UI without reading them back from the database.
            latest_stats = build_progress_stats(existing)

            # A progress line the interval skipped, held so it can be flushed
            # when rsync stops talking.
            pending_progress = None

            # What this run itself printed, for naming why it failed. `tail`
            # starts with the lines of the runs before it.
            own_lines: List[str] = []

            # Read output line by line
            for line in iter(process.stdout.readline, ''):
                if not line:
                    continue

                line = line.strip()
                if not line:
                    continue

                progress = parse_rsync_progress(line)
                heard.heard(line, progress)
                is_progress = progress is not None
                if not is_progress:
                    own_lines.append(line)
                    del own_lines[:-SOCKET_LOG_TAIL]

                # Asked to stop, or replaced by a newer run: the output is
                # still read, so rsync is never left blocked on a full pipe,
                # and none of it is written.
                if not self._may_write(attempt):
                    pending_progress = None
                    continue

                stats = self._progress_updates(transfer_id, line)
                if stats:
                    latest_stats.update(stats)

                # A progress line supersedes the previous one instead of adding
                # to the log; anything else is a real event and is kept.
                if is_progress and last_line_was_progress and tail:
                    tail[-1] = line
                else:
                    tail.append(line)
                    log_count += 1
                del tail[:-SOCKET_LOG_TAIL]

                # Progress lines arrive several times a second and each one only
                # moves the same numbers along, so they are persisted at an
                # interval. Everything else is written as it happens, and
                # carries the newest figures so the columns never lag behind a
                # tick that the interval skipped.
                now = time.monotonic()
                if not is_progress or (now - last_progress_write) >= PROGRESS_WRITE_INTERVAL:
                    self.transfer_model.add_log(
                        transfer_id, line, _known(latest_stats),
                        replace_last=is_progress and db_last_was_progress
                    )
                    db_last_was_progress = is_progress
                    pending_progress = None
                    if is_progress:
                        last_progress_write = now
                else:
                    # Remember it so the last thing rsync reported is not lost
                    # to the interval when the output ends.
                    pending_progress = line

                last_line_was_progress = is_progress

                # The UI still sees every tick - the throttle is only about what
                # reaches the database.
                #
                # The log tail is ~93% of what this event used to weigh and is
                # only of interest to whoever has this transfer's row open, so
                # it travels separately to that transfer's room. Everyone still
                # gets the figures the list needs.
                if socketio:
                    socketio.emit('transfer_progress', {
                        'transfer_id': transfer_id,
                        'progress': line,
                        'log_count': log_count,
                        'status': 'running',
                        'stats': dict(latest_stats)
                    })
                    self._emit_logs(transfer_id, tail, log_count, 'running')

            # rsync has stopped writing. Flush the last progress line if the
            # write interval skipped it, otherwise a finished transfer would be
            # left showing whatever percentage happened to land on an interval.
            if pending_progress and self._may_write(attempt):
                self.transfer_model.add_log(
                    transfer_id, pending_progress, _known(latest_stats),
                    replace_last=db_last_was_progress
                )

            # Wait for process to complete
            logger.debug(f"Waiting for transfer {transfer_id} to complete...")
            return_code = process.wait()
            attempt.exit_codes.append(return_code)
            heard.ended(return_code, transfer_id)
            logger.info(f"rsync ended with exit code {return_code}")
            # Before the queue moves on: the next copy asks whether it may log in.
            self._note_login(return_code, own_lines, started,
                             '' if existing.get('transport') == DAEMON or attempt.is_simulation
                             else 'copy', copied=bool(heard.file_bytes))

            # Failed on the fast route: run the same transfer once more over
            # SSH before calling it failed. The new rsync is watched by a fresh
            # pass of this method, which finds no fallback left to take. It is
            # the same run: one attempt, two routes.
            ssh_fallback, attempt.ssh_fallback = attempt.ssh_fallback, None
            if ssh_fallback and self._may_write(attempt) and route_failed(return_code):
                retry = self._fall_back_to_ssh(
                    transfer_id, ssh_fallback, return_code, own_lines, attempt)
                if retry is not None:
                    self._total_estimates.pop(transfer_id, None)
                    return self._watch_run(transfer_id, retry, attempt)

            # That was the pass that finishes half-copied files, and it ended
            # well: the transfer's ordinary command follows, watched by a fresh
            # pass of this method. Any other ending is the run's ending, and
            # the ordinary command is not run.
            rest, attempt.rest = attempt.rest, None
            rest_not_run = bool(rest) and return_code == 0
            if rest_not_run and self._may_write(attempt):
                following = self._start_the_rest(transfer_id, rest, attempt)
                if following is not None:
                    self._total_estimates.pop(transfer_id, None)
                    return self._watch_run(transfer_id, following, attempt)

            # Decided under the stop lock: a pause or cancel either set its
            # request before this, and is honoured, or finds the run finished.
            with self._process_lock:
                # We terminate rsync ourselves for pause and cancel, so a
                # non-zero exit is expected there. cancel_transfer and
                # pause_transfer already wrote the row; it is left alone.
                intentional_stop = attempt.stop
                owner = self._owns(attempt)

                if intentional_stop == 'paused':
                    status = 'paused'
                    progress = 'Transfer paused'
                elif intentional_stop == 'cancelled':
                    status = 'cancelled'
                    progress = 'Transfer cancelled by user'
                elif rest_not_run:
                    # Only the half-copied files were done. Exit 0 from that
                    # pass alone is not the transfer completing.
                    status = 'failed'
                    progress = ('Transfer failed: it stopped after finishing its half-copied '
                                'files, before copying the rest. Retry carries on.')
                elif return_code == 0:
                    status = 'completed'
                    # Says so in the row, not only in the log. A rehearsal and a
                    # real transfer both finished with code 0 and both recorded
                    # "completed successfully", so a week later the history could
                    # not tell you which runs had actually moved anything.
                    progress = (
                        'Test mode: nothing was transferred (rsync ran as a dry run)'
                        if test_mode_enabled() and not is_simulation
                        else 'Transfer completed successfully!'
                    )
                else:
                    status = 'failed'
                    # rsync's own words for why, not only the number: "exit
                    # code: 23" sends an operator to the log to find out what
                    # the row could have said.
                    reason = _rsync_reason(own_lines)
                    progress = f'Transfer failed with exit code: {return_code}'
                    if reason:
                        progress = f'{progress} ({reason})'

                attempt.outcome = status
                attempt.message = progress

                if not owner:
                    # A newer run of this transfer is copying. This one ended
                    # the way a replaced run does, and has nothing to add.
                    logger.info(f"{transfer_id}: run #{attempt.number} ended ({status}) "
                          f"after a newer run had started; its result is not recorded")
                    return status

                if not intentional_stop:
                    # Update final status in database
                    self.transfer_model.update(transfer_id, {
                        'status': status,
                        'progress': progress,
                        'end_time': datetime.now().isoformat(),
                        'speed_bps': 0,
                        'eta_seconds': None
                    })

            # Get final transfer data
            transfer = self.transfer_model.get(transfer_id)

            # Emit completion status to all clients
            if socketio:
                socketio.emit('transfer_complete', {
                    'transfer_id': transfer_id,
                    'status': status,
                    'message': progress,
                    'log_count': len(transfer['logs']),
                    'stats': build_progress_stats(transfer)
                })
                # One last push to anyone watching, so an open row ends on the
                # real final output rather than waiting for a refetch.
                self._emit_logs(transfer_id, transfer['logs'][-SOCKET_LOG_TAIL:],
                                len(transfer['logs']), status)

            self._total_estimates.pop(transfer_id, None)

            return status

        except Exception as e:
            logger.exception(f"Error monitoring transfer {transfer_id}: {e}")

            # The watch is over, so nothing reads this rsync's output or would
            # see it end. Stopped and waited for before anything says the run
            # has failed: a failed transfer has no copy still writing.
            stopped = self._stop_and_reap(attempt.process)
            if isinstance(e, CopyNotRecorded):
                error_msg = f"Transfer failed: {e}"
            elif stopped:
                error_msg = (f"Transfer monitoring failed: {e}. The copy was stopped; "
                             f"Retry carries on.")
            else:
                error_msg = f"Transfer monitoring failed: {e}"
            attempt.outcome = attempt.stop or 'failed'
            attempt.message = error_msg

            # The monitor of a stopped or replaced run has no say over the row.
            if not self._may_write(attempt):
                return attempt.outcome

            # What broke the watch may well break this too (a database that
            # cannot be written). The run has failed either way, and its
            # outcome is on the attempt for whoever waits for it.
            try:
                # Update error status in database
                self.transfer_model.update(transfer_id, {
                    'status': 'failed',
                    'progress': error_msg,
                    'end_time': datetime.now().isoformat()
                })

                # Add error to logs
                self.transfer_model.add_log(transfer_id, f"ERROR: {error_msg}")

                # Get updated transfer data
                transfer = self.transfer_model.get(transfer_id)

                # Emit error to all clients
                if self.socketio:
                    self.socketio.emit('transfer_complete', {
                        'transfer_id': transfer_id,
                        'status': 'failed',
                        'message': error_msg,
                        'log_count': len(transfer['logs'])
                    })
                    self._emit_logs(transfer_id, transfer['logs'][-SOCKET_LOG_TAIL:],
                                    len(transfer['logs']), 'failed')
            except Exception as again:  # noqa: BLE001
                logger.warning(f"Could not record the failure of {transfer_id}: {again}")

            return 'failed'

    def _signal_stop(self, pid: Optional[int]) -> None:
        """Ask the rsync with this pid to stop. Raises when it cannot be signalled."""
        import psutil

        try:
            psutil.Process(pid).terminate()
        except psutil.NoSuchProcess:
            # Gone between the check and the signal: stopped is what was wanted.
            pass

    def cancel_transfer(self, transfer_id: str) -> bool:
        """Cancel a running or queued transfer"""
        transfer = self.transfer_model.get(transfer_id)
        if not transfer:
            return False
        
        # Handle queued transfers (not yet started)
        if transfer['status'] == 'queued':
            self.transfer_model.update(transfer_id, {
                'status': 'cancelled',
                'progress': 'Transfer cancelled by user (was in queue)',
                'end_time': datetime.now().isoformat()
            })
            logger.info(f"Queued transfer {transfer_id} cancelled")
            return True
        
        # A paused transfer has no live process, so cancelling is a state change
        if transfer['status'] == 'paused':
            self.transfer_model.update(transfer_id, {
                'status': 'cancelled',
                'progress': 'Transfer cancelled by user (was paused)',
                'paused_at': None,
                'end_time': datetime.now().isoformat()
            })
            logger.info(f"Paused transfer {transfer_id} cancelled")
            return True

        # Handle running transfers
        if transfer['status'] == 'running':
            # A running row without a live rsync process is either a simulated
            # transfer or one whose process already exited. There is nothing to
            # signal, but the row still has to be cancellable - otherwise it is
            # stuck as 'running' forever.
            # Under the stop lock, and the rsync read again inside it: a fast
            # route fallback may have just replaced it with an SSH one.
            with self._process_lock:
                current = self.transfer_model.get(transfer_id) or transfer
                pid = current.get('rsync_process_id')
                has_process = bool(pid) and self._is_process_running(pid, transfer_id)

                # Recorded on the run before the process check, not inside it.
                # `has_process` is a point-in-time answer: rsync can have exited
                # while its monitor is still parked in process.wait(), about to
                # write a terminal status. With the request on its run, that
                # monitor leaves this cancellation alone. It belongs to that run
                # only, so it cannot reach the next one.
                attempt = self._live_attempt(transfer_id)
                if attempt is not None:
                    attempt.stop = 'cancelled'

                if has_process:
                    try:
                        self._signal_stop(pid)
                    except Exception as e:
                        logger.error(f"Error cancelling transfer {transfer_id}: {e}")
                        if attempt is not None:
                            attempt.stop = None
                        return False
                else:
                    logger.info(f"Transfer {transfer_id} has no live rsync process to signal")

                self.transfer_model.update(transfer_id, {
                    'status': 'cancelled',
                    'progress': 'Transfer cancelled by user',
                    'end_time': datetime.now().isoformat(),
                    'speed_bps': 0,
                    'eta_seconds': None
                })

            return True

        return False

    def pause_transfer(self, transfer_id: str) -> Tuple[bool, str]:
        """
        Pause a running transfer.

        rsync cannot be suspended safely (the command sets --timeout=300, so a
        frozen process loses its connection after five minutes). Instead we stop
        rsync: it keeps the file it was in the middle of in the transfer's
        partial folder, and the resumed run continues from it
        (`services/transfer_resume.py`).

        Stopping is a request. This waits, for a bounded time, until rsync has
        really gone, so that by the time the answer is back a resume can start.
        When rsync takes longer, the transfer is still paused and says the copy
        is stopping; a resume is refused until it has.
        """
        transfer = self.transfer_model.get(transfer_id)
        if not transfer:
            return False, 'Transfer not found'

        if transfer['status'] != 'running':
            return False, f"Only running transfers can be paused (currently {transfer['status']})"

        # A running row without a live rsync process is either a simulated
        # transfer or one whose process already exited; there is nothing to
        # signal, so pausing is purely a state change.
        # Under the stop lock, and the rsync read again inside it: a fast route
        # fallback may have just replaced it with an SSH one.
        with self._process_lock:
            current = self.transfer_model.get(transfer_id) or transfer
            pid = current.get('rsync_process_id')
            has_process = bool(pid) and self._is_process_running(pid, transfer_id)

            # The request goes on the run first, so its monitor does not race
            # us to 'failed'. Left there even when there is no process to
            # signal: rsync may have exited with its monitor still to run, and
            # that monitor then keeps the row 'paused' instead of finalising it.
            attempt = self._live_attempt(transfer_id)
            if attempt is not None:
                attempt.stop = 'paused'
            self.transfer_model.update(transfer_id, {
                'status': 'paused',
                'progress': 'Transfer paused - partial files kept, resume to continue',
                'paused_at': datetime.now().isoformat(),
                'speed_bps': 0,
                'eta_seconds': None
            })

            if has_process:
                try:
                    self._signal_stop(pid)
                except Exception as e:
                    # Signalling failed, so the process is still running - put the
                    # row back rather than stranding it in a state it is not in
                    logger.error(f"Error pausing transfer {transfer_id}: {e}")
                    if attempt is not None:
                        attempt.stop = None
                    self.transfer_model.update(transfer_id, {
                        'status': 'running',
                        'progress': f'Pause failed: {e}',
                        'paused_at': None
                    })
                    return False, f'Failed to pause transfer: {e}'
            else:
                logger.info(f"Transfer {transfer_id} has no live rsync process to signal")

        # Outside the lock: the monitor needs it to finish.
        if attempt is not None and not attempt.done.wait(STOP_WAIT_SECONDS):
            logger.info(f"Transfer {transfer_id} paused; rsync is still stopping")
            return True, 'Transfer paused. The copy is still stopping; resume once it has.'

        logger.info(f"Transfer {transfer_id} paused")
        return True, 'Transfer paused'

    def resume_active_transfers(self):
        """Resume transfers that were running when app was stopped"""
        active_transfers = self.transfer_model.get_all(statuses=['running'], include_logs=False)
        resumed_count = 0
        active_running_transfer_ids = []
        
        for transfer in active_transfers:
            if transfer['status'] == 'running':
                active_running_transfer_ids.append(transfer['transfer_id'])

                # Check if process is still running
                if transfer['rsync_process_id'] and self._is_process_running(
                        transfer['rsync_process_id'], transfer['transfer_id']):
                    telemetry.event(
                        logger, 'copy.found_running', 'Still copying after a restart',
                        job=transfer['transfer_id'], rehearsal=bool(transfer.get('is_simulation')),
                        facts={'pid': transfer['rsync_process_id']})
                    # A run like any other, so a pause or cancel of it is
                    # honoured and its watcher waits for it to really end.
                    attempt = self._begin_attempt(
                        transfer['transfer_id'], bool(transfer.get('is_simulation')))
                    attempt.found_running = True
                    # Resume monitoring in a separate thread
                    threading.Thread(
                        target=afresh(self._resume_transfer_monitoring),
                        args=(transfer['transfer_id'], attempt),
                        daemon=True
                    ).start()
                    resumed_count += 1
                else:
                    # rsync is gone and nobody saw how it ended: it may have
                    # finished before DragonCP stopped, or been cut off with it.
                    # Recorded as failed so it can be retried, but worded as
                    # what it is, so the pipeline raises "Result unknown" rather
                    # than announcing a failure nobody saw.
                    self.transfer_model.update(transfer['transfer_id'], {
                        'status': 'failed',
                        'progress': UNKNOWN_RESULT_MESSAGE,
                        'end_time': datetime.now().isoformat()
                    })
                    telemetry.event(
                        logger, 'copy.lost_in_restart', 'A copy was running and its rsync is gone',
                        telemetry.FAILED, reason=UNKNOWN_RESULT_MESSAGE, level=logging.WARNING,
                        job=transfer['transfer_id'], rehearsal=bool(transfer.get('is_simulation')),
                        facts={'bytes': transfer.get('bytes_transferred'),
                               'bytes_total': transfer.get('total_bytes'),
                               'route': transfer.get('transport')})
        
        return active_running_transfer_ids
    
    def _is_process_running(self, pid: int, transfer_id: str) -> bool:
        """
        Whether this pid is still this transfer's rsync.

        A pid in the database can be from before a reboot and belong to another
        program by now, or to another copy. That one must be neither watched nor
        stopped. Every copy names its own tray, which has the transfer's id.
        """
        import psutil
        with self._process_lock:
            started = self.transfers.get(transfer_id)
        if started is not None and getattr(started, 'pid', None) == pid:
            return psutil.pid_exists(pid)
        try:
            process = psutil.Process(pid)
            return 'rsync' in process.name() and transfer_id in ' '.join(process.cmdline())
        except psutil.Error:
            return False
    
    @for_copy
    def _resume_transfer_monitoring(self, transfer_id: str,
                                    attempt: Optional[CopyAttempt] = None):
        """
        Watch an rsync that was already copying when DragonCP started.

        It is not this process's child, so its output and its exit code cannot
        be read: all that is known is when it is gone. A pause or cancel during
        that time is on its run like any other, and is not written over.
        """
        if attempt is None:
            attempt = self._live_attempt(transfer_id) or self._begin_attempt(transfer_id)
        try:
            self._watch_reattached(transfer_id, attempt)
        finally:
            if attempt.outcome is None:
                attempt.outcome = attempt.stop or 'failed'
            transfer_records.ended(attempt)
            attempt.done.set()

    def _watch_reattached(self, transfer_id: str, attempt: CopyAttempt) -> None:
        transfer = self.transfer_model.get(transfer_id)
        if not transfer:
            return
        attempt.asked_at, attempt.route = transfer.get('created_at'), transfer.get('transport')
        attempt.bytes_before_restart = transfer.get('bytes_transferred')
        # A run that continues half-copied files is two rsyncs, one after the
        # other, and the second was this process's to start. Which of the two
        # is still running cannot be told from here, so such a run never ends
        # as completed: its staging folder still holding starting points says
        # it was one.
        two_passes = False
        if callable(self.staging_dir_of):
            try:
                staging = self.staging_dir_of(transfer_id)
                two_passes = bool(staging and transfer_resume.resume_files(staging))
            except Exception as error:  # noqa: BLE001 - unsure means not completed
                logger.warning(f"Could not find the staging folder of {transfer_id}: {error}")
                two_passes = True

        def finish(status: str, progress: str) -> None:
            with self._process_lock:
                if attempt.stop:
                    attempt.outcome = attempt.stop
                    return
                attempt.outcome = status
                attempt.message = progress
                if not self._owns(attempt):
                    return
                self.transfer_model.update(transfer_id, {
                    'status': status,
                    'progress': progress,
                    'end_time': datetime.now().isoformat()
                })

        import psutil
        try:
            process = psutil.Process(transfer['rsync_process_id'])

            # Monitor the process until completion
            return_code = process.wait()

            if return_code is None or (two_passes and return_code == 0):
                # rsync is not this process's child any more, so its exit status
                # cannot be read. Calling that "completed" claimed a success
                # nobody saw; the sync engine turns this wording into an alert
                # that asks a person to check the folder instead.
                finish('failed', UNKNOWN_RESULT_MESSAGE)
            elif return_code == 0:
                finish('completed', 'Transfer completed successfully!')
            else:
                finish('failed', f'Transfer failed with exit code: {return_code}')
        except psutil.NoSuchProcess:
            # The usual end here: rsync is not this process's child, so its
            # exit cannot be read.
            finish('failed', UNKNOWN_RESULT_MESSAGE)
        except Exception as e:
            logger.error(f"Error resuming monitoring for {transfer_id}: {e}")
            refreshed_transfer = self.transfer_model.get(transfer_id)
            if refreshed_transfer and refreshed_transfer['status'] == 'running':
                finish('failed', f'Monitoring failed: {e}')
