#!/usr/bin/env python3
"""
SABnzbd's page in Integrations (2.4.4): its queue, history, orphaned jobs and
warnings, and the few changes it can ask SABnzbd for.

What these hold down:

  1. Test mode sends SABnzbd nothing, whatever is pressed.
  2. Only a folder SABnzbd lists as orphaned right now is ever named to it,
     and never a path.
  3. Deleting orphaned jobs needs the admin's password again.
  4. A job Sonarr or Radarr is still importing stays on the history.
  5. Taking a job off the history never asks for its files to be deleted.

Every name is made up.
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from services.connectors import transport  # noqa: E402
from services.connectors.adapters import sabnzbd  # noqa: E402
from services.connectors.adapters.sabnzbd import Answer, SabnzbdConnector  # noqa: E402
from services.downloads import Refused  # noqa: E402
from services.downloads import entries as e  # noqa: E402
from services.downloads import sabnzbd_page as page  # noqa: E402


def result(ok=True, status=200, body='', parsed=None, error=None):
    return transport.TransportResult(ok=ok, status_code=status, body=body, parsed=parsed,
                                     cookies={}, error=error)


class AdapterTests(unittest.TestCase):
    def adapter(self):
        return SabnzbdConnector(config={'base_url': 'https://box.example/sabnzbd'},
                                secrets=lambda name: 'the-key')

    def test_no_change_is_sent_in_test_mode(self):
        adapter = self.adapter()
        with mock.patch.object(transport, 'send') as send, \
                mock.patch.object(sabnzbd, 'test_mode_enabled', return_value=True):
            for call in (lambda: adapter.retry('job1'),
                         lambda: adapter.add_orphan('Example.Job'),
                         lambda: adapter.delete_orphan('Example.Job'),
                         adapter.clear_warnings,
                         lambda: adapter.forget(['job1'])):
                done, words = call()
                self.assertFalse(done)
                self.assertIn('Test mode', words)
        send.assert_not_called()

    def test_each_change_is_the_call_sabnzbd_documents(self):
        seen = []

        def send(method, url, **kwargs):
            seen.append(url)
            return result(parsed={'status': True})
        adapter = self.adapter()
        with mock.patch.object(transport, 'send', side_effect=send), \
                mock.patch.object(sabnzbd, 'test_mode_enabled', return_value=False):
            self.assertTrue(adapter.retry('job1')[0])
            self.assertTrue(adapter.add_orphan('Example Job')[0])
            self.assertTrue(adapter.delete_orphan('Example Job')[0])
            self.assertTrue(adapter.clear_warnings()[0])
            self.assertTrue(adapter.forget(['job1'])[0])
        self.assertIn('mode=retry&value=job1', seen[0])
        self.assertIn('mode=status&name=add_orphan&value=Example+Job', seen[1])
        self.assertIn('mode=status&name=delete_orphan&value=Example+Job', seen[2])
        self.assertIn('mode=warnings&name=clear', seen[3])
        self.assertIn('mode=history&name=delete&value=job1', seen[4])
        self.assertNotIn('del_files', seen[4])

    def test_a_refusal_from_sabnzbd_is_not_a_success(self):
        with mock.patch.object(transport, 'send',
                               return_value=result(parsed={'status': False})), \
                mock.patch.object(sabnzbd, 'test_mode_enabled', return_value=False):
            done, words = self.adapter().delete_orphan('Example.Job')
        self.assertFalse(done)
        self.assertIn('refused', words)

    def test_orphans_are_the_folders_sabnzbd_lists(self):
        with mock.patch.object(transport, 'send', return_value=result(parsed={
                'status': {'folders': ['Example.Job', '', 7, 'Other.Job'], 'apikey': 'x'}})):
            answer = self.adapter().orphans()
        self.assertEqual(answer.data, ['Example.Job', 'Other.Job'])


class FakeSab:
    def __init__(self):
        self.slots = []
        self.rows = []
        self.folders_listed = []
        self.said = []
        self.sent = []
        self.down = False
        self.paused = False

    def queue(self, limit=200):
        if self.down:
            return Answer(False, error='Could not reach SABnzbd')
        return Answer(True, data={
            'version': '5.1.3', 'paused': self.paused, 'pause_int': '0',
            'status': 'Downloading' if self.slots else 'Idle', 'kbpersec': '2048.00',
            'mb': '300.00', 'mbleft': '100.00', 'timeleft': '0:01:40',
            'diskspace1': '10.00', 'noofslots_total': len(self.slots),
            'have_warnings': str(len(self.said)), 'slots': list(self.slots)})

    def history_page(self, start=0, limit=50, search='', failed_only=False):
        rows = [row for row in self.rows
                if (not failed_only or row['status'] == 'Failed')
                and search.lower() in row['name'].lower()]
        return Answer(True, data={'noofslots': len(rows), 'slots': rows[start:start + limit],
                                  'month_size': '208.5 G', 'total_size': '8.9 T',
                                  'week_size': '0', 'day_size': '0'})

    def job(self, job_id):
        return Answer(True, data=next((row for row in self.rows
                                       if row['nzo_id'] == job_id), None))

    def orphans(self):
        return Answer(True, data=list(self.folders_listed))

    def warnings(self):
        return Answer(True, data=list(self.said))

    def folders(self):
        return Answer(True, data={'complete': '/dl/complete', 'incomplete': '/dl/incomplete'})

    def retry(self, job_id):
        self.sent.append(('retry', job_id))
        return True, 'SABnzbd accepted it'

    def forget(self, job_ids, delete_files=False):
        self.sent.append(('forget', tuple(job_ids), delete_files))
        return True, 'SABnzbd accepted it'

    def add_orphan(self, folder):
        self.sent.append(('add_orphan', folder))
        return True, 'SABnzbd accepted it'

    def delete_orphan(self, folder):
        self.sent.append(('delete_orphan', folder))
        if folder == 'Stubborn.Job':
            return False, 'SABnzbd refused it'
        self.folders_listed.remove(folder)
        return True, 'SABnzbd accepted it'

    def clear_warnings(self):
        self.sent.append(('clear_warnings',))
        self.said = []
        return True, 'SABnzbd accepted it'


class FakeDownloads:
    """What the page uses of the Leftover downloads service."""

    def __init__(self, adapter, rehearsing=False):
        self.adapter = adapter
        self.rehearsing = rehearsing
        self.tracked = {}
        self.unread = []
        self._built = 'a list'
        self.measured_again = 0

    def _adapter(self, connector_id):
        return self.adapter if connector_id == 'sabnzbd' else None

    def _tracked(self):
        return self.tracked, self.unread

    def after_run(self):
        self.measured_again += 1


def row(job_id, name, status='Completed', **extra):
    return {'nzo_id': job_id, 'name': name, 'status': status, 'bytes': 1000,
            'category': 'tv', 'completed': 1_700_000_000, 'time_added': 1_699_999_000,
            'download_time': 90, 'fail_message': '', 'retry': False, **extra}


class PageTests(unittest.TestCase):
    def setUp(self):
        self.sab = FakeSab()
        self.downloads = FakeDownloads(self.sab)
        self.page = page.SabnzbdPage(self.downloads)
        for name in ('record', 'record_failure'):
            patcher = mock.patch.object(page, name)
            self.addCleanup(patcher.stop)
            setattr(self, name, patcher.start())

    # ------------------------------------------------------------- reads

    def test_off_and_down_are_said_apart(self):
        self.downloads.adapter = None
        self.assertEqual(self.page.live()['state'], 'off')
        self.assertEqual(self.page.history()['state'], 'off')
        self.assertEqual(self.page.problems()['state'], 'off')
        self.downloads.adapter = self.sab
        self.sab.down = True
        live = self.page.live()
        self.assertEqual(live['state'], 'down')
        self.assertIn('Could not reach', live['message'])

    def test_the_queue_is_in_bytes_and_seconds(self):
        self.sab.slots = [{'nzo_id': 'q1', 'filename': 'Example.Job', 'status': 'Downloading',
                           'percentage': '66', 'mb': '300.00', 'mbleft': '100.00',
                           'timeleft': '0:01:40', 'cat': 'tv', 'priority': 'Normal',
                           'direct_unpack': '10/30'},
                          {'nzo_id': 'q2', 'filename': 'Other.Job', 'status': 'Queued',
                           'percentage': '0', 'mb': '50', 'mbleft': '50',
                           'timeleft': '0:00:00'}]
        self.sab.rows = [row('h1', 'Unpacking.Job', status='Extracting',
                             action_line='Unpacking: 03/12'),
                         row('h2', 'Done.Job')]
        live = self.page.live()
        self.assertEqual(live['state'], 'ok')
        self.assertEqual(live['speed_bytes'], 2048 * 1024)
        self.assertEqual(live['left_bytes'], 100 * 1024 * 1024)
        self.assertEqual(live['time_left_seconds'], 100)
        self.assertEqual(live['free_bytes'], 10 * 1024 ** 3)
        first, second = live['jobs']
        self.assertEqual((first['phase'], first['percent'], first['time_left_seconds'],
                          first['unpacking']), ('downloading', 66.0, 100, '10/30'))
        self.assertEqual((second['phase'], second['time_left_seconds']), ('waiting', None))
        self.assertEqual([w['name'] for w in live['working']], ['Unpacking.Job'])
        self.assertEqual(live['working'][0]['doing'], 'Unpacking: 03/12')

    def test_one_read_answers_every_open_page(self):
        ticks = [100.0]
        self.page = page.SabnzbdPage(self.downloads, monotonic=lambda: ticks[0])
        with mock.patch.object(self.sab, 'queue', wraps=self.sab.queue) as queue:
            self.page.live()
            self.page.live()
            self.assertEqual(queue.call_count, 1)
            ticks[0] += page.LIVE_SECONDS + 1
            self.page.live()
            self.assertEqual(queue.call_count, 2)

    def test_history_is_paged_and_keyed_like_leftover_downloads(self):
        self.sab.rows = [row('h1', 'Example.Job'),
                         row('h2', 'Broken.Job', status='Failed', retry=True,
                             fail_message='Aborted, cannot be completed\nmore')]
        history = self.page.history(limit=1)
        self.assertEqual((history['total'], len(history['rows'])), (2, 1))
        self.assertEqual(history['rows'][0]['key'], 'sabnzbd:h1')
        failed = self.page.history(failed_only=True)['rows'][0]
        self.assertEqual((failed['phase'], failed['can_retry'], failed['fail_message']),
                         ('failed', True, 'Aborted, cannot be completed'))
        self.assertEqual(self.page.history(limit=5000)['limit'], page.HISTORY_PAGE_MAX)

    def test_problems_lists_orphans_and_warnings_newest_first(self):
        self.sab.folders_listed = ['Example.Job']
        self.sab.said = [{'type': 'WARNING', 'text': 'first', 'time': 1_700_000_000},
                         {'type': 'ERROR', 'text': 'second', 'time': 1_700_000_100},
                         'a bare line']
        problems = self.page.problems()
        self.assertEqual(problems['orphans'], [{
            'name': 'Example.Job', 'key': e.folder_key('/dl/incomplete/Example.Job')}])
        self.assertEqual([w['text'] for w in problems['warnings']],
                         ['a bare line', 'second', 'first'])
        self.assertEqual(problems['warnings'][1]['kind'], 'error')
        self.assertEqual(problems['warnings_total'], 3)

    # ------------------------------------------------------------ changes

    def test_only_a_failed_job_sabnzbd_offers_is_tried_again(self):
        self.sab.rows = [row('h1', 'Example.Job'),
                         row('h2', 'Broken.Job', status='Failed', retry=True)]
        with self.assertRaises(Refused):
            self.page.retry_job('h1')
        with self.assertRaises(Refused):
            self.page.retry_job('gone')
        self.assertEqual(self.sab.sent, [])
        self.assertIn('trying it again', self.page.retry_job('h2')['message'])
        self.assertEqual(self.sab.sent, [('retry', 'h2')])
        self.assertIsNone(self.downloads._built)

    def test_a_job_still_being_imported_stays_on_the_history(self):
        self.sab.rows = [row('h1', 'Example.Job'), row('h3', 'Busy.Job', status='Extracting')]
        self.downloads.tracked = {'h1': {'holds': True, 'service': 'Sonarr'}}
        with self.assertRaises(Refused) as refused:
            self.page.forget_job('h1')
        self.assertIn('Sonarr is still', refused.exception.message)
        self.downloads.tracked = {}
        self.downloads.unread = ['Radarr']
        with self.assertRaises(Refused) as refused:
            self.page.forget_job('h1')
        self.assertIn('Radarr did not answer', refused.exception.message)
        self.downloads.unread = []
        with self.assertRaises(Refused):
            self.page.forget_job('h3')
        self.assertEqual(self.sab.sent, [])

    def test_taking_a_job_off_the_history_never_asks_for_its_files(self):
        self.sab.rows = [row('h1', 'Example.Job')]
        self.page.forget_job('h1')
        self.assertEqual(self.sab.sent, [('forget', ('h1',), False)])

    def test_only_a_listed_orphan_is_named_to_sabnzbd(self):
        self.sab.folders_listed = ['Example.Job', 'Other.Job', 'Stubborn.Job']
        for names in (['Not.Listed'], ['../Example.Job'], ['/dl/incomplete/Example.Job'], []):
            with self.assertRaises(Refused):
                self.page.delete_orphans(names)
        with self.assertRaises(Refused):
            self.page.retry_orphan('Not.Listed')
        self.assertEqual(self.sab.sent, [])

        done = self.page.delete_orphans(['Example.Job', 'Not.Listed', 'Stubborn.Job'])
        self.assertEqual(self.sab.sent, [('delete_orphan', 'Example.Job'),
                                         ('delete_orphan', 'Stubborn.Job')])
        self.assertEqual(done['deleted'], ['Example.Job'])
        self.assertEqual(done['failed'][0]['name'], 'Stubborn.Job')
        self.assertEqual(self.downloads.measured_again, 1)

        self.page.retry_orphan('Other.Job')
        self.assertEqual(self.sab.sent[-1], ('add_orphan', 'Other.Job'))

    def test_a_rehearsal_checks_everything_and_sends_nothing(self):
        self.downloads.rehearsing = True
        self.sab.rows = [row('h1', 'Example.Job'),
                         row('h2', 'Broken.Job', status='Failed', retry=True)]
        self.sab.folders_listed = ['Example.Job']
        for call in (lambda: self.page.retry_job('h2'),
                     lambda: self.page.forget_job('h1'),
                     lambda: self.page.retry_orphan('Example.Job'),
                     lambda: self.page.delete_orphans(['Example.Job']),
                     self.page.clear_warnings):
            done = call()
            self.assertTrue(done['rehearsal'])
            self.assertIn('Test mode', done['message'])
        self.assertEqual(self.sab.sent, [])
        self.assertEqual(self.downloads.measured_again, 0)
        # The checks still run: a rehearsal of something not allowed is refused.
        with self.assertRaises(Refused):
            self.page.delete_orphans(['Not.Listed'])
        with self.assertRaises(Refused):
            self.page.retry_job('h1')


class FreeSpaceTests(unittest.TestCase):
    def test_a_full_disk_is_zero_and_no_answer_is_not_known(self):
        self.assertEqual(page._free_bytes('0.00'), 0)
        self.assertEqual(page._free_bytes('1.5'), int(1.5 * 1024 ** 3))
        for unsaid in (None, '', 'n/a', '-1'):
            self.assertIsNone(page._free_bytes(unsaid), unsaid)


class RouteTests(unittest.TestCase):
    IDENTITY = {'account_id': 1, 'username': 'tester', 'role': 'admin', 'token_version': 1,
                'must_change_password': False, 'source': 'db'}

    def setUp(self):
        import auth
        import login_guard
        import routes.sabnzbd as routes
        from flask import Flask
        before = login_guard.current_config()
        self.addCleanup(lambda: login_guard.configure(**before))
        login_guard.configure(max_attempts=5, window_seconds=900, lockout_seconds=900,
                              enabled=True)
        login_guard.reset()
        self.addCleanup(login_guard.reset)
        self.page = mock.Mock()
        self.page.history.return_value = {'state': 'ok', 'rows': []}
        self.page.problems.return_value = {'state': 'ok'}
        self.page.delete_orphans.return_value = {'message': 'Deleted.'}
        self.page.retry_orphan.return_value = {'message': 'Back.'}
        self.page.forget_job.return_value = {'message': 'Taken off.'}
        routes.init_sabnzbd_routes(self.page)
        self.addCleanup(routes.init_sabnzbd_routes, None)
        app = Flask(__name__)
        app.register_blueprint(routes.sabnzbd_bp, url_prefix='/api')
        self.client = app.test_client()
        self.password = 'the right one'
        for target, value in (
                ('auth.get_token_from_request', lambda: 'token'),
                ('auth.validate_token', lambda *a, **k: {'sub': 'tester', 'type': 'access'}),
                ('auth.resolve_identity', lambda payload: (self.IDENTITY, auth.REASON_OK)),
                ('routes.remote_space.authenticate',
                 lambda name, password: self.IDENTITY if password == self.password else None),
                ('routes.remote_space.record_refusal', lambda *a, **k: None)):
            patcher = mock.patch(target, side_effect=value)
            self.addCleanup(patcher.stop)
            patcher.start()

    def test_what_sabnzbd_refused_and_a_locked_password_keep_their_status(self):
        self.page.retry_job.side_effect = Refused('SABnzbd did not take it.', 502)
        self.assertEqual(self.client.post('/api/sabnzbd/history/h1/retry').status_code, 502)
        self.page.forget_job.side_effect = Refused('SABnzbd is busy with it.', 409)
        self.assertEqual(self.client.post('/api/sabnzbd/history/h1/forget').status_code, 409)
        self.page.delete_orphans.side_effect = Refused('SABnzbd did not delete it.', 502)
        post = lambda password: self.client.post(  # noqa: E731
            '/api/sabnzbd/orphans/delete', json={'names': ['Example.Job'], 'password': password})
        self.assertEqual(post(self.password).status_code, 502)
        # Too many wrong passwords lock the delete, whatever is typed next.
        for _ in range(5):
            post('typo')
        self.assertEqual(post(self.password).status_code, 429)
        self.assertEqual(self.page.delete_orphans.call_count, 1)

    def test_orphans_are_not_deleted_without_the_right_password(self):
        post = lambda **body: self.client.post('/api/sabnzbd/orphans/delete', json=body)  # noqa: E731
        self.assertEqual(post(names=['Example.Job']).status_code, 400)
        wrong = post(names=['Example.Job'], password='typo')
        self.assertEqual(wrong.status_code, 403)
        self.assertEqual(wrong.get_json()['code'], 'INVALID_CREDENTIALS')
        self.page.delete_orphans.assert_not_called()
        self.assertEqual(post(names=['Example.Job'], password=self.password).status_code, 200)
        self.page.delete_orphans.assert_called_once_with(['Example.Job'])

    def test_a_body_that_is_not_what_the_page_sends_is_a_400(self):
        for body in ([1], 'text', {'names': 'Example.Job'}, {'names': []}, {'names': [7]}):
            answer = self.client.post('/api/sabnzbd/orphans/delete', json=body)
            self.assertEqual(answer.status_code, 400, body)
        for body in ({}, {'name': 7}, {'name': ''}):
            answer = self.client.post('/api/sabnzbd/orphans/retry', json=body)
            self.assertEqual(answer.status_code, 400, body)
        self.page.delete_orphans.assert_not_called()
        self.page.retry_orphan.assert_not_called()

    def test_the_history_filters_reach_the_page(self):
        self.client.get('/api/sabnzbd/history?start=50&limit=25&search=example&failed=1')
        self.page.history.assert_called_once_with(start=50, limit=25, search='example',
                                                  failed_only=True)
        self.client.get('/api/sabnzbd/history?start=abc')
        self.page.history.assert_called_with(start=0, limit=50, search='', failed_only=False)

    def test_a_refusal_keeps_its_status(self):
        self.page.forget_job.side_effect = Refused('Sonarr is still importing it.', 409)
        answer = self.client.post('/api/sabnzbd/history/h1/forget')
        self.assertEqual(answer.status_code, 409)
        self.assertIn('Sonarr', answer.get_json()['message'])

    def test_nothing_answers_without_a_sign_in(self):
        with mock.patch('auth.get_token_from_request', return_value=None):
            self.assertEqual(self.client.get('/api/sabnzbd/live').status_code, 401)
            self.assertEqual(self.client.post('/api/sabnzbd/warnings/clear').status_code, 401)


if __name__ == '__main__':
    unittest.main()
