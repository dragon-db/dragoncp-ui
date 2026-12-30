#!/usr/bin/env python3
"""
The transfer server on the remote host.

Three things are worth pinning here, and they are the three that would hurt:

  1. Which local paths map to which published library. Getting this wrong sends
     a transfer to the wrong place or, worse, publishes a route to a directory
     that is not a library at all.
  2. What the generated configuration says. The access rule is the main thing
     protecting the media, and it is a generated file — so the generator is
     where it has to be checked.
  3. That the allowed address never leaves this machine through the API. The
     operator treats it as private and it is only useful to us.
"""

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

from flask import Flask

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import auth
import routes.remote_daemon as remote_daemon_routes
from services.remote_daemon import layout, probe, render
from services.remote_daemon.service import RemoteDaemonError, RemoteDaemonService
from tests.test_sync_engine_routes import SIGNED_IN_IDENTITY, SIGNED_IN_PAYLOAD


class FakeSettings:
    def __init__(self, values=None):
        self.values = {
            'MOVIE_PATH': '/srv/media/movies',
            'TVSHOW_PATH': '/srv/media/tv',
            'ANIME_PATH': '/srv/media/anime',
            'RSYNC_DAEMON_PORT': '52314',
            'FAST_TRANSPORT_ACCESS_MODE': 'restricted',
            'FAST_TRANSPORT_LIFECYCLE': 'on_demand',
            'FAST_TRANSPORT_ENABLED': 'false',
        }
        self.values.update(values or {})

    def get(self, key, default=''):
        return self.values.get(key, default)

    def get_bool(self, key, default=False):
        return str(self.values.get(key, default)).strip().lower() in ('1', 'true', 'yes', 'on')


class FakeConfig:
    def __init__(self, values=None):
        self.values = {
            'REMOTE_IP': 'remote.example',
            'REMOTE_USER': 'someone',
            'RSYNC_DAEMON_ALLOWED_IP': '198.51.100.7',
        }
        self.values.update(values or {})

    def get(self, key, default=''):
        return self.values.get(key, default)


# ---------------------------------------------------------------------------
# Mapping a path to a published library
# ---------------------------------------------------------------------------

class SourceMappingTests(unittest.TestCase):
    def setUp(self):
        self.settings = FakeSettings()

    def test_a_path_inside_a_library_maps_to_it(self):
        found = layout.source_for(self.settings, '/srv/media/tv/Example Show/Season 01')
        self.assertEqual(found, ('tvshows', 'Example Show/Season 01'))

    def test_the_library_root_itself_maps_with_an_empty_remainder(self):
        self.assertEqual(layout.source_for(self.settings, '/srv/media/movies'),
                         ('movies', ''))

    def test_a_path_outside_every_library_is_refused(self):
        self.assertIsNone(layout.source_for(self.settings, '/srv/other/thing'))
        self.assertIsNone(layout.source_for(self.settings, '/etc/passwd'))
        self.assertIsNone(layout.source_for(self.settings, ''))

    def test_a_sibling_directory_sharing_a_prefix_is_not_inside(self):
        # /srv/media/tv-archive starts with /srv/media/tv as a STRING but is a
        # different directory. A prefix test would publish a route into it.
        self.assertIsNone(
            layout.source_for(self.settings, '/srv/media/tv-archive/Example Show'))

    def test_a_library_with_no_directory_configured_is_not_published(self):
        settings = FakeSettings({'ANIME_PATH': ''})
        names = [name for name, _ in layout.module_roots(settings)]
        self.assertEqual(names, ['movies', 'tvshows'])
        # And nothing maps into it, rather than mapping to the filesystem root.
        self.assertIsNone(layout.source_for(settings, '/anything'))

    def test_trailing_slashes_do_not_change_the_answer(self):
        settings = FakeSettings({'MOVIE_PATH': '/srv/media/movies/'})
        self.assertEqual(layout.source_for(settings, '/srv/media/movies/A Film (2024)'),
                         ('movies', 'A Film (2024)'))

    def test_the_source_address_keeps_the_path_as_written(self):
        # Media names carry spaces, brackets and ampersands. The address form
        # used here has no encoding layer, so they must survive untouched.
        address = layout.daemon_source(
            'remote.example', 'tvshows', 'Alpha & Bravo [2024]/S01E01.mkv')
        self.assertEqual(
            address, 'dragoncp@remote.example::tvshows/Alpha & Bravo [2024]/S01E01.mkv')

    def test_the_trailing_slash_is_the_callers_decision(self):
        # To rsync, "source/" means the CONTENTS of a folder and "source" means
        # the folder itself, landing inside the destination. Getting it wrong
        # nests a season inside itself, so neither can be the silent default.
        self.assertEqual(
            layout.daemon_source('remote.example', 'tvshows', 'Example Show'),
            'dragoncp@remote.example::tvshows/Example Show')
        self.assertEqual(
            layout.daemon_source('remote.example', 'tvshows', 'Example Show', True),
            'dragoncp@remote.example::tvshows/Example Show/')
        self.assertEqual(layout.daemon_source('remote.example', 'movies'),
                         'dragoncp@remote.example::movies')
        self.assertEqual(layout.daemon_source('remote.example', 'movies', '', True),
                         'dragoncp@remote.example::movies/')

    def test_an_address_splits_back_into_the_library_root_and_the_folder(self):
        address = layout.daemon_source(
            'remote.example', 'tvshows', 'Alpha - Bravo, Charlie of the Delta/Season 01', True)
        self.assertEqual(
            layout.split_daemon_source(address),
            ('dragoncp@remote.example::tvshows/', 'Alpha - Bravo, Charlie of the Delta/Season 01'))

    def test_the_library_root_splits_into_itself_and_nothing(self):
        for address in ('dragoncp@remote.example::movies',
                        'dragoncp@remote.example::movies/'):
            self.assertEqual(layout.split_daemon_source(address),
                             ('dragoncp@remote.example::movies/', ''))

    def test_an_ssh_address_is_not_split(self):
        with self.assertRaises(ValueError):
            layout.split_daemon_source('someone@remote.example:/srv/media/movies/')


# ---------------------------------------------------------------------------
# The generated configuration
# ---------------------------------------------------------------------------

class RenderTests(unittest.TestCase):
    def setUp(self):
        self.roots = [('movies', '/srv/media/movies'), ('tvshows', '/srv/media/tv')]

    def render(self, mode=render.ACCESS_RESTRICTED, address='198.51.100.7'):
        return render.render_conf('/home/someone', 52314, mode, address, self.roots)

    def test_restricted_mode_names_the_allowed_address(self):
        text = self.render()
        self.assertIn('hosts allow = 198.51.100.7', text)

    def test_password_only_mode_names_no_address(self):
        text = self.render(mode=render.ACCESS_PASSWORD_ONLY)
        self.assertNotIn('hosts allow', text)
        self.assertNotIn('198.51.100.7', text)

    def test_restricted_mode_with_no_address_does_not_publish_an_empty_rule(self):
        # An empty "hosts allow" would be read by rsync as a rule matching
        # nothing at all. Better to emit no rule than a broken one — and the
        # service refuses this combination before it ever gets here.
        text = self.render(address='')
        self.assertNotIn('hosts allow', text)

    def test_every_library_is_read_only_and_unlisted(self):
        text = self.render()
        for name, root in self.roots:
            self.assertIn(f"[{name}]", text)
            self.assertIn(f"path = {root}", text)
        self.assertEqual(text.count('read only = yes'), len(self.roots))
        self.assertEqual(text.count('list = no'), len(self.roots))

    def test_no_library_is_ever_the_home_directory(self):
        text = self.render()
        self.assertNotIn('path = /home/someone\n', text)

    def test_the_password_never_appears_in_the_configuration(self):
        self.assertNotIn('hunter2', self.render())
        self.assertIn('hunter2', render.render_secrets('hunter2'))

    def test_the_fingerprint_changes_when_the_settings_change(self):
        base = render.fingerprint(52314, 'restricted', '198.51.100.7', self.roots)
        self.assertNotEqual(base, render.fingerprint(52315, 'restricted', '198.51.100.7', self.roots))
        self.assertNotEqual(base, render.fingerprint(52314, 'password', '198.51.100.7', self.roots))
        self.assertNotEqual(base, render.fingerprint(52314, 'restricted', '203.0.113.9', self.roots))
        self.assertNotEqual(base, render.fingerprint(52314, 'restricted', '198.51.100.7', []))

    def test_the_fingerprint_can_be_read_back_out_of_the_configuration(self):
        text = self.render()
        expected = render.fingerprint(52314, 'restricted', '198.51.100.7', self.roots)
        self.assertEqual(render.installed_fingerprint(text), expected)
        self.assertIsNone(render.installed_fingerprint('nothing here'))
        self.assertIsNone(render.installed_fingerprint(None))

    def test_the_service_definition_supervises_a_process_that_stays_put(self):
        unit = render.render_unit('/home/someone', '/usr/bin/rsync', 52314)
        # Without --no-detach the daemon forks away and the supervisor watches a
        # process that has already exited, so it never restarts anything.
        self.assertIn('--no-detach', unit)
        self.assertIn('Restart=always', unit)
        self.assertIn('WantedBy=default.target', unit)
        self.assertIn('--port=52314', unit)


# ---------------------------------------------------------------------------
# Asking the server whether it will talk to us
# ---------------------------------------------------------------------------

class ClassifyTests(unittest.TestCase):
    """
    rsync's answers, mapped to ours.

    Kept apart from anything that needs a server so the mapping is pinned even
    where rsync is not installed — and so an unfamiliar failure is checked to
    surface rsync's own words rather than a reassuring guess.
    """

    def test_success_is_ready(self):
        self.assertEqual(probe.classify(0, 'drwxr-xr-x 4,096 .').state, probe.READY)

    def test_a_hidden_or_missing_library_is_blocked(self):
        # rsync says "unknown module" BOTH for a library that is not published
        # and for one the asking address may not see — it will not confirm that
        # a hidden library exists. This layer does not guess between them.
        result = probe.classify(5, "@ERROR: Unknown module 'movies'")
        self.assertEqual(result.state, probe.BLOCKED)
        self.assertTrue(result.running)

    def test_a_wrong_password_is_its_own_answer(self):
        result = probe.classify(5, '@ERROR: auth failed on module movies')
        self.assertEqual(result.state, probe.AUTH_FAILED)
        self.assertTrue(result.running)
        self.assertIn('reinstall', result.detail.lower())

    def test_nothing_listening_is_unreachable(self):
        result = probe.classify(10, 'rsync: failed to connect: Connection refused (111)')
        self.assertEqual(result.state, probe.UNREACHABLE)
        self.assertFalse(result.running)

    def test_a_name_that_does_not_resolve_is_unreachable(self):
        result = probe.classify(10, 'rsync: Name or service not known')
        self.assertEqual(result.state, probe.UNREACHABLE)

    def test_an_unfamiliar_failure_keeps_rsyncs_own_words(self):
        result = probe.classify(5, '@ERROR: chdir failed')
        self.assertEqual(result.state, probe.ERROR)
        self.assertIn('chdir failed', result.detail)

    def test_the_probe_asks_for_nothing_it_does_not_need(self):
        command = probe.build_command('remote.example', 52314, 'movies', '/tmp/pw')
        # Without this it would fetch a listing of the top of a media library
        # every time, for no gain.
        self.assertIn('--exclude=*', command)
        self.assertIn('--list-only', command)
        self.assertIn('--port=52314', command)
        self.assertIn('dragoncp@remote.example::movies', command)


class ProbeAgainstARealDaemonTests(unittest.TestCase):
    """
    The mapping above, against a real rsync daemon.

    A hand-written stand-in would only prove that our idea of rsync agrees with
    itself. This runs the actual client against the actual server, on this
    machine, so the answers are the ones production will get.
    """

    @classmethod
    def setUpClass(cls):
        if shutil.which('rsync') is None:
            raise unittest.SkipTest('rsync is not installed')

    def start_daemon(self, allow_us=True):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        served = os.path.join(tmp, 'library')
        os.makedirs(served)
        open(os.path.join(served, 'placeholder.txt'), 'w').close()

        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        sock.close()

        secrets_file = os.path.join(tmp, 'secrets')
        with open(secrets_file, 'w') as handle:
            handle.write('dragoncp:correct-horse\n')
        os.chmod(secrets_file, 0o600)

        # "hosts allow" naming an address that is not us is exactly what a
        # changed home address looks like from the server's side.
        access = '127.0.0.1' if allow_us else '203.0.113.99'
        conf = os.path.join(tmp, 'rsyncd.conf')
        with open(conf, 'w') as handle:
            handle.write(
                f"pid file = {tmp}/pid\nlock file = {tmp}/lock\nlog file = {tmp}/log\n"
                f"use chroot = no\nreverse lookup = no\nhosts allow = {access}\n\n"
                f"[movies]\n    path = {served}\n    read only = yes\n    list = no\n"
                f"    auth users = dragoncp\n    secrets file = {secrets_file}\n"
            )

        proc = subprocess.Popen(
            ['rsync', '--daemon', '--no-detach', f'--config={conf}', f'--port={port}'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self._stop, proc)
        for _ in range(50):
            probe_sock = socket.socket()
            probe_sock.settimeout(0.2)
            try:
                probe_sock.connect(('127.0.0.1', port))
                probe_sock.close()
                break
            except OSError:
                time.sleep(0.1)
            finally:
                probe_sock.close()
        else:
            self.skipTest('the test rsync daemon would not start')
        return port, tmp

    @staticmethod
    def _stop(proc):
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    def password_file(self, tmp, value='correct-horse'):
        path = os.path.join(tmp, 'client-password')
        with open(path, 'w') as handle:
            handle.write(value + '\n')
        os.chmod(path, 0o600)
        return path

    def test_the_right_password_from_an_allowed_address_is_ready(self):
        port, tmp = self.start_daemon(allow_us=True)
        result = probe.probe('127.0.0.1', port, 'movies', self.password_file(tmp))
        self.assertEqual(result.state, probe.READY, result.detail)

    def test_an_address_the_server_does_not_allow_reads_as_blocked(self):
        # The fallback depends on this: the server is up, so restarting it would
        # achieve nothing, and saying "it is down" would send an operator after
        # the wrong problem entirely.
        port, tmp = self.start_daemon(allow_us=False)
        result = probe.probe('127.0.0.1', port, 'movies', self.password_file(tmp))
        self.assertEqual(result.state, probe.BLOCKED, result.detail)
        self.assertTrue(result.running)

    def test_a_wrong_password_is_told_apart_from_being_blocked(self):
        port, tmp = self.start_daemon(allow_us=True)
        result = probe.probe('127.0.0.1', port, 'movies',
                             self.password_file(tmp, 'wrong'))
        self.assertEqual(result.state, probe.AUTH_FAILED, result.detail)

    def test_nothing_listening_is_unreachable(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        spare = socket.socket()
        spare.bind(('127.0.0.1', 0))
        port = spare.getsockname()[1]
        spare.close()
        result = probe.probe('127.0.0.1', port, 'movies', self.password_file(tmp),
                             timeout=3)
        self.assertEqual(result.state, probe.UNREACHABLE, result.detail)

    def test_the_probe_never_sends_a_password_it_does_not_have(self):
        result = probe.probe('127.0.0.1', 873, 'movies', '/nonexistent/password')
        self.assertEqual(result.state, probe.ERROR)

    def test_an_unconfigured_server_is_not_probed_at_all(self):
        self.assertEqual(probe.probe('', 0, '', '/tmp/x').state, probe.UNREACHABLE)


# ---------------------------------------------------------------------------
# The service itself
# ---------------------------------------------------------------------------

class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch('services.remote_daemon.service._app_dir',
                        return_value=self.tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self, config=None, settings=None):
        return RemoteDaemonService(FakeConfig(config), FakeSettings(settings))

    def test_the_password_is_generated_owner_only_and_reused(self):
        service = self.build()
        first = service.password()
        self.assertTrue(len(first) >= 32)
        self.assertEqual(service.password(), first)
        self.assertTrue(service.password_file_ok())

        mode = os.stat(os.path.join(self.tmp.name, 'dragoncp_rsyncd.secret')).st_mode
        self.assertEqual(mode & 0o077, 0)

    def test_rotating_produces_a_different_password(self):
        service = self.build()
        first = service.password()
        second = service.rotate_password()
        self.assertNotEqual(first, second)
        self.assertEqual(service.password(), second)

    def test_a_readable_password_file_is_reported_as_insecure(self):
        service = self.build()
        service.password()
        os.chmod(os.path.join(self.tmp.name, 'dragoncp_rsyncd.secret'), 0o644)
        self.assertFalse(service.password_file_ok())

    def test_asking_for_the_password_without_creating_one_does_not_create_one(self):
        service = self.build()
        self.assertEqual(service.password(create=False), '')
        self.assertFalse(os.path.exists(
            os.path.join(self.tmp.name, 'dragoncp_rsyncd.secret')))

    def test_restricted_access_without_an_address_refuses_to_install(self):
        service = self.build(config={'RSYNC_DAEMON_ALLOWED_IP': ''})
        ok, why = service.configured()
        self.assertFalse(ok)
        self.assertIn('allowed address', why.lower())

    def test_password_only_access_needs_no_address(self):
        service = self.build(
            config={'RSYNC_DAEMON_ALLOWED_IP': ''},
            settings={'FAST_TRANSPORT_ACCESS_MODE': 'password'})
        ok, _ = service.configured()
        self.assertTrue(ok)

    def test_no_libraries_configured_refuses_to_install(self):
        service = self.build(settings={
            'MOVIE_PATH': '', 'TVSHOW_PATH': '', 'ANIME_PATH': ''})
        ok, why = service.configured()
        self.assertFalse(ok)
        self.assertIn('media directories', why.lower())

    def test_an_unrecognised_access_mode_falls_back_to_the_safe_one(self):
        service = self.build(settings={'FAST_TRANSPORT_ACCESS_MODE': 'nonsense'})
        self.assertEqual(service.access_mode, render.ACCESS_RESTRICTED)

    def test_on_demand_is_the_default_so_the_port_is_not_open_all_day(self):
        self.assertFalse(self.build().start_at_boot)
        self.assertTrue(self.build(settings={'FAST_TRANSPORT_LIFECYCLE': 'always'}).start_at_boot)

    def test_the_allowed_address_is_never_in_what_the_panel_is_sent(self):
        # It is private to the operator and useless to a reader. The panel only
        # needs to know whether one is set and whether it still matches.
        service = self.build()
        with patch.object(RemoteDaemonService, '_ssh', side_effect=RuntimeError('no ssh')), \
                patch.object(RemoteDaemonService, '_probe_now',
                             return_value=probe.ProbeResult(probe.UNREACHABLE, 'not checked')):
            state = service.status(refresh=False)
        self.assertNotIn('198.51.100.7', repr(state))
        self.assertTrue(state['has_allowed_address'])

    def test_the_fast_route_is_refused_until_it_is_switched_on(self):
        service = self.build()
        service.password()
        with patch.object(RemoteDaemonService, 'ensure_running', return_value=(True, 'Ready')):
            self.assertIsNone(service.route_for('/srv/media/movies/A Film'))

    def test_a_path_outside_every_library_never_gets_a_fast_route(self):
        # Failing closed. A path we cannot place inside a published library is
        # one we must not invent an address for.
        service = self.build(settings={'FAST_TRANSPORT_ENABLED': 'true'})
        service.password()
        with patch.object(RemoteDaemonService, 'ensure_running', return_value=(True, 'Ready')):
            self.assertIsNone(service.route_for('/etc/passwd'))
            self.assertIsNone(service.route_for('/srv/other/thing'))

    def test_a_server_that_will_not_answer_falls_back(self):
        service = self.build(settings={'FAST_TRANSPORT_ENABLED': 'true'})
        service.password()
        with patch.object(RemoteDaemonService, 'ensure_running', return_value=(False, 'blocked')):
            self.assertIsNone(service.route_for('/srv/media/movies/A Film'))

    def test_no_generated_password_means_no_fast_route(self):
        service = self.build(settings={'FAST_TRANSPORT_ENABLED': 'true'})
        with patch.object(RemoteDaemonService, 'ensure_running', return_value=(True, 'Ready')):
            self.assertIsNone(service.route_for('/srv/media/movies/A Film'))

    def test_a_usable_route_carries_the_port_and_the_password_file(self):
        service = self.build(settings={'FAST_TRANSPORT_ENABLED': 'true'})
        service.password()
        with patch.object(RemoteDaemonService, 'ensure_running', return_value=(True, 'Ready')):
            # The directory on disk is /srv/media/tv; the published name is
            # 'tvshows'. The address carries the published name, never the
            # layout of somebody's disk.
            source, args = service.route_for('/srv/media/tv/Example Show', True)
        self.assertEqual(source, 'dragoncp@remote.example::tvshows/Example Show/')
        self.assertIn('--port=52314', args)
        self.assertIn('--password-file', args)

    def test_it_stays_up_when_told_to_run_always(self):
        service = self.build(settings={'FAST_TRANSPORT_LIFECYCLE': 'always'})
        with patch.object(RemoteDaemonService, 'stop') as stop:
            service.release(lambda: False)
        stop.assert_not_called()

    def test_it_stops_once_nothing_needs_it(self):
        service = self.build(settings={'FAST_TRANSPORT_ENABLED': 'true'})
        service.idle_grace = 0  # the wait has its own tests, in IdleGraceTests
        with patch.object(RemoteDaemonService, 'stop', return_value=(True, 'stopped')) as stop, \
                patch.object(RemoteDaemonService, 'health',
                             return_value=probe.ProbeResult(probe.READY, 'Ready')):
            service.release(lambda: False)
        stop.assert_called_once()

    def test_it_is_left_alone_while_a_transfer_still_needs_it(self):
        service = self.build()
        with patch.object(RemoteDaemonService, 'stop') as stop, \
                patch.object(RemoteDaemonService, 'health',
                             return_value=probe.ProbeResult(probe.READY, 'Ready')):
            service.release(lambda: True)
        stop.assert_not_called()

    def test_a_failure_while_stopping_is_swallowed(self):
        # This runs after a transfer has already finished. A server left up
        # costs a listening port; raising here would turn a completed transfer
        # into an error.
        service = self.build()
        with patch.object(RemoteDaemonService, 'health', side_effect=RuntimeError('boom')):
            service.release(lambda: False)  # must not raise

    def test_status_always_answers_even_when_the_remote_is_unreachable(self):
        service = self.build()
        with patch.object(RemoteDaemonService, '_ssh', side_effect=RuntimeError('boom')), \
                patch.object(RemoteDaemonService, '_probe_now',
                             return_value=probe.ProbeResult(probe.UNREACHABLE, 'not checked')):
            state = service.status(refresh=False)
        self.assertFalse(state['reachable_over_ssh'])
        self.assertTrue(state['summary'])
class ReviewFindingsTests(unittest.TestCase):
    """
    Failure and lifecycle paths raised in review. Each one reported success
    while leaving the installation in a state the operator was not told about.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch('services.remote_daemon.service._app_dir', return_value=self.tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self, config=None, settings=None):
        return RemoteDaemonService(FakeConfig(config), FakeSettings(settings))

    # ---- a filesystem root must never be published ------------------------

    def test_a_root_library_is_not_published(self):
        # '/' survived the truthiness check and then became '' — an empty root
        # that matches every path on the machine.
        settings = FakeSettings({'MOVIE_PATH': '/', 'TVSHOW_PATH': '', 'ANIME_PATH': '  '})
        self.assertEqual(layout.module_roots(settings), [])

    def test_nothing_maps_onto_an_empty_root(self):
        settings = FakeSettings({'MOVIE_PATH': '/', 'TVSHOW_PATH': '', 'ANIME_PATH': ''})
        for path in ('/etc/shadow', '/', '/home/someone/private'):
            self.assertIsNone(layout.source_for(settings, path), path)

    def test_a_trailing_slash_still_publishes_normally(self):
        settings = FakeSettings({'MOVIE_PATH': '/srv/media/movies/'})
        self.assertIn(('movies', '/srv/media/movies'), layout.module_roots(settings))

    # ---- uninstall must not lie -------------------------------------------

    def test_uninstall_refuses_when_the_service_will_not_stop(self):
        service = self.build()
        with patch.object(RemoteDaemonService, '_ssh'), \
                patch.object(RemoteDaemonService, '_home', return_value='/home/someone'), \
                patch.object(RemoteDaemonService, '_run', return_value=(1, '', 'stop failed')):
            ok, message = service.uninstall()
        self.assertFalse(ok)
        self.assertIn('nothing was removed', message)

    def test_uninstall_refuses_while_it_is_still_answering(self):
        service = self.build()
        with patch.object(RemoteDaemonService, '_ssh'), \
                patch.object(RemoteDaemonService, '_home', return_value='/home/someone'), \
                patch.object(RemoteDaemonService, '_run', return_value=(0, '', '')), \
                patch.object(RemoteDaemonService, '_probe_now',
                             return_value=probe.ProbeResult(probe.READY, 'Ready')):
            ok, message = service.uninstall()
        self.assertFalse(ok)
        self.assertIn('still answering', message)

    # ---- lifecycle drift must be visible ----------------------------------

    def test_a_boot_setting_that_did_not_apply_is_not_reported_as_up_to_date(self):
        self.build(settings={'FAST_TRANSPORT_LIFECYCLE': 'always'})
        state = {
            'installed': True, 'service_enabled': 'disabled', 'start_at_boot': True,
            'up_to_date': True, 'configured': True, 'reachable_over_ssh': True,
            'lifecycle_matches': False, 'configuration_problem': '',
            'health': probe.ProbeResult(probe.READY, 'Ready').to_dict(),
            'service_state': 'active',
        }
        self.assertIn('boot', RemoteDaemonService._summarise(state))

    def test_an_unreadable_password_is_reported_rather_than_called_absent(self):
        """
        "Not generated yet" and "generated but unreadable" need different
        actions. Collapsing both to False said "no password" about a file
        sitting right there, while the security check beside it — which only
        stats the file — went on calling it fine.
        """
        service = self.build()
        path = os.path.join(self.tmp.name, 'dragoncp_rsyncd.secret')
        with open(path, 'w') as handle:
            handle.write('a-password\n')
        os.chmod(path, 0o600)

        with patch.object(RemoteDaemonService, 'password',
                          side_effect=RemoteDaemonError('permission denied')):
            stored, problem = service._password_state()
        self.assertTrue(stored, 'the file is there, so it is stored')
        self.assertIn('permission denied', problem)

    def test_no_password_file_at_all_is_not_a_problem(self):
        service = self.build()
        stored, problem = service._password_state()
        self.assertFalse(stored)
        self.assertIsNone(problem)

    # ---- the stored password is never briefly readable --------------------

    def test_rotating_over_a_readable_file_narrows_before_writing(self):
        service = self.build()
        path = os.path.join(self.tmp.name, 'dragoncp_rsyncd.secret')
        with open(path, 'w') as handle:
            handle.write('old\n')
        os.chmod(path, 0o644)

        service.rotate_password()
        self.assertEqual(os.stat(path).st_mode & 0o077, 0)
        self.assertTrue(service.password_file_ok())


class ThirdPassFindingsTests(unittest.TestCase):
    """
    Reporting an outcome that did not happen. Each of these returned success
    while leaving something behind.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch('services.remote_daemon.service._app_dir', return_value=self.tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self, config=None, settings=None):
        return RemoteDaemonService(FakeConfig(config), FakeSettings(settings))

    @staticmethod
    def ssh_that_works():
        """An SSH session whose file writes succeed, for install-path tests."""
        from unittest.mock import MagicMock

        session = MagicMock()
        session.write_file.return_value = (True, '')
        session.read_file.return_value = ''
        # `rm -rf` succeeds; the `test -e` sweep afterwards must report the
        # paths as GONE, or every uninstall test fails on leftovers instead of
        # the thing it is checking.
        session.execute_command.side_effect = (
            lambda command: (1, '', '') if command.startswith('test -e') else (0, '', ''))
        session._quote_remote_path.side_effect = lambda p: f"'{p}'"
        holder = MagicMock()
        holder.return_value.__enter__.return_value = session
        return holder

    def test_release_says_whether_it_actually_stopped(self):
        service = self.build(settings={'FAST_TRANSPORT_ENABLED': 'true'})
        service.idle_grace = 0  # stop at once, so there is an answer to read
        with patch.object(RemoteDaemonService, 'stop', return_value=(False, 'refused')):
            self.assertFalse(service.release(lambda: False))
        with patch.object(RemoteDaemonService, 'stop', return_value=(True, 'stopped')):
            self.assertTrue(service.release(lambda: False))

    def test_an_instance_not_using_the_fast_route_never_stops_it(self):
        # A test instance beside production shares the media host. With the
        # route off it never started the server, so it must not stop the one
        # production may be copying through.
        service = self.build(settings={'FAST_TRANSPORT_ENABLED': 'false'})
        with patch.object(RemoteDaemonService, 'stop') as stop, \
                patch.object(RemoteDaemonService, '_ssh') as ssh:
            self.assertFalse(service.release(lambda: False))
        stop.assert_not_called()
        ssh.assert_not_called()

    def test_release_reports_false_when_it_was_told_to_stay_up(self):
        service = self.build(settings={'FAST_TRANSPORT_LIFECYCLE': 'always'})
        with patch.object(RemoteDaemonService, 'stop') as stop:
            self.assertFalse(service.release(lambda: False))
        stop.assert_not_called()

    def test_release_reports_false_when_something_still_needs_it(self):
        service = self.build()
        with patch.object(RemoteDaemonService, 'stop') as stop:
            self.assertFalse(service.release(lambda: True))
        stop.assert_not_called()

    def test_install_does_not_claim_it_stopped_when_stopping_failed(self):
        service = self.build()
        with patch.object(RemoteDaemonService, 'configured', return_value=(True, '')), \
                patch.object(RemoteDaemonService, 'password', return_value='pw'), \
                patch.object(RemoteDaemonService, '_ssh', self.ssh_that_works()), \
                patch.object(RemoteDaemonService, '_home', return_value='/home/someone'), \
                patch.object(RemoteDaemonService, '_rsync_binary', return_value='/usr/bin/rsync'), \
                patch.object(RemoteDaemonService, '_missing_roots', return_value=[]), \
                patch.object(RemoteDaemonService, '_run', return_value=(0, '', '')), \
                patch.object(RemoteDaemonService, '_probe_now',
                             return_value=probe.ProbeResult(probe.READY, 'Ready')), \
                patch.object(RemoteDaemonService, '_release', return_value=False):
            ok, message = service.install()

        # NOT a success. Everything was written and the service runs, but the
        # port is open when the configured lifecycle says it should be closed —
        # and that is the part an operator chose for security reasons.
        self.assertFalse(ok)
        # Checked on meaning rather than on a phrase: it must say the port is
        # still open, not that the server was stopped.
        self.assertIn('still open', message)
        self.assertNotIn('It is stopped again', message)

    def test_install_says_it_stopped_when_it_did(self):
        service = self.build()
        with patch.object(RemoteDaemonService, 'configured', return_value=(True, '')), \
                patch.object(RemoteDaemonService, 'password', return_value='pw'), \
                patch.object(RemoteDaemonService, '_ssh', self.ssh_that_works()), \
                patch.object(RemoteDaemonService, '_home', return_value='/home/someone'), \
                patch.object(RemoteDaemonService, '_rsync_binary', return_value='/usr/bin/rsync'), \
                patch.object(RemoteDaemonService, '_missing_roots', return_value=[]), \
                patch.object(RemoteDaemonService, '_run', return_value=(0, '', '')), \
                patch.object(RemoteDaemonService, '_probe_now',
                             return_value=probe.ProbeResult(probe.READY, 'Ready')), \
                patch.object(RemoteDaemonService, '_release', return_value=True):
            ok, message = service.install()

        self.assertTrue(ok)
        self.assertIn('stopped again', message)

    def test_a_partial_uninstall_is_not_reported_as_success(self):
        # The files went, but the boot registration did not. Something this
        # application installed is still known to the service manager and needs
        # a person — a green toast is how that gets forgotten.
        service = self.build()

        def run(_ssh, command):
            if 'disable' in command:
                return 1, '', 'permission denied'
            return 0, '', ''

        with patch.object(RemoteDaemonService, '_ssh', self.ssh_that_works()), \
                patch.object(RemoteDaemonService, '_home', return_value='/home/someone'), \
                patch.object(RemoteDaemonService, '_run', side_effect=run), \
                patch.object(RemoteDaemonService, '_probe_now',
                             return_value=probe.ProbeResult(probe.UNREACHABLE, 'gone')):
            ok, message = service.uninstall()

        self.assertFalse(ok)
        self.assertIn('start-at-boot', message)


class StandingByTests(unittest.TestCase):
    """
    On demand, stopped is the resting state. Each transfer starts the server
    and the last one to finish stops it, so a healthy installation spends most
    of the day stopped and must not read as broken.
    """

    @staticmethod
    def state(**overrides):
        state = {
            'configured': True, 'configuration_problem': '', 'reachable_over_ssh': True,
            'problem': None, 'installed': True, 'start_at_boot': False,
            'enabled_for_transfers': True, 'service_state': 'inactive',
            'service_enabled': 'disabled', 'lifecycle_matches': True, 'up_to_date': True,
            'detected_address_differs': None, 'password_stored': True,
            'password_problem': None,
            'health': probe.ProbeResult(
                probe.UNREACHABLE, 'Nothing is listening on that port').to_dict(),
        }
        state.update(overrides)
        state['standing_by'] = RemoteDaemonService._standing_by(state)
        return state

    def test_a_stopped_on_demand_server_is_ready(self):
        state = self.state()
        self.assertTrue(state['standing_by'])
        self.assertIn('starts for each transfer', RemoteDaemonService._summarise(state))

    def test_a_server_meant_to_run_always_is_not_standing_by(self):
        state = self.state(start_at_boot=True, service_enabled='enabled')
        self.assertFalse(state['standing_by'])
        self.assertIn('run all the time', RemoteDaemonService._summarise(state))

    def test_anything_that_would_stop_the_next_start_is_not_ready(self):
        cases = {
            'older settings': {'up_to_date': False},
            'boot setting drifted': {'lifecycle_matches': False},
            'address changed': {'detected_address_differs': True},
            'no password': {'password_stored': False},
            'unreadable password': {'password_problem': 'permission denied'},
            'crashed last time': {'service_state': 'failed'},
        }
        for name, overrides in cases.items():
            with self.subTest(name):
                state = self.state(**overrides)
                self.assertFalse(state['standing_by'])
                self.assertNotIn('starts for each transfer',
                                 RemoteDaemonService._summarise(state))

    def test_switched_off_for_transfers_says_so(self):
        state = self.state(enabled_for_transfers=False)
        self.assertTrue(state['standing_by'])
        self.assertIn('use SSH', RemoteDaemonService._summarise(state))

    def test_a_running_server_is_not_standing_by(self):
        state = self.state(service_state='active',
                           health=probe.ProbeResult(probe.READY, 'Ready').to_dict())
        self.assertFalse(state['standing_by'])
        self.assertEqual(RemoteDaemonService._summarise(state), 'Installed and answering')


# ---------------------------------------------------------------------------
# Staying up for a short while after the last job
# ---------------------------------------------------------------------------
class SharedServerRouteTests(unittest.TestCase):
    def setUp(self):
        self.service = MagicMock()
        for action in ('install', 'uninstall', 'start', 'stop', 'restart'):
            getattr(self.service, action).return_value = (True, 'done')
        remote_daemon_routes.init_remote_daemon_routes(self.service)
        self.addCleanup(remote_daemon_routes.init_remote_daemon_routes, None)
        app = Flask(__name__)
        app.register_blueprint(remote_daemon_routes.remote_daemon_bp, url_prefix='/api')
        self.client = app.test_client()
        for target, value in (
            ('auth.get_token_from_request', 'token'),
            ('auth.validate_token', SIGNED_IN_PAYLOAD),
            ('auth.resolve_identity', (SIGNED_IN_IDENTITY, auth.REASON_OK)),
            ('routes.remote_daemon.record', None),
            ('routes.remote_daemon.record_refusal', None),
        ):
            patcher = patch(target, return_value=value)
            self.addCleanup(patcher.stop)
            patcher.start()

    def press(self, action):
        return self.client.post(f'/api/remote-transfer/{action}').status_code

    def test_the_test_instance_leaves_the_shared_server_alone(self):
        actions = ('install', 'uninstall', 'stop', 'restart', 'rotate-password')
        with patch.dict('os.environ', {'TEST_MODE': '1'}):
            self.assertEqual([self.press(action) for action in actions], [409] * 5)
            self.assertEqual(self.service.method_calls, [])
            self.assertEqual(self.press('start'), 200)
        with patch.dict('os.environ', {'TEST_MODE': '0'}):
            self.assertEqual([self.press(action) for action in actions], [200] * 5)


class IdleGraceTests(unittest.TestCase):
    """
    On demand used to mean "stopped the moment a transfer ends". A season
    arrives as a run of syncs a few seconds apart, and each one then paid to
    start the server again. Since 2.4.5 the stop waits a short while after the
    last job, and using the server again calls it off.
    """

    GRACE = 0.25

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch('services.remote_daemon.service._app_dir',
                        return_value=self.tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.commands = []   # what was run on the remote server
        self.probes = []     # each time the server was asked whether it answers
        self.answers = []    # what it says, in order; the last one repeats
        self.other_copying = False
        self.service = self.build()
        self.addCleanup(self.service._cancel_idle_stop)

    def build(self, settings=None):
        values = {'FAST_TRANSPORT_ENABLED': 'true'}
        values.update(settings or {})
        service = RemoteDaemonService(FakeConfig(), FakeSettings(values))
        service.idle_grace = self.GRACE

        @contextmanager
        def ssh():
            yield object()

        def run(_ssh, command):
            self.commands.append(command)
            # Only the idle stop looks for the other instance's copy.
            return (75 if self.other_copying and 'exit 75' in command else 0), '', ''

        def probe_now(retries=1):
            self.probes.append(retries)
            if len(self.answers) > 1:
                return self.answers.pop(0)
            if self.answers:
                return self.answers[0]
            return probe.ProbeResult(probe.READY, 'Ready')

        service._ssh = ssh
        service._run = run
        service._probe_now = probe_now
        return service

    def stops(self):
        return [c for c in self.commands if ' stop ' in c]

    def starts(self):
        return [c for c in self.commands if ' start ' in c]

    def marker(self):
        return os.path.join(self.tmp.name, 'dragoncp_rsyncd.idle')

    def wait_past_the_grace(self):
        time.sleep(self.GRACE * 3)

    def test_the_last_job_ending_does_not_stop_it_at_once(self):
        stopped = self.service.release(lambda: False)
        self.assertFalse(stopped)
        self.assertEqual(self.stops(), [])
        self.assertIsNotNone(self.service.idle_stop_in())
        self.assertLessEqual(self.service.idle_stop_in(), self.GRACE)

    def test_it_stops_when_the_wait_ends_with_nothing_using_it(self):
        self.service.release(lambda: False)
        self.wait_past_the_grace()
        self.assertEqual(len(self.stops()), 1)
        self.assertIsNone(self.service.idle_stop_in())

    def test_a_job_that_starts_during_the_wait_finds_it_running(self):
        self.service.release(lambda: False)
        ready, _ = self.service.ensure_running()
        self.assertTrue(ready)
        self.assertIsNone(self.service.idle_stop_in())
        self.wait_past_the_grace()
        # Not stopped under the job that is now using it, and never restarted.
        self.assertEqual(self.stops(), [])
        self.assertEqual(self.starts(), [])

    def test_the_wait_runs_from_the_end_of_the_last_job(self):
        # A longer wait than the other tests: `release` also writes a marker
        # file, and on a slow disk that alone can outlast the short one.
        self.service.idle_grace = grace = 1.5
        self.service.release(lambda: False)
        time.sleep(grace * 0.6)
        self.service.release(lambda: False)
        time.sleep(grace * 0.6)
        # Past the first release's deadline, inside the second's.
        self.assertEqual(self.stops(), [])
        time.sleep(grace)
        self.assertEqual(len(self.stops()), 1)

    def test_whether_it_is_needed_is_asked_when_the_wait_ends(self):
        needed = {'now': False}
        self.service.release(lambda: needed['now'])
        needed['now'] = True   # a transfer was queued during the wait
        self.wait_past_the_grace()
        self.assertEqual(self.stops(), [])

    def test_a_stop_by_hand_calls_the_waiting_stop_off(self):
        self.service.release(lambda: False)
        self.service.stop()
        self.assertIsNone(self.service.idle_stop_in())
        self.wait_past_the_grace()
        self.assertEqual(len(self.stops()), 1)

    def uninstallable(self, stop_code=0):
        """An uninstall that can run: the files go, and the stop answers `stop_code`."""
        class Ssh:
            @staticmethod
            def _quote_remote_path(path):
                return path

            @staticmethod
            def execute_command(command):
                return (1 if command.startswith('test -e') else 0), '', ''

        @contextmanager
        def ssh():
            yield Ssh()

        def run(_ssh, command):
            self.commands.append(command)
            return (stop_code if ' stop ' in command else 0), '', ''

        self.service._ssh = ssh
        self.service._run = run
        self.service._home = lambda _ssh: '/home/someone'

    def test_an_uninstall_calls_the_waiting_stop_off(self):
        # Uninstalled within the grace period of the last copy. The timer used
        # to log in later to stop a unit that was gone.
        self.uninstallable()
        self.service.release(lambda: False)
        self.assertIsNotNone(self.service.idle_stop_in())
        self.assertTrue(os.path.exists(self.marker()))
        self.answers = [probe.ProbeResult(probe.UNREACHABLE, 'Connection refused')]

        ok, message = self.service.uninstall()
        self.assertTrue(ok, message)
        self.assertIsNone(self.service.idle_stop_in())
        self.assertFalse(os.path.exists(self.marker()))
        self.assertEqual(len(self.stops()), 1, "the uninstall's own stop")
        self.wait_past_the_grace()
        self.assertEqual(len(self.stops()), 1, 'nothing logged in again to stop it')

    def test_an_uninstall_that_could_not_stop_it_leaves_the_stop_owed(self):
        self.uninstallable(stop_code=1)
        self.service.release(lambda: False)
        ok, _message = self.service.uninstall()
        self.assertFalse(ok)
        self.assertIsNotNone(self.service.idle_stop_in())
        self.assertTrue(os.path.exists(self.marker()))

    def test_an_uninstall_that_finds_it_still_answering_leaves_the_stop_owed(self):
        self.uninstallable()
        self.service.release(lambda: False)   # the probe still says Ready
        ok, message = self.service.uninstall()
        self.assertFalse(ok)
        self.assertIn('still answering', message)
        self.assertIsNotNone(self.service.idle_stop_in())

    def test_a_pending_stop_is_written_down_and_crossed_off(self):
        self.service.idle_grace = 1.5   # writing the marker can take half a second
        self.assertFalse(os.path.exists(self.marker()))
        self.service.release(lambda: False)
        self.assertTrue(os.path.exists(self.marker()))
        time.sleep(1.5 * 2)
        self.assertFalse(os.path.exists(self.marker()))

        # Written from the moment it is used: DragonCP may stop during the copy.
        self.service.ensure_running()
        self.assertTrue(os.path.exists(self.marker()))
        self.service.stop()
        self.assertFalse(os.path.exists(self.marker()))

    def test_a_restart_during_the_wait_still_stops_it(self):
        self.service.release(lambda: False)
        self.service._idle_timer.cancel()  # the process dies before the wait ends
        after_restart = self.build()
        self.addCleanup(after_restart._cancel_idle_stop)
        self.assertTrue(after_restart.resume_idle_stop(lambda: False))
        self.wait_past_the_grace()
        self.assertEqual(len(self.stops()), 1)

    def test_a_start_up_that_owes_no_stop_leaves_the_server_alone(self):
        # Production and the test instance share one remote server. Starting
        # one of them must not stop the server under the other's copy.
        self.assertFalse(self.service.resume_idle_stop(lambda: False))
        self.wait_past_the_grace()
        self.assertEqual(self.commands, [])

    def test_an_instance_that_does_not_use_it_never_stops_it(self):
        other = self.build(settings={'FAST_TRANSPORT_ENABLED': 'false'})
        self.assertFalse(other.release(lambda: False))
        self.assertIsNone(other.idle_stop_in())
        # Nor does it take over a stop another instance wrote down: that note is
        # in the other one's own folder.
        self.service.ensure_running()
        with tempfile.TemporaryDirectory() as elsewhere, \
                patch('services.remote_daemon.service._app_dir', return_value=elsewhere):
            self.assertFalse(other.resume_idle_stop(lambda: False))
            self.assertFalse(other.release(lambda: False))
        self.wait_past_the_grace()
        self.assertEqual(self.commands, [])
        self.assertTrue(os.path.exists(self.marker()))

    def restarted(self, **settings):
        """The process dies, timer and all, and DragonCP starts again."""
        self.service._drop_idle_timer()
        after = self.build(settings=settings)
        self.addCleanup(after._cancel_idle_stop)
        return after

    def switched_off_during_a_copy(self):
        self.assertTrue(self.service.ensure_running()[0])
        self.service.settings.values['FAST_TRANSPORT_ENABLED'] = 'false'

    def test_switched_off_and_restarted_during_the_wait_it_is_still_stopped(self):
        self.switched_off_during_a_copy()
        self.service.release(lambda: False)
        after = self.restarted(FAST_TRANSPORT_ENABLED='false')
        self.assertTrue(after.resume_idle_stop(lambda: False))
        self.wait_past_the_grace()
        self.assertEqual(len(self.stops()), 1)
        # Done, so the next start owes nothing.
        self.assertFalse(self.restarted(FAST_TRANSPORT_ENABLED='false')
                         .resume_idle_stop(lambda: False))

    def test_that_stop_still_spares_the_other_instances_copy(self):
        self.switched_off_during_a_copy()
        self.service.release(lambda: False)
        self.other_copying = True
        after = self.restarted(FAST_TRANSPORT_ENABLED='false')
        after.resume_idle_stop(lambda: False)
        self.wait_past_the_grace()
        self.assertEqual(len(self.commands), 1, 'one look')
        self.assertIn('exit 75', self.commands[0])
        # The other one stops it after its own copy: nothing is owed here.
        self.assertFalse(os.path.exists(self.marker()))
        self.assertFalse(after.release(lambda: False))
        self.assertIsNone(after.idle_stop_in())

    def test_restarted_during_the_copy_itself_it_is_stopped_after_it(self):
        # Never released before the restart, and a copy goes on after it: the
        # stop comes with the release of that copy, although the switch is off.
        self.switched_off_during_a_copy()
        copying = {'now': True}
        after = self.restarted(FAST_TRANSPORT_ENABLED='false')
        self.assertTrue(after.resume_idle_stop(lambda: copying['now']))
        self.wait_past_the_grace()
        self.assertEqual(self.commands, [], 'not under a copy of this instance')
        self.assertTrue(os.path.exists(self.marker()))
        copying['now'] = False
        after.release(lambda: copying['now'])
        self.wait_past_the_grace()
        self.assertEqual(len(self.stops()), 1)
        self.assertFalse(os.path.exists(self.marker()))

    def test_switched_off_during_a_copy_it_is_still_stopped_afterwards(self):
        self.assertTrue(self.service.ensure_running()[0])
        self.service.settings.values['FAST_TRANSPORT_ENABLED'] = 'false'
        self.service.release(lambda: False)
        self.wait_past_the_grace()
        self.assertEqual(len(self.stops()), 1)
        # Once stopped, it owes nothing any more.
        self.service.release(lambda: False)
        self.assertIsNone(self.service.idle_stop_in())

    def test_the_other_instances_copy_is_not_cut_off(self):
        self.other_copying = True
        self.service.ensure_running()
        self.service.release(lambda: False)
        self.wait_past_the_grace()
        # One look, and no stop owed: the other one stops it after its copy.
        self.assertEqual(len(self.commands), 1)
        self.assertIn(f":{self.service.port} ", self.commands[0])
        self.assertIsNone(self.service.idle_stop_in())
        self.assertFalse(os.path.exists(self.marker()))
        # A stop by hand still stops it, whoever is connected.
        self.assertTrue(self.service.stop()[0])

    def test_one_told_to_run_always_is_never_scheduled_to_stop(self):
        always = self.build(settings={'FAST_TRANSPORT_LIFECYCLE': 'always'})
        always.ensure_running()
        self.assertFalse(always.release(lambda: False))
        self.assertFalse(always.resume_idle_stop(lambda: False))
        self.assertIsNone(always.idle_stop_in())
        self.assertFalse(os.path.exists(self.marker()))

    def test_starting_it_asks_whether_it_answers_once_not_twice(self):
        # Before the start: not answering. After it: ready.
        self.answers = [probe.ProbeResult(probe.UNREACHABLE, 'Nothing is listening'),
                        probe.ProbeResult(probe.READY, 'Ready')]
        ready, _ = self.service.ensure_running()
        self.assertTrue(ready)
        self.assertEqual(len(self.starts()), 1)
        # One look before starting, one (with retries) by the start itself.
        # Until 2.4.5 a third followed, repeating the question just answered.
        self.assertEqual(self.probes, [1, 3])

    def test_a_server_already_running_costs_one_question_and_no_start(self):
        ready, _ = self.service.ensure_running()
        self.assertTrue(ready)
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.probes, [1])
        # And the next job within the cache window asks nothing at all.
        self.service.ensure_running()
        self.assertEqual(self.probes, [1])


if __name__ == '__main__':
    unittest.main()
