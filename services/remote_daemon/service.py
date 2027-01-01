#!/usr/bin/env python3
"""
Owning the transfer server on the remote host from here.

Install it, start and stop it, ask how it is, and take it away again. Everything
it runs is generated on this machine and pushed, so there is never a question of
what is over there — and taking it away is a complete statement rather than a
best guess. See `layout.py` for the list of everything installed.

The control channel is SSH, which is the right tool for it: the payload is a few
kilobytes of configuration, so the speed ceiling that started this whole project
is irrelevant here, and it keeps working when the transfer server itself is
unreachable — which is exactly when it is needed.

Supervision is not written here. The account already permits services that
restart on failure and survive a reboot, and every other application on that
host is run that way. A supervisor of our own would need a supervisor.

SECURITY
- The password is generated here, never chosen, and kept in a file this
  application owns at owner-only permissions. It is pushed over the file
  transfer channel, never on a command line.
- The address allowed to connect comes from the environment file and is never
  written to the database, never returned to a browser, and never logged.
- Every library is published read only, so nothing can be written, replaced or
  deleted through this channel.
"""

import logging
import os
import secrets
import stat
import threading
import time
from contextlib import contextmanager
from typing import Callable, Dict, List, Optional, Tuple

from ssh import SSHManager

from telemetry import afresh
from telemetry.meters import how_it_went, logged_in

from . import layout, probe, records, render

logger = logging.getLogger(__name__)

#: Where the generated password is kept on this machine. It sits beside the
#: managed known_hosts file and for the same reason: it is neither a constant an
#: operator sets nor a preference they change, but a credential this application
#: generates and owns. Excluded from version control.
SECRET_FILENAME = 'dragoncp_rsyncd.secret'

#: How long a health answer is reused. Long enough that a batch of queued
#: transfers asks once rather than once each; short enough that the panel is not
#: reporting yesterday's news.
PROBE_CACHE_SECONDS = 20.0

#: How long an on-demand server is left up after the last job that used it.
#:
#: Every sync uses it twice a moment apart: the safety check's dry run, then the
#: copy. Stopping it the instant the dry run ended meant one login to stop it
#: and, about a tenth of a second later, another to start it again, with its
#: start-up checks: 12 to 16 seconds of every sync, measured on production. A
#: batch of webhooks did the same between each of its syncs. Two minutes covers
#: both, and the port is still closed for all but minutes of a day.
IDLE_GRACE_SECONDS = 120.0

#: Written when this instance uses the server, removed once it is stopped or left
#: to the other instance. If DragonCP restarts in between, the timer is gone with
#: the process; this is how the next start knows it left the server up and still
#: owes it a stop, also when the switch was turned off since. Beside the password
#: file, one per checkout, and not in version control, for the same reason.
IDLE_MARKER_FILENAME = 'dragoncp_rsyncd.idle'

#: What the idle stop's command answers when another instance is copying.
IN_USE_ELSEWHERE = 75

#: Every remote command is prefixed with this. A non-interactive session usually
#: has the user service manager's address set already, but "usually" is not a
#: property to build the start button on.
_USER_ENV = 'export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"; '


def _app_dir() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class RemoteDaemonError(Exception):
    """Something went wrong that the operator needs to read."""


class RemoteDaemonService:
    """Install, control and inspect the transfer server on the remote host."""

    def __init__(self, config, settings_service):
        self.config = config
        self.settings = settings_service
        self._probe_cache: Optional[Tuple[float, probe.ProbeResult]] = None
        self._lock = threading.Lock()
        #: The state of the last answer, to say when it changes.
        self._last_answer: Optional[str] = None
        # Held while a transfer is deciding to use the server, and while the
        # idle shutdown decides to stop it. Separate from the cache lock, which
        # is taken for microseconds; this one is held across SSH round trips.
        self._use_lock = threading.RLock()
        # The stop that is waiting for the grace period, if one is.
        self.idle_grace = IDLE_GRACE_SECONDS
        self._idle_lock = threading.Lock()
        self._idle_timer: Optional[threading.Timer] = None
        self._idle_generation = 0
        self._idle_due_at: Optional[float] = None
        # Whether this instance had the server running and has not seen it
        # stopped since. The switch can be turned off while a copy uses it.
        self._used = False
        #: The app's RemoteSession: whether a login is allowed now, and who is
        #: told when one is refused. None in tests.
        self.remote_logins = None

    # ---- configuration ----------------------------------------------------

    @property
    def host(self) -> str:
        return (self.config.get('REMOTE_IP') or '').strip()

    @property
    def port(self) -> int:
        try:
            return int(str(self.settings.get('RSYNC_DAEMON_PORT')).strip())
        except (TypeError, ValueError):
            return 0

    @property
    def access_mode(self) -> str:
        mode = (self.settings.get('FAST_TRANSPORT_ACCESS_MODE') or '').strip().lower()
        return mode if mode in (render.ACCESS_RESTRICTED, render.ACCESS_PASSWORD_ONLY) \
            else render.ACCESS_RESTRICTED

    @property
    def allowed_address(self) -> str:
        """
        The one address permitted to connect.

        Read from the environment file only. It is never copied into the
        database and never returned to a browser — the operator treats it as
        private, and a value that exists in one place is a value that can only
        leak from one place.
        """
        return (self.config.get('RSYNC_DAEMON_ALLOWED_IP') or '').strip()

    @property
    def start_at_boot(self) -> bool:
        """
        Whether the service is registered to come up on its own.

        Off by default. The transfer server only needs to be listening while a
        transfer is running, and a port that is open for minutes a day is a much
        smaller thing to defend than one that is open always.
        """
        return (self.settings.get('FAST_TRANSPORT_LIFECYCLE') or '').strip().lower() == 'always'

    def module_roots(self) -> List[Tuple[str, str]]:
        return layout.module_roots(self.settings)

    def configured(self) -> Tuple[bool, str]:
        """Whether there is enough here to install anything."""
        if not self.host:
            return False, 'No remote host is configured'
        if not self.port:
            return False, 'No port is configured for the transfer server'
        if not self.module_roots():
            return False, 'No media directories are configured on the remote host'
        if self.access_mode == render.ACCESS_RESTRICTED and not self.allowed_address:
            return False, (
                'No allowed address is set. Add RSYNC_DAEMON_ALLOWED_IP to the '
                'environment file, or switch to password-only access.'
            )
        return True, ''

    def switched_on(self) -> bool:
        """Whether transfers are meant to take this route: switched on and set up.

        Read from settings and the password file only; nothing is asked of the
        remote server. `route_for` says whether it actually works right now.
        """
        if not self.settings.get_bool('FAST_TRANSPORT_ENABLED'):
            return False
        configured, _ = self.configured()
        return bool(configured and self.password(create=False))

    # ---- the generated password -------------------------------------------

    def _secret_file(self) -> str:
        return os.path.join(_app_dir(), SECRET_FILENAME)

    def password(self, create: bool = True) -> str:
        """
        The transfer server's password, generated on first use.

        Generated rather than chosen: this is the credential protecting a
        read-only view of the media library, and the one way it becomes weak is
        someone picking it.
        """
        path = self._secret_file()
        if os.path.exists(path):
            try:
                with open(path, 'r', encoding='utf-8') as handle:
                    existing = handle.read().strip()
                if existing:
                    return existing
            except OSError as error:
                raise RemoteDaemonError(f"Could not read the stored password: {error}")
        if not create:
            return ''
        return self.rotate_password()

    def rotate_password(self) -> str:
        """Generate and store a new password. Reinstall is what applies it."""
        logger.info('A new password for the transfer server is made')
        path = self._secret_file()
        value = secrets.token_urlsafe(32)
        try:
            # Created owner-only from the outset rather than chmod'ed afterwards,
            # so the secret never exists at the umask's default permissions.
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'w') as handle:
                # Narrowed BEFORE the secret is written, not after. The mode
                # passed to os.open only applies when the file is created, so
                # rotating over an existing world-readable file would otherwise
                # write the new password into it at the old permissions and only
                # narrow them afterwards — a window a crash can stop inside.
                os.fchmod(handle.fileno(), 0o600)
                handle.write(value + '\n')
        except OSError as error:
            raise RemoteDaemonError(f"Could not store the password: {error}")
        return value

    def _password_state(self) -> Tuple[bool, Optional[str]]:
        """
        Whether a password is stored, and what is wrong if something is.

        Returns (stored, problem). "Not generated yet" and "generated but this
        process cannot read it" are different situations needing different
        actions, and collapsing both to False said "no password" about a file
        sitting right there — while the security check beside it, which only
        stats the file, went on reporting it as fine.
        """
        path = self._secret_file()
        if not os.path.exists(path):
            return False, None
        try:
            self.password(create=False)
            return True, None
        except RemoteDaemonError as error:
            return True, str(error)

    def password_file_ok(self) -> bool:
        """rsync refuses a password file others can read, and so should we."""
        path = self._secret_file()
        try:
            mode = os.stat(path).st_mode
        except OSError:
            return False
        return not (mode & (stat.S_IRWXG | stat.S_IRWXO))

    # ---- the SSH control channel ------------------------------------------

    @contextmanager
    def _ssh(self):
        """
        A connection for one operation.

        Deliberately not the browse session. That one only exists while an
        operator has connected in the UI, and the checks and restarts here run
        from background threads with nobody watching. It keeps that session's
        most important rule: after a refused login nothing logs in until a
        person connects.
        """
        logins = self.remote_logins
        held = logins.logins_on_hold() if logins is not None else ''
        if held:
            raise RemoteDaemonError(held)
        started = time.time()
        manager = SSHManager(
            self.host,
            self.config.get('REMOTE_USER'),
            self.config.get('REMOTE_PASSWORD', ''),
            self.config.get('SSH_KEY_PATH', ''),
            host_key_policy=self.config.get('SSH_HOST_KEY_CHECKING', 'accept-new'),
            known_hosts_file=self.config.get('SSH_KNOWN_HOSTS_FILE', ''),
        )
        connected = manager.connect()
        logged_in('fast transfer set-up',
                  how_it_went(connected, getattr(manager, 'last_error_kind', None)),
                  seconds=time.time() - started)
        if not connected:
            if logins is not None:
                logins.login_refused(getattr(manager, 'last_error_kind', None),
                                     getattr(manager, 'last_error', ''), started)
            raise RemoteDaemonError(
                'Could not reach the remote host over SSH. Check the host, user and key.'
            )
        try:
            yield manager
        finally:
            manager.disconnect()

    @staticmethod
    def _run(ssh, command: str) -> Tuple[int, str, str]:
        return ssh.execute_command(_USER_ENV + command)

    @staticmethod
    def _home(ssh) -> str:
        code, out, _ = ssh.execute_command('printf %s "$HOME"')
        home = (out or '').strip()
        if code != 0 or not home:
            raise RemoteDaemonError('Could not determine the remote home directory')
        return home

    @staticmethod
    def _rsync_binary(ssh) -> str:
        code, out, _ = ssh.execute_command('command -v rsync')
        binary = (out or '').strip().splitlines()[0] if out else ''
        if code != 0 or not binary:
            raise RemoteDaemonError('rsync is not installed on the remote host')
        return binary

    # ---- what address does the remote see us as ---------------------------

    def detect_address(self) -> str:
        """
        Ask the remote host which address our connection arrives from.

        This is why the address never has to be typed or looked up anywhere: the
        far end already knows it, and asking it is both exact and private — the
        value is never sent to a third party to be told what it is.
        """
        with self._ssh() as ssh:
            code, out, _ = ssh.execute_command(
                'printf %s "${SSH_CONNECTION%% *}"'
            )
            address = (out or '').strip()
            if code != 0 or not address:
                raise RemoteDaemonError(
                    'The remote host did not report the address this connection came from'
                )
            return address

    # ---- install and remove ------------------------------------------------

    @records.told('fast_server.installed', 'Installing the transfer server')
    def install(self) -> Tuple[bool, str]:
        """
        Generate everything, push it, register the service and start it.

        Safe to run repeatedly — it is how a configuration change is applied, so
        it overwrites rather than refusing when something is already there.
        """
        ok, why = self.configured()
        if not ok:
            return False, why

        roots = self.module_roots()
        password = self.password()

        with self._ssh() as ssh:
            home = self._home(ssh)
            binary = self._rsync_binary(ssh)

            missing = self._missing_roots(ssh, roots)
            if missing:
                return False, (
                    'These media directories do not exist on the remote host: '
                    + ', '.join(missing)
                )

            # SECURITY: shell-quoted like every other remote path in this
            # application. The home directory is not attacker-controlled today,
            # but the rule exists so that no path reaches a remote shell
            # unquoted — and an exception is how the rule stops being one.
            directory = ssh._quote_remote_path(layout.remote_dir(home))
            units = ssh._quote_remote_path(layout.unit_dir(home))
            code, _, err = self._run(
                ssh, f'mkdir -p {directory} {units} && chmod 700 {directory}'
            )
            if code != 0:
                return False, f"Could not create the remote directory: {err or code}"

            files = [
                (layout.conf_path(home),
                 render.render_conf(home, self.port, self.access_mode,
                                    self.allowed_address, roots), 0o600),
                (layout.secrets_path(home), render.render_secrets(password), 0o600),
                (layout.unit_path(home),
                 render.render_unit(home, binary, self.port), 0o644),
            ]
            for path, content, mode in files:
                written, error = ssh.write_file(path, content, mode)
                if not written:
                    return False, f"Could not write {path}: {error}"

            code, _, err = self._run(ssh, 'systemctl --user daemon-reload')
            if code != 0:
                return False, f"Could not register the service: {err or code}"

            # Registering it to start on its own is a separate decision from
            # installing it, so that "only while transfers run" is a real
            # setting rather than something an operator has to remember to undo.
            action = 'enable' if self.start_at_boot else 'disable'
            code, _, err = self._run(ssh, f'systemctl --user {action} {layout.UNIT_NAME}')
            if code != 0:
                return False, (
                    f"Installed, but could not set it to {action} at boot: {err or code}. "
                    'Its start-up behaviour is not what the settings say.'
                )

            code, _, err = self._run(ssh, f'systemctl --user restart {layout.UNIT_NAME}')
            if code != 0:
                return False, f"Installed, but the transfer server would not start: {err or code}"

        self._forget_probe()
        result = self._probe_now(retries=3)

        # Installing starts it so the result can be verified, but on demand
        # means on demand: an install with nothing to transfer must not leave a
        # port listening. Released after the check, not before it.
        released = False
        shutdown_failed = False
        if not self.start_at_boot:
            # Whether it actually stopped, not merely whether we asked. `release`
            # swallows a failed stop on purpose — it is housekeeping that runs
            # after a transfer and must not raise — so taking the attempt as the
            # answer told operators the port was closed when it was still open.
            released = self._release(lambda: False, spare_others=False)
            shutdown_failed = not released

        # A shutdown that did not happen is not a successful install of an
        # on-demand server. Everything was written and the service runs, but the
        # port is open when the configured lifecycle says it should be closed —
        # which is the one part of this an operator chose for security reasons.
        # Reported as a failure so it reaches them in red and is recorded as
        # such, with the message carrying what did work.
        if shutdown_failed:
            return False, (
                'Installed and working, but it could not be stopped again '
                'afterwards, so its port is still open. It is set to run only '
                'while transfers need it — stop it by hand, or set it to run '
                'always if that is what you want.'
            )

        # The tense matters. After the release above it is no longer answering,
        # and saying that it is sends an operator to look for a listening port
        # that this method just closed on purpose.
        if result.ok:
            return True, (
                'The transfer server is installed and working. It is stopped again '
                'until a transfer needs it.'
                if released else 'The transfer server is installed and answering'
            )
        if result.state == probe.BLOCKED:
            return True, (
                'Installed, but it refused this address. '
                'Check the allowed address, or switch to password-only access.'
            )
        return True, f"Installed, but it did not answer: {result.detail}"

    def _missing_roots(self, ssh, roots: List[Tuple[str, str]]) -> List[str]:
        """
        Which libraries point at something that is not there.

        Publishing a path that does not exist produces a transfer server that
        starts cleanly and then fails every transfer, which is a much worse thing
        to debug than a refusal at install time.
        """
        missing = []
        for name, root in roots:
            quoted = ssh._quote_remote_path(root)
            code, _, _ = ssh.execute_command(f'test -d {quoted}')
            if code != 0:
                missing.append(name)
        return missing

    @records.told('fast_server.removed', 'Removing the transfer server')
    def uninstall(self) -> Tuple[bool, str]:
        """
        Stop it, unregister it, and remove everything this application put there.

        Removes exactly the paths `layout.installed_paths` lists. Written at the
        same time as the installer, because an installer that can leave things
        behind on a machine we have no root on is the thing worth being careful
        about.
        """
        with self._ssh() as ssh:
            home = self._home(ssh)

            # Refuse to remove the configuration while the service is still up.
            # Deleting the files under a running daemon leaves a listener with
            # no configuration to inspect and no unit to stop it by — the worst
            # of both, and it used to be reported as a successful removal.
            code, _, err = self._run(ssh, f'systemctl --user stop {layout.UNIT_NAME}')
            if code != 0:
                return False, (
                    f"Could not stop the transfer server, so nothing was removed: "
                    f"{err or code}"
                )
            if self._probe_now().running:
                return False, (
                    'The transfer server is still answering after being asked to '
                    'stop, so nothing was removed.'
                )
            # It is stopped, so no stop is owed. Left armed, the idle timer
            # logged in up to two minutes later to stop a unit that is gone,
            # and its marker had the next start of DragonCP do it once more.
            self._cancel_idle_stop()

            code, _, err = self._run(ssh, f'systemctl --user disable {layout.UNIT_NAME}')
            # Not fatal — the service is already stopped and the files are about
            # to go — but not silent either. A failed disable leaves the boot
            # link behind pointing at a unit that will not exist, which the
            # service manager complains about on every start until somebody
            # removes it by hand. Reported in the result rather than swallowed.
            disable_problem = '' if code == 0 else (err or f'exit {code}')

            for path in layout.installed_paths(home):
                quoted = ssh._quote_remote_path(path)
                code, _, err = ssh.execute_command(f'rm -rf {quoted}')
                if code != 0:
                    return False, f"Could not remove {path}: {err or code}"
            self._run(ssh, 'systemctl --user daemon-reload')

            leftovers = []
            for path in layout.installed_paths(home):
                quoted = ssh._quote_remote_path(path)
                code, _, _ = ssh.execute_command(f'test -e {quoted}')
                if code == 0:
                    leftovers.append(path)

        self._forget_probe()
        if leftovers:
            return False, 'Some files could not be removed: ' + ', '.join(leftovers)
        if disable_problem:
            # Reported as NOT successful, even though the files did go. Something
            # this application installed is still registered with the service
            # manager and needs a person, and a green toast plus a successful
            # activity entry is how that gets forgotten. The message carries the
            # nuance the flag cannot.
            return False, (
                'The transfer server\'s files were removed, but its start-at-boot '
                f'registration could not be cancelled ({disable_problem}). The service '
                'manager will report a missing unit until it is removed by hand.'
            )
        return True, 'The transfer server was removed from the remote host'

    # ---- run control -------------------------------------------------------

    @records.told('fast_server.started', 'Starting the transfer server')
    def start(self) -> Tuple[bool, str]:
        return self._service_action('start', 'started')

    @records.told('fast_server.stopped', 'Stopping the transfer server')
    def stop(self, spare_others: bool = False) -> Tuple[bool, str]:
        """
        Stop it. With `spare_others`, only when nobody is connected to it.

        The look and the stop are one remote command, so no extra login. An
        instance that finds the other one connected owes no stop any more: the
        other one is using the server, and stops it after its own last copy.
        """
        if not spare_others:
            return self._service_action('stop', 'stopped')
        with self._ssh() as ssh:
            code, _, err = self._run(ssh, (
                f"if ss -Htn state established '( sport = :{self.port} )' 2>/dev/null "
                f"| grep -q .; then exit {IN_USE_ELSEWHERE}; fi; "
                f"systemctl --user stop {layout.UNIT_NAME}"))
        if code == IN_USE_ELSEWHERE:
            self._cancel_idle_stop()
            self._used = False
            return False, records.ELSEWHERE
        if code != 0:
            return False, f"Could not stop the transfer server: {err or code}"
        self._forget_probe()
        self._cancel_idle_stop()
        self._used = False
        return True, 'The transfer server was stopped'

    @records.told('fast_server.restarted', 'Restarting the transfer server')
    def restart(self) -> Tuple[bool, str]:
        return self._service_action('restart', 'restarted')

    def _service_action(self, action: str, past: str) -> Tuple[bool, str]:
        with self._ssh() as ssh:
            code, _, err = self._run(ssh, f'systemctl --user {action} {layout.UNIT_NAME}')
            if code != 0:
                return False, f"Could not {action} the transfer server: {err or code}"
        self._forget_probe()
        if action == 'stop':
            # Stopped by hand or by the idle stop: either way no stop is owed.
            self._cancel_idle_stop()
            self._used = False
            return True, f"The transfer server was {past}"
        result = self._probe_now(retries=3)
        # Kept, so the caller that asked for the start does not ask the server
        # the same question again a moment later.
        self._remember_probe(result)
        if result.ok:
            return True, f"The transfer server was {past} and is answering"
        return True, f"The transfer server was {past}, but it is not answering: {result.detail}"

    def ensure_running(self) -> Tuple[bool, str]:
        """
        Make it answer if it can, with one bounded attempt.

        Used before a transfer. One attempt, not a retry loop: a transfer
        waiting on a server that is never coming back should fall through to the
        route that works, not sit there.

        Holds the use lock, so a transfer starting can never interleave with the
        idle shutdown in `release`.
        """
        with self._use_lock:
            # Something is about to use it, so a stop that was waiting for it
            # to go idle is off. Whoever uses it releases it again afterwards.
            self._drop_idle_timer()
            self._used = True
            if not self.start_at_boot:
                self._note_stop_owed()
            result = self.health()
            if result.ok:
                return True, 'Ready'
            if result.state in (probe.BLOCKED, probe.AUTH_FAILED):
                # It is up and it is refusing us. Restarting a service that is
                # running perfectly well cannot change its mind, and doing it
                # anyway would throw away what the check established.
                return False, result.detail
            started, message = self.start()
            if not started:
                return False, message
            # `start` has just asked the server, up to three times, and kept
            # the answer. Until 2.4.5 it was thrown away and asked for again
            # here, which cost every sync a second connection for nothing.
            return self.health().ok, message

    def release(self, still_needed: Callable[[], bool]) -> bool:
        """
        Switch it off after a dry run or a transfer, if this instance uses it:
        not at once, but `IDLE_GRACE_SECONDS` after the last job that used it,
        so the next job finds it running. Using it again calls the stop off.

        An instance that never used the server does not stop it either.
        Production and the beta share one remote server, and the other one may be
        copying through it. The switch alone does not say so: turned off during
        a copy, the server that copy used still has to be stopped.
        """
        if not self.settings.get_bool('FAST_TRANSPORT_ENABLED') and not self._used:
            return False
        if self.start_at_boot:
            # Told to stay up. Nothing to do.
            return False
        if self.idle_grace <= 0:
            return self._release(still_needed)
        self._schedule_idle_stop(still_needed)
        # Not stopped now: it stops when the grace period ends with nothing
        # needing it.
        return False

    # ---- the stop that waits for the grace period ---------------------------

    def _idle_marker(self) -> str:
        return os.path.join(_app_dir(), IDLE_MARKER_FILENAME)

    def _schedule_idle_stop(self, still_needed: Callable[[], bool]) -> None:
        """
        Stop the server `idle_grace` seconds from now, unless it is used again.

        Each release starts the wait over, so the grace period runs from the
        end of the last job. `still_needed` is asked when the wait ends, not
        now: what matters is whether anything needs the server then.
        """
        with self._idle_lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
            self._idle_generation += 1
            timer = threading.Timer(self.idle_grace, afresh(self._idle_stop),
                                    args=(self._idle_generation, still_needed))
            timer.daemon = True
            self._idle_timer = timer
            self._idle_due_at = time.time() + self.idle_grace
            timer.start()
        self._note_stop_owed()

    def _note_stop_owed(self) -> None:
        if os.path.exists(self._idle_marker()):
            return
        try:
            with open(self._idle_marker(), 'w', encoding='utf-8') as handle:
                handle.write(f"{time.time():.0f}\n")
        except OSError as error:
            logger.warning(f"Could not note the pending transfer server stop: {error}")

    def _drop_idle_timer(self) -> None:
        with self._idle_lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
            self._idle_timer = None
            self._idle_due_at = None
            self._idle_generation += 1

    def _cancel_idle_stop(self) -> None:
        """No stop is owed any more: it is stopped, or the other instance stops it."""
        self._drop_idle_timer()
        try:
            os.unlink(self._idle_marker())
        except FileNotFoundError:
            pass
        except OSError as error:
            logger.warning(f"Could not clear the pending transfer server stop: {error}")

    def _idle_stop(self, generation: int, still_needed: Callable[[], bool]) -> None:
        """The grace period ended: stop it, if nothing came along in between."""
        # Under the use lock, the one a starting job holds while it calls the
        # stop off: this either runs before that job looks, or sees that it did.
        with self._use_lock:
            with self._idle_lock:
                if generation != self._idle_generation:
                    # Used again, or released again, since this was set.
                    return
                self._idle_timer = None
                self._idle_due_at = None
            # `_release` asks `still_needed`. When something does still need
            # it, that job releases it when it ends, which starts a new wait;
            # when the stop is carried out, `stop` clears the marker.
            self._release(still_needed)

    def idle_stop_in(self) -> Optional[float]:
        """Seconds until the waiting stop, or None when none is waiting."""
        with self._idle_lock:
            due = self._idle_due_at
        return None if due is None else max(0.0, due - time.time())

    def resume_idle_stop(self, still_needed: Callable[[], bool]) -> bool:
        """
        At start-up: if the last run of DragonCP left the server up, start the
        wait for its stop again.

        Only then. An instance that owes no stop must not go and stop a server
        another instance may be copying through. The switch is not asked: turned
        off during a copy, the server that copy used still has to be stopped.
        """
        if self.start_at_boot or not os.path.exists(self._idle_marker()):
            return False
        # So a stop that cannot be made now (`release`) is tried again later.
        self._used = True
        self._schedule_idle_stop(still_needed)
        return True

    def _release(self, still_needed: Callable[[], bool],
                 spare_others: bool = True) -> bool:
        """
        Switch it off once nothing needs it, if it is meant to run on demand.

        Returns True only when the server is actually stopped now — so a caller
        that wants to TELL somebody the port is closed has something truthful to
        read. False covers every other outcome: told to stay up, still needed,
        or the stop failed.

        `still_needed` is asked INSIDE the lock, and starting a transfer takes
        the same lock, so the answer cannot go stale between the question and
        the shutdown. Worst case a transfer whose row does not exist yet finds
        the server stopped and starts it again — a second of SSH, not a failure.

        Never raises. This is housekeeping that runs after a transfer has
        already finished; a server that stays up costs a listening port, and
        that is not worth turning a completed transfer into an error. The return
        value is how a caller learns that anyway.
        """
        if self.start_at_boot:
            # Told to stay up. Nothing to do.
            return False
        try:
            with self._use_lock:
                if still_needed():
                    return False
                # Deliberately NOT conditioned on the health check. `running` is
                # only true for the three answers that prove the daemon spoke to
                # us; an unclassified rsync error reads as not-running while the
                # daemon is listening perfectly well, and an install that had
                # just started it would then skip the shutdown entirely. Asking
                # the service manager to stop something already stopped costs
                # one round trip and always succeeds.
                #
                # But not under a copy of the other instance. `still_needed`
                # knows only this one's transfers, and none of those is running,
                # so whoever is connected now is the other's.
                stopped, _ = self.stop(spare_others=spare_others)
                return stopped
        except Exception as error:  # noqa: BLE001 - housekeeping must not raise
            logger.warning(f"Could not stop the transfer server: {error}")
            return False

    # ---- choosing a route for one transfer --------------------------------

    def route_for(self, source_path: str, trailing_slash: bool = True
                  ) -> Optional[Tuple[str, List[str]]]:
        """
        The address and extra arguments for pulling `source_path` over this
        server, or None to say "use SSH".

        Returns None — meaning fall back — for every reason a transfer might not
        be able to take this route:

          * the operator has not switched it on
          * it is not configured, or no password has been generated
          * the path is not inside a published library, so there is no library
            to ask for. Failing closed here matters: a path we cannot place is
            one we should not be inventing an address for.
          * it is not running, will not accept us, or could not be started

        The caller does not need to know which of those happened; the panel
        already explains it, and a transfer's job is to run, not to diagnose.
        The reason goes into the record `route.chosen`.
        """
        wanted = self.settings.get_bool('FAST_TRANSPORT_ENABLED')
        if not wanted:
            records.route_chosen('The fast transfer server is switched off', wanted)
            return None
        configured, why = self.configured()
        if not configured:
            records.route_chosen(f'Not set up: {why}', wanted)
            return None
        if not self.password(create=False):
            records.route_chosen('No password has been made for it', wanted)
            return None

        placed = layout.source_for(self.settings, source_path)
        if placed is None:
            records.route_chosen('The folder is in none of the libraries it serves', wanted)
            return None
        module, relative = placed

        ready, why = self.ensure_running()
        if not ready:
            records.route_chosen(why or 'It does not answer', wanted)
            return None
        records.route_chosen('', wanted)

        source = layout.daemon_source(self.host, module, relative, trailing_slash)
        return source, [
            f'--port={self.port}',
            '--password-file', self._secret_file(),
        ]

    # ---- health ------------------------------------------------------------

    def health(self, refresh: bool = False) -> probe.ProbeResult:
        """The cached answer to "will it talk to us right now?"."""
        with self._lock:
            cached = self._probe_cache
            if not refresh and cached and (time.monotonic() - cached[0]) < PROBE_CACHE_SECONDS:
                return cached[1]
        result = self._probe_now()
        self._remember_probe(result)
        return result

    def _remember_probe(self, result: probe.ProbeResult) -> None:
        with self._lock:
            self._probe_cache = (time.monotonic(), result)
            before, self._last_answer = self._last_answer, result.state
        records.answer_changed(before, result.state, result.detail)

    def _probe_now(self, retries: int = 1) -> probe.ProbeResult:
        roots = self.module_roots()
        if not roots:
            return probe.ProbeResult(
                probe.UNREACHABLE, 'No media directories are configured')
        module = roots[0][0]
        result = probe.ProbeResult(probe.UNREACHABLE, 'Not checked')
        for attempt in range(max(1, retries)):
            result = probe.probe(self.host, self.port, module, self._secret_file())
            if result.running:
                break
            if attempt + 1 < retries:
                # A service that has just been asked to start needs a moment to
                # bind before a refusal means anything.
                time.sleep(1.0)
        return result

    def _forget_probe(self) -> None:
        with self._lock:
            self._probe_cache = None

    # ---- what the panel shows ---------------------------------------------

    def status(self, refresh: bool = True) -> Dict:
        """
        Everything the remote panel needs, in one answer.

        Reports four separate facts that are easy to conflate and need different
        responses: is it configured, is it installed, is it running, and will it
        talk to us. A server that is running and refusing us is not a server that
        is down, and telling an operator to restart it would waste the finding.
        """
        configured, why = self.configured()
        roots = self.module_roots()
        password_stored, password_problem = self._password_state()

        state: Dict = {
            'configured': configured,
            'configuration_problem': why,
            'host_set': bool(self.host),
            'port': self.port,
            'access_mode': self.access_mode,
            'has_allowed_address': bool(self.allowed_address),
            'start_at_boot': self.start_at_boot,
            # An on-demand server is left up for a short while after the last
            # job, so the next one finds it running. Seconds until it stops.
            'idle_stop_in': self.idle_stop_in(),
            'enabled_for_transfers': self.settings.get_bool('FAST_TRANSPORT_ENABLED'),
            'libraries': [name for name, _ in roots],
            # Never allowed to raise. An unreadable password file is something
            # status exists to REPORT, and reading it here used to happen before
            # the guarded section below — so the one situation the panel most
            # needs to describe was the one that made it return a 500 instead.
            'password_stored': password_stored,
            'password_problem': password_problem,
            # Only meaningful when the file can actually be read; an unreadable
            # one is reported by password_problem instead of being called secure.
            'password_file_secure': self.password_file_ok() and not password_problem,
            'installed': None,
            'service_state': None,
            'service_enabled': None,
            'lifecycle_matches': None,
            'up_to_date': None,
            'address_matches': None,
            'detected_address_differs': None,
            'health': self.health(refresh=refresh).to_dict(),
            'reachable_over_ssh': None,
            'problem': None,
        }

        try:
            with self._ssh() as ssh:
                state['reachable_over_ssh'] = True
                home = self._home(ssh)
                conf = ssh.read_file(layout.conf_path(home))
                unit_present, _, _ = ssh.execute_command(
                    f'test -f {ssh._quote_remote_path(layout.unit_path(home))}')
                state['installed'] = bool(conf) and unit_present == 0

                _, active, _ = self._run(ssh, f'systemctl --user is-active {layout.UNIT_NAME}')
                _, enabled, _ = self._run(ssh, f'systemctl --user is-enabled {layout.UNIT_NAME}')
                state['service_state'] = (active or '').strip() or 'unknown'
                state['service_enabled'] = (enabled or '').strip() or 'unknown'

                # Whether it will come back on its own matches the setting that
                # says it should. This is NOT part of the configuration
                # fingerprint, because it is not in the configuration file — it
                # is a fact about the service manager, so it has to be asked of
                # the service manager. Without this, a server set to "always"
                # but actually disabled reported itself fully up to date and
                # then failed to return after a reboot.
                if state['installed'] and state['service_enabled'] != 'unknown':
                    actually_enabled = state['service_enabled'].startswith('enabled')
                    state['lifecycle_matches'] = actually_enabled == self.start_at_boot

                if conf:
                    expected = render.fingerprint(
                        self.port, self.access_mode, self.allowed_address, roots)
                    matches = render.installed_fingerprint(conf) == expected
                    # A settings change that has not been applied is a settings
                    # change that has not been applied, whichever half of it
                    # drifted.
                    state['up_to_date'] = matches and state['lifecycle_matches'] is not False

                # Ask the far end what address we arrive from and compare it with
                # what the transfer server is told to allow. This is what turns
                # "the fast route stopped working" into "your address changed".
                if self.access_mode == render.ACCESS_RESTRICTED and self.allowed_address:
                    _, seen, _ = ssh.execute_command('printf %s "${SSH_CONNECTION%% *}"')
                    seen = (seen or '').strip()
                    if seen:
                        state['address_matches'] = seen == self.allowed_address
                        state['detected_address_differs'] = seen != self.allowed_address
        except RemoteDaemonError as error:
            state['reachable_over_ssh'] = False
            state['problem'] = str(error)
        except Exception as error:  # noqa: BLE001 - a status call must always answer
            state['reachable_over_ssh'] = False
            state['problem'] = f"Could not inspect the remote host: {error}"

        state['standing_by'] = self._standing_by(state)
        state['summary'] = self._summarise(state)
        return state

    @staticmethod
    def _standing_by(state: Dict) -> bool:
        """
        Stopped only because nothing is transferring, with nothing in the way
        of the next start.

        This is how a server set to run on demand spends most of the day: each
        transfer starts it and the last one to finish stops it. Reporting it as
        "not running" read as a fault when it is the resting state. What the
        status check could establish over SSH all has to hold: installed, its
        settings current, its boot setting as asked, a password to offer it,
        and no sign that our address changed underneath it.
        """
        return bool(
            state.get('installed') is True
            and not state.get('start_at_boot')
            and state.get('service_state') == 'inactive'
            and not state['health']['running']
            and state.get('up_to_date') is not False
            and state.get('lifecycle_matches') is not False
            and not state.get('detected_address_differs')
            and state.get('password_stored')
            and not state.get('password_problem')
        )

    @staticmethod
    def _summarise(state: Dict) -> str:
        """One sentence an operator can act on, in the order that matters."""
        if not state['configured']:
            return state['configuration_problem']
        if state['reachable_over_ssh'] is False:
            return state['problem'] or 'The remote host cannot be reached'
        if not state['installed']:
            return 'Not installed on the remote host yet'
        health = state['health']
        if health['state'] == probe.AUTH_FAILED:
            return ('Running, but it is not accepting our password. Reinstall '
                    'to push the current one.')
        # rsync will not distinguish "you may not see this" from "it is not
        # there", so a refusal is explained from what is known here. The
        # address comes first because it is by far the likelier cause on an
        # installation that was working yesterday. A stopped server would meet
        # the same refusal at its next start, so it is told the same.
        if state.get('detected_address_differs') and not health['ok']:
            return ('This connection now comes from a different address than '
                    'the one it allows. Update the allowed address or switch to '
                    'password-only access.')
        if health['state'] == probe.BLOCKED:
            if state['up_to_date'] is False:
                return ('Running, but with older settings than the ones here. '
                        'Reinstall to apply them.')
            return ('Running, but it will not serve this library. Check the '
                    'allowed address and the configured media directories.')
        if state.get('lifecycle_matches') is False:
            return (
                'It is set to '
                + ('stay off at boot when it should stay on'
                   if state['start_at_boot'] else 'start at boot when it should not')
                + '. Reinstall to apply.'
            )
        if state['up_to_date'] is False:
            return 'Its settings are older than the ones here. Reinstall to apply them.'
        if health['ok']:
            return 'Installed and answering'
        if state.get('standing_by'):
            if not state.get('enabled_for_transfers'):
                return 'Installed and stopped. Transfers use SSH while it is off for them.'
            return 'Ready. It starts for each transfer and stops when they finish.'
        if state['service_state'] == 'active':
            return f"The service is running but not answering: {health['detail']}"
        if state['service_state'] == 'failed':
            return 'It stopped with an error the last time it ran. Press Start to try it.'
        if state['start_at_boot']:
            return 'Not running, though it is set to run all the time. Press Start.'
        return 'Installed but not running'
