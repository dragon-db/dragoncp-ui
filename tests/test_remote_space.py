#!/usr/bin/env python3
"""Remote space: the suggestions, the link reads, the narrow writes and the run."""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models.database import DatabaseManager  # noqa: E402
from models.remote_space import INTERRUPTED, RUNNING, RemoteSpaceStore  # noqa: E402
from services import library_compare as cmp  # noqa: E402
from services.connectors.adapters import _arr  # noqa: E402
from services.connectors.adapters.radarr import RadarrConnector  # noqa: E402
from services.connectors.adapters.sonarr import SonarrConnector  # noqa: E402
from services.remote_space import Refused, RemoteSpace, checks, links  # noqa: E402
from services.remote_space.service import parse_key  # noqa: E402

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
GIB = 1024 ** 3


class CheckTests(unittest.TestCase):
    def season(self, **extra):
        return dict({'season_number': 2, 'episode_file_count': 10}, **extra)

    def test_an_announced_episode_means_still_airing(self):
        ended, words = checks.airing(self.season(next_airing='2026-12-14T15:00:00Z'), [],
                                     'continuing', NOW)
        self.assertFalse(ended)
        self.assertIn('Next one on Dec 14', words)

    def test_episodes_to_come_are_counted_when_known(self):
        ended, words = checks.airing(self.season(), [], 'continuing', NOW, to_come=3)
        self.assertFalse(ended)
        self.assertIn('3 episodes still to come', words)

    def test_each_sign_that_a_season_is_over(self):
        old = self.season(previous_airing='2026-06-01T00:00:00Z')
        self.assertEqual(checks.airing(old, [], 'continuing', NOW),
                         (True, 'Last episode aired 6 months ago.'))
        self.assertEqual(checks.airing(self.season(), [], 'ended', NOW), (True, 'Series ended.'))
        later = [{'season_number': 3, 'episode_file_count': 1}]
        self.assertEqual(checks.airing(self.season(), later, 'continuing', NOW),
                         (True, 'A later season has aired.'))
        self.assertTrue(checks.airing(self.season(), [], 'continuing', NOW, finale=True)[0])

    def test_no_sign_either_way_is_not_ended(self):
        recent = self.season(previous_airing='2026-11-29T00:00:00Z')
        ended, words = checks.airing(recent, [], 'continuing', NOW)
        self.assertFalse(ended)
        self.assertIn('May still be airing', words)
        self.assertFalse(checks.airing(self.season(), [], 'continuing', NOW)[0])

    def test_an_earlier_season_is_not_a_later_one(self):
        earlier = [{'season_number': 1, 'episode_file_count': 12}]
        self.assertFalse(checks.airing(self.season(), earlier, 'continuing', NOW)[0])

    def test_the_episodes_own_dates(self):
        episodes = [
            {'seasonNumber': 2, 'hasFile': True, 'airDateUtc': '2026-11-01T00:00:00Z'},
            {'seasonNumber': 2, 'hasFile': False, 'airDateUtc': '2026-12-20T00:00:00Z'},
            {'seasonNumber': 2, 'hasFile': False, 'airDateUtc': None},
            {'seasonNumber': 2, 'hasFile': False, 'airDateUtc': '2026-10-01T00:00:00Z'},
            {'seasonNumber': 1, 'hasFile': True, 'finaleType': 'season',
             'airDateUtc': '2025-01-01T00:00:00Z'},
        ]
        found = checks.episodes_to_come(episodes, 2, NOW)
        self.assertEqual(found['to_come'], 2)   # a missed past episode is not "to come"
        self.assertFalse(found['finale'])       # the finale belongs to season 1
        self.assertTrue(found['next_airing'].startswith('2026-12-20'))
        self.assertTrue(found['previous_airing'].startswith('2026-11-01'))
        self.assertTrue(checks.episodes_to_come(episodes, 1, NOW)['finale'])

    def test_the_list_reads_missing_episodes_from_the_library_view(self):
        entry = {'sync_state': cmp.OUT_OF_SYNC, 'present_locally': True, 'attention': [
            {'kind': 'short', 'season_number': 2, 'count': 4, 'theirs': 12}]}
        season = {'season_number': 2, 'episode_file_count': 12, 'counts_towards_state': True}
        self.assertEqual(checks.season_here(entry, season),
                         (False, '4 of 12 episodes are not on the media server.'))
        other = dict(season, season_number=1)
        self.assertTrue(checks.season_here(entry, other)[0])
        never = {'sync_state': cmp.NEVER, 'present_locally': False}
        self.assertEqual(checks.season_here(never, season)[1],
                         'Never synced to the media server.')

    def test_specials_are_counted_since_the_list_does_not_judge_them(self):
        entry = {'sync_state': cmp.TITLE_IN_SYNC, 'present_locally': True, 'attention': []}
        specials = {'season_number': 0, 'episode_file_count': 3, 'episodes_here': 1,
                    'counts_towards_state': False}
        self.assertFalse(checks.season_here(entry, specials)[0])

    def test_busy_outranks_everything_and_warnings_are_all_kept(self):
        judged = checks.verdict(busy='A sync is running.', here=(False, 'Never synced.'),
                                ended=(False, 'Still airing.'))
        self.assertEqual(judged['state'], checks.BUSY)
        self.assertEqual([w['kind'] for w in judged['warnings']],
                         [checks.NOT_LOCAL, checks.AIRING])
        self.assertEqual(checks.verdict(here=(False, 'x'), ended=(False, 'y'))['state'],
                         checks.NOT_LOCAL)
        self.assertEqual(checks.verdict(ended=(False, 'y'))['state'], checks.AIRING)
        self.assertEqual(checks.verdict(here=(True, 'On the media server.'),
                                        ended=(True, 'Series ended.')),
                         {'state': checks.CLEAR, 'why': 'On the media server. Series ended.',
                          'warnings': []})

    def test_a_sync_reading_inside_the_title_folder_counts(self):
        self.assertTrue(checks.same_folder('/r/tv/Example Show/Season 02', '/r/tv/Example Show'))
        self.assertTrue(checks.same_folder('/r/tv/Example Show', '/r/tv/Example Show/'))
        self.assertFalse(checks.same_folder('/r/tv/Example Show 2', '/r/tv/Example Show'))

    def test_keys(self):
        self.assertEqual(parse_key('sonarr:123:2'), ('sonarr', '123', 2))
        self.assertEqual(parse_key('radarr:55'), ('radarr', '55', None))
        for bad in ('sonarr:123', 'radarr:1:2', 'x:1', '', 'sonarr:a:1'):
            with self.assertRaises(Refused):
                parse_key(bad)


class LinkTests(unittest.TestCase):
    WALK = ('ROOT\t/r/tv\0'
            '2\t100\tExample Show/Season 01/a.mkv\0'
            '1\t50\tExample Show/Season 01/b.mkv\0'
            '3\t70\tExample Show/Season 02/c.mkv\0'
            '1\t5\tExample Show/poster.jpg\0'
            '1\t9\tloose.txt\0'
            'ROOT\t/r/films\0'
            '2\t900\tExample Film (2024)/film.mkv\0'
            '1\t10\tExample Film (2024)/Extras/x.mkv\0')

    def test_the_walk_is_summed_per_title_and_season(self):
        found = links.parse_walk(self.WALK)
        self.assertEqual(found['/r/tv/Example Show'],
                         {'1': [2, 150, 100], '2': [1, 70, 70], '-': [1, 5, 0]})
        self.assertEqual(found['/r/films/Example Film (2024)'], {'-': [2, 910, 900]})
        self.assertNotIn('/r/tv/loose.txt', found)

    def test_what_a_download_still_holds(self):
        found = links.parse_walk(self.WALK)
        self.assertEqual(links.held_bytes(found, '/r/tv/Example Show/', 1), 100)
        self.assertEqual(links.held_bytes(found, '/r/films/Example Film (2024)', None), 900)
        self.assertIsNone(links.held_bytes(found, '/r/tv/Example Show', 9))
        self.assertIsNone(links.held_bytes(found, '/r/tv/Unknown', 1))
        self.assertIsNone(links.held_bytes({}, '/r/tv/Example Show', 1))

    def test_paths_are_quoted_and_read_in_small_batches(self):
        command = links.walk_command(["/r/it's here"])
        self.assertIn("'/r/it'\"'\"'s here'", command)
        commands = links.stat_commands([f"/r/f{i}" for i in range(5)], per_command=2)
        self.assertEqual(len(commands), 3)
        self.assertEqual(links.parse_stat('2\t10\t/r/a b.mkv\x001\t7\t/r/c.mkv\0'),
                         {'/r/a b.mkv': (2, 10), '/r/c.mkv': (1, 7)})


class WriteTests(unittest.TestCase):
    def adapter(self, kind=SonarrConnector):
        return kind(config={'base_url': 'http://service.test/app'},
                    secrets=lambda name: 'key')

    def sent(self):
        result = mock.Mock(ok=True, json={}, error=None)
        return mock.patch.object(_arr.transport, 'send', return_value=result)

    def test_only_listed_changes_may_be_sent(self):
        with mock.patch.object(_arr, 'test_mode_enabled', return_value=False), \
                self.sent() as send:
            for verb, path in (('DELETE', '/api/v3/series/5'), ('POST', '/api/v3/series'),
                               ('PUT', '/api/v3/series/5/extra'), ('DELETE', '/api/v3/movie/5'),
                               ('PUT', '/api/v3/config/mediamanagement')):
                done, _, words = self.adapter().write(verb, path, {})
                self.assertFalse(done, (verb, path))
                self.assertIn('never', words)
            send.assert_not_called()
            self.assertTrue(self.adapter().write('PUT', '/api/v3/series/5', {})[0])
            self.assertFalse(self.adapter(RadarrConnector).write('PUT', '/api/v3/series/5')[0])
            self.assertTrue(self.adapter(RadarrConnector).write('DELETE',
                                                                '/api/v3/moviefile/9')[0])
            self.assertEqual(send.call_count, 2)
            self.assertEqual(send.call_args.kwargs['max_retries'], 0)

    def test_nothing_is_sent_in_test_mode(self):
        with mock.patch.object(_arr, 'test_mode_enabled', return_value=True), \
                self.sent() as send:
            done, _, words = self.adapter().write('PUT', '/api/v3/series/5', {})
            self.assertFalse(done)
            self.assertIn('Test mode', words)
            send.assert_not_called()

    def test_reads_still_refuse_every_other_verb(self):
        self.assertEqual(self.adapter()._request('DELETE', '/api/v3/series/5'), (False, None))

    def test_unmonitoring_a_season_leaves_the_series_and_other_seasons_alone(self):
        adapter = self.adapter()
        row = {'id': 5, 'monitored': True, 'seasons': [
            {'seasonNumber': 1, 'monitored': True}, {'seasonNumber': 2, 'monitored': True}]}
        episodes = [{'id': 71, 'monitored': True}, {'id': 72, 'monitored': False}]
        writes = []
        with mock.patch.object(adapter, 'item', return_value=(True, row)), \
                mock.patch.object(adapter, '_get', return_value=(True, episodes)), \
                mock.patch.object(adapter, 'write',
                                  side_effect=lambda *a, **k: (writes.append(a) or (True, {}, ''))):
            self.assertEqual(adapter.unmonitor_season(5, 2), (True, 'Unmonitored'))
        self.assertEqual(writes[0][:2], ('PUT', '/api/v3/series/5'))
        sent = writes[0][2]
        self.assertTrue(sent['monitored'])
        self.assertEqual([s['monitored'] for s in sent['seasons']], [True, False])
        self.assertEqual(writes[1], ('PUT', '/api/v3/episode/monitor',
                                     {'episodeIds': [71], 'monitored': False}))

    def test_a_link_out_only_when_a_browser_could_reach_it(self):
        self.assertEqual(self.adapter().web_url({'titleSlug': 'example-show'}),
                         'http://service.test/app/series/example-show')
        self.assertEqual(self.adapter(RadarrConnector).web_url({'tmdbId': 55}),
                         'http://service.test/app/movie/55')
        local = SonarrConnector(config={'base_url': 'http://localhost:8989'},
                                secrets=lambda name: 'key')
        self.assertEqual(local.web_url({'titleSlug': 'example-show'}), '')


# ---------------------------------------------------------------- the run

class FakeSonarr:
    """Sonarr holding one series: season 1 over and synced, season 2 still airing."""

    display_name = 'Sonarr'
    external_id_field = 'tvdbId'

    def __init__(self):
        self.calls = []
        self.bin = ''
        self.queue = []
        self.delete_ok = True
        self.files = [
            {'id': 11, 'seasonNumber': 1, 'size': 4 * GIB, 'relativePath': 'Season 01/a.mkv',
             'path': '/r/tv/Example Show/Season 01/a.mkv'},
            {'id': 12, 'seasonNumber': 1, 'size': 2 * GIB, 'relativePath': 'Season 01/b.mkv',
             'path': '/r/tv/Example Show/Season 01/b.mkv'},
            {'id': 21, 'seasonNumber': 2, 'size': 3 * GIB, 'relativePath': 'Season 02/c.mkv',
             'path': '/r/tv/Example Show/Season 02/c.mkv'},
        ]

    def row(self):
        return {'id': 5, 'tvdbId': 900, 'title': 'Example Show', 'year': 2020,
                'status': 'continuing', 'path': '/r/tv/Example Show', 'titleSlug': 'example-show',
                'seasons': [
                    {'seasonNumber': 1, 'monitored': True, 'statistics': {'episodeFileCount': 2}},
                    {'seasonNumber': 2, 'monitored': True, 'statistics': {
                        'episodeFileCount': 1, 'nextAiring': '2026-12-14T15:00:00Z'}}]}

    def item(self, service_id):
        return True, self.row()

    def recycle_bin(self):
        return self.bin

    def queue_all(self):
        return True, self.queue

    def classify_row(self, row):
        return {'holds': True}

    def episodes(self, series_id):
        return True, [
            {'seasonNumber': 1, 'episodeNumber': 1, 'hasFile': True, 'episodeFileId': 11,
             'airDateUtc': '2025-01-01T00:00:00Z'},
            {'seasonNumber': 1, 'episodeNumber': 2, 'hasFile': True, 'episodeFileId': 12,
             'airDateUtc': '2025-01-08T00:00:00Z', 'finaleType': 'season'},
            {'seasonNumber': 2, 'episodeNumber': 1, 'hasFile': True, 'episodeFileId': 21,
             'airDateUtc': '2026-12-01T00:00:00Z'},
            {'seasonNumber': 2, 'episodeNumber': 2, 'hasFile': False,
             'airDateUtc': '2026-12-14T15:00:00Z'},
        ]

    def episode_files(self, series_id):
        return True, list(self.files)

    def unmonitor_season(self, series_id, season):
        self.calls.append(('unmonitor', series_id, season))
        return True, 'Unmonitored'

    def delete_episode_files(self, ids):
        self.calls.append(('delete', tuple(ids)))
        if not self.delete_ok:
            return False, 'Sonarr refused it'
        self.files = [f for f in self.files if f['id'] not in ids]
        return True, 'ok'

    def web_url(self, row):
        return ''


class FakeLocal:
    """The media server: season 1 complete, season 2 complete, same sizes."""

    def find(self, title, year, folder):
        return {'folder': 'Example Show (2020)', 'path': '/m/tv/Example Show (2020)',
                'media_type': 'tvshows'}

    def files_of(self, folder):
        def one(season, episode, name, size):
            return {'name': name, 'relative_path': f"Season {season:02d}/{name}",
                    'folder': f"Season {season:02d}", 'folder_season': season, 'size': size,
                    'keys': [(season, episode)], 'coded': True}
        return {'files': [one(1, 1, 'a.mkv', 4 * GIB), one(1, 2, 'b.mkv', 2 * GIB),
                          one(2, 1, 'c.mkv', 3 * GIB)], 'loose': [], 'nested_loose': []}


class FakeTitles:
    def get(self, source, external_id):
        return {'id': 1, 'source': source, 'external_id': str(external_id),
                'title': 'Example Show', 'service_item_id': 5, 'local_folder': ''}

    def forget_service_item_id(self, title_id):
        pass


class FakeIndex:
    def __init__(self, adapter):
        self.adapter = adapter
        self.store = FakeTitles()
        self.local = FakeLocal()

    def _adapter(self, source):
        return self.adapter if source == 'sonarr' else None

    def service_item_id(self, item):
        return item.get('service_item_id')


class FakeHistory:
    def __init__(self):
        self.lines = []

    def get_by_path(self, media_type, rel_path):
        return {'state': 'arrived'}

    def record(self, kind, media_type, rel_path, **kwargs):
        self.lines.append((kind, media_type, rel_path))


class FakeSession:
    """The remote disk: answers `stat` for whichever paths Sonarr still holds."""

    def __init__(self, adapter, linked=()):
        self.adapter = adapter
        self.linked = set(linked)

    def ensure(self):
        return self

    def run_command(self, command, timeout=60, max_bytes=0):
        out = ''
        for record in self.adapter.files:
            if record['path'] in command:
                links_ = 2 if record['path'] in self.linked else 1
                out += f"{links_}\t{record['size']}\t{record['path']}\0"
        return 0, out, ''


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = DatabaseManager(os.path.join(self.tmp.name, 'remote_space.db'))
        self.store = RemoteSpaceStore(self.db)
        self.sonarr = FakeSonarr()
        self.history = FakeHistory()
        self.announced = []

    def service(self, rehearse=False, linked=()):
        return RemoteSpace(
            mock.Mock(), FakeIndex(self.sonarr), self.store,
            session=FakeSession(self.sonarr, linked), media_files=self.history,
            clock=lambda: NOW, notify=self.announced.append, test_mode=rehearse,
            sleep=lambda seconds: None)

    def run_and_wait(self, service, keys, typed=None):
        job = service.start(keys, typed)
        service._thread.join(10)
        return self.store.get_job(job['job_id'])

    def test_the_review_reads_each_season_file_by_file(self):
        review = self.service(linked=['/r/tv/Example Show/Season 01/a.mkv']).review(
            ['sonarr:900:1', 'sonarr:900:2'])
        first, second = review['items']
        self.assertEqual((first['state'], first['files'], first['bytes']),
                         (checks.CLEAR, 2, 6 * GIB))
        self.assertIn('Finale aired', first['why'])
        self.assertEqual((first['seeding_bytes'], first['frees_bytes']), (4 * GIB, 2 * GIB))
        self.assertEqual(second['state'], checks.AIRING)
        self.assertIn('1 episode still to come', second['why'])
        self.assertEqual(review['needs_title'], 1)
        self.assertEqual(review['totals']['frees_bytes'], 5 * GIB)
        self.assertEqual(self.sonarr.calls, [])

    def test_a_clear_season_is_unmonitored_then_deleted_then_confirmed(self):
        job = self.run_and_wait(self.service(), ['sonarr:900:1'])
        item = job['items'][0]
        self.assertEqual(item['status'], 'deleted')
        self.assertEqual(self.sonarr.calls, [('unmonitor', 5, 1), ('delete', (11, 12))])
        self.assertEqual(job['freed_bytes'], 6 * GIB)
        self.assertEqual(job['status'], 'done')
        self.assertEqual(sorted(line[2] for line in self.history.lines),
                         ['Example Show (2020)/Season 01/a.mkv',
                          'Example Show (2020)/Season 01/b.mkv'])
        self.assertEqual(self.history.lines[0][0], 'remote_removed')
        self.assertEqual(self.announced[0].key, 'storage.cleanup')
        self.assertEqual([f['id'] for f in self.sonarr.files], [21])

    def test_an_item_that_is_not_clear_needs_its_title_typed(self):
        service = self.service()
        with self.assertRaises(Refused) as refused:
            service.start(['sonarr:900:2'])
        self.assertEqual(refused.exception.code, 'TITLE_NEEDED')
        with self.assertRaises(Refused):
            service.start(['sonarr:900:2'], {'sonarr:900:2': 'Another Show'})
        self.assertEqual(self.sonarr.calls, [])
        job = self.run_and_wait(service, ['sonarr:900:2'], {'sonarr:900:2': ' example show '})
        self.assertEqual(job['items'][0]['status'], 'deleted')
        self.assertEqual(self.sonarr.calls, [('unmonitor', 5, 2), ('delete', (21,))])

    def test_test_mode_checks_everything_and_changes_nothing(self):
        job = self.run_and_wait(self.service(rehearse=True), ['sonarr:900:1'])
        self.assertTrue(job['rehearsal'])
        self.assertEqual(job['items'][0]['status'], 'rehearsed')
        self.assertIn('Nothing was changed', job['items'][0]['message'])
        self.assertEqual(self.sonarr.calls, [])
        self.assertEqual(self.history.lines, [])
        self.assertEqual(self.announced, [])
        self.assertEqual(job['freed_bytes'], 0)

    def test_something_in_motion_stops_that_item(self):
        service = self.service()
        self.sonarr.queue = [{'seriesId': 5, 'seasonNumber': 1}]
        with self.assertRaises(Refused):
            service.start(['sonarr:900:1'])
        # Picked with another season: the busy one is skipped, the other goes.
        job = self.run_and_wait(service, ['sonarr:900:1', 'sonarr:900:2'],
                                {'sonarr:900:2': 'Example Show'})
        self.assertEqual([i['status'] for i in job['items']], ['skipped', 'deleted'])
        self.assertIn('Nothing was deleted', job['items'][0]['message'])
        self.assertEqual(self.sonarr.calls, [('unmonitor', 5, 2), ('delete', (21,))])

    def test_a_sync_running_here_stops_the_item(self):
        with self.db.get_connection() as conn:
            conn.execute(
                "INSERT INTO transfers (transfer_id, media_type, folder_name, season_name, "
                "source_path, dest_path, operation_type, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ('t1', 'tvshows', 'Example Show', 'Season 01',
                 '/r/tv/Example Show/Season 01', '/m/tv/Example Show (2020)/Season 01',
                 'folder', 'running'))
            conn.commit()
        review = self.service().review(['sonarr:900:1', 'sonarr:900:2'])
        self.assertEqual(review['items'][0]['state'], checks.BUSY)
        self.assertIn('sync', review['items'][0]['stop'])
        self.assertEqual(review['items'][1]['stop'], '')

    def test_a_recycle_bin_stops_every_delete(self):
        self.sonarr.bin = '/r/bin'
        service = self.service()
        self.assertIn('recycle bin', service.review(['sonarr:900:1'])['items'][0]['stop'])
        with self.assertRaises(Refused):
            service.start(['sonarr:900:1'])
        self.assertEqual(self.sonarr.calls, [])

    def test_a_refused_delete_says_the_season_is_left_unmonitored(self):
        self.sonarr.delete_ok = False
        job = self.run_and_wait(self.service(), ['sonarr:900:1'])
        item = job['items'][0]
        self.assertEqual(item['status'], 'failed')
        self.assertIn('still on the remote server', item['message'])
        self.assertEqual(job['freed_bytes'], 0)
        self.assertEqual(self.announced, [])

    def test_a_season_already_gone_is_skipped(self):
        self.sonarr.files = [f for f in self.sonarr.files if f['seasonNumber'] != 1]
        review = self.service().review(['sonarr:900:1'])
        self.assertTrue(review['items'][0]['gone'])
        self.assertEqual(review['totals']['count'], 0)

    def test_a_run_cut_short_by_a_restart_is_closed_and_not_resumed(self):
        self.store.create_job({'job_id': 'j1', 'status': RUNNING, 'rehearsal': False,
                               'items': [{'key': 'sonarr:900:1', 'status': 'running', 'step': 2},
                                         {'key': 'sonarr:900:2', 'status': 'waiting'}]})
        self.assertEqual(self.service().recover(), 1)
        job = self.store.get_job('j1')
        self.assertEqual(job['status'], INTERRUPTED)
        self.assertEqual([i['status'] for i in job['items']], ['failed', 'skipped'])
        self.assertIn('by hand', job['items'][0]['message'])
        self.assertIsNone(self.store.running_job())
        self.assertEqual(self.sonarr.calls, [])



# ------------------------------------------------- titles before a delete

TBA = 'Example Show - S01E02 - TBA [WEBDL-1080p][GRP].mkv'
TITLED = 'Example Show - S01E02 - The Second One [WEBDL-1080p][GRP].mkv'


class TbaLocal(FakeLocal):
    """Season 1 here with its second episode still named TBA."""

    def files_of(self, folder):
        out = super().files_of(folder)
        out['files'][1] = dict(out['files'][1], name=TBA, relative_path=f"Season 01/{TBA}")
        return out


class FakeRenames:
    """Browse media's rename: what it would do, and that it was asked to."""

    def __init__(self, items=None, sonarr='found'):
        self.items = [] if items is None else items
        self.sonarr = sonarr
        self.planned = []
        self.applied = []
        self.dry_run = False

    def plan(self, media_type, folder, season=None):
        self.planned.append((media_type, folder, season))
        return {'items': list(self.items),
                'sonarr': {'state': self.sonarr, 'message': 'Sonarr did not answer'}}

    def apply(self, media_type, folder, season=None, picks=None, actor=None):
        self.applied.append((media_type, folder, season, picks, actor))
        self.items = []
        return {'success_count': len(picks), 'failed_count': 0, 'dry_run': self.dry_run,
                'sonarr': {'command_id': None}}


def ready(source='sonarr'):
    return {'path': f"Season 01/{TBA}", 'old_name': TBA, 'new_name': TITLED,
            'state': 'ready', 'source': source}


class TitleTests(unittest.TestCase):
    setUp = RunTests.setUp
    run_and_wait = RunTests.run_and_wait

    def service(self, renames=None, local=None, rehearse=False):
        index = FakeIndex(self.sonarr)
        if local is not None:
            index.local = local
        # The remote copy carries the same name, as it does after a sync.
        self.sonarr.files[1] = dict(self.sonarr.files[1], relativePath=f"Season 01/{TBA}")
        self.renames = renames
        return RemoteSpace(
            mock.Mock(), index, self.store, session=FakeSession(self.sonarr),
            media_files=self.history, renames=renames, clock=lambda: NOW,
            notify=self.announced.append, test_mode=rehearse, sleep=lambda seconds: None)

    def test_a_title_waiting_in_sonarr_holds_the_season(self):
        review = self.service(FakeRenames([ready()]), TbaLocal()).review(['sonarr:900:1'])
        item = review['items'][0]
        self.assertEqual(item['state'], checks.TITLES)
        self.assertEqual(review['needs_title'], 1)
        self.assertEqual((item['titles']['named'], item['titles']['ready']), (1, 1))
        self.assertEqual(item['titles']['renames'], [{'old_name': TBA, 'new_name': TITLED}])
        self.assertIn('Sonarr has the real title for 1 episode here', item['why'])
        self.assertNotIn('_rename', item['titles'])
        self.assertEqual(self.renames.planned, [('tvshows', 'Example Show (2020)', 'Season 01')])

    def test_no_title_in_sonarr_yet_is_said_and_does_not_hold(self):
        waiting = dict(ready(), state='waiting', new_name=None, source=None)
        item = self.service(FakeRenames([waiting]), TbaLocal()).review(['sonarr:900:1'])['items'][0]
        self.assertEqual(item['state'], checks.CLEAR)
        self.assertFalse(item['titles']['hold'])
        self.assertIn('Sonarr has no title yet', item['titles']['text'])

    def test_a_title_only_tmdb_has_is_left_to_browse_media(self):
        item = self.service(FakeRenames([ready('tmdb')]), TbaLocal()).review(
            ['sonarr:900:1'])['items'][0]
        self.assertEqual(item['state'], checks.CLEAR)
        self.assertIsNone(item['titles'])

    def test_sonarr_is_asked_nothing_more_when_no_name_says_tba(self):
        renames = FakeRenames([ready()])
        service = RemoteSpace(mock.Mock(), FakeIndex(self.sonarr), self.store,
                              session=FakeSession(self.sonarr), renames=renames,
                              clock=lambda: NOW, test_mode=False, sleep=lambda seconds: None)
        item = service.review(['sonarr:900:1'])['items'][0]
        self.assertEqual((item['state'], item['titles']), (checks.CLEAR, None))
        self.assertEqual(renames.planned, [])

    def test_titles_that_could_not_be_asked_about_hold_the_season(self):
        item = self.service(FakeRenames([], sonarr='unavailable'), TbaLocal()).review(
            ['sonarr:900:1'])['items'][0]
        self.assertEqual(item['state'], checks.TITLES)
        self.assertIn('could not be asked', item['why'])
        self.assertEqual(item['titles']['ready'], 0)

    def test_the_delete_still_needs_the_title_typed(self):
        service = self.service(FakeRenames([ready()]), TbaLocal())
        with self.assertRaises(Refused) as refused:
            service.start(['sonarr:900:1'])
        self.assertEqual(refused.exception.code, 'TITLE_NEEDED')
        job = self.run_and_wait(service, ['sonarr:900:1'], {'sonarr:900:1': 'example show'})
        self.assertEqual(job['items'][0]['status'], 'deleted')

    def test_renaming_first_clears_it(self):
        renames = FakeRenames([ready()])
        service = self.service(renames, TbaLocal())
        with mock.patch('services.remote_space.service.record'):
            result = service.rename_titles('sonarr:900:1')
        self.assertEqual(result['message'], 'Renamed 1 episode, here and in Sonarr.')
        media_type, folder, season, picks, _ = renames.applied[0]
        self.assertEqual((media_type, folder, season), ('tvshows', 'Example Show (2020)',
                                                        'Season 01'))
        self.assertEqual(picks, [{'path': f"Season 01/{TBA}", 'new_name': TITLED}])
        self.assertEqual(self.sonarr.calls, [])     # a rename deletes nothing
        with self.assertRaises(Refused) as refused:
            service.rename_titles('sonarr:900:1')
        self.assertIn('Nothing here has a title waiting', refused.exception.message)

    def test_a_rename_in_test_mode_says_nothing_changed(self):
        renames = FakeRenames([ready()])
        renames.dry_run = True
        with mock.patch('services.remote_space.service.record'):
            result = self.service(renames, TbaLocal(), rehearse=True).rename_titles(
                'sonarr:900:1')
        self.assertTrue(result['rehearsal'])
        self.assertIn('Nothing was changed', result['message'])

    def test_a_rename_is_refused_for_a_film_or_a_busy_season(self):
        service = self.service(FakeRenames([ready()]), TbaLocal())
        with self.assertRaises(Refused):
            service.rename_titles('radarr:55')
        self.sonarr.queue = [{'seriesId': 5, 'seasonNumber': 1}]
        with self.assertRaises(Refused) as refused:
            service.rename_titles('sonarr:900:1')
        self.assertIn('Nothing was renamed', refused.exception.message)
        self.assertEqual(self.renames.applied, [])


if __name__ == '__main__':
    unittest.main()
