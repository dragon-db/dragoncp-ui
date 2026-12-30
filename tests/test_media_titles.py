#!/usr/bin/env python3
"""
The title table: one row per show or film, local-only ones too, each with a
TMDB id where one can be known (models/media_title.py, services/media_titles.py).
"""

import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from models.database import DatabaseManager
from models.media_title import (
    MATCH_ADMIN, MATCH_AUTO, PRESENCE_ARR_ONLY, PRESENCE_GONE, PRESENCE_LOCAL, SOURCE_LOCAL,
    SOURCE_RADARR, SOURCE_SONARR, TMDB_MOVIE, TMDB_TV, MediaTitleStore,
)
from models.title_store import TitleStore
from services.connectors.transport import TransportResult
from services import media_titles as titles_module
from services.media_titles import MediaTitlesError, MediaTitlesService, clear_match
from services.renames import tmdb as tmdb_module


class _Config:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


class _Tmdb:
    """Answers from a script, and remembers what was asked."""

    def __init__(self, tv=None, movies=None, tvdb=None, reject=False, posters=None):
        self.tv = tv or {}
        self.movies = movies or {}
        self.tvdb = tvdb or {}
        #: True: the key is refused. 'down': no answer. 'slow': TMDB asked to wait.
        self.reject = reject
        #: (kind, tmdb id) -> poster path ('' for none), 'reject' or 'slow'.
        #: Missing: TMDB did not answer.
        self.posters = posters or {}
        #: (kind, tmdb id) whose first poster read gets no answer.
        self.flaky = set()
        self.asked = []

    def _search_down(self):
        if self.reject == 'down':
            return False, [], 'Could not reach https://api.themoviedb.org/3/…'
        if self.reject == 'slow':
            return False, [], tmdb_module.SLOW_DOWN
        if self.reject:
            return False, [], 'TMDB rejected the key'
        return None

    def search(self, query, year=None):
        self.asked.append(('tv', query, year))
        return self._search_down() or (True, self.tv.get(query, []), '')

    def search_movies(self, query, year=None):
        self.asked.append(('movie', query, year))
        return self._search_down() or (True, self.movies.get(query, []), '')

    def find_by_tvdb(self, tvdb_id):
        self.asked.append(('tvdb', str(tvdb_id), None))
        return self.tvdb.get(str(tvdb_id))

    def show(self, tmdb_id):
        return {'tmdb_id': tmdb_id, 'name': 'Picked Show', 'year': 2020,
                'poster_path': '/picked-show.jpg'}

    def movie(self, tmdb_id):
        return {'tmdb_id': tmdb_id, 'name': 'Picked Film', 'year': 2021,
                'poster_path': '/picked-film.jpg'}

    def poster(self, kind, tmdb_id):
        self.asked.append(('poster', kind, tmdb_id))
        answer = self.posters.get((kind, tmdb_id))
        if (kind, tmdb_id) in self.flaky:
            self.flaky.discard((kind, tmdb_id))
            answer = None
        if answer is None:
            return False, '', 'Could not reach https://api.themoviedb.org/3/…'
        if answer == 'reject':
            return False, '', 'TMDB rejected the key'
        if answer == 'slow':
            return False, '', tmdb_module.SLOW_DOWN
        return True, answer, ''


def _hit(tmdb_id, name, year, original='', poster=None):
    return {'tmdb_id': tmdb_id, 'name': name, 'original_name': original, 'year': year,
            'poster_path': poster}


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = DatabaseManager(os.path.join(self.tmp.name, 'titles.db'))
        self.store = MediaTitleStore(self.db)

    def row(self, title_id):
        return self.store.get_by_id(title_id)


class MigrationTests(_Base):
    """A database from before the rename: `media_item`, `title_link`."""

    def _make_old(self):
        with sqlite3.connect(self.db.db_path) as conn:
            conn.execute('DROP TABLE media_title_season')
            conn.execute('DROP TABLE media_title')
            conn.execute('ALTER TABLE transfers RENAME COLUMN media_title_id TO media_item_id')
            conn.execute('ALTER TABLE backup_capture RENAME COLUMN media_title_id TO media_item_id')
            conn.execute('''CREATE TABLE media_item (
                id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL,
                external_id TEXT NOT NULL, media_type TEXT, service_item_id INTEGER,
                service_item_id_seen_at DATETIME, title TEXT, year INTEGER,
                title_slug TEXT, imdb_id TEXT, local_folder TEXT,
                present_in_service INTEGER DEFAULT 1, last_seen_in_service_at DATETIME,
                first_seen_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(source, external_id))''')
            conn.execute('''CREATE TABLE media_item_season (
                id INTEGER PRIMARY KEY AUTOINCREMENT, media_item_id INTEGER NOT NULL,
                season_number INTEGER NOT NULL, episodes_total INTEGER,
                episodes_with_file INTEGER, episodes_monitored INTEGER, refreshed_at DATETIME,
                last_synced_transfer_id TEXT, last_synced_at DATETIME,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(media_item_id, season_number))''')
            conn.execute('''CREATE TABLE title_link (
                media_type TEXT NOT NULL, folder TEXT NOT NULL, tmdb_id INTEGER NOT NULL,
                tmdb_name TEXT, tmdb_year INTEGER, source TEXT NOT NULL DEFAULT 'manual',
                linked_by TEXT, linked_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (media_type, folder))''')
            conn.execute("INSERT INTO media_item (id, source, external_id, title, local_folder) "
                         "VALUES (7, 'sonarr', '900001', 'Example Show', 'Example Show (2020)')")
            conn.execute("INSERT INTO media_item (id, source, external_id, title, local_folder) "
                         "VALUES (9, 'radarr', '555', 'Example Film', 'Example Film (2024)')")
            conn.execute("INSERT INTO media_item_season (media_item_id, season_number, "
                         "episodes_total) VALUES (7, 1, 10)")
            conn.execute("INSERT INTO transfers (transfer_id, media_type, folder_name, source_path, "
                         "dest_path, operation_type, status, media_item_id) VALUES "
                         "('t1', 'tvshows', 'Example Show (2020)', '/a', '/b', 'folder', "
                         "'completed', 7)")
            conn.execute("INSERT INTO title_link (media_type, folder, tmdb_id, tmdb_name, "
                         "tmdb_year, source, linked_by) VALUES "
                         "('tvshows', 'Local Show (2019)', 4004, 'Local Show', 2019, 'manual', 'admin1')")
            conn.commit()

    def test_rows_keep_their_ids_and_links(self):
        self._make_old()
        self.db.init_database()
        with self.db.get_connection() as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn('media_item', tables)
            self.assertNotIn('title_link', tables)
            transfer = conn.execute("SELECT media_title_id FROM transfers WHERE transfer_id = 't1'").fetchone()
        self.assertEqual(transfer[0], 7)
        self.assertEqual(self.store.get(SOURCE_SONARR, '900001')['id'], 7)
        self.assertEqual(self.store.seasons(7)[0]['episodes_total'], 10)

    def test_a_film_learns_it_is_a_film_and_its_tmdb_id(self):
        self._make_old()
        self.db.init_database()
        film = self.store.get(SOURCE_RADARR, '555')
        self.assertEqual(film['media_type'], 'movies')
        self.assertEqual((film['tmdb_kind'], film['tmdb_id'], film['tmdb_matched_by']),
                         ('movie', 555, 'radarr'))

    def test_a_manual_tmdb_pick_moves_onto_a_local_title(self):
        self._make_old()
        self.db.init_database()
        local = self.store.get_by_folder('Local Show (2019)', 'tvshows')
        self.assertEqual(local['source'], SOURCE_LOCAL)
        self.assertEqual(local['title'], 'Local Show')
        self.assertEqual((local['tmdb_id'], local['tmdb_matched_by'], local['tmdb_picked_by']),
                         (4004, MATCH_ADMIN, 'admin1'))

    def test_a_second_start_changes_nothing(self):
        self._make_old()
        self.db.init_database()
        before = self.store.count()
        self.db.init_database()
        self.assertEqual(self.store.count(), before)

    def test_renamed_rows_say_where_they_are(self):
        self._make_old()
        self.db.init_database()
        self.assertEqual(self.store.get(SOURCE_SONARR, '900001')['presence'], PRESENCE_LOCAL)


class PresenceTests(_Base):
    """`presence`: local (a folder here), arr_only (only Sonarr/Radarr's list), gone."""

    def test_the_folder_decides(self):
        here = self.store.add_local('movies', 'Home Video (2001)')
        listed = self.store.upsert(SOURCE_RADARR, 700, title='Example Film', media_type='movies')
        self.assertEqual((self.row(here)['presence'], self.row(listed)['presence']),
                         (PRESENCE_LOCAL, PRESENCE_ARR_ONLY))
        self.assertTrue(self.store.set_folder(listed, 'movies', 'Example Film (2024)'))
        self.assertEqual(self.row(listed)['presence'], PRESENCE_LOCAL, 'synced here: local')
        self.store.forget_folder(listed)
        self.assertEqual(self.row(listed)['presence'], PRESENCE_ARR_ONLY, 'folder deleted')

    def test_a_local_title_whose_folder_went_keeps_its_history_as_gone(self):
        title_id = self.store.add_local('tvshows', 'Example Show (2020)')
        with sqlite3.connect(self.db.db_path) as conn:
            conn.execute("INSERT INTO transfers (transfer_id, media_type, folder_name, source_path, "
                         "dest_path, operation_type, status, media_title_id) VALUES "
                         "('t9', 'tvshows', 'Example Show (2020)', '/a', '/b', 'folder', "
                         "'completed', ?)", (title_id,))
        self.store.forget_folder(title_id)
        self.assertEqual(self.row(title_id)['presence'], PRESENCE_GONE)

    def test_a_database_from_before_the_column_gets_it(self):
        listed = self.store.upsert(SOURCE_SONARR, 900002, title='Example Show')
        with sqlite3.connect(self.db.db_path) as conn:
            conn.execute('ALTER TABLE media_title DROP COLUMN presence')
            names = {r[1] for r in conn.execute('PRAGMA table_xinfo(media_title)')}
        self.assertNotIn('presence', names)
        self.db.init_database()
        self.db.init_database()
        self.assertEqual(self.row(listed)['presence'], PRESENCE_ARR_ONLY)

    def test_the_media_index_counts_local_titles_only(self):
        self.store.add_local('movies', 'Home Video (2001)')
        self.store.upsert(SOURCE_RADARR, 701, title='Example Film', media_type='movies')
        self.store.upsert(SOURCE_SONARR, 900003, title='Example Show', media_type='tvshows',
                          local_folder='Example Show (2020)')
        summary = self.store.summary()
        self.assertEqual(summary['total'], 2)
        self.assertEqual(summary['by_source'], {SOURCE_LOCAL: 1, SOURCE_SONARR: 1})
        self.assertEqual(summary['tmdb']['matched'], 0, "Radarr's TMDB id is not counted")


class StoreTests(_Base):

    def test_a_film_gets_its_tmdb_id_from_radarr(self):
        title_id = self.store.upsert(SOURCE_RADARR, 603, title='Example Film')
        row = self.row(title_id)
        self.assertEqual((row['media_type'], row['tmdb_kind'], row['tmdb_id']),
                         ('movies', 'movie', 603))

    def test_sonarr_adding_a_local_title_takes_over_its_row(self):
        local = self.store.add_local('tvshows', 'Example Show (2020)', 'Example Show', 2020)
        self.store.set_tmdb(local, 'tv', 1399, MATCH_AUTO)
        taken = self.store.upsert(SOURCE_SONARR, 900001, title='Example Show', tmdb_id=1399)
        self.assertEqual(taken, local, 'the same row, so whatever hangs off it stays')
        row = self.row(taken)
        self.assertEqual((row['source'], row['external_id']), (SOURCE_SONARR, '900001'))
        self.assertEqual(row['tmdb_matched_by'], SOURCE_SONARR)
        self.assertEqual(self.store.count(), 1)

    def test_a_service_title_learning_its_folder_merges_the_local_row(self):
        service = self.store.upsert(SOURCE_SONARR, 900002, title='Other Show')
        local = self.store.add_local('anime', 'Other Show (2021)')
        with self.db.get_connection() as conn:
            conn.execute("INSERT INTO transfers (transfer_id, media_type, folder_name, source_path, "
                         "dest_path, operation_type, status, media_title_id) VALUES "
                         "('t9', 'anime', 'Other Show (2021)', '/a', '/b', 'folder', 'completed', ?)",
                         (local,))
            conn.commit()
        self.assertTrue(self.store.set_folder(service, 'anime', 'Other Show (2021)'))
        self.assertIsNone(self.row(local))
        with self.db.get_connection() as conn:
            moved = conn.execute("SELECT media_title_id FROM transfers WHERE transfer_id = 't9'").fetchone()[0]
        self.assertEqual(moved, service)

    def test_two_service_titles_never_share_a_folder(self):
        first = self.store.upsert(SOURCE_SONARR, 1, title='A', media_type='tvshows',
                                  local_folder='Same (2020)')
        second = self.store.upsert(SOURCE_SONARR, 2, title='B', media_type='tvshows',
                                   local_folder='Same (2020)')
        self.assertIsNotNone(second, 'the title is still recorded')
        self.assertEqual(self.row(first)['local_folder'], 'Same (2020)')
        self.assertIsNone(self.row(second)['local_folder'])

    def test_a_persons_pick_is_never_replaced_by_anything_automatic(self):
        title_id = self.store.upsert(SOURCE_SONARR, 3, title='Show')
        self.store.set_tmdb(title_id, 'tv', 100, MATCH_ADMIN, by='admin1')
        self.store.upsert(SOURCE_SONARR, 3, tmdb_id=200)
        done, why = self.store.set_tmdb(title_id, 'tv', 300, MATCH_AUTO)
        self.assertFalse(done)
        self.assertTrue(why)
        self.assertEqual(self.row(title_id)['tmdb_id'], 100)

    def test_one_tmdb_id_belongs_to_one_title(self):
        first = self.store.upsert(SOURCE_SONARR, 4, title='One', tmdb_id=500)
        second = self.store.upsert(SOURCE_SONARR, 5, title='Two', tmdb_id=500)
        self.assertEqual(self.row(first)['tmdb_id'], 500)
        self.assertIsNone(self.row(second)['tmdb_id'])

    def test_a_stronger_claim_takes_the_id_from_a_weaker_one(self):
        local = self.store.add_local('tvshows', 'Guess (2020)')
        self.store.set_tmdb(local, 'tv', 77, MATCH_AUTO)
        other = self.store.add_local('tvshows', 'Right (2020)')
        done, _ = self.store.set_tmdb(other, 'tv', 77, MATCH_ADMIN, by='admin1')
        self.assertTrue(done)
        self.assertIsNone(self.row(local)['tmdb_id'], 'the guess goes back to unmatched')

    def test_a_film_and_a_show_can_share_a_number(self):
        film = self.store.upsert(SOURCE_RADARR, 42, title='Film')
        show = self.store.add_local('tvshows', 'Show (2020)')
        done, _ = self.store.set_tmdb(show, 'tv', 42, MATCH_AUTO)
        self.assertTrue(done)
        self.assertEqual(self.row(film)['tmdb_id'], 42)

    def test_no_match_is_remembered_and_search_again_forgets_it(self):
        local = self.store.add_local('movies', 'Home Video (2001)')
        self.store.clear_tmdb(local, by='admin1', keep_off=True)
        self.assertEqual(self.store.unmatched(), [])
        self.assertEqual(self.store.summary()['tmdb']['none'], 1)
        self.store.clear_tmdb(local)
        self.assertEqual([r['id'] for r in self.store.unmatched()], [local])

    def test_a_local_row_whose_folder_is_gone_is_removed(self):
        local = self.store.add_local('movies', 'Gone (2001)')
        self.store.forget_folder(local)
        self.assertIsNone(self.row(local))
        service = self.store.upsert(SOURCE_RADARR, 9, title='Kept', local_folder='Kept (2002)')
        self.store.forget_folder(service)
        self.assertIsNotNone(self.row(service), 'a service title keeps its identity')
        self.assertIsNone(self.row(service)['local_folder'])


class TitleLinkTests(_Base):
    """The renames screen's TMDB link now lives on the title."""

    def setUp(self):
        super().setUp()
        self.links = TitleStore(self.db)

    def test_a_manual_link_on_an_unknown_folder_creates_a_local_title(self):
        done, _ = self.links.save_link('tvshows', 'New Show (2022)', 321, 'New Show', 2022,
                                       source='manual', linked_by='admin1')
        self.assertTrue(done)
        link = self.links.link('tvshows', 'New Show (2022)')
        self.assertEqual((link['tmdb_id'], link['source'], link['linked_by']),
                         (321, 'manual', 'admin1'))

    def test_unlink_goes_back_to_automatic(self):
        self.links.save_link('tvshows', 'New Show (2022)', 321, 'New Show', 2022)
        self.assertTrue(self.links.remove_link('tvshows', 'New Show (2022)'))
        self.assertIsNone(self.links.link('tvshows', 'New Show (2022)'))
        done, _ = self.links.save_link('tvshows', 'New Show (2022)', 321, 'New Show', 2022,
                                       source='sonarr')
        self.assertTrue(done, 'Sonarr may link it again')

    def test_a_sonarr_matched_title_reads_as_linked(self):
        self.store.upsert(SOURCE_SONARR, 900001, title='Example Show', media_type='tvshows',
                          local_folder='Example Show (2020)', year=2020, tmdb_id=1399)
        link = self.links.link('tvshows', 'Example Show (2020)')
        self.assertEqual((link['tmdb_id'], link['source'], link['tmdb_name']),
                         (1399, 'sonarr', 'Example Show'))


class ClearMatchTests(unittest.TestCase):

    def test_one_result_with_the_same_name_and_year(self):
        hit = clear_match([_hit(1, 'Example Show', 2020), _hit(2, 'Example Show Two', 2020)],
                          'Example Show', 2020)
        self.assertEqual(hit['tmdb_id'], 1)

    def test_two_of_the_same_name_is_not_clear(self):
        self.assertIsNone(clear_match([_hit(1, 'Remake', 2020), _hit(2, 'Remake', 2020)],
                                      'Remake', 2020))

    def test_another_year_is_not_this_title(self):
        self.assertIsNone(clear_match([_hit(1, 'Remake', 1990)], 'Remake', 2020))

    def test_punctuation_and_the_original_name_count(self):
        hit = clear_match([_hit(5, 'English Name', 2019, original='Alpha - Bravo')],
                          'Alpha Bravo', 2019)
        self.assertEqual(hit['tmdb_id'], 5)

    def test_without_a_year_one_result_of_that_name(self):
        self.assertEqual(clear_match([_hit(3, 'Show', 2001)], 'Show', None)['tmdb_id'], 3)


class _ScanBase(_Base):
    """Three empty library folders and a scripted TMDB."""

    def setUp(self):
        super().setUp()
        self.roots = {}
        for media_type, key in (('movies', 'MOVIE_DEST_PATH'), ('tvshows', 'TVSHOW_DEST_PATH'),
                                ('anime', 'ANIME_DEST_PATH')):
            path = os.path.join(self.tmp.name, media_type)
            os.makedirs(path)
            self.roots[key] = path
        self.tmdb = _Tmdb()
        self.service = MediaTitlesService(self.db, _Config(self.roots),
                                          tmdb_factory=lambda: self.tmdb)
        patcher = mock.patch.object(titles_module, 'POSTER_AGAIN_WAIT', 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def folder(self, key, name):
        os.makedirs(os.path.join(self.roots[key], name))


class ScanTests(_ScanBase):

    def test_every_folder_gets_a_title(self):
        self.folder('MOVIE_DEST_PATH', 'Example Film (2024)')
        self.folder('TVSHOW_DEST_PATH', 'Example Show (2020)')
        self.folder('ANIME_DEST_PATH', 'Example Anime (2019)')
        counts = self.service.scan_folders()
        self.assertEqual(counts['added'], 3)
        anime = self.store.get_by_folder('Example Anime (2019)', 'anime')
        self.assertEqual((anime['source'], anime['title'], anime['year']),
                         (SOURCE_LOCAL, 'Example Anime', 2019))
        self.assertEqual(self.service.scan_folders()['added'], 0, 'a second scan adds nothing')

    def test_a_service_title_finds_its_folder_by_name_and_year(self):
        self.folder('TVSHOW_DEST_PATH', 'Example Show - The Sequel (2024)')
        title_id = self.store.upsert(SOURCE_SONARR, 900001, title='Example Show: The Sequel',
                                     year=2024)
        counts = self.service.scan_folders()
        self.assertEqual((counts['learned'], counts['added']), (1, 0))
        row = self.row(title_id)
        self.assertEqual((row['media_type'], row['local_folder']),
                         ('tvshows', 'Example Show - The Sequel (2024)'))

    def test_a_title_sonarr_adds_later_takes_over_its_local_folder(self):
        self.folder('TVSHOW_DEST_PATH', 'Late Show (2018)')
        self.service.scan_folders()
        local = self.store.get_by_folder('Late Show (2018)', 'tvshows')
        title_id = self.store.upsert(SOURCE_SONARR, 900007, title='Late Show', year=2018,
                                     tmdb_id=88)
        self.assertNotEqual(title_id, local['id'], 'no folder yet, so a row of its own')
        self.assertEqual(self.service.scan_folders()['learned'], 1)
        self.assertIsNone(self.row(local['id']), 'the local row is merged in')
        row = self.row(title_id)
        self.assertEqual((row['local_folder'], row['tmdb_id']), ('Late Show (2018)', 88))

    def test_a_folder_matching_a_service_title_on_tmdb_joins_it(self):
        self.folder('MOVIE_DEST_PATH', 'Odd Name (2011)')
        self.service.scan_folders()
        local = self.store.get_by_folder('Odd Name (2011)', 'movies')
        film = self.store.upsert(SOURCE_RADARR, 71, title='Proper Name', year=2011)
        self.tmdb.movies['Odd Name'] = [_hit(71, 'Odd Name', 2011)]
        self.service.match_tmdb(self.tmdb)
        self.assertIsNone(self.row(local['id']))
        self.assertEqual(self.row(film)['local_folder'], 'Odd Name (2011)')

    def test_a_folder_two_films_could_own_is_given_to_neither(self):
        self.folder('MOVIE_DEST_PATH', 'Remake')
        old = self.store.upsert(SOURCE_RADARR, 61, title='Remake', year=1990)
        new = self.store.upsert(SOURCE_RADARR, 62, title='Remake', year=2020)
        self.assertEqual(self.service.scan_folders()['learned'], 0)
        self.assertEqual([self.row(old)['local_folder'], self.row(new)['local_folder']],
                         [None, None])
        # Once one of them has a folder of its own, the other is the only one left.
        self.folder('MOVIE_DEST_PATH', 'Remake (2020)')
        self.assertEqual(self.service.scan_folders()['learned'], 2)
        self.assertEqual([self.row(old)['local_folder'], self.row(new)['local_folder']],
                         ['Remake', 'Remake (2020)'])

    def test_two_films_of_one_name_are_two_titles(self):
        self.folder('MOVIE_DEST_PATH', 'Remake (1990)')
        self.folder('MOVIE_DEST_PATH', 'Remake (2020)')
        self.assertEqual(self.service.scan_folders()['added'], 2)

    def test_a_removed_folder_is_forgotten_but_an_empty_library_is_not_trusted(self):
        self.folder('MOVIE_DEST_PATH', 'Stays (2001)')
        self.folder('MOVIE_DEST_PATH', 'Goes (2002)')
        self.folder('TVSHOW_DEST_PATH', 'Show (2003)')
        self.service.scan_folders()
        os.rmdir(os.path.join(self.roots['MOVIE_DEST_PATH'], 'Goes (2002)'))
        os.rmdir(os.path.join(self.roots['TVSHOW_DEST_PATH'], 'Show (2003)'))
        counts = self.service.scan_folders()
        self.assertEqual(counts['forgotten'], 1)
        self.assertIsNone(self.store.get_by_folder('Goes (2002)', 'movies'))
        self.assertIsNotNone(self.store.get_by_folder('Show (2003)', 'tvshows'),
                             'an empty TV library looks like an unmounted disk')

    def test_tmdb_matches_clear_results_and_leaves_the_rest_for_a_person(self):
        self.folder('MOVIE_DEST_PATH', 'Example Film (2024)')
        self.folder('TVSHOW_DEST_PATH', 'Remake (2020)')
        self.service.scan_folders()
        self.tmdb.movies['Example Film'] = [_hit(11, 'Example Film', 2024)]
        self.tmdb.tv['Remake'] = [_hit(21, 'Remake', 2020), _hit(22, 'Remake', 2020)]
        self.assertEqual(self.store.summary()['tmdb']['waiting'], 2)
        counts = self.service.match_tmdb(self.tmdb)
        self.assertEqual((counts['matched'], counts['needs_pick']), (1, 1))
        tmdb = self.store.summary()['tmdb']
        self.assertEqual((tmdb['needs_pick'], tmdb['waiting']), (1, 0))
        film = self.store.get_by_folder('Example Film (2024)', 'movies')
        self.assertEqual((film['tmdb_id'], film['tmdb_matched_by']), (11, MATCH_AUTO))
        asked = len(self.tmdb.asked)
        self.service.match_tmdb(self.tmdb)
        self.assertEqual(len(self.tmdb.asked), asked, 'a searched title is not searched again')

    def test_a_sonarr_title_is_matched_by_its_tvdb_id(self):
        self.folder('ANIME_DEST_PATH', 'Example Anime (2019)')
        title_id = self.store.upsert(SOURCE_SONARR, 900005, title='Example Anime', year=2019)
        self.service.scan_folders()
        self.tmdb.tvdb['900005'] = {'tmdb_id': 31, 'name': 'Example Anime', 'year': 2019}
        self.service.match_tmdb(self.tmdb)
        row = self.row(title_id)
        self.assertEqual((row['tmdb_id'], row['tmdb_matched_by']), (31, SOURCE_SONARR))
        self.assertNotIn('tv', [kind for kind, _, _ in self.tmdb.asked])

    def test_a_rejected_key_stops_the_pass(self):
        for name in ('One (2001)', 'Two (2002)'):
            self.folder('TVSHOW_DEST_PATH', name)
        self.service.scan_folders()
        counts = self.service.match_tmdb(_Tmdb(reject=True))
        self.assertIn('stopped', counts)

    def test_the_pass_gives_up_when_tmdb_does_not_answer(self):
        for n in range(5):
            self.folder('MOVIE_DEST_PATH', f'Film {n} (2001)')
        self.service.scan_folders()
        down = _Tmdb(reject='down')
        counts = self.service.match_tmdb(down)
        self.assertEqual((counts['failed'], counts['stopped']), (3, 'TMDB did not answer'))
        self.assertEqual(len(down.asked), 3, 'the last two are not asked')
        self.assertEqual(len([r for r in self.service.store.unmatched() if r.get('tmdb_searched_at')]),
                         0, 'nothing unanswered is marked as searched')

    def test_tmdb_asking_to_slow_down_stops_the_pass(self):
        for name in ('One (2001)', 'Two (2002)'):
            self.folder('MOVIE_DEST_PATH', name)
        self.service.scan_folders()
        slow = _Tmdb(reject='slow')
        counts = self.service.match_tmdb(slow)
        self.assertEqual(counts['stopped'], tmdb_module.SLOW_DOWN)
        self.assertEqual(len(slow.asked), 1)

    def test_a_person_picks_or_says_none(self):
        self.folder('MOVIE_DEST_PATH', 'Home Video (2001)')
        self.service.scan_folders()
        title_id = self.service.store.unmatched()[0]['id']
        answer = self.service.pick(title_id, 99, actor='admin1')
        picked = answer['title']
        self.assertEqual((picked['tmdb']['id'], picked['tmdb']['matched_by'],
                          picked['tmdb']['picked_by']), (99, MATCH_ADMIN, 'admin1'))
        self.assertIsNone(answer['took_from'])
        none = self.service.no_match(title_id, actor='admin1')
        self.assertTrue(none['tmdb_none'])
        self.assertEqual(self.service.store.unmatched(), [])
        with self.assertRaises(MediaTitlesError):
            self.service.pick(123456, 1)

    def test_the_scan_cannot_run_twice(self):
        self.service._status = {'running': True}
        started, _ = self.service.start_scan()
        self.assertFalse(started)


class PosterStoreTests(_Base):
    """A title's poster belongs to its TMDB entry and goes when the entry does."""

    def test_the_poster_follows_the_tmdb_id(self):
        title_id = self.store.add_local('movies', 'Example Film (2024)')
        self.store.set_tmdb(title_id, TMDB_MOVIE, 11, MATCH_AUTO, poster='/a.jpg')
        self.assertEqual(self.row(title_id)['tmdb_poster'], '/a.jpg')
        self.store.set_tmdb(title_id, TMDB_MOVIE, 11, MATCH_ADMIN, by='admin1')
        self.assertEqual(self.row(title_id)['tmdb_poster'], '/a.jpg',
                         'the same entry keeps its poster when none is given')
        self.store.set_tmdb(title_id, TMDB_MOVIE, 12, MATCH_ADMIN, by='admin1')
        self.assertIsNone(self.row(title_id)['tmdb_poster'], 'a new entry starts unknown')
        self.store.set_tmdb(title_id, TMDB_MOVIE, 12, MATCH_ADMIN, by='admin1', poster='')
        self.assertEqual(self.row(title_id)['tmdb_poster'], '', 'TMDB has none: looked up')
        self.store.clear_tmdb(title_id)
        self.assertIsNone(self.row(title_id)['tmdb_poster'])

    def test_a_poster_is_written_only_while_the_title_has_that_entry(self):
        title_id = self.store.add_local('tvshows', 'Example Show (2020)')
        self.store.set_tmdb(title_id, TMDB_TV, 21, MATCH_AUTO)
        self.assertEqual([r['id'] for r in self.store.needs_poster()], [title_id])
        self.assertFalse(self.store.set_poster(title_id, TMDB_TV, 22, '/old.jpg'))
        self.assertIsNone(self.row(title_id)['tmdb_poster'])
        self.assertTrue(self.store.set_poster(title_id, TMDB_TV, 21, '/show.jpg'))
        self.assertEqual(self.row(title_id)['tmdb_poster'], '/show.jpg')
        self.assertEqual(self.store.needs_poster(), [])

    def test_a_title_that_loses_its_id_to_a_stronger_claim_loses_the_poster(self):
        weak = self.store.add_local('tvshows', 'Example Show (2020)')
        strong = self.store.add_local('tvshows', 'Example Show Again (2020)')
        self.store.set_tmdb(weak, TMDB_TV, 31, MATCH_AUTO, poster='/weak.jpg')
        done, _ = self.store.set_tmdb(strong, TMDB_TV, 31, MATCH_ADMIN, by='admin1')
        self.assertTrue(done)
        self.assertEqual((self.row(weak)['tmdb_id'], self.row(weak)['tmdb_poster']), (None, None))


class SplitTests(_ScanBase):
    """One show in two folders here: said plainly, never a silent "not looked up"."""

    def two_folders(self):
        """Sonarr's anime folder matched by its TVDB id, and a second local folder."""
        self.folder('ANIME_DEST_PATH', 'Example Anime')
        self.folder('ANIME_DEST_PATH', 'EXAMPLE ANIME (2020)')
        sonarr = self.store.upsert(SOURCE_SONARR, 900020, title='Example Anime', year=2020,
                                   media_type='anime', local_folder='Example Anime')
        self.service.scan_folders()
        self.tmdb.tvdb['900020'] = {'tmdb_id': 777, 'name': 'Example Anime', 'year': 2020}
        self.service.match_tmdb(self.tmdb)
        local = self.store.get_by_folder('EXAMPLE ANIME (2020)', 'anime')['id']
        return sonarr, local

    def test_a_pick_that_takes_a_match_from_another_folder_says_so(self):
        sonarr, local = self.two_folders()
        self.assertEqual(self.row(sonarr)['tmdb_id'], 777)
        answer = self.service.pick(local, 777, actor='admin1')
        self.assertEqual(answer['took_from'], {'id': sonarr, 'folder': 'Example Anime'})
        self.assertIsNone(self.row(sonarr)['tmdb_id'])
        summary = self.store.summary()['tmdb']
        self.assertEqual((summary['split'], summary['waiting']), (1, 0),
                         'not "not looked up": the other folder has its show')
        [group] = self.service.overview()['splits']
        self.assertEqual([t['folder'] for t in group['titles']],
                         ['EXAMPLE ANIME (2020)', 'Example Anime'])
        self.assertEqual(group['tmdb']['id'], 777)
        self.assertIn('poster', group['tmdb'], 'the page shows the show by its poster')

    def test_both_folders_are_listed_under_in_two_folders(self):
        sonarr, local = self.two_folders()
        self.service.pick(local, 777, actor='admin1')
        page = self.service.list_titles(state='split')
        self.assertEqual(sorted(t['id'] for t in page['titles']), sorted([sonarr, local]))
        self.assertEqual(page['counts']['split'], 2)
        rows = {t['id']: t for t in page['titles']}
        self.assertEqual(rows[sonarr]['split_with'], [{'id': local, 'folder': 'EXAMPLE ANIME (2020)'}])
        self.assertEqual(rows[local]['split_with'], [{'id': sonarr, 'folder': 'Example Anime'}])
        self.assertNotIn(sonarr, [t['id'] for t in self.service.list_titles(state='waiting')['titles']])

    def test_the_scan_finds_it_again_and_does_not_search_by_name(self):
        sonarr, local = self.two_folders()
        self.service.pick(local, 777, actor='admin1')
        self.tmdb.asked.clear()
        counts = self.service.match_tmdb(self.tmdb)
        self.assertEqual(counts['split'], 1)
        self.assertEqual([a[0] for a in self.tmdb.asked], ['tvdb'], 'no name search')
        self.assertIsNone(self.row(sonarr)['tmdb_searched_at'], 'asked again next scan')

    def test_a_search_result_another_folder_holds_is_marked_in_the_window(self):
        sonarr, local = self.two_folders()
        self.tmdb.tv['EXAMPLE ANIME'] = [_hit(777, 'Example Anime', 2020), _hit(778, 'Other', 2020)]
        found = self.service.candidates(local)
        held = {r['tmdb_id']: r['held_by'] for r in found['results']}
        self.assertEqual(held[777], {'id': sonarr, 'folder': 'Example Anime', 'source': 'sonarr'})
        self.assertIsNone(held[778])

    def test_a_search_that_finds_a_show_another_folder_holds_is_a_split(self):
        self.folder('TVSHOW_DEST_PATH', 'Example Show (2020)')
        self.folder('TVSHOW_DEST_PATH', 'Example Show (2020) copy')
        self.service.scan_folders()
        first = self.store.get_by_folder('Example Show (2020)', 'tvshows')['id']
        second = self.store.get_by_folder('Example Show (2020) copy', 'tvshows')['id']
        self.store.set_tmdb(first, TMDB_TV, 555, MATCH_ADMIN, by='admin1')
        self.tmdb.tv['Example Show (2020) copy'] = [_hit(555, 'Example Show (2020) copy', None)]
        counts = self.service.match_tmdb(self.tmdb)
        self.assertEqual(counts['split'], 1)
        self.assertEqual(self.store.summary()['tmdb']['split'], 1)
        self.assertEqual(len(self.service.overview()['splits']), 1)
        self.assertIsNotNone(second)

    def test_a_refused_pick_names_the_other_folder(self):
        sonarr, local = self.two_folders()
        self.service.pick(sonarr, 777, actor='admin1')
        with self.assertRaises(MediaTitlesError) as caught:
            self.service.pick(local, 777, actor='admin1')
        self.assertIn('“Example Anime” already has this TMDB entry', str(caught.exception))
        self.assertEqual(self.store.summary()['tmdb']['split'], 1)

    def test_it_clears_when_the_other_folder_gets_its_own_show(self):
        sonarr, local = self.two_folders()
        self.service.pick(local, 777, actor='admin1')
        self.service.pick(sonarr, 900, actor='admin1')
        self.assertEqual(self.service.overview()['splits'], [])
        self.assertEqual(self.store.summary()['tmdb']['split'], 0)

    def test_it_clears_when_the_files_are_moved_into_one_folder(self):
        sonarr, local = self.two_folders()
        self.service.pick(local, 777, actor='admin1')
        os.rmdir(os.path.join(self.roots['ANIME_DEST_PATH'], 'Example Anime'))
        self.service.scan_folders()
        self.assertEqual(self.service.overview()['splits'], [], 'one folder left: nothing to say')
        self.assertEqual(self.store.summary()['tmdb']['split'], 0)

    def test_moving_into_the_sonarr_folder_gives_sonarr_the_show_and_its_history(self):
        sonarr, local = self.two_folders()
        self.service.pick(local, 777, actor='admin1')
        with self.db.get_connection() as conn:
            conn.execute("INSERT INTO transfers (transfer_id, media_type, folder_name, source_path, "
                         "dest_path, operation_type, status, media_title_id) VALUES "
                         "('t7', 'anime', 'EXAMPLE ANIME (2020)', '/a', '/b', 'folder', 'completed', ?)",
                         (local,))
            conn.commit()
        self.service.match_tmdb(self.tmdb)
        self.assertEqual(self.store.summary()['tmdb']['split'], 1, 'said before the move')

        os.rmdir(os.path.join(self.roots['ANIME_DEST_PATH'], 'EXAMPLE ANIME (2020)'))
        self.service.scan_folders()
        self.service.match_tmdb(self.tmdb)

        self.assertEqual((self.row(sonarr)['tmdb_id'], self.row(sonarr)['local_folder']),
                         (777, 'Example Anime'))
        self.assertIsNone(self.row(local), 'the emptied folder is folded into Sonarr\'s title')
        with self.db.get_connection() as conn:
            moved = conn.execute("SELECT media_title_id FROM transfers WHERE transfer_id = 't7'").fetchone()[0]
        self.assertEqual(moved, sonarr, 'its history goes with it')
        self.assertEqual(self.service.overview()['splits'], [])
        self.assertEqual(self.store.summary()['tmdb']['split'], 0)


class PosterScanTests(_ScanBase):
    """Scan folders keeps the poster each TMDB answer carries, and looks up the rest once."""

    def film(self, tmdb_id, title):
        """A Radarr film with a folder here."""
        return self.store.upsert(SOURCE_RADARR, tmdb_id, title=title, media_type='movies',
                                 local_folder=f'{title} (2001)')

    def test_a_title_only_in_radarr_gets_no_poster_read(self):
        self.store.upsert(SOURCE_RADARR, 95, title='Not Here Film')
        here = self.film(96, 'Here Film')
        self.tmdb.posters = {(TMDB_MOVIE, 95): '/no.jpg', (TMDB_MOVIE, 96): '/here.jpg'}
        counts = self.service.fill_posters(self.tmdb)
        self.assertEqual((counts['total'], counts['found']), (1, 1))
        self.assertEqual([a[2] for a in self.tmdb.asked if a[0] == 'poster'], [96])
        self.assertEqual(self.row(here)['tmdb_poster'], '/here.jpg')

    def test_a_match_keeps_the_poster_tmdb_sent_with_it(self):
        self.folder('MOVIE_DEST_PATH', 'Example Film (2024)')
        self.folder('MOVIE_DEST_PATH', 'Bare Film (2023)')
        self.folder('ANIME_DEST_PATH', 'Example Anime (2019)')
        anime = self.store.upsert(SOURCE_SONARR, 900005, title='Example Anime', year=2019)
        self.service.scan_folders()
        self.tmdb.movies['Example Film'] = [_hit(11, 'Example Film', 2024, poster='/film.jpg')]
        self.tmdb.movies['Bare Film'] = [_hit(12, 'Bare Film', 2023)]
        self.tmdb.tvdb['900005'] = {'tmdb_id': 31, 'name': 'Example Anime', 'year': 2019,
                                    'poster_path': '/anime.jpg'}
        self.service.match_tmdb(self.tmdb)
        self.assertEqual(self.store.get_by_folder('Example Film (2024)', 'movies')['tmdb_poster'],
                         '/film.jpg')
        self.assertEqual(self.store.get_by_folder('Bare Film (2023)', 'movies')['tmdb_poster'], '',
                         'TMDB sent no poster: known to have none')
        self.assertEqual(self.row(anime)['tmdb_poster'], '/anime.jpg')
        counts = self.service.fill_posters(self.tmdb)
        self.assertEqual(counts['total'], 0, 'nothing left to look up')

    def test_a_pick_keeps_its_poster_and_the_list_shows_it(self):
        self.folder('MOVIE_DEST_PATH', 'Home Video (2001)')
        self.service.scan_folders()
        title_id = self.service.store.unmatched()[0]['id']
        picked = self.service.pick(title_id, 99, actor='admin1')['title']
        self.assertEqual(picked['tmdb']['poster'], '/picked-film.jpg')
        listed = self.service.list_titles()['titles'][0]
        self.assertEqual(listed['tmdb']['poster'], '/picked-film.jpg')
        self.service.search_again(title_id)
        self.assertIsNone(self.service.list_titles()['titles'][0]['tmdb'])

    def test_titles_matched_without_a_poster_get_one_read_each_once(self):
        show = self.store.upsert(SOURCE_SONARR, 900010, title='Example Show', tmdb_id=41,
                                 media_type='tvshows', local_folder='Example Show (2020)')
        film = self.film(42, 'Example Film')
        self.tmdb.posters = {(TMDB_TV, 41): '/show.jpg', (TMDB_MOVIE, 42): ''}
        counts = self.service.fill_posters(self.tmdb)
        self.assertEqual((counts['found'], counts['none'], counts['failed']), (1, 1, 0))
        self.assertEqual((self.row(show)['tmdb_poster'], self.row(film)['tmdb_poster']),
                         ('/show.jpg', ''))
        asked = len(self.tmdb.asked)
        self.assertEqual(self.service.fill_posters(self.tmdb)['total'], 0)
        self.assertEqual(len(self.tmdb.asked), asked, 'a looked-up poster is not asked again')

    def test_the_poster_pass_gives_up_when_tmdb_does_not_answer(self):
        for n in range(5):
            self.film(50 + n, f'Film {n}')
        self.tmdb.posters = {(TMDB_MOVIE, 54): '/last.jpg'}
        counts = self.service.fill_posters(self.tmdb)
        self.assertEqual((counts['failed'], counts['stopped']), (3, 'TMDB did not answer'))
        self.assertNotIn('again', counts, 'a pass that gave up has no second round')
        self.assertEqual(len(self.store.needs_poster()), 5, 'nothing is marked as having none')

    def test_one_answer_resets_the_unanswered_count(self):
        for n in range(5):
            self.film(60 + n, f'Film {n}')
        self.tmdb.posters = {(TMDB_MOVIE, 60 + n): f'/{n}.jpg' for n in range(5)}
        self.tmdb.flaky = {(TMDB_MOVIE, n) for n in (60, 61, 63, 64)}
        counts = self.service.fill_posters(self.tmdb)
        self.assertEqual((counts['found'], counts['failed'], counts['again']), (5, 0, 4))
        self.assertNotIn('stopped', counts)

    def test_missed_posters_get_a_second_round(self):
        for n in range(3):
            self.film(90 + n, f'Film {n}')
        self.tmdb.posters = {(TMDB_MOVIE, 90): '/a.jpg', (TMDB_MOVIE, 91): '/b.jpg'}
        self.tmdb.flaky = {(TMDB_MOVIE, 90)}
        told = []
        counts = self.service.fill_posters(self.tmdb, again=told.append)
        self.assertEqual((counts['found'], counts['failed'], counts['again']), (2, 1, 2))
        self.assertEqual(told, [2])
        asked = [a[2] for a in self.tmdb.asked if a[0] == 'poster']
        self.assertEqual(asked, [90, 91, 92, 90, 92], 'only the missed are asked again')
        self.assertEqual([r['tmdb_id'] for r in self.store.needs_poster()], [92],
                         'still missed: left for the next scan')

    def test_the_second_round_gives_up_too_and_counts_what_it_did_not_reach(self):
        for n in range(5):
            self.film(60 + n, f'Film {n}')
        self.tmdb.posters = {(TMDB_MOVIE, 62): '/c.jpg'}
        counts = self.service.fill_posters(self.tmdb)
        self.assertEqual((counts['found'], counts['failed'], counts['again']), (1, 4, 4))
        self.assertEqual(counts['stopped'], 'TMDB did not answer')
        self.assertEqual(len([a for a in self.tmdb.asked if a[0] == 'poster']), 5 + 3)

    def test_tmdb_asking_to_slow_down_stops_the_poster_pass(self):
        self.film(72, 'Film A')
        self.film(73, 'Film B')
        self.tmdb.posters = {(TMDB_MOVIE, 72): 'slow', (TMDB_MOVIE, 73): '/b.jpg'}
        counts = self.service.fill_posters(self.tmdb)
        self.assertEqual((counts['stopped'], counts['failed']), (tmdb_module.SLOW_DOWN, 1))
        self.assertEqual(len([a for a in self.tmdb.asked if a[0] == 'poster']), 1)

    def test_a_rejected_key_stops_the_poster_pass(self):
        self.film(70, 'Film A')
        self.film(71, 'Film B')
        self.tmdb.posters = {(TMDB_MOVIE, 70): 'reject', (TMDB_MOVIE, 71): 'reject'}
        counts = self.service.fill_posters(self.tmdb)
        self.assertEqual(counts['stopped'], 'TMDB rejected the key')
        self.assertEqual(len([a for a in self.tmdb.asked if a[0] == 'poster']), 1)

    def test_the_scan_runs_the_poster_pass_last(self):
        self.store.upsert(SOURCE_RADARR, 80, title='Example Film')
        self.tmdb.posters = {(TMDB_MOVIE, 80): '/film.jpg'}
        self.folder('MOVIE_DEST_PATH', 'Example Film (2024)')
        self.tmdb.flaky = {(TMDB_MOVIE, 80)}
        phases = []
        real_set = self.service._set
        self.service._set = lambda **kw: (phases.append(kw.get('phase')), real_set(**kw))
        self.service._run()
        status = self.service._status
        self.assertEqual(status['phase'], 'done')
        self.assertEqual(status['result']['posters']['found'], 1)
        self.assertEqual(status['result']['posters']['again'], 1)
        self.assertEqual([p for p in phases if p][-3:], ['posters', 'posters-again', 'done'])


class _TmdbClientCase(unittest.TestCase):
    """No pacing, no waits between tries, no cool-down left over from another test."""

    def setUp(self):
        tmdb_module.clear_cache()
        self.addCleanup(tmdb_module.clear_cache)
        for name, value in (('SPACING', 0), ('RETRY_WAITS', (0, 0))):
            patcher = mock.patch.object(tmdb_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        tmdb_module._cool_until[0] = 0.0
        self.addCleanup(lambda: tmdb_module._cool_until.__setitem__(0, 0.0))
        self.client = tmdb_module.TmdbClient('token-for-tests')


class TmdbPosterReadTests(_TmdbClientCase):
    """TmdbClient.poster: an answer with or without a poster, or none at all."""

    def read(self, result, kind='movie', tmdb_id=5):
        with mock.patch.object(tmdb_module.transport, 'send', return_value=result) as send:
            answer = self.client.poster(kind, tmdb_id)
        return answer, send

    def test_answers(self):
        found, send = self.read(TransportResult(ok=True, status_code=200,
                                                parsed={'poster_path': '/p.jpg'}))
        self.assertEqual(found, (True, '/p.jpg', ''))
        self.assertIn('/movie/5?', send.call_args[0][1])
        none, _ = self.read(TransportResult(ok=True, status_code=200, parsed={'poster_path': None}),
                            kind='tv', tmdb_id=6)
        self.assertEqual(none, (True, '', ''))
        gone, _ = self.read(TransportResult(ok=False, status_code=404), tmdb_id=7)
        self.assertEqual(gone, (True, '', ''), 'no such entry any more: no poster')

    def test_no_answer(self):
        down, _ = self.read(TransportResult(ok=False, error='Could not reach TMDB'), tmdb_id=8)
        self.assertEqual(down, (False, '', 'Could not reach TMDB'))
        rejected, _ = self.read(TransportResult(ok=False, status_code=401), tmdb_id=9)
        self.assertEqual(rejected, (False, '', 'TMDB rejected the key'))
        self.assertEqual(self.client.poster('person', 1)[0], False)


class TmdbRetryTests(_TmdbClientCase):
    """A read with no answer is tried again a moment later; TMDB's 429 pauses every read."""

    CUT = TransportResult(ok=False, error='Could not reach https://api.themoviedb.org/3/…')
    FOUND = TransportResult(ok=True, status_code=200, parsed={'poster_path': '/p.jpg'})

    def read(self, answers, tmdb_id=5):
        with mock.patch.object(tmdb_module.transport, 'send', side_effect=answers) as send:
            answer = self.client.poster('movie', tmdb_id)
        return answer, send

    def test_a_cut_connection_is_tried_again(self):
        answer, send = self.read([self.CUT, self.FOUND])
        self.assertEqual(answer, (True, '/p.jpg', ''))
        self.assertEqual(send.call_count, 2)
        self.assertEqual(send.call_args.kwargs['max_retries'], 0,
                         'the client waits between tries; the transport does not retry at once')

    def test_three_tries_at_most(self):
        answer, send = self.read([self.CUT] * 5)
        self.assertEqual(answer[0], False)
        self.assertEqual(send.call_count, tmdb_module.ATTEMPTS)
        self.assertEqual(tmdb_module.ATTEMPTS, 3)

    def test_the_tries_wait_two_then_five_seconds(self):
        with mock.patch.object(tmdb_module, 'RETRY_WAITS', (2.0, 5.0)), \
                mock.patch.object(tmdb_module.time, 'sleep') as sleep:
            self.read([self.CUT] * 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [2.0, 5.0])

    def test_a_server_error_is_tried_again(self):
        answer, send = self.read([TransportResult(ok=False, status_code=502), self.FOUND])
        self.assertEqual((answer[0], send.call_count), (True, 2))

    def test_a_missing_entry_or_refused_key_is_not_tried_again(self):
        for status in (404, 401, 400):
            tmdb_module.clear_cache()
            _, send = self.read([TransportResult(ok=False, status_code=status), self.FOUND],
                                tmdb_id=status)
            self.assertEqual(send.call_count, 1, status)

    def test_a_429_pauses_for_its_retry_after_then_tries_again(self):
        busy = TransportResult(ok=False, status_code=429, retry_after=4.0)
        with mock.patch.object(tmdb_module.time, 'sleep') as sleep:
            answer, send = self.read([busy, self.FOUND])
        self.assertEqual((answer[0], send.call_count), (True, 2))
        waits = [c.args[0] for c in sleep.call_args_list]
        self.assertTrue(any(w > 3.5 for w in waits), waits)

    def test_a_long_429_answers_slow_down_and_holds_every_read(self):
        busy = TransportResult(ok=False, status_code=429, retry_after=120.0)
        answer, send = self.read([busy, self.FOUND])
        self.assertEqual(answer, (False, '', tmdb_module.SLOW_DOWN))
        self.assertEqual(send.call_count, 1, 'not asked again inside the wait')
        later, send = self.read([self.FOUND], tmdb_id=6)
        self.assertEqual((later[2], send.call_count), (tmdb_module.SLOW_DOWN, 0),
                         'another read inside the wait does not reach TMDB')
        self.assertEqual(self.client.search_movies('Example Film')[2], tmdb_module.SLOW_DOWN)

    def test_a_429_with_no_retry_after_pauses_ten_seconds(self):
        busy = TransportResult(ok=False, status_code=429)
        with mock.patch.object(tmdb_module.time, 'sleep') as sleep:
            self.read([busy, self.FOUND])
        self.assertIn(True, [abs(c.args[0] - tmdb_module.COOL_DOWN) < 0.5
                             for c in sleep.call_args_list])


if __name__ == '__main__':
    unittest.main()
