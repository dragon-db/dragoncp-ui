#!/usr/bin/env python3
"""
qBittorrent's page in Integrations (2.4.4): its torrents, private or public,
the torrents on the same files, and the changes its own web page offers.

What these hold down:

  1. Test mode sends qBittorrent nothing, whatever is pressed.
  2. A private torrent, one whose tracker type is not known, and one Prowlarr
     lists as private are never deleted from this page.
  3. Files another torrent still seeds are never deleted. The torrent goes,
     the files stay.
  4. Deleting needs the admin's password again.
  5. No tracker address, with its passkey, reaches the browser.
  6. A torrent DragonCP has not measured is held to the same rules: its
     cross-seeds, Sonarr and Radarr, and Prowlarr's list are all still asked.

Every name is made up.
"""

import json
import os
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

from flask import Flask

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / 'tests'))

import auth  # noqa: E402
import login_guard  # noqa: E402
import test_downloads as base  # noqa: E402
from routes import qbittorrent as routes  # noqa: E402
from services.connectors.adapters import qbittorrent  # noqa: E402
from services.connectors.adapters.qbittorrent import Answer, QBittorrentConnector  # noqa: E402
from services.downloads import Refused  # noqa: E402
from services.downloads import entries as e  # noqa: E402
from services.downloads import qbittorrent_page as page  # noqa: E402
from services.downloads import trackers as t  # noqa: E402

PUBLIC, PRIVATE, LINKED, TWIN = 'a' * 40, 'b' * 40, 'c' * 40, 'd' * 40
PASSKEY = '0123456789abcdef'
NAMES = t.from_indexers([
    {'name': 'Alpha Tracker', 'protocol': 'torrent', 'privacy': 'private',
     'indexerUrls': ['https://alpha.example/']},
    {'name': 'Bravo Open', 'protocol': 'torrent', 'privacy': 'public',
     'indexerUrls': ['https://bravo.example/']},
])


class AdapterTests(unittest.TestCase):
    def adapter(self):
        return QBittorrentConnector(config={'base_url': 'https://box.example/qbittorrent'},
                                    secrets=lambda name: 'secret')

    def test_no_change_is_sent_in_test_mode(self):
        adapter = self.adapter()
        with mock.patch.object(adapter, '_call') as call, \
                mock.patch.object(qbittorrent, 'test_mode_enabled', return_value=True):
            for change in (adapter.stop, adapter.start, adapter.force_start,
                           adapter.reannounce, adapter.remove):
                done, words = change([PUBLIC])
                self.assertFalse(done)
                self.assertIn('Test mode', words)
        call.assert_not_called()

    def test_each_change_is_the_call_qbittorrent_documents(self):
        adapter = self.adapter()
        with mock.patch.object(adapter, '_call', return_value=Answer(True)) as call, \
                mock.patch.object(qbittorrent, 'test_mode_enabled', return_value=False):
            self.assertTrue(adapter.stop([PUBLIC, PRIVATE])[0])
            self.assertTrue(adapter.force_start([PUBLIC])[0])
            self.assertTrue(adapter.reannounce([PUBLIC])[0])
            self.assertTrue(adapter.start([PUBLIC])[0])
        sent = [(c.args[1], c.kwargs['data']) for c in call.call_args_list]
        self.assertEqual(sent, [
            ('/torrents/stop', {'hashes': f"{PUBLIC}|{PRIVATE}"}),
            ('/torrents/setForceStart', {'hashes': PUBLIC, 'value': 'true'}),
            ('/torrents/reannounce', {'hashes': PUBLIC}),
            # A start takes the force off first, so the limits apply again.
            ('/torrents/setForceStart', {'hashes': PUBLIC, 'value': 'false'}),
            ('/torrents/start', {'hashes': PUBLIC}),
        ])
        self.assertTrue(all(c.args[0] == 'POST' for c in call.call_args_list))

    def test_a_refusal_is_not_a_success_and_nothing_follows_it(self):
        adapter = self.adapter()
        with mock.patch.object(adapter, '_call',
                               return_value=Answer(False, error='Conflict')) as call, \
                mock.patch.object(qbittorrent, 'test_mode_enabled', return_value=False):
            self.assertEqual(adapter.start([PUBLIC]), (False, 'Conflict'))
            self.assertEqual(adapter.stop([]), (False, 'No torrent was named'))
        self.assertEqual(call.call_count, 1)


class FakeArr:
    """Sonarr or Radarr: a queue that holds a download, or does not answer."""

    def __init__(self, download_ids=(), answers=True):
        self.rows = [{'downloadId': one} for one in download_ids]
        self.answers = answers

    def queue_all(self):
        return self.answers, list(self.rows)

    def classify_row(self, row):
        return {'holds': True, 'why': ''}


class FakeTimer:
    started = []

    def __init__(self, seconds, call):
        self.seconds, self.call, self.cancelled = seconds, call, False

    def start(self):
        FakeTimer.started.append(self)

    def cancel(self):
        self.cancelled = True


class PageTests(base.ServiceTests):
    """The scratch remote server of the main tests, seen from qBittorrent's page."""

    def setUp(self):
        super().setUp()
        self.qbit.rows.clear()
        self.qbit.add(PUBLIC, 'Old.Public', category='tv', tags='one, two',
                      tracker=f"https://tracker.bravo.example/{PASSKEY}/announce",
                      magnet_uri=f"magnet:?xt=urn:btih:{PUBLIC}", size=3000, upspeed=2048,
                      state='uploading', ratio=1.5, uploaded=4500, trackers_count=3)
        self.qbit.add(PRIVATE, 'Old.Private', private=True, category='films',
                      tracker=f"https://tracker.alpha.example/{PASSKEY}/announce", size=2000)
        self.qbit.add(LINKED, 'Linked.Pack', category='tv', size=5100, state='stoppedUP')
        self.qbit.trackers = lambda torrent_hash: Answer(True, data=[
            {'url': '** [DHT] **', 'status': 2, 'msg': ''},
            {'url': '** [PeX] **', 'status': 0, 'msg': 'This torrent is private'},
            {'url': f"https://tracker.bravo.example/{PASSKEY}/announce", 'status': 2,
             'msg': ''},
            {'url': f"udp://open.charlie.example:1337/{PASSKEY}", 'status': 4,
             'msg': 'Connection timed out'}])
        self.calls = []
        for name in ('stop', 'start', 'force_start', 'reannounce'):
            setattr(self.qbit, name, self.change(name))
        FakeTimer.started = []
        self.time = 100.0
        self.recorded = []
        for target in ('record', 'record_failure'):
            patcher = mock.patch.object(
                page, target, side_effect=lambda kind, summary, **more: self.recorded.append(
                    (kind, summary)))
            self.addCleanup(patcher.stop)
            patcher.start()

    def change(self, name):
        def call(hashes):
            self.calls.append((name, list(hashes)))
            return True, 'qBittorrent accepted it'
        return call

    def page(self, rehearse=False, names=None):
        service = self.measured(rehearse=rehearse)
        if names is not None:
            service._tracker_map = names
            service.tracker_names = lambda refresh=False: names
        return page.QbittorrentPage(service, monotonic=lambda: self.time, timer=FakeTimer)

    def unmeasured(self, **adapters):
        """The page before any measurement: nothing says where a torrent's files are."""
        service = self.service(adapters=dict({'qbittorrent': self.qbit, 'sabnzbd': self.sab},
                                             **adapters))
        return page.QbittorrentPage(service, monotonic=lambda: self.time, timer=FakeTimer)

    def listed(self, shown):
        return {row['hash']: row for row in shown.torrents()['torrents']}

    def twin(self, **extra):
        """A second torrent on the public one's folder: a cross-seed."""
        self.qbit.add(TWIN, 'Old.Public', **extra)

    # --------------------------------------------------------------- reads

    def test_the_list_says_private_or_public_and_never_an_address(self):
        answer = self.page(names=NAMES).torrents()
        self.assertEqual(answer['state'], 'ok')
        rows = {row['hash']: row for row in answer['torrents']}
        self.assertIs(rows[PUBLIC]['private'], False)
        self.assertEqual(rows[PUBLIC]['lock'], '')
        self.assertEqual(rows[PUBLIC]['tracker'], 'tracker.bravo.example')
        self.assertEqual(rows[PUBLIC]['tracker_name'], 'Bravo Open')
        self.assertEqual((rows[PUBLIC]['category'], rows[PUBLIC]['status']), ('tv', 'seeding'))
        self.assertEqual((rows[PUBLIC]['up_speed'], rows[PUBLIC]['ratio']), (2048, 1.5))
        self.assertIs(rows[PRIVATE]['private'], True)
        self.assertEqual(rows[PRIVATE]['privacy_by'], 'both')
        self.assertEqual(rows[PRIVATE]['lock'], 'private')
        self.assertEqual(rows[LINKED]['status'], 'stopped')
        self.assertTrue(rows[LINKED]['used_by_library'])
        self.assertEqual(answer['totals'] | {'bytes': 0}, {
            'count': 3, 'private': 1, 'public': 2, 'unknown': 0, 'cross': 0, 'bytes': 0,
            'down_speed': 0, 'up_speed': 2048, 'uploading': 1})
        self.assertEqual(answer['categories'], [{'name': 'films', 'count': 1},
                                                {'name': 'tv', 'count': 2}])
        sent = json.dumps(answer)
        for secret in (PASSKEY, 'announce', 'magnet:'):
            self.assertNotIn(secret, sent)

    def test_off_and_down_are_said_apart(self):
        shown = self.page()
        self.qbit.down = True
        self.time += page.LIVE_SECONDS + 1
        self.assertEqual(shown.torrents()['state'], 'down')
        off = page.QbittorrentPage(self.service(adapters={'sabnzbd': self.sab}))
        self.assertEqual(off.torrents()['state'], 'off')
        with self.assertRaises(Refused):
            off.details(PUBLIC)

    def test_one_read_answers_every_open_page(self):
        shown = self.page()
        with mock.patch.object(self.qbit, 'torrents', wraps=self.qbit.torrents) as asked:
            shown.torrents()
            before = asked.call_count
            shown._rows(self.qbit)
            shown._rows(self.qbit)
            self.assertEqual(asked.call_count, before)
            self.time += page.LIVE_SECONDS + 1
            shown._rows(self.qbit)
            self.assertEqual(asked.call_count, before + 1)
            shown._rows(self.qbit, fresh=True)
            self.assertEqual(asked.call_count, before + 2)

    def test_torrents_on_one_folder_are_a_cross_seed_group(self):
        self.twin(private=True, tracker=f"https://tracker.alpha.example/{PASSKEY}/announce")
        shown = self.page(names=NAMES)
        rows = self.listed(shown)
        self.assertEqual(rows[PUBLIC]['same_count'], 1)
        self.assertEqual(rows[TWIN]['same_count'], 1)
        self.assertEqual(rows[PUBLIC]['files_stay'], 'shared')
        self.assertEqual(rows[PRIVATE]['same_count'], 0)
        self.assertEqual(shown.torrents()['totals']['cross'], 2)
        detail = shown.details(PUBLIC)
        self.assertEqual([(s['hash'], s['how'], s['private'], s['tracker_name'])
                          for s in detail['siblings']],
                         [(TWIN, 'same', True, 'Alpha Tracker')])
        self.assertIn('stay', detail['files_stay_why'])

    def test_a_torrent_added_since_the_last_look_is_seen_as_a_cross_seed(self):
        shown = self.page(names=NAMES)
        shown.torrents()
        # Added a moment ago: DragonCP's own list does not have it yet.
        self.twin(private=None, tracker=f"https://tracker.alpha.example/{PASSKEY}/announce")
        self.time += page.LIVE_SECONDS + 1
        rows = self.listed(shown)
        self.assertEqual(rows[PUBLIC]['same_count'], 1)
        # Prowlarr names its tracker as private, so it is locked from the start.
        self.assertIs(rows[TWIN]['private'], True)
        self.assertEqual(rows[TWIN]['privacy_by'], 'prowlarr')
        self.assertEqual(rows[TWIN]['lock'], 'private')

    def test_a_torrent_with_no_private_flag_is_treated_as_private(self):
        self.qbit.rows[0].pop('private')
        rows = self.listed(self.page())
        self.assertIsNone(rows[PUBLIC]['private'])
        self.assertEqual(rows[PUBLIC]['lock'], 'unknown')

    def test_opening_a_torrent_lists_its_trackers_by_host(self):
        detail = self.page(names=NAMES).details(PUBLIC)
        hosts = [row['host'] for row in detail['trackers']['trackers']]
        self.assertEqual(hosts, ['tracker.bravo.example', 'open.charlie.example'])
        self.assertEqual([row['state'] for row in detail['trackers']['trackers']],
                         ['working', 'failing'])
        self.assertEqual([(row['name'], row['state']) for row in detail['trackers']['special']],
                         [('DHT', 'working'), ('PeX', 'off')])
        self.assertEqual(detail['tags'], ['one', 'two'])
        self.assertTrue(detail['save_path'].endswith('/Old.Public'))
        self.assertNotIn(PASSKEY, json.dumps(detail))

    def test_a_torrent_that_is_not_there_is_said_so(self):
        shown = self.page()
        for wrong, status in (('e' * 40, 404), ('not-a-hash', 400), ('../etc', 400)):
            with self.assertRaises(Refused) as refused:
                shown.details(wrong)
            self.assertEqual(refused.exception.status, status, wrong)

    # ------------------------------------------------------------- changes

    def test_stop_start_force_and_reannounce_reach_qbittorrent(self):
        shown = self.page()
        for action in ('stop', 'start', 'force_start', 'reannounce'):
            self.assertIn('message', shown.act(PRIVATE.upper(), action))
        self.assertEqual(self.calls, [(action, [PRIVATE]) for action in
                                      ('stop', 'start', 'force_start', 'reannounce')])
        self.assertEqual([kind for kind, _ in self.recorded],
                         ['storage.qbittorrent_stop', 'storage.qbittorrent_start',
                          'storage.qbittorrent_force_start', 'storage.qbittorrent_reannounce'])
        for action, wanted in (('delete', PUBLIC), ('stop', 'e' * 40)):
            with self.assertRaises(Refused):
                shown.act(wanted, action)

    def test_a_change_qbittorrent_refuses_is_an_error(self):
        shown = self.page()
        self.qbit.stop = lambda hashes: (False, 'Conflict')
        with self.assertRaises(Refused) as refused:
            shown.act(PUBLIC, 'stop')
        self.assertEqual(refused.exception.status, 502)
        self.assertEqual(self.recorded[-1][0], 'storage.qbittorrent_stop')

    def test_a_rehearsal_checks_everything_and_sends_nothing(self):
        shown = self.page(rehearse=True)
        self.assertTrue(shown.torrents()['rehearsal'])
        self.assertTrue(shown.act(PUBLIC, 'stop')['rehearsal'])
        answer = shown.delete(PUBLIC, True)
        self.assertTrue(answer['rehearsal'])
        self.assertIn('Test mode', answer['message'])
        # The rules are still applied in a rehearsal.
        with self.assertRaises(Refused):
            shown.delete(PRIVATE, False)
        self.assertEqual((self.calls, self.qbit.removed), ([], []))
        self.assertTrue(os.path.exists(f"{self.torrents}/Old.Public/x.mkv"))
        self.assertEqual(FakeTimer.started, [])

    # ---------------------------------------------------------- the delete

    def test_a_public_torrent_goes_with_its_files(self):
        shown = self.page()
        answer = shown.delete(PUBLIC, True)
        self.assertTrue(answer['files_gone'])
        self.assertEqual(self.qbit.removed_with_files, {PUBLIC: True})
        self.assertFalse(os.path.exists(f"{self.torrents}/Old.Public"))
        self.assertEqual(self.recorded[-1][0], 'storage.qbittorrent_delete')
        self.assertNotIn(PUBLIC, self.listed(shown))
        # The remote folders are measured again later, once.
        self.assertEqual(len(FakeTimer.started), 1)
        self.assertEqual(FakeTimer.started[0].seconds, page.REMEASURE_AFTER_SECONDS)

    def test_deletes_in_a_row_are_one_measurement(self):
        shown = self.page()
        shown._measure_later()
        shown._measure_later()
        self.assertEqual([timer.cancelled for timer in FakeTimer.started], [True, False])

    def test_a_torrent_can_go_and_leave_its_files(self):
        answer = self.page().delete(PUBLIC, False)
        self.assertFalse(answer['files_gone'])
        self.assertEqual(self.qbit.removed_with_files, {PUBLIC: False})
        self.assertTrue(os.path.exists(f"{self.torrents}/Old.Public/x.mkv"))
        self.assertEqual(FakeTimer.started, [])

    def test_a_private_torrent_is_never_deleted(self):
        shown = self.page()
        for with_files in (True, False):
            with self.assertRaises(Refused) as refused:
                shown.delete(PRIVATE, with_files)
            self.assertIn('Private tracker', refused.exception.message)
        self.assertEqual(self.qbit.removed, [])

    def test_a_torrent_of_unknown_tracker_type_is_never_deleted(self):
        self.qbit.rows[0].pop('private')
        with self.assertRaises(Refused) as refused:
            self.page().delete(PUBLIC, False)
        self.assertIn('treated as private', refused.exception.message)
        self.assertEqual(self.qbit.removed, [])

    def test_a_torrent_prowlarr_lists_as_private_is_never_deleted(self):
        self.qbit.rows[0]['tracker'] = f"https://tracker.alpha.example/{PASSKEY}/announce"
        with self.assertRaises(Refused) as refused:
            self.page(names=NAMES).delete(PUBLIC, False)
        self.assertIn('Prowlarr', refused.exception.message)
        self.assertEqual(self.qbit.removed, [])

    def test_qbittorrent_is_asked_about_that_torrent_again_at_the_last_moment(self):
        shown = self.page()
        self.qbit.private_now[PUBLIC] = True
        with self.assertRaises(Refused) as refused:
            shown.delete(PUBLIC, True)
        self.assertEqual(refused.exception.status, 502)
        self.assertIn(PUBLIC, self.qbit.asked_private)
        self.assertEqual(self.qbit.removed, [])
        self.assertTrue(os.path.exists(f"{self.torrents}/Old.Public/x.mkv"))

    def test_files_another_torrent_seeds_stay(self):
        self.twin(private=True)
        answer = self.page().delete(PUBLIC, True)
        self.assertFalse(answer['files_gone'])
        self.assertIn('another torrent', answer['message'])
        self.assertEqual(self.qbit.removed_with_files, {PUBLIC: False})
        self.assertTrue(os.path.exists(f"{self.torrents}/Old.Public/x.mkv"))
        self.assertEqual(FakeTimer.started, [])

    def test_files_a_torrent_added_a_moment_ago_seeds_stay(self):
        shown = self.page()
        shown.torrents()
        self.twin(private=True)
        shown.delete(PUBLIC, True)
        self.assertEqual(self.qbit.removed_with_files, {PUBLIC: False})
        self.assertTrue(os.path.exists(f"{self.torrents}/Old.Public/x.mkv"))

    def test_a_cross_seed_is_seen_without_a_measurement(self):
        self.twin(private=True)
        shown = self.unmeasured()
        self.assertEqual(shown.downloads._current()['by_key'][f"qbittorrent:{PUBLIC}"]['_paths'],
                         [])
        answer = shown.delete(PUBLIC, True)
        self.assertFalse(answer['files_gone'])
        self.assertIn('another torrent', answer['message'])
        self.assertEqual(self.qbit.removed_with_files, {PUBLIC: False})
        self.assertTrue(os.path.exists(f"{self.torrents}/Old.Public/x.mkv"))

    def test_an_unmeasured_torrent_alone_on_its_files_goes_with_them(self):
        answer = self.unmeasured().delete(PUBLIC, True)
        self.assertTrue(answer['files_gone'])
        self.assertEqual(self.qbit.removed_with_files, {PUBLIC: True})

    def test_files_stay_when_nothing_says_which_are_its_own(self):
        # No folder of its own, and qBittorrent cannot list its files.
        loose = 'e' * 40
        self.qbit.add(loose, 'Loose.Files', content_path=self.torrents)
        for shown in (self.unmeasured(), self.page()):
            self.qbit.removed_with_files.clear()
            if not any(row['hash'] == loose for row in self.qbit.rows):
                self.qbit.add(loose, 'Loose.Files', content_path=self.torrents)
            answer = shown.delete(loose, True)
            self.assertFalse(answer['files_gone'])
            self.assertIn('could not tell which files are its own', answer['message'])
            self.assertEqual(self.qbit.removed_with_files, {loose: False})
        self.assertTrue(os.path.exists(f"{self.torrents}/Old.Public/x.mkv"))

    def test_loose_files_another_torrent_also_has_stay(self):
        first, second = 'e' * 40, 'f' * 40
        self.put(f"{self.torrents}/loose.mkv", 600)
        for one in (first, second):
            self.qbit.add(one, 'Loose.Files', content_path=self.torrents)
            self.qbit.file_lists[one] = ['loose.mkv']
        self.unmeasured().delete(first, True)
        self.assertEqual(self.qbit.removed_with_files, {first: False})
        self.assertTrue(os.path.exists(f"{self.torrents}/loose.mkv"))

    def test_an_unread_torrent_sonarr_still_holds_is_not_deleted(self):
        shown = self.unmeasured(sonarr=FakeArr([PUBLIC]))
        entry = shown.downloads._current()['by_key'][f"qbittorrent:{PUBLIC}"]
        self.assertEqual(entry['state'], e.UNREAD)
        self.assertEqual(self.listed(shown)[PUBLIC]['lock'], 'busy')
        for with_files in (True, False):
            with self.assertRaises(Refused) as refused:
                shown.delete(PUBLIC, with_files)
            self.assertIn('Sonarr is still downloading or importing it',
                          refused.exception.message)
        self.assertEqual(self.qbit.removed, [])

    def test_an_unread_torrent_is_not_deleted_while_radarr_is_silent(self):
        shown = self.unmeasured(radarr=FakeArr(answers=False))
        with self.assertRaises(Refused) as refused:
            shown.delete(PUBLIC, False)
        self.assertIn('Radarr did not answer', refused.exception.message)
        self.assertEqual(self.qbit.removed, [])
        # A torrent whose files qBittorrent cannot list is unread too.
        loose = 'e' * 40
        self.qbit.add(loose, 'Loose.Files', content_path=self.torrents)
        measured = page.QbittorrentPage(
            self.measured(adapters={'qbittorrent': self.qbit, 'sabnzbd': self.sab,
                                    'sonarr': FakeArr([loose])}),
            monotonic=lambda: self.time, timer=FakeTimer)
        with self.assertRaises(Refused) as refused:
            measured.delete(loose, False)
        self.assertIn('Sonarr', refused.exception.message)
        self.assertEqual(self.qbit.removed, [])

    def test_prowlarr_is_asked_about_every_tracker_at_the_last_moment(self):
        private = {'url': f"https://tracker.alpha.example/{PASSKEY}/announce", 'status': 2}
        public = {'url': f"https://tracker.bravo.example/{PASSKEY}/announce", 'status': 2}
        # A stopped torrent whose row names no tracker, then one whose row
        # names its public tracker and whose second tracker is the private one.
        for row_tracker, listed in (('', [private]), (public['url'], [public, private])):
            self.qbit.rows[0]['tracker'] = row_tracker
            self.qbit.trackers = lambda torrent_hash, listed=listed: Answer(True, data=[
                {'url': '** [DHT] **', 'status': 2}] + listed)
            shown = self.page(names=NAMES)
            self.assertEqual(self.listed(shown)[PUBLIC]['lock'], '')
            with self.assertRaises(Refused) as refused:
                shown.delete(PUBLIC, True)
            self.assertEqual(refused.exception.status, 502)
            self.assertIn('Prowlarr lists its tracker, Alpha Tracker, as private',
                          refused.exception.message)
        self.assertEqual(self.qbit.removed, [])
        self.assertTrue(os.path.exists(f"{self.torrents}/Old.Public/x.mkv"))

    def test_a_torrent_with_no_tracker_to_check_is_not_deleted(self):
        self.qbit.rows[0]['tracker'] = ''
        self.qbit.trackers = lambda torrent_hash: Answer(False, error='no answer')
        with self.assertRaises(Refused) as refused:
            self.page(names=NAMES).delete(PUBLIC, True)
        self.assertIn('did not list its trackers', refused.exception.message)
        self.assertEqual(self.qbit.removed, [])
        # With no list from Prowlarr there is nothing to check against.
        self.page().delete(PUBLIC, True)
        self.assertEqual(self.qbit.removed, [PUBLIC])

    def test_prowlarrs_list_still_locks_after_a_restart(self):
        self.qbit.rows[0]['tracker'] = f"https://tracker.alpha.example/{PASSKEY}/announce"
        service = self.measured()
        service.store.set_trackers({'at': service.clock().isoformat(), 'sites': NAMES})
        self.assertIsNone(service._tracker_map)
        shown = page.QbittorrentPage(service, monotonic=lambda: self.time, timer=FakeTimer)
        # Even when DragonCP's own list cannot be built just now.
        with mock.patch.object(service, '_current', side_effect=RuntimeError('boom')):
            row = self.listed(shown)[PUBLIC]
        self.assertEqual((row['private'], row['privacy_by'], row['lock']),
                         (True, 'prowlarr', 'private'))

    def test_a_button_asks_qbittorrent_for_that_one_torrent(self):
        shown = self.page()
        asked = []
        real = self.qbit.torrents
        self.qbit.torrents = lambda hashes=(): asked.append(list(hashes)) or real(hashes)
        shown.act(PUBLIC, 'reannounce')
        self.assertEqual(asked, [[PUBLIC]])
        self.qbit.down = True
        with self.assertRaises(Refused) as refused:
            shown.act(PUBLIC, 'stop')
        self.assertEqual(refused.exception.status, 502)

    def test_a_torrent_being_imported_is_not_deleted(self):
        shown = self.page()
        entry = shown.downloads._current(refresh=True)['by_key'][f"qbittorrent:{PUBLIC}"]
        busy = dict(entry, state=e.BUSY, why='Sonarr is still importing it.')
        with mock.patch.object(shown.downloads, '_current', return_value={
                'by_key': {entry['key']: busy}, 'at': None}):
            with self.assertRaises(Refused) as refused:
                shown.delete(PUBLIC, False)
        self.assertIn('importing', refused.exception.message)
        self.assertEqual(self.qbit.removed, [])

    def test_files_inside_the_library_folder_are_not_deleted(self):
        inside = f"{self.library}/Seeded.In.Place"
        self.put(f"{inside}/s.mkv", 300)
        self.qbit.add('f' * 40, 'Seeded.In.Place', save_path=self.library, content_path=inside)
        shown = self.page()
        self.assertEqual(self.listed(shown)['f' * 40]['files_stay'], 'library')
        with self.assertRaises(Refused) as refused:
            shown.delete('f' * 40, True)
        self.assertIn('library folder', refused.exception.message)
        self.assertEqual(self.qbit.removed, [])
        self.assertTrue(os.path.exists(f"{inside}/s.mkv"))

    def test_a_cleanup_cannot_start_while_a_torrent_is_being_deleted(self):
        shown = self.page()
        jobs, running, started = shown.downloads.jobs, [], threading.Event()

        def cleanup():
            started.set()
            with shown.downloads._lock:             # what every cleanup starts under
                running.append(list(self.qbit.removed))
        other = threading.Thread(target=cleanup)
        remove = self.qbit.remove

        def slow(hashes, delete_files=True):
            other.start()
            started.wait(5)
            other.join(0.2)
            self.assertEqual(running, [])
            return remove(hashes, delete_files)
        self.qbit.remove = slow
        shown.delete(PUBLIC, True)
        other.join(5)
        self.assertEqual(running, [[PUBLIC]])
        self.assertIsNone(jobs.running_job())

    def test_a_delete_waits_for_a_cleanup_that_is_starting(self):
        shown = self.page()
        refused = []

        def press():
            try:
                shown.delete(PUBLIC, True)
            except Refused as why:
                refused.append(why.message)
        with shown.downloads._lock:
            other = threading.Thread(target=press)
            other.start()
            other.join(0.2)
            self.assertEqual((refused, self.qbit.removed), ([], []))
            shown.downloads.jobs.create_job(
                {'job_id': 'library-run', 'status': 'running', 'items': []})
        other.join(5)
        self.assertIn('cleanup is running', refused[0])
        self.assertEqual(self.qbit.removed, [])

    def test_a_delete_qbittorrent_did_not_confirm_is_said_and_recorded_as_that(self):
        shown = self.page()
        remove = self.qbit.remove

        def remove_and_go(hashes, delete_files=True):
            done = remove(hashes, delete_files)
            self.qbit.down = True
            return done
        self.qbit.remove = remove_and_go
        with self.assertRaises(Refused) as refused:
            shown.delete(PUBLIC, False)
        self.assertIn('not confirmed: qBittorrent did not answer', refused.exception.message)
        self.assertEqual([summary for _kind, summary in self.recorded],
                         ['Removing Old.Public from qBittorrent was not confirmed'])

    def test_nothing_is_deleted_while_a_remote_cleanup_runs(self):
        shown = self.page()
        with mock.patch.object(shown.downloads.jobs, 'running_job', return_value={'id': 1}):
            with self.assertRaises(Refused) as refused:
                shown.delete(PUBLIC, True)
        self.assertIn('cleanup is running', refused.exception.message)
        self.assertEqual(self.qbit.removed, [])


class RouteTests(unittest.TestCase):
    IDENTITY = {'account_id': 1, 'username': 'tester', 'role': 'admin', 'token_version': 1,
                'must_change_password': False, 'source': 'db'}

    def setUp(self):
        before = login_guard.current_config()
        self.addCleanup(lambda: login_guard.configure(**before))
        login_guard.configure(max_attempts=5, window_seconds=900, lockout_seconds=900,
                              enabled=True)
        login_guard.reset()
        self.addCleanup(login_guard.reset)
        self.page = mock.Mock()
        self.page.torrents.return_value = {'state': 'ok', 'torrents': []}
        self.page.details.return_value = {'hash': PUBLIC}
        self.page.act.return_value = {'message': 'Done.'}
        self.page.delete.return_value = {'message': 'Removed.'}
        routes.init_qbittorrent_routes(self.page)
        self.addCleanup(routes.init_qbittorrent_routes, None)
        app = Flask(__name__)
        app.register_blueprint(routes.qbittorrent_bp, url_prefix='/api')
        self.client = app.test_client()
        self.password = 'the right one'
        self.signed_in = True
        for target, value in (
                ('auth.get_token_from_request', lambda: 'token' if self.signed_in else None),
                ('auth.validate_token', lambda *a, **k: {'sub': 'tester', 'type': 'access'}),
                ('auth.resolve_identity', lambda payload: (self.IDENTITY, auth.REASON_OK)),
                ('routes.remote_space.authenticate',
                 lambda name, password: self.IDENTITY if password == self.password else None),
                ('routes.remote_space.record_refusal', lambda *a, **k: None)):
            patcher = mock.patch(target, side_effect=value)
            self.addCleanup(patcher.stop)
            patcher.start()

    def test_a_torrent_is_not_deleted_without_the_right_password(self):
        post = lambda **body: self.client.post(  # noqa: E731
            f"/api/qbittorrent/torrents/{PUBLIC}/delete", json=body)
        self.assertEqual(post(with_files=True).status_code, 400)
        wrong = post(with_files=True, password='typo')
        self.assertEqual(wrong.status_code, 403)
        self.assertEqual(wrong.get_json()['code'], 'INVALID_CREDENTIALS')
        self.page.delete.assert_not_called()
        self.assertEqual(post(with_files=True, password=self.password).status_code, 200)
        self.page.delete.assert_called_once_with(PUBLIC, True)
        self.assertEqual(post(password=self.password).status_code, 200)
        self.page.delete.assert_called_with(PUBLIC, False)
        self.assertEqual(post(with_files='yes', password=self.password).status_code, 400)

    def test_each_button_reaches_its_change(self):
        for address, action in (('stop', 'stop'), ('start', 'start'),
                                ('force-start', 'force_start'), ('reannounce', 'reannounce')):
            answer = self.client.post(f"/api/qbittorrent/torrents/{PUBLIC}/{address}")
            self.assertEqual(answer.status_code, 200, address)
            self.page.act.assert_called_with(PUBLIC, action)
        missing = self.client.post(f"/api/qbittorrent/torrents/{PUBLIC}/explode")
        self.assertEqual(missing.status_code, 404)

    def test_a_refusal_keeps_its_status(self):
        self.page.act.side_effect = Refused('qBittorrent no longer lists it.', 404)
        answer = self.client.post(f"/api/qbittorrent/torrents/{PUBLIC}/stop")
        self.assertEqual(answer.status_code, 404)
        self.assertIn('no longer lists', json.dumps(answer.get_json()))

    def test_a_long_list_is_sent_compressed(self):
        self.page.torrents.return_value = {
            'state': 'ok', 'torrents': [{'name': f"Example.Torrent.{n}"} for n in range(3000)]}
        plain = self.client.get('/api/qbittorrent/torrents')
        self.assertNotIn('Content-Encoding', plain.headers)
        packed = self.client.get('/api/qbittorrent/torrents?fresh=1',
                                 headers={'Accept-Encoding': 'gzip, br'})
        self.assertEqual(packed.headers['Content-Encoding'], 'gzip')
        self.assertLess(len(packed.data), len(plain.data) // 4)
        self.page.torrents.assert_called_with(fresh=True)
        import gzip
        self.assertEqual(json.loads(gzip.decompress(packed.data)), plain.get_json())

    def test_what_qbittorrent_refused_and_a_locked_password_keep_their_status(self):
        for path, method in ((f"/api/qbittorrent/torrents/{PUBLIC}", 'get'),
                             (f"/api/qbittorrent/torrents/{PUBLIC}/stop", 'post')):
            target = self.page.details if method == 'get' else self.page.act
            target.side_effect = Refused('qBittorrent did not answer', 502)
            self.assertEqual(getattr(self.client, method)(path).status_code, 502, path)
        self.page.delete.side_effect = Refused('It was not removed.', 502)
        delete = f"/api/qbittorrent/torrents/{PUBLIC}/delete"
        self.assertEqual(self.client.post(delete, json={
            'with_files': False, 'password': self.password}).status_code, 502)
        # Too many wrong passwords lock the delete, whatever is typed next.
        for _ in range(5):
            self.client.post(delete, json={'with_files': False, 'password': 'typo'})
        locked = self.client.post(delete, json={'with_files': False,
                                                'password': self.password})
        self.assertEqual(locked.status_code, 429)
        self.assertEqual(self.page.delete.call_count, 1)

    def test_nothing_answers_without_a_sign_in(self):
        self.signed_in = False
        self.assertEqual(self.client.get('/api/qbittorrent/torrents').status_code, 401)
        self.assertEqual(self.client.get(f"/api/qbittorrent/torrents/{PUBLIC}").status_code,
                         401)
        for action in ('stop', 'delete'):
            answer = self.client.post(f"/api/qbittorrent/torrents/{PUBLIC}/{action}",
                                      json={'password': self.password})
            self.assertEqual(answer.status_code, 401, action)
        self.page.act.assert_not_called()
        self.page.delete.assert_not_called()


# The inherited tests already ran in their own file.
for _name in [name for name in dir(base.ServiceTests) if name.startswith('test_')]:
    setattr(PageTests, _name, None)


if __name__ == '__main__':
    unittest.main()
