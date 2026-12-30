#!/usr/bin/env python3
"""
What a stranger on the internet can and cannot do: the address a caller is
counted by, signing out, the limits on failed sign-ins, what a browser may run,
and who may open a live connection.
"""

import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from wsgiref.simple_server import WSGIRequestHandler, make_server

import requests
from flask import Flask
from flask_socketio import SocketIO

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import auth
import login_guard
import security_headers
import websocket
from client_address import client_address, network_of
from tests import test_auth_routes


class ClientAddressTests(unittest.TestCase):
    def seen(self, peer, headers=None):
        with Flask(__name__).test_request_context(
                '/', environ_base={'REMOTE_ADDR': peer}, headers=headers or {}):
            return client_address()

    def test_a_public_visitor_is_known_by_the_tunnels_header(self):
        self.assertEqual(self.seen('127.0.0.1', {'Cf-Connecting-Ip': '203.0.113.7'}), '203.0.113.7')

    def test_an_address_the_visitor_wrote_is_ignored(self):
        self.assertEqual(self.seen('127.0.0.1', {
            'Cf-Connecting-Ip': '203.0.113.7', 'X-Forwarded-For': '198.51.100.1, 203.0.113.7',
        }), '203.0.113.7')
        self.assertEqual(self.seen('127.0.0.1', {'X-Forwarded-For': '198.51.100.1'}), '127.0.0.1')

    def test_the_header_counts_only_when_it_comes_from_this_machine(self):
        self.assertEqual(self.seen('192.0.2.10', {'Cf-Connecting-Ip': '203.0.113.7'}), '192.0.2.10')

    def test_a_header_that_is_no_address_is_ignored(self):
        self.assertEqual(self.seen('127.0.0.1', {'Cf-Connecting-Ip': 'not an address'}), '127.0.0.1')

    def test_one_ipv6_connection_is_one_caller(self):
        self.assertEqual(network_of('2001:db8:1:2::1'), network_of('2001:db8:1:2:ffff::9'))
        self.assertNotEqual(network_of('2001:db8:1:2::1'), network_of('2001:db8:1:3::1'))
        self.assertEqual(network_of('203.0.113.7'), '203.0.113.7')


class HeaderTests(unittest.TestCase):
    def answer(self, headers=None):
        app = Flask(__name__)
        app.after_request(security_headers.apply)
        app.add_url_rule('/', view_func=lambda: 'page')
        return app.test_client().get('/', headers=headers or {}).headers

    def test_every_answer_forbids_framing_and_foreign_scripts(self):
        headers = self.answer()
        self.assertIn("script-src 'self';", headers['Content-Security-Policy'])
        self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
        self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')

    def test_https_only_is_asked_on_the_public_address_alone(self):
        self.assertNotIn('Strict-Transport-Security', self.answer())
        self.assertIn('Strict-Transport-Security',
                      self.answer({'Cf-Connecting-Ip': '203.0.113.7'}))

    def test_the_real_app_sends_them(self):
        self.assertIn('security_headers.apply(response)',
                      (REPO_ROOT / 'app.py').read_text(encoding='utf-8'))


class SignInTestCase(unittest.TestCase):
    """The same bare app and database as the sign-in tests, without their tests."""

    setUp = test_auth_routes.AuthRouteTests.setUp
    make_account = test_auth_routes.AuthRouteTests.make_account
    login = test_auth_routes.AuthRouteTests.login

    def sign_in(self):
        body = self.login().get_json()
        return body, {'Authorization': f"Bearer {body['token']}"}


class SignOutTests(SignInTestCase):
    def setUp(self):
        super().setUp()
        self.make_account(must_change_password=False)

    def works(self, headers):
        return self.client.get('/api/guarded', headers=headers).status_code == 200

    def test_signing_out_ends_both_tokens(self):
        body, headers = self.sign_in()
        self.assertEqual(self.client.post('/api/auth/logout', headers=headers).status_code, 200)
        self.assertFalse(self.works(headers))
        renewed = self.client.post('/api/auth/refresh',
                                   json={'refresh_token': body['refresh_token']})
        self.assertEqual(renewed.status_code, 401)

    def test_a_renewed_token_ends_with_its_session(self):
        body, headers = self.sign_in()
        renewed = self.client.post('/api/auth/refresh',
                                   json={'refresh_token': body['refresh_token']}).get_json()
        later = {'Authorization': f"Bearer {renewed['token']}"}
        self.assertTrue(self.works(later))
        self.client.post('/api/auth/logout', headers=headers)
        self.assertFalse(self.works(later))

    def test_the_persons_other_browser_stays_signed_in(self):
        _, here = self.sign_in()
        _, elsewhere = self.sign_in()
        self.client.post('/api/auth/logout', headers=here)
        self.assertTrue(self.works(elsewhere))

    def test_it_ends_the_live_connection_too(self):
        body, headers = self.sign_in()
        identity = auth.validate_websocket_token({'token': body['token']})
        same = (identity['account_id'], identity['token_version'], identity['source'],
                identity['session_id'])
        self.assertTrue(auth.websocket_identity_still_valid(*same))
        self.client.post('/api/auth/logout', headers=headers)
        self.assertFalse(auth.websocket_identity_still_valid(*same))


class FailedSignInTests(SignInTestCase):
    def test_a_made_up_address_does_not_dodge_the_limit(self):
        for number in range(3):
            self.client.post('/api/auth/login', json={'username': f'name{number}', 'password': 'x'},
                             headers={'Cf-Connecting-Ip': '203.0.113.7',
                                      'X-Forwarded-For': f'198.51.100.{number}'})
        answer = self.client.post('/api/auth/login', json={'username': 'other', 'password': 'x'},
                                  headers={'Cf-Connecting-Ip': '203.0.113.7',
                                           'X-Forwarded-For': '198.51.100.99'})
        self.assertEqual(answer.status_code, 429)

    def test_strangers_cannot_fill_the_activity_trail(self):
        written = []
        # Checking a password is slow on purpose, and this asks 60 times.
        with patch('routes.auth.authenticate', return_value=None), \
             patch('routes.auth.record_failure', side_effect=lambda *a, **k: written.append(a)), \
             patch('routes.auth.record_refusal', side_effect=lambda *a, **k: written.append(a)):
            for number in range(login_guard.RECORDS_PER_HOUR + 20):
                self.client.post('/api/auth/login', json={'username': f'name{number}', 'password': 'x'},
                                 headers={'Cf-Connecting-Ip': f'203.0.113.{number}'})
        self.assertEqual(len(written), login_guard.RECORDS_PER_HOUR)

    def test_strangers_cannot_fill_the_memory(self):
        with patch.object(login_guard, 'SWEEP_ABOVE', 10), patch.object(login_guard, 'MOST_KEPT', 20):
            for number in range(200):
                login_guard.record_failure(f'name{number}', f'203.0.113.{number}')
        self.assertLess(len(login_guard._failures), 30)

    def test_a_sweep_keeps_the_caller_who_is_locked_out(self):
        for _ in range(3):
            login_guard.record_failure('alice', '203.0.113.7')
        with patch.object(login_guard, 'SWEEP_ABOVE', 1):
            login_guard.record_failure('bob', '203.0.113.8')
        self.assertIsNotNone(login_guard.retry_after('alice', '203.0.113.7'))

    def test_a_name_or_password_that_is_no_text_is_a_bad_request(self):
        for body in ({'username': 5, 'password': 'x'}, {'username': 'a', 'password': ['x']},
                     {'username': 'a' * 500, 'password': 'x'}, ['a']):
            with self.subTest(body=body):
                self.assertEqual(self.client.post('/api/auth/login', json=body).status_code, 400)

    def test_guessing_through_change_password_locks_too(self):
        self.make_account()
        _, headers = self.sign_in()
        guess = {'current_password': 'a-wrong-guess', 'new_password': 'something-longer'}
        codes = [self.client.post('/api/auth/change-password', json=guess, headers=headers).status_code
                 for _ in range(4)]
        self.assertEqual(codes, [403, 403, 403, 429])

    def test_the_open_status_says_nothing_about_accounts(self):
        self.make_account()
        self.assertEqual(set(self.client.get('/api/auth/status').get_json()),
                         {'status', 'auth_configured', 'message'})


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *args):
        pass


class LiveConnectionTests(SignInTestCase):
    """Against the real Socket.IO server over HTTP: the check sits inside the library."""

    def setUp(self):
        super().setUp()
        self.make_account(must_change_password=False)
        app = Flask(__name__)
        self.socketio = SocketIO(app, async_mode='threading', cors_allowed_origins=['http://ours'])
        websocket.require_token_to_open(self.socketio)
        server = make_server('127.0.0.1', 0, app.wsgi_app, handler_class=QuietHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.address = f'http://127.0.0.1:{server.server_port}/socket.io/?EIO=4&transport='

    def open(self, transport='polling', **headers):
        answer = requests.get(self.address + transport, headers=headers, timeout=5)
        return answer.status_code

    def test_a_stranger_opens_nothing(self):
        self.assertEqual(self.open(), 401)
        self.assertEqual(self.open(Authorization='Bearer nonsense'), 401)
        self.assertEqual(self.open('websocket', Connection='Upgrade', Upgrade='websocket'), 401)
        self.assertEqual(self.socketio.server.eio.sockets, {})

    def test_a_signed_in_browser_opens_one(self):
        _, headers = self.sign_in()
        self.assertEqual(self.open(**headers), 200)
        self.assertEqual(len(self.socketio.server.eio.sockets), 1)

    def test_the_real_app_asks_for_the_token(self):
        self.assertIn('\nrequire_token_to_open(socketio)\n',
                      (REPO_ROOT / 'app.py').read_text(encoding='utf-8'))

    def test_a_wrong_page_address_is_still_told_apart(self):
        # docs/operations/public-address.md checks CORS_ORIGINS this way.
        self.assertEqual(self.open(Origin='http://ours'), 401)
        self.assertEqual(self.open(Origin='http://theirs'), 400)


if __name__ == '__main__':
    unittest.main()
