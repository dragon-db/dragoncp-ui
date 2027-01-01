#!/usr/bin/env python3
"""
The one browse session to the remote server, and every rule about opening it.

Explore, the remote disk reading, Remote space, Leftover downloads and reading a
remote file's tracks all share one SSH session. It used to be
opened only when someone pressed Auto Connect in Settings, was gone after every
restart, and was believed open after the server had reset it — so Re-check
failed at once and the fix was a trip to Settings (operator, 2026-10-20).

Now each of them asks this for a session and gets a live one: reconnected with the
saved login when it is missing or dead, if the **Auto-connect** setting is on.

The rule that matters more than the convenience: **never hammer the remote
server** (operator, 2026-10-20). A run of failed logins is what gets an address
banned, and a ban stops every sync, not just Explore. So:

* one connect at a time — concurrent requests wait for it and share the result;
* after a failed automatic attempt, the next waits 30 s, then 1, 2, 4, 5 min;
* a refused login or a host key that does not match **stops** automatic
  attempts until a person connects by hand — retrying a wrong password
  achieves nothing but the ban;
* a person's own attempts are spaced too: 60 s after a refused login, 10 s
  after any other failure.

The sync engine does not use this session: rsync opens its own, and the fast
transfer server's set-up opens short-lived ones of its own. The stop after a
refused login holds for those too: they ask `logins_on_hold` before they log in
and tell `login_refused` when the server refused them, so one refusal anywhere
stops every login until a person connects.
"""

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Tuple

import telemetry
import timeutil
from ssh import FAILED_AUTH, FAILED_HOST_KEY, SSHManager
from telemetry.meters import how_it_went, logged_in

log = logging.getLogger('dragoncp.remote_session')

#: Wait before the next automatic attempt, after the 1st, 2nd, … failure.
RETRY_DELAYS = (30, 60, 120, 240, 300)

#: The least a person waits between their own attempts, by why the last failed.
MANUAL_SPACING = {FAILED_AUTH: 60, FAILED_HOST_KEY: 60}
MANUAL_SPACING_OTHER = 10

#: Failures that stop automatic attempts until a person connects.
PAUSING = (FAILED_AUTH, FAILED_HOST_KEY)


def _clock_text(moment: float) -> str:
    return timeutil.clock(moment, seconds=True)


class SessionUnavailable(Exception):
    """No live session, and none may be opened right now. Says why, for a person."""

    def __init__(self, message: str, reason: str, retry_at: Optional[float] = None):
        super().__init__(message)
        self.message = message
        #: off | not_configured | paused | waiting | failed
        self.reason = reason
        self.retry_at = retry_at


class RemoteSession:
    def __init__(self, config, settings=None,
                 on_change: Optional[Callable[[Optional[SSHManager]], None]] = None,
                 factory: Optional[Callable[..., Any]] = None,
                 clock: Callable[[], float] = time.time):
        self.config = config
        self.settings = settings
        self.on_change = on_change
        self.factory = factory or SSHManager
        self.clock = clock
        self.manager = None
        self._lock = threading.Lock()
        self.failures = 0
        self.last_failure_at: Optional[float] = None
        self.last_error = ''
        self.last_error_kind: Optional[str] = None
        self.next_attempt_at = 0.0
        #: No login of ours is allowed until a person connects.
        self.paused = False
        self.last_success_at: Optional[float] = None
        #: The refused login was rsync's own, which offers less than this session does.
        self.refused_sync = False
        #: Told when the hold on logins starts or ends. Reads the state itself.
        self.on_hold_change: Optional[Callable[[], None]] = None

    # ------------------------------------------------------------ reading

    def auto_connect(self) -> bool:
        if self.settings is None:
            return True
        try:
            return self.settings.get_bool('SSH_AUTO_CONNECT', True)
        except Exception:  # noqa: BLE001 - the default is on
            return True

    def alive(self) -> bool:
        manager = self.manager
        if manager is None:
            return False
        check = getattr(manager, 'is_alive', None)
        return bool(check()) if check is not None else bool(getattr(manager, 'connected', False))

    def logins_on_hold(self) -> str:
        """Why nothing may log in to the remote server now, or '' when it may.

        Reads memory only, so it can be asked as often as needed.
        """
        return self._failure_text() if self.paused else ''

    def status(self) -> Dict[str, Any]:
        # An open session outlives a login that is refused from now on. Shown as
        # connected, it would hide why every sync waits.
        connected = self.alive() and not self.paused
        now = self.clock()

        def iso(moment: Optional[float]) -> Optional[str]:
            if not moment or moment <= now:
                return None
            return datetime.fromtimestamp(moment, timezone.utc).isoformat()

        failing = not connected and self.last_failure_at is not None
        return {
            'connected': connected,
            'auto_connect': self.auto_connect(),
            'host': (self.config.get('REMOTE_IP') if self.config else '') or '',
            'last_error': '' if connected else self.last_error,
            'last_error_kind': None if connected else self.last_error_kind,
            'paused': self.paused,
            #: When it tries again by itself (None when paused or not failing).
            'retry_at': iso(self.next_attempt_at) if failing and not self.paused else None,
            #: When a person may press Connect again.
            'manual_retry_at': iso(self._manual_allowed_at()) if failing else None,
        }

    # ------------------------------------------------------------ opening

    def ensure(self):
        """A live session, opening one with the saved login if that is allowed now."""
        if self.alive():
            return self.manager
        if not self.auto_connect():
            raise SessionUnavailable(
                'Not connected to the remote server. Auto-connect is off, so connect by hand.',
                'off')
        ok, message = self._connect(manual=False)
        if ok:
            return self.manager
        raise SessionUnavailable(message, self._reason(), self._retry_at())

    def connect(self) -> Tuple[bool, str]:
        """A person pressed Connect, in Settings or on the Explore page."""
        return self._connect(manual=True)

    def _connect(self, manual: bool) -> Tuple[bool, str]:
        # One attempt at a time. Whoever waited here finds the session the
        # first one opened, or the reason it could not, and does not try again.
        with self._lock:
            before = self.paused
            answer = self._try(manual)
            changed = self.paused != before
        if changed:
            self._say_hold()
            self._hold_changed()
        return answer

    def login_refused(self, kind: Optional[str], message: str, started: float,
                      by_sync: bool = False) -> None:
        """A login of rsync (`by_sync`) or of the transfer server's set-up was refused.

        `started` is when that login began: one that began before the last good
        login says nothing about the login a person has corrected since.
        """
        if kind not in PAUSING:
            return
        with self._lock:
            if self.last_success_at is not None and started <= self.last_success_at:
                return
            before = self.paused
            self._note_failure(kind, message, by_sync)
        telemetry.event(log, 'login.refused', 'The remote server refused a login',
                        telemetry.FAILED, reason=message or kind, level=logging.WARNING,
                        facts={'kind': kind, 'login_of': 'sync' if by_sync else 'fast transfer set-up'})
        if not before:
            self._say_hold()
            self._hold_changed()

    def _try(self, manual: bool) -> Tuple[bool, str]:
        """One attempt, when the rules allow one. The caller holds the lock."""
        # While logins are on hold a person's Connect must try the login
        # itself: a session that is still open proves nothing about it.
        if self.alive() and not (manual and self.paused):
            return True, 'Connected'
        now = self.clock()
        if manual:
            allowed = self._manual_allowed_at()
            if now < allowed:
                return False, (f"{self._failure_text()} To keep the remote server from "
                               f"banning this address, the next try is allowed at "
                               f"{_clock_text(allowed)}.")
        else:
            if self.paused:
                return False, (f"{self._failure_text()} Automatic connecting is paused "
                               f"so repeated attempts cannot get this address banned. "
                               f"Check the login, then connect by hand.")
            if now < self.next_attempt_at:
                return False, (f"{self._failure_text()} Trying again at "
                               f"{_clock_text(self.next_attempt_at)}.")

        host = self.config.get('REMOTE_IP')
        username = self.config.get('REMOTE_USER')
        if not host or not username:
            return False, 'No remote server is configured (REMOTE_IP and REMOTE_USER).'

        manager = self.factory(
            host, username, self.config.get('REMOTE_PASSWORD', '') or '',
            self.config.get('SSH_KEY_PATH', '') or '',
            host_key_policy=self.config.get('SSH_HOST_KEY_CHECKING', 'accept-new'),
            known_hosts_file=self.config.get('SSH_KNOWN_HOSTS_FILE', ''))
        how = 'by hand' if manual else 'automatically'
        began = time.monotonic()
        connected = manager.connect()
        logged_in('browse session', how_it_went(connected, getattr(manager, 'last_error_kind', None)),
                  seconds=time.monotonic() - began)
        if not connected:
            self._note_failure(getattr(manager, 'last_error_kind', None),
                               getattr(manager, 'last_error', ''))
            telemetry.event(
                log, 'login.failed', f'Could not connect to the remote server ({how})',
                telemetry.FAILED, reason=self.last_error, level=logging.WARNING,
                facts={'how': how, 'kind': self.last_error_kind, 'failure_number': self.failures,
                       'stops_automatic_tries': self.paused})
            return False, self._failure_text()

        previous, self.manager = self.manager, manager
        failed_before, self.failures = self.failures, 0
        self.last_failure_at = None
        self.last_error = ''
        self.last_error_kind = None
        self.next_attempt_at = 0.0
        self.last_success_at = self.clock()
        self.paused = False
        if previous is not None and previous is not manager:
            # The old one, dead or not, is closed rather than left open.
            try:
                previous.disconnect()
            except Exception:  # noqa: BLE001 - already closed
                pass
        telemetry.event(log, 'login.opened', f'Connected to the remote server ({how})',
                        facts={'how': how, 'failures_before': failed_before,
                               'replaced_a_session': previous is not None})
        self._changed()
        return True, 'Connected'

    def _note_failure(self, kind: Optional[str], message: str, by_sync: bool = False) -> None:
        now = self.clock()
        self.failures += 1
        self.last_failure_at = now
        self.last_error = message or 'Connection failed'
        self.last_error_kind = kind
        self.refused_sync = by_sync
        self.next_attempt_at = now + RETRY_DELAYS[min(self.failures, len(RETRY_DELAYS)) - 1]
        if kind in PAUSING:
            self.paused = True

    def disconnect(self) -> None:
        """A person closed the session. Auto-connect may open it again when needed."""
        with self._lock:
            manager, self.manager = self.manager, None
            if manager is not None:
                try:
                    manager.disconnect()
                except Exception:  # noqa: BLE001 - already closed
                    pass
        log.info('The session with the remote server was closed by hand')
        self._changed()

    # ------------------------------------------------------------ helpers

    def _say_hold(self) -> None:
        if self.paused:
            telemetry.event(log, 'login.hold_started', 'No more logins until a person connects',
                            telemetry.FAILED, reason=self._failure_text(), level=logging.WARNING)
        else:
            telemetry.event(log, 'login.hold_ended', 'Logins are allowed again')

    def _manual_allowed_at(self) -> float:
        if self.last_failure_at is None:
            return 0.0
        return self.last_failure_at + MANUAL_SPACING.get(self.last_error_kind,
                                                         MANUAL_SPACING_OTHER)

    def _failure_text(self) -> str:
        if self.last_error_kind == FAILED_AUTH:
            if self.refused_sync:
                # Connect can work while this one is still refused, so say which.
                return (f"The remote server refused the login of a sync ({self.last_error}). "
                        f"Syncs log in with a key, never with the password.")
            return f"The remote server refused the login ({self.last_error})."
        if self.last_error_kind == FAILED_HOST_KEY:
            return f"{self.last_error}; not connecting to it."
        return f"Could not reach the remote server ({self.last_error or 'no answer'})."

    def _reason(self) -> str:
        if self.paused:
            return 'paused'
        if self.last_failure_at is not None and self.clock() < self.next_attempt_at:
            return 'waiting'
        return 'failed'

    def _retry_at(self) -> Optional[float]:
        if self.paused:
            return self._manual_allowed_at()
        return self.next_attempt_at or None

    def _changed(self) -> None:
        if self.on_change is None:
            return
        try:
            self.on_change(self.manager)
        except Exception:  # noqa: BLE001
            log.exception('Could not hand the new session to the routes')

    def _hold_changed(self) -> None:
        if self.on_hold_change is None:
            return
        try:
            self.on_hold_change()
        except Exception:  # noqa: BLE001
            log.exception('Could not say that logins are on hold, or allowed again')
