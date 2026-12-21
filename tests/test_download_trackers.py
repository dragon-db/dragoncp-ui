#!/usr/bin/env python3
"""
Trackers by name, seeding details, and Prowlarr as a second check on whether
a torrent is private (2.4.4).

What these hold down:

  1. Prowlarr can lock a torrent. It can never unlock one.
  2. When Prowlarr stops answering, what it said before still locks.
  3. No tracker passkey leaves the server.
  4. The details pop-up asks qBittorrent about one torrent, not all of them.

Every name is made up.
"""

import os
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / 'tests'))

import test_downloads as base  # noqa: E402
from services.connectors.adapters.qbittorrent import Answer  # noqa: E402
from services.downloads import entries as e  # noqa: E402
from services.downloads import trackers as t  # noqa: E402
from services.downloads.service import Refused  # noqa: E402

INDEXERS = [
    {'name': 'Alpha Tracker', 'protocol': 'torrent', 'privacy': 'private',
     'indexerUrls': ['https://alpha.example/'], 'legacyUrls': ['https://old-alpha.example/'],
     'fields': [{'name': 'baseUrl', 'value': 'https://www.alpha-mirror.example/'}]},
    {'name': 'Bravo Open', 'protocol': 'torrent', 'privacy': 'public',
     'indexerUrls': ['https://bravo.example/']},
    {'name': 'Charlie Semi', 'protocol': 'torrent', 'privacy': 'semiPrivate',
     'indexerUrls': ['https://charlie.co.uk/']},
    {'name': 'Delta News', 'protocol': 'usenet', 'privacy': 'private',
     'indexerUrls': ['https://delta.example/']},
    {'name': 'Bravo Private Side', 'protocol': 'torrent', 'privacy': 'private',
     'indexerUrls': ['https://members.shared.example/']},
    {'name': 'Bravo Public Side', 'protocol': 'torrent', 'privacy': 'public',
     'indexerUrls': ['https://shared.example/']},
    'not a row', {'name': '', 'protocol': 'torrent', 'privacy': 'private'},
]
KNOWN = t.from_indexers(INDEXERS)


class TrackerNameTests(unittest.TestCase):
    def test_a_host_is_matched_by_its_domain(self):
        self.assertEqual(t.site('tracker.alpha.example'), 'alpha.example')
        self.assertEqual(t.site('announce.charlie.co.uk'), 'charlie.co.uk')
        self.assertEqual(t.site('localhost'), '')
        self.assertEqual(t.site('10.0.0.7'), '10.0.0.7')
        for host in ('tracker.alpha.example', 'old-alpha.example', 'alpha-mirror.example'):
            self.assertEqual(t.match(host, KNOWN)['name'], 'Alpha Tracker', host)
        self.assertIsNone(t.match('tracker.unknown.example', KNOWN))
        self.assertIsNone(t.match('', KNOWN))
        self.assertIsNone(t.match('tracker.alpha.example', None))

    def test_only_torrent_indexers_count_and_the_stricter_word_wins(self):
        self.assertNotIn('delta.example', KNOWN)
        self.assertEqual(KNOWN['shared.example']['privacy'], 'private')
        self.assertEqual(KNOWN['charlie.co.uk']['privacy'], 'semiprivate')
        self.assertTrue(t.locks(KNOWN['charlie.co.uk']))
        self.assertTrue(t.locks(KNOWN['alpha.example']))
        self.assertFalse(t.locks(KNOWN['bravo.example']))
        self.assertFalse(t.locks(None))

    def test_health_says_what_the_trackers_say_without_a_passkey(self):
        special = [{'url': '** [DHT] **', 'status': 0, 'msg': 'This torrent is private'}]
        secret = 'https://tracker.alpha.example/a/0123456789abcdef/announce'
        working = t.health(special + [{'url': secret, 'status': 2, 'msg': ''}], KNOWN)
        self.assertEqual((working['state'], working['count']), ('working', 1))
        self.assertEqual(working['trackers'][0],
                         {'host': 'tracker.alpha.example', 'name': 'Alpha Tracker',
                          'listed': 'private', 'state': 'working', 'message': ''})
        # DHT, PeX and LSD are kept apart: all off is how a private torrent looks.
        self.assertEqual(working['special'], [
            {'name': 'DHT', 'state': 'off', 'message': 'This torrent is private'}])
        self.assertNotIn('0123456789abcdef', repr(working))
        many = t.health([{'url': f"https://t{n}.open.example/announce", 'status': 4}
                         for n in range(30)], KNOWN)
        self.assertEqual((many['count'], len(many['trackers'])), (30, 8))
        self.assertEqual(len(t.health([{'url': f"https://t{n}.open.example/announce"}
                                       for n in range(30)], KNOWN, 150)['trackers']), 30)
        self.assertEqual(many['trackers'][0]['listed'], '')

        gone = t.health([{'url': secret, 'status': 4, 'msg': 'Unregistered torrent'}], KNOWN)
        self.assertEqual(gone['state'], 'unregistered')
        down = t.health([{'url': secret, 'status': 4, 'msg': 'Connection timed out'}])
        self.assertEqual(down['state'], 'down')
        self.assertIn('Connection timed out', down['words'])
        self.assertEqual(t.health([{'url': secret, 'status': 1, 'msg': ''}])['state'], 'waiting')
        self.assertEqual(t.health(special)['state'], 'none')
        many = t.health([{'url': f"udp://t{i}.open.example:80/announce", 'status': 2 if i % 2 else 4,
                          'msg': ''} for i in range(40)])
        self.assertEqual((many['count'], many['working'], len(many['trackers'])), (40, 20, 8))


class LockTests(unittest.TestCase):
    """Prowlarr's word against qBittorrent's, on a torrent that is otherwise a leftover."""

    def judged(self, private, tracker, known=KNOWN):
        rows = [base.torrent('aa', 'Old.Torrent', private=private,
                             tracker=f"https://{tracker}/announce")]
        files = {base.ROOT: [base.one('Old.Torrent/x.mkv', 700)]}
        reads = {'qbittorrent': base.read('qbittorrent', rows, [base.ROOT])}
        built = e.build(base.measured(files), reads, {}, {}, {}, [], base.NOW, trackers=known)
        return built[0]

    def test_prowlarr_locks_a_torrent_qbittorrent_calls_public(self):
        entry = self.judged(False, 'tracker.alpha.example')
        self.assertEqual((entry['state'], entry['can_pick'], entry['private']),
                         (e.PRIVATE, False, True))
        self.assertEqual((entry['privacy_by'], entry['tracker_name']),
                         ('prowlarr', 'Alpha Tracker'))
        self.assertIn('Prowlarr lists its tracker, Alpha Tracker, as private', entry['why'])
        self.assertIn('calls it public', entry['why'])
        # Semi-private is locked the same way.
        self.assertEqual(self.judged(False, 'charlie.co.uk')['state'], e.PRIVATE)

    def test_prowlarr_never_unlocks(self):
        for tracker in ('bravo.example', 'tracker.unknown.example'):
            unknown = self.judged(None, tracker)
            self.assertEqual((unknown['state'], unknown['can_pick']), (e.UNCHECKED, False))
            private = self.judged(True, tracker)
            self.assertEqual((private['state'], private['can_pick']), (e.PRIVATE, False))
            self.assertEqual(private['privacy_by'], 'qbittorrent')

    def test_agreement_is_said_and_a_public_torrent_stays_a_leftover(self):
        both = self.judged(True, 'tracker.alpha.example')
        self.assertEqual((both['state'], both['privacy_by']), (e.PRIVATE, 'both'))
        self.assertIn('DragonCP never removes it', both['why'])
        public = self.judged(False, 'bravo.example')
        self.assertEqual((public['state'], public['can_pick'], public['privacy_by'],
                          public['tracker_name'], public['tracker_privacy']),
                         (e.LEFTOVER, True, 'qbittorrent', 'Bravo Open', 'public'))
        plain = self.judged(False, 'tracker.alpha.example', known=None)
        self.assertEqual((plain['state'], plain['tracker_name']), (e.LEFTOVER, ''))

    def test_a_torrent_sharing_files_with_a_prowlarr_locked_one_is_kept_too(self):
        rows = [base.torrent('aa', 'Old.Torrent', tracker='https://tracker.alpha.example/a'),
                base.torrent('bb', 'Old.Torrent', tracker='https://open.example/a')]
        files = {base.ROOT: [base.one('Old.Torrent/x.mkv', 700)]}
        reads = {'qbittorrent': base.read('qbittorrent', rows, [base.ROOT])}
        built = {x['key']: x for x in e.build(base.measured(files), reads, {}, {}, {}, [],
                                              base.NOW, trackers=KNOWN)}
        self.assertEqual(built['qbittorrent:bb']['state'], e.PRIVATE)
        self.assertFalse(built['qbittorrent:bb']['can_pick'])

    def test_seeding_is_told_apart_from_stopped(self):
        seen = {}
        for state, speed in (('uploading', 2048), ('stalledUP', 0), ('stoppedUP', 0),
                             ('pausedUP', 0), ('stalledDL', 0), ('error', 0)):
            row = base.torrent('aa', 'Old.Torrent', state=state, upspeed=speed,
                               uploaded=5000, ratio=1.5, seeding_time=3600)
            seen[state] = row['seeding']
            self.assertEqual((row['uploaded'], row['up_speed']), (5000, speed))
        self.assertEqual(seen, {'uploading': 'active', 'stalledUP': 'idle',
                                'stoppedUP': 'stopped', 'pausedUP': 'stopped',
                                'stalledDL': None, 'error': None})


class FakeProwlarr:
    def __init__(self):
        self.rows = list(INDEXERS)
        self.asked = 0
        self.down = False

    def indexers(self):
        self.asked += 1
        if self.down:
            return Answer(False, error='Could not reach Prowlarr')
        return Answer(True, data=list(self.rows))


class ServiceTests(base.ServiceTests):
    """The scratch remote server of the main tests, with Prowlarr beside it."""

    def setUp(self):
        super().setUp()
        self.prowlarr = FakeProwlarr()
        self.now = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
        self.clock = lambda: self.now
        self.qbit.trackers = self.trackers
        self.asked_trackers = []

    def trackers(self, torrent_hash):
        self.asked_trackers.append(torrent_hash)
        return Answer(True, data=[
            {'url': '** [DHT] **', 'status': 0, 'msg': ''},
            {'url': 'https://tracker.alpha.example/a/0123456789abcdef/announce', 'status': 2,
             'msg': ''}])

    def adapters(self):
        return {'qbittorrent': self.qbit, 'sabnzbd': self.sab, 'prowlarr': self.prowlarr}

    def test_prowlarr_is_asked_rarely_and_its_last_word_is_kept(self):
        service = self.service(adapters=self.adapters())
        names = service.tracker_names()
        self.assertEqual(names['alpha.example']['name'], 'Alpha Tracker')
        service.tracker_names()
        service.overview(refresh=True)
        self.assertEqual(self.prowlarr.asked, 1)

        # Six hours on Prowlarr is silent: what it said still stands, and it is
        # not asked again on every read.
        self.now += timedelta(hours=7)
        self.prowlarr.down = True
        self.assertEqual(service.tracker_names(), names)
        service.tracker_names()
        self.assertEqual(self.prowlarr.asked, 2)

        # A restart reads it from the database; an empty answer does not clear it.
        again = self.service(adapters=self.adapters())
        self.prowlarr.down = False
        self.prowlarr.rows = []
        self.now += timedelta(hours=7)
        self.assertEqual(again.tracker_names(), names)

    def test_a_tracker_prowlarr_calls_private_cannot_be_removed(self):
        self.qbit.rows[0]['tracker'] = 'https://tracker.alpha.example/a/secret/announce'
        service = self.measured(adapters=self.adapters())
        self.assertEqual(self.states(service)['qbittorrent:aa'], e.PRIVATE)
        with self.assertRaises(Refused):
            service.start(['qbittorrent:aa'], {})
        self.assertEqual(self.qbit.removed, [])
        # Without Prowlarr the same torrent is what qBittorrent says it is.
        plain = self.measured(adapters={'qbittorrent': self.qbit, 'sabnzbd': self.sab})
        plain._tracker_map = {}
        self.assertEqual(self.states(plain)['qbittorrent:aa'], e.LEFTOVER)

    def test_the_details_ask_about_one_torrent_and_show_no_passkey(self):
        self.qbit.add('dd', 'Old.Public', private=False,
                      tracker='https://open.example/announce')
        self.qbit.rows[0].update(upspeed=4096, uploaded=9000, ratio=3.0, state='uploading',
                                 num_complete=12, num_incomplete=3)
        service = self.measured(adapters=self.adapters())
        details = service.details('qbittorrent:aa')
        self.assertEqual(self.asked_trackers, ['aa'])
        self.assertEqual((details['live']['seeding'], details['live']['up_speed'],
                          details['live']['uploaded_bytes'], details['live']['seeds']),
                         ('active', 4096, 9000, 12))
        self.assertEqual(details['trackers']['state'], 'working')
        self.assertEqual(details['trackers']['trackers'][0]['name'], 'Alpha Tracker')
        self.assertNotIn('0123456789abcdef', repr(details))
        self.assertEqual([other['key'] for other in details['shared']], ['qbittorrent:dd'])
        self.assertEqual(details['shared'][0]['tracker'], 'open.example')

        usenet = service.details('sabnzbd:SABnzbd_nzo_1')
        self.assertIsNone(usenet['live'])
        self.assertIsNone(usenet['trackers'])
        with self.assertRaises(Refused):
            service.details('qbittorrent:gone')

    def test_a_torrent_with_no_tracker_on_its_row_is_asked_once(self):
        self.qbit.rows[0]['tracker'] = ''
        service = self.measured(adapters=self.adapters())
        service.check()
        service.check()
        self.assertEqual(self.asked_trackers, ['aa'])
        item = next(x for x in service.overview(refresh=True)['items']
                    if x['key'] == 'qbittorrent:aa')
        self.assertEqual((item['tracker'], item['tracker_name'], item['state']),
                         ('tracker.alpha.example', 'Alpha Tracker', e.PRIVATE))

    def test_the_review_names_every_other_torrent_on_the_same_files(self):
        self.qbit.add('dd', 'Old.Public', private=False,
                      tracker='https://tracker.alpha.example/a/secret/announce')
        plain = {'qbittorrent': self.qbit, 'sabnzbd': self.sab}
        service = self.measured(adapters=plain)
        alone = service.review(['qbittorrent:aa'])['items'][0]
        self.assertEqual([(other['key'], other['in_review'], other['can_pick'])
                          for other in alone['shared']], [('qbittorrent:dd', False, True)])
        self.assertEqual(alone['frees_bytes'], 0)
        both = service.review(['qbittorrent:aa', 'qbittorrent:dd'])['items']
        self.assertEqual([other['in_review'] for other in both[0]['shared']], [True])
        self.assertGreater(both[1]['frees_bytes'], 0)
        self.assertNotIn('secret', repr(both))

        # With Prowlarr beside it the other one is private: both are kept, and
        # the review says which one holds the files.
        locked = self.measured(adapters=self.adapters())
        kept = locked.review(['qbittorrent:aa'])['items'][0]
        self.assertTrue(kept['stop'])
        self.assertEqual([(other['private'], other['privacy_by'], other['tracker_name'])
                          for other in kept['shared']], [(True, 'prowlarr', 'Alpha Tracker')])

    def test_prowlarr_is_looked_at_again_at_the_moment_of_removal(self):
        service = self.measured(adapters={'qbittorrent': self.qbit, 'sabnzbd': self.sab})
        entry = service._current()['by_key']['qbittorrent:aa']
        self.assertTrue(entry['can_pick'])
        # Prowlarr's list arrives after the list was built, and the tracker is on it.
        self.qbit.rows[0]['tracker'] = 'https://tracker.alpha.example/a/secret/announce'
        service._tracker_map = dict(KNOWN)
        done, words, kept = service._remove(entry)
        self.assertEqual((done, kept), (False, False))
        self.assertIn('Prowlarr lists its tracker, Alpha Tracker, as private', words)
        self.assertEqual(self.qbit.removed, [])

    def test_a_season_review_says_what_a_person_weighs_about_each_download(self):
        self.qbit.rows[2].update(tracker='https://bravo.example/announce', ratio=2.5,
                                 uploaded=9000, state='uploading', upspeed=512)
        self.qbit.add('ee', 'Linked.Pack', private=False,
                      tracker='https://open.example/announce')
        service = self.measured(adapters=self.adapters())
        plan, ids = self.plan()
        service.holders([plan], ids)
        rows = {row['key']: row for row in plan['downloads']}
        first = rows['qbittorrent:cc']
        self.assertEqual((first['tracker_name'], first['privacy_by'], first['ratio'],
                          first['uploaded_bytes'], first['seeding'], first['up_speed']),
                         ('Bravo Open', 'qbittorrent', 2.5, 9000, 'active', 512))
        # Each names the other: the files only go when both are removed.
        self.assertEqual(first['shared_keys'], ['qbittorrent:ee'])
        self.assertEqual(rows['qbittorrent:ee']['shared_keys'], ['qbittorrent:cc'])

        # The same download from a tracker Prowlarr calls private is kept.
        self.qbit.rows[2]['tracker'] = 'https://tracker.alpha.example/a/secret/announce'
        service._built = None
        service.holders([plan], ids)
        rows = {row['key']: row for row in plan['downloads']}
        self.assertEqual((rows['qbittorrent:cc']['action'], rows['qbittorrent:cc']['why']),
                         ('keep', 'Private tracker: kept seeding.'))
        self.assertEqual(rows['qbittorrent:ee']['action'], 'keep')
        self.assertNotIn('secret', repr(plan['downloads']))


class UsenetTests(base.ServiceTests):
    """Usenet does not seed: what is left of a job is cleaned up, with or without a season."""

    def job(self, job_id, name, status='Completed', **extra):
        self.sab.jobs.append(dict({
            'nzo_id': job_id, 'name': name, 'status': status, 'bytes': 0,
            'storage': f"{self.complete}/{name}", 'completed': time.time() - base.OLD}, **extra))

    def test_a_failed_job_that_left_nothing_can_be_taken_off_sabnzbd(self):
        self.job('SABnzbd_nzo_7', 'Gone.Job', 'Failed', fail_message='Out of retention')
        service = self.measured()
        item = next(x for x in service.overview(refresh=True)['items']
                    if x['key'] == 'sabnzbd:SABnzbd_nzo_7')
        self.assertEqual((item['state'], item['can_pick'], item['files']), (e.STUCK, True, 0))
        self.assertIn('Out of retention', item['why'])
        self.assertIn('It left nothing on the remote server', item['why'])
        review = service.review(['sabnzbd:SABnzbd_nzo_7'])['items'][0]
        self.assertEqual((review['stop'], review['gone'], review['frees_bytes']), ('', False, 0))
        self.assertIn('It has no files on the remote server', review['does'])
        job = self.run_and_wait(service, ['sabnzbd:SABnzbd_nzo_7'])
        self.assertEqual(job['items'][0]['status'], 'deleted')
        self.assertEqual(self.sab.forgotten, [(('SABnzbd_nzo_7',), True)])
        # The finished job beside it was not touched.
        self.assertTrue(os.path.exists(f"{self.complete}/Old.Job/j.mkv"))

    def test_a_finished_job_with_nothing_left_goes_with_its_season(self):
        self.job('SABnzbd_nzo_8', 'Moved.Job')
        service = self.measured()
        self.assertNotIn('sabnzbd:SABnzbd_nzo_8', self.states(service))
        plan, ids = self.plan()
        plan['_job_ids'] = ['sabnzbd_nzo_8', 'not-a-job-sabnzbd-has']
        service.holders([plan], ids)
        rows = {row['key']: row for row in plan['downloads']}
        row = rows['sabnzbd:SABnzbd_nzo_8']
        self.assertEqual((row['action'], row['only_history'], row['bytes'], row['kind']),
                         ('remove', True, 0, 'usenet'))
        self.assertIn('qbittorrent:cc', rows)       # the torrent on its files is still offered

        rehearsed = service.remove_holder('sabnzbd:SABnzbd_nzo_8', True)
        self.assertEqual(rehearsed['status'], 'rehearsed')
        self.assertEqual(self.sab.forgotten, [])
        done = service.remove_holder('sabnzbd:SABnzbd_nzo_8', False)
        self.assertEqual((done['status'], done['freed']), ('removed', 0))
        self.assertEqual(self.sab.forgotten, [(('SABnzbd_nzo_8',), False)])
        self.assertEqual(service.remove_holder('sabnzbd:SABnzbd_nzo_8', False)['status'],
                         'kept')

    def test_a_job_sonarr_still_handles_stays_on_the_history(self):
        self.job('SABnzbd_nzo_8', 'Moved.Job')
        service = self.measured()
        service._tracked = lambda: ({'sabnzbd_nzo_8': {'holds': True, 'service': 'Sonarr',
                                                       'why': ''}}, [])
        kept = service.remove_holder('sabnzbd:SABnzbd_nzo_8', False)
        self.assertEqual((kept['status'], kept['words']),
                         ('kept', 'Sonarr or Radarr is still handling it.'))
        service._tracked = lambda: ({}, ['Sonarr'])
        self.assertEqual(service.remove_holder('sabnzbd:SABnzbd_nzo_8', False)['status'], 'kept')
        self.assertEqual(self.sab.forgotten, [])

    def test_leftovers_of_a_season_s_job_are_offered_and_removed_with_it(self):
        service = self.measured()
        plan, ids = self.plan()
        plan['_job_ids'] = ['sabnzbd_nzo_1']
        service.holders([plan], ids)
        row = next(x for x in plan['downloads'] if x['key'] == 'sabnzbd:SABnzbd_nzo_1')
        self.assertEqual((row['action'], row['only_history'], row['bytes']),
                         ('remove', False, 900))
        done = service.remove_holder('sabnzbd:SABnzbd_nzo_1', False)
        self.assertEqual((done['status'], done['freed']), ('removed', 900))
        self.assertFalse(os.path.exists(f"{self.complete}/Old.Job"))
        self.assertEqual(self.sab.forgotten, [(('SABnzbd_nzo_1',), False)])

    def test_a_job_still_being_worked_on_is_shown_and_kept(self):
        self.put(f"{self.complete}/Fresh.Job/f.mkv", 600, age=60)
        self.job('SABnzbd_nzo_9', 'Fresh.Job', completed=time.time() - 60)
        service = self.measured()
        plan, ids = self.plan()
        plan['_job_ids'] = ['sabnzbd_nzo_9']
        service.holders([plan], ids)
        row = next(x for x in plan['downloads'] if x['key'] == 'sabnzbd:SABnzbd_nzo_9')
        self.assertEqual(row['action'], 'keep')
        self.assertTrue(row['why'])


class SeasonJobTests(unittest.TestCase):
    """Which downloads a season came from, as Sonarr and Radarr recorded it."""

    class Arr:
        def __init__(self, rows, ok=True):
            self.rows, self.ok, self.asked = rows, ok, 0

        def title_history(self, service_id):
            self.asked += 1
            return self.ok, self.rows

    class Space:
        log = None

        def __init__(self, connected=True):
            self.downloads = mock.Mock()
            self.downloads.usenet_connected.return_value = connected

    def ids(self, plans, connected=True):
        from services.remote_space.service import RemoteSpace
        RemoteSpace._add_job_ids(self.Space(connected), plans)
        return [plan.get('_job_ids') for plan in plans]

    def test_a_season_gets_only_its_own_downloads(self):
        sonarr = self.Arr([
            {'downloadId': 'SABnzbd_nzo_A', 'episode': {'seasonNumber': 1}},
            {'downloadId': 'SABnzbd_nzo_A', 'episode': {'seasonNumber': 1}},
            {'downloadId': 'SABnzbd_nzo_B', 'episode': {'seasonNumber': 2}},
            {'downloadId': '', 'episode': {'seasonNumber': 1}},
            {'eventType': 'episodeFileDeleted', 'episode': {'seasonNumber': 1}}])
        radarr = self.Arr([{'downloadId': 'SABnzbd_nzo_F'}, {'downloadId': 'ABCDEF0123'}])
        plans = [
            {'service': 'Sonarr', '_service_id': 5, '_adapter': sonarr, 'season_number': 1},
            {'service': 'Sonarr', '_service_id': 5, '_adapter': sonarr, 'season_number': 2},
            {'service': 'Radarr', '_service_id': 9, '_adapter': radarr, 'season_number': None},
            {'service': 'Sonarr', '_service_id': 6, '_adapter': sonarr, 'season_number': 1,
             'stop': 'Still airing.'}]
        self.assertEqual(self.ids(plans), [['sabnzbd_nzo_a'], ['sabnzbd_nzo_b'],
                                           ['abcdef0123', 'sabnzbd_nzo_f'], None])
        self.assertEqual((sonarr.asked, radarr.asked), (1, 1))      # once per series or film

    def test_nothing_is_asked_without_sabnzbd_and_a_silent_sonarr_offers_nothing(self):
        sonarr = self.Arr([{'downloadId': 'SABnzbd_nzo_A', 'episode': {'seasonNumber': 1}}])
        plan = {'service': 'Sonarr', '_service_id': 5, '_adapter': sonarr, 'season_number': 1}
        self.assertEqual(self.ids([plan], connected=False), [None])
        self.assertEqual(sonarr.asked, 0)
        silent = self.Arr([], ok=False)
        plan = {'service': 'Sonarr', '_service_id': 5, '_adapter': silent, 'season_number': 1}
        self.assertEqual(self.ids([plan]), [[]])


# The inherited tests already ran in their own file.
for _name in [name for name in dir(base.ServiceTests) if name.startswith('test_')]:
    setattr(ServiceTests, _name, None)
    setattr(UsenetTests, _name, None)


if __name__ == '__main__':
    unittest.main()
