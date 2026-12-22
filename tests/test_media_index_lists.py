#!/usr/bin/env python3
"""
The Media index page's two lists: every title (`GET /api/media-titles/list`)
and every file (`GET /api/media-files/list`), each with search, filters,
counts and paging, and one file's detail with its title.
"""

import os
import tempfile
import unittest
from unittest.mock import patch

from flask import Flask

import auth
from actor import admin_actor
from models.database import DatabaseManager
from models.media_file import MediaFileStore
from models.media_title import MATCH_AUTO, SOURCE_SONARR, TMDB_TV, MediaTitleStore
from routes import media_files as media_files_routes
from routes import media_titles as media_titles_routes
from services.media_files.service import MediaFilesService
from services.media_titles import MediaTitlesService

ADMIN = admin_actor('admin', 1)
SIGNED_IN_PAYLOAD = {'sub': 'tester', 'uid': 1, 'tv': 1, 'src': 'db', 'type': 'access'}
SIGNED_IN_IDENTITY = {
    'account_id': 1, 'username': 'tester', 'role': 'admin',
    'token_version': 1, 'must_change_password': False, 'source': 'db',
}


class _Config:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = DatabaseManager(os.path.join(self.tmp.name, 'index.db'))
        self.titles = MediaTitleStore(self.db)
        self.store = MediaFileStore(self.db)
        self.roots = {}
        for media_type in ('movies', 'tvshows', 'anime'):
            self.roots[media_type] = os.path.join(self.tmp.name, media_type)
            os.makedirs(self.roots[media_type])
        self.config = _Config({'MOVIE_DEST_PATH': self.roots['movies'],
                               'TVSHOW_DEST_PATH': self.roots['tvshows'],
                               'ANIME_DEST_PATH': self.roots['anime']})
        self.files = MediaFilesService(self.db, self.config, test_mode=lambda: False)
        self.title_service = MediaTitlesService(self.db, self.config, tmdb_factory=lambda: None)

    def put(self, media_type, rel, data=b'video'):
        path = os.path.join(self.roots[media_type], *rel.split('/'))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as handle:
            handle.write(data)
        return path

    def make_titles(self):
        """One title in every TMDB state, plus one with 100%_done in its name."""
        ids = {}
        ids['matched'] = self.titles.add_local('tvshows', 'Example Show (2020)')
        self.titles.set_tmdb(ids['matched'], TMDB_TV, 4242, MATCH_AUTO, name='Example Show',
                             year=2020, poster='/example-show.jpg')
        ids['pick'] = self.titles.add_local('tvshows', 'Alpha - Bravo (2021)')
        self.titles.note_tmdb_searched(ids['pick'])
        ids['waiting'] = self.titles.add_local('movies', 'Example Film (2024)')
        ids['none'] = self.titles.add_local('movies', 'Home Video (2019)')
        self.titles.clear_tmdb(ids['none'], by='admin', keep_off=True)
        ids['literal'] = self.titles.add_local('anime', 'A.B.C. 100%_done (2022)')
        ids['arr_only'] = self.titles.upsert(SOURCE_SONARR, 900001, title='Not Here Show',
                                             media_type='tvshows')
        return ids


class TitleListTests(_Base):
    def test_every_state_is_counted_and_filtered(self):
        ids = self.make_titles()
        page = self.title_service.list_titles()
        self.assertEqual(page['total'], 5)
        self.assertEqual(page['counts'], {'all': 5, 'matched': 1, 'split': 0, 'pick': 1,
                                          'waiting': 2, 'none': 1})
        for state in ('matched', 'pick', 'none'):
            only = self.title_service.list_titles(state=state)
            self.assertEqual([t['id'] for t in only['titles']], [ids[state]], state)
            self.assertEqual(only['counts']['all'], 5, 'counts ignore the state filter')

    def test_a_title_only_in_sonarr_is_not_listed_until_it_has_a_folder_here(self):
        ids = self.make_titles()
        listed = [t['id'] for t in self.title_service.list_titles(limit=200)['titles']]
        self.assertNotIn(ids['arr_only'], listed)
        self.assertEqual(self.title_service.list_titles(q='Not Here')['total'], 0)
        self.assertEqual(self.title_service.list_titles(q='Not Here')['counts']['all'], 0)
        self.assertTrue(self.titles.set_folder(ids['arr_only'], 'tvshows', 'Not Here Show (2023)'))
        self.assertEqual([t['id'] for t in self.title_service.list_titles(q='Not Here')['titles']],
                         [ids['arr_only']])

    def test_the_counts_agree_with_the_summary(self):
        self.make_titles()
        summary = self.titles.summary()['tmdb']
        counts = self.title_service.list_titles()['counts']
        self.assertEqual((counts['matched'], counts['pick'], counts['none']),
                         (summary['matched'], summary['needs_pick'], summary['none']))

    def test_search_by_folder_tmdb_name_or_id_and_wildcards_are_literal(self):
        ids = self.make_titles()
        self.assertEqual([t['id'] for t in self.title_service.list_titles(q='bravo')['titles']],
                         [ids['pick']])
        self.assertEqual([t['id'] for t in self.title_service.list_titles(q='4242')['titles']],
                         [ids['matched']])
        self.assertEqual([t['id'] for t in self.title_service.list_titles(q='0%_d')['titles']],
                         [ids['literal']])
        self.assertEqual(self.title_service.list_titles(q='%')['total'], 1, '% is a character')
        self.assertEqual(self.title_service.list_titles(q='_')['total'], 1, '_ is a character')
        narrowed = self.title_service.list_titles(q='example')
        self.assertEqual(narrowed['counts']['all'], 2, 'counts follow the search')

    def test_library_filter_paging_and_file_counts(self):
        ids = self.make_titles()
        self.files.arrived(self.put('tvshows', 'Example Show (2020)/Season 01/a.mkv', b'12345'),
                           actor=ADMIN)
        self.files.arrived(self.put('tvshows', 'Example Show (2020)/Season 01/b.mkv', b'123'),
                           actor=ADMIN)
        shows = self.title_service.list_titles(media_type='tvshows')
        self.assertEqual(shows['total'], 2, 'the show only in Sonarr is not listed')
        show = next(t for t in shows['titles'] if t['id'] == ids['matched'])
        self.assertEqual(show['files'], {'count': 2, 'bytes': 8})
        self.assertEqual((show['tmdb']['id'], show['tmdb']['poster']), (4242, '/example-show.jpg'))
        first = self.title_service.list_titles(limit=2)
        second = self.title_service.list_titles(limit=2, offset=2)
        self.assertEqual(len(first['titles']) + len(second['titles']), 4)
        self.assertFalse({t['id'] for t in first['titles']} & {t['id'] for t in second['titles']})

    def test_sorted_by_size_files_or_year_with_the_name_breaking_ties(self):
        ids = self.make_titles()
        self.files.arrived(self.put('tvshows', 'Example Show (2020)/Season 01/a.mkv', b'12345'),
                           actor=ADMIN)
        self.files.arrived(self.put('tvshows', 'Example Show (2020)/Season 01/b.mkv', b'1'),
                           actor=ADMIN)
        self.files.arrived(self.put('movies', 'Example Film (2024)/film.mkv', b'1234567'),
                           actor=ADMIN)
        folders = lambda page: [t['folder'] for t in page['titles']]  # noqa: E731
        by_size = self.title_service.list_titles(sort='size')
        self.assertEqual(folders(by_size)[:2], ['Example Film (2024)', 'Example Show (2020)'])
        by_files = self.title_service.list_titles(sort='files')
        self.assertEqual(folders(by_files)[:2], ['Example Show (2020)', 'Example Film (2024)'])
        self.assertEqual(folders(by_files)[2:], sorted(folders(by_files)[2:], key=str.lower),
                         'titles with no files keep name order')
        by_year = self.title_service.list_titles(sort='year')
        self.assertEqual(by_year['titles'][0]['id'], ids['matched'], 'only it has a year')
        self.assertEqual(folders(self.title_service.list_titles(sort='bogus')),
                         folders(self.title_service.list_titles()))


class FileListTests(_Base):
    EP1 = 'Example Show (2020)/Season 01/Example Show - S01E01 - Pilot.mkv'
    EP2 = 'Example Show (2020)/Season 01/Example Show - S01E02 - 100%_Second.mkv'
    FILM = 'Example Film (2024)/Example Film (2024).mkv'

    def fill(self):
        for media_type, rel in (('tvshows', self.EP1), ('tvshows', self.EP2),
                                ('movies', self.FILM)):
            self.put(media_type, rel)
        started, _ = self.files.start_index(ADMIN)
        self.assertTrue(started)
        self.files._thread.join(10)

    def test_states_counts_and_the_latest_history_line(self):
        self.fill()
        ep1 = os.path.join(self.roots['tvshows'], *self.EP1.split('/'))
        self.put('tvshows', self.EP1, b'tidied tracks')
        self.files.edited(ep1, actor=ADMIN, edit_job_id='job1')
        film = os.path.join(self.roots['movies'], *self.FILM.split('/'))
        os.remove(film)
        self.files.removed(film, actor=ADMIN)
        page = self.store.search()
        self.assertEqual(page['counts'], {'all': 3, 'here': 2, 'changed': 1, 'edited': 1,
                                          'removed': 1, 'tba': 0})
        changed = self.store.search(state='changed')['rows']
        self.assertEqual([r['rel_path'] for r in changed], [self.EP1])
        self.assertEqual((changed[0]['last_kind'], changed[0]['event_count']), ('edited', 2))
        self.assertEqual(changed[0]['title_folder'], 'Example Show (2020)')
        here = self.store.search(state='here')['rows']
        self.assertEqual({r['last_kind'] for r in here}, {'indexed', 'edited'})

    def test_search_title_library_and_paging(self):
        self.fill()
        self.assertEqual([r['rel_path'] for r in self.store.search(q='0%_s')['rows']],
                         [self.EP2])
        self.assertEqual(self.store.search(q='%')['total'], 1, '% is a character')
        self.assertEqual(self.store.search(media_type='movies')['total'], 1)
        title_id = self.titles.get_by_folder('Example Show (2020)', 'tvshows')['id']
        self.assertEqual(self.store.search(media_title_id=title_id)['total'], 2)
        first = self.store.search(limit=2)
        rest = self.store.search(limit=2, offset=2)
        self.assertEqual((len(first['rows']), len(rest['rows']), first['total']), (2, 1, 3))


class RouteTests(_Base):
    def setUp(self):
        super().setUp()
        media_files_routes.init_media_files_routes(self.files)
        media_titles_routes.init_media_titles_routes(self.title_service)
        app = Flask(__name__)
        app.register_blueprint(media_files_routes.media_files_bp, url_prefix='/api')
        app.register_blueprint(media_titles_routes.media_titles_bp, url_prefix='/api')
        self.client = app.test_client()

    def sign_in(self):
        for target, value in (('auth.get_token_from_request', 'token'),
                              ('auth.validate_token', SIGNED_IN_PAYLOAD)):
            patcher = patch(target, return_value=value)
            self.addCleanup(patcher.stop)
            patcher.start()
        patcher = patch('auth.resolve_identity', return_value=(SIGNED_IN_IDENTITY, auth.REASON_OK))
        self.addCleanup(patcher.stop)
        patcher.start()

    # -- one file's history, found by its path (2.4.5: Explore's History tab) --

    def test_a_files_history_by_where_the_file_is(self):
        self.assertEqual(self.client.get(
            '/api/media-files/by-path?library=tvshows&path=x.mkv').status_code, 401)
        self.sign_in()
        rel = 'Example Show (2020)/Season 01/a.mkv'
        path = self.put('tvshows', rel)
        file_id = self.files.arrived(path, actor=ADMIN)
        self.files.edited(path, actor=ADMIN, edit_job_id='job1', summary='Names tidied')
        found = self.client.get('/api/media-files/by-path',
                                query_string={'library': 'tvshows', 'path': rel}).get_json()
        self.assertTrue(found['success'])
        self.assertEqual(found['file']['id'], file_id)
        self.assertEqual([e['kind'] for e in found['events']], ['edited', 'arrived'],
                         'newest first')
        self.assertEqual(found['events'][0]['summary'], 'Names tidied')

    def test_a_file_with_nothing_recorded_is_an_answer_not_an_error(self):
        self.sign_in()
        response = self.client.get('/api/media-files/by-path', query_string={
            'library': 'tvshows', 'path': 'Example Show (2020)/Season 01/never seen.mkv'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.get_json()['file'], response.get_json()['events']),
                         (None, []))

    def test_history_by_path_refuses_what_is_not_a_file_in_a_library(self):
        self.sign_in()
        for query in ({'library': 'elsewhere', 'path': 'a.mkv'},
                      {'library': 'tvshows', 'path': ''},
                      {'library': 'tvshows', 'path': '../outside/a.mkv'},
                      {'library': 'tvshows', 'path': 'Show/../../a.mkv'},
                      {'path': 'a.mkv'}):
            response = self.client.get('/api/media-files/by-path', query_string=query)
            self.assertEqual(response.status_code, 400, query)

    # -- the edited files one sync replaced (2.4.5: the alert's Re-apply link) --

    def test_the_edited_files_a_sync_replaced(self):
        url = '/api/media-files/replaced-edits'
        self.assertEqual(self.client.get(url, query_string={'transfer': 't1'}).status_code, 401)
        self.sign_in()
        self.assertEqual(self.client.get(url).status_code, 400)
        season = 'Example Show (2020)/Season 01'
        edited, untouched = f'{season}/a.mkv', f'{season}/b.mkv'
        for rel in (edited, untouched):
            self.files.arrived(self.put('tvshows', rel), actor=ADMIN)
        later = os.stat(self.put('tvshows', edited, b'edited')).st_mtime + 5
        os.utime(os.path.join(self.roots['tvshows'], edited), (later, later))
        self.files.edited(os.path.join(self.roots['tvshows'], edited), actor=ADMIN,
                          edit_job_id='job1', summary='Names tidied')
        for rel in (edited, untouched):
            path = self.put('tvshows', rel, b'a newer copy, longer')
            os.utime(path, (later + 50, later + 50))
        self.files.folder_synced(os.path.join(self.roots['tvshows'], season), transfer_id='t1')
        found = self.client.get(url, query_string={'transfer': 't1'}).get_json()
        self.assertTrue(found['success'])
        self.assertEqual([(one['name'], one['folder'], one['edit_job_id'], one['edit_summary'])
                          for one in found['files']],
                         [('a.mkv', season, 'job1', 'Names tidied')],
                         'only the file that was edited, with its own edit')
        other = self.client.get(url, query_string={'transfer': 'another'}).get_json()
        self.assertEqual(other['files'], [])

    def test_both_lists_need_a_sign_in(self):
        for path in ('/api/media-titles/list', '/api/media-files/list'):
            self.assertEqual(self.client.get(path).status_code, 401, path)

    def test_lists_filters_and_one_file(self):
        self.sign_in()
        self.make_titles()
        titles = self.client.get('/api/media-titles/list?state=pick&library=tvshows').get_json()
        self.assertEqual([t['folder'] for t in titles['titles']], ['Alpha - Bravo (2021)'])
        unknown = self.client.get('/api/media-titles/list?state=bogus&library=elsewhere')
        self.assertEqual(unknown.get_json()['total'], 5, 'an unknown filter lists every local title')
        gone = self.client.get('/api/media-titles/list?state=absent').get_json()
        self.assertEqual((gone['total'], 'absent' in gone['counts']), (5, False),
                         'no "no folder here" filter any more')

        path = self.put('tvshows', 'Example Show (2020)/Season 01/a.mkv')
        file_id = self.files.arrived(path, actor=ADMIN)
        files = self.client.get('/api/media-files/list?state=here&limit=500').get_json()
        self.assertEqual((files['total'], files['limit'], files['files'][0]['id']),
                         (1, 200, file_id))
        one = self.client.get(f'/api/media-files/{file_id}').get_json()
        self.assertEqual(files['files'][0]['title_poster'], '/example-show.jpg')
        self.assertEqual((one['title']['folder'], one['title']['poster'], one['title']['media_type'],
                          one['title']['tmdb_kind']),
                         ('Example Show (2020)', '/example-show.jpg', 'tvshows', 'tv'))
        self.assertEqual(one['events'][0]['kind'], 'arrived')
        self.assertEqual(self.client.get('/api/media-files/999').status_code, 404)

    def test_recording_a_check_finding(self):
        body = {'library': 'tvshows', 'finding': 'moved', 'expect': 1}
        self.assertEqual(self.client.post('/api/media-files/fix', json=body).status_code, 401)
        self.sign_in()
        refused = self.client.post('/api/media-files/fix', json=body)
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(refused.get_json()['error'], 'Index files has not filled that library yet')
        self.assertEqual(self.client.post('/api/media-files/fix', json={}).status_code, 400)

        old = self.put('tvshows', 'Example Show/Season 01/Example Show - S01E01.mkv')
        self.files.start_index(ADMIN)
        self.files._thread.join(10)
        os.rename(os.path.dirname(os.path.dirname(old)),
                  os.path.join(self.roots['tvshows'], 'Example Show (2020)'))
        self.files.start_index(ADMIN)
        self.files._thread.join(10)

        def result():
            return self.client.get('/api/media-files').get_json()['index']['result']

        check = result()['libraries']['tvshows']
        self.assertEqual(check['moved'], 1)
        missing = self.client.post('/api/media-files/fix', json=body)
        self.assertEqual(missing.status_code, 400, 'the approval must say what was listed')
        self.assertIn('Check files again', missing.get_json()['error'])

        # The right count for a list that is not the one on disk: nothing recorded.
        stale = self.client.post('/api/media-files/fix', json=dict(body, token='0' * 64))
        self.assertEqual(stale.status_code, 202)
        self.files._thread.join(10)
        fixed = result()['fixed']
        self.assertEqual(fixed['done'], 0)
        self.assertIn('The disk changed since the check', fixed['refused'])
        self.assertNotIn('token', fixed)

        answer = self.client.post('/api/media-files/fix',
                                  json=dict(body, token=check['tokens']['moved']))
        self.assertEqual(answer.status_code, 202)
        self.assertTrue(answer.get_json()['started'])
        self.files._thread.join(10)
        fixed = result()['fixed']
        self.assertEqual((fixed['done'], fixed['refused']), (1, None))
        line = self.client.get('/api/media-files/list').get_json()['files'][0]
        self.assertEqual((line['rel_path'], line['last_kind'], line['last_actor']),
                         ('Example Show (2020)/Season 01/Example Show - S01E01.mkv', 'fixed',
                          'tester'))


if __name__ == '__main__':
    unittest.main()
