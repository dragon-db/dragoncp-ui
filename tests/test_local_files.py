#!/usr/bin/env python3
"""The file manager: rename, move, copy, merge, new folder and delete on the media server."""

import errno
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models.database import DatabaseManager  # noqa: E402
from models.local_files import DONE, INTERRUPTED, RUNNING, LocalFilesStore  # noqa: E402
from services.local_files import LocalFiles, Refused, disk  # noqa: E402
from services.local_files.paths import BadPath, clean_name, split  # noqa: E402
from tests.test_backup_engine import Stack  # noqa: E402


class FakeConfig:
    def __init__(self, paths):
        self.paths = paths

    def get(self, key, default=None):
        return self.paths.get(key, default)

    def get_destination_paths(self):
        return [v for k, v in self.paths.items() if k.endswith('_DEST_PATH') and v]


class FakeQueue:
    """The queue's folder locks: which folders a sync or a hold has."""

    def __init__(self):
        self.active = {}
        self.held = []
        self.released = []

    def check_duplicate_destination(self, path, own):
        for taken, who in self.active.items():
            if who != own and (path == taken or path.startswith(taken + os.sep)
                               or taken.startswith(path + os.sep)):
                return True, who
        return False, None

    def hold_folder(self, hold_id, path):
        busy, who = self.check_duplicate_destination(path, hold_id)
        if busy:
            return False, who
        self.active[path] = hold_id
        self.held.append(path)
        return True, None

    def unregister_transfer(self, hold_id, path=None):
        self.active.pop(path, None)
        self.released.append(path)


class FakeTitles:
    """The title table: which folder each known title lives in."""

    def __init__(self):
        self.rows = {}
        self.forgotten = []

    def know(self, title_id, library, folder, source='sonarr'):
        self.rows[title_id] = {'id': title_id, 'media_type': library, 'local_folder': folder,
                               'source': source}

    def get_by_folder(self, folder, library=None):
        for row in self.rows.values():
            if row['local_folder'] == folder and row['media_type'] == library:
                return dict(row)
        return None

    def set_folder(self, title_id, library, folder):
        self.rows[title_id].update(media_type=library, local_folder=folder)
        return True

    def forget_folder(self, title_id):
        self.forgotten.append(title_id)
        self.rows[title_id]['local_folder'] = None


class FakeHistory:
    def __init__(self):
        self.renamed_files = []
        self.removed_files = []
        self.arrived_files = []

    def renamed(self, old, new, **kwargs):
        self.renamed_files.append((old, new))

    def removed(self, path, **kwargs):
        self.removed_files.append(path)

    def arrived(self, path, **kwargs):
        self.arrived_files.append(path)


class FakeSnapshots:
    """What Explore last saw on the remote server, as it saves it."""

    def __init__(self):
        self.saved = {}

    def saw(self, library, *titles, hours_ago=1, ok=True):
        from datetime import datetime, timedelta
        self.saved[library] = {
            'payload': {'series': [{'name': title, 'status': 'SYNCED',
                                    'counts': {'remote_total': 1}} for title in titles]},
            'remote_ok': ok,
            'checked_at': (datetime.now() - timedelta(hours=hours_ago)).isoformat()}

    def get_snapshot(self, library, scope):
        return self.saved.get(library) if scope == 'library' else None


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = os.path.realpath(self.tmp.name)
        self.tv = os.path.join(base, 'tv')
        self.anime = os.path.join(base, 'anime')
        self.movies = os.path.join(base, 'movies')
        for folder in (self.tv, self.anime, self.movies):
            os.mkdir(folder)
        self.outside = os.path.join(base, 'outside')
        os.mkdir(self.outside)
        self.backup = os.path.join(base, 'backup')
        os.mkdir(self.backup)
        self.config = FakeConfig({'TVSHOW_DEST_PATH': self.tv, 'ANIME_DEST_PATH': self.anime,
                                  'MOVIE_DEST_PATH': self.movies, 'BACKUP_PATH': self.backup})
        self.db = DatabaseManager(os.path.join(base, 'files.db'))
        self.queue = FakeQueue()
        # The real Backup Engine over a real folder and a real index: the point
        # of a delete is that the file can be found there afterwards. It reads
        # test mode from the environment.
        env = mock.patch.dict(os.environ, {'TEST_MODE': '0'})
        env.start()
        self.addCleanup(env.stop)
        holder = mock.Mock()
        holder.queue_manager = self.queue
        self.stack = Stack(base, libraries=self.config, coordinator=holder, db=self.db)
        self.backups = self.stack.engine
        self.captures = self.stack.captures
        self.snapshots = FakeSnapshots()
        self.store = LocalFilesStore(self.db)
        self.titles = FakeTitles()
        self.history = FakeHistory()
        patcher = mock.patch('services.media_files.recorder', return_value=self.history)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.recorded = []
        for name in ('record', 'record_failure'):
            patcher = mock.patch(f'services.local_files.service.{name}',
                                 side_effect=lambda *a, **k: self.recorded.append((a, k)))
            patcher.start()
            self.addCleanup(patcher.stop)

    def service(self, rehearse=False, backups=True):
        coordinator = mock.Mock()
        coordinator.queue_manager = self.queue
        return LocalFiles(
            self.config, self.store, coordinator=coordinator, media_titles=self.titles,
            backups=self.backups if backups else None, snapshots=self.snapshots,
            test_mode=rehearse, clock=lambda: '2026-12-17T06:00:00Z')

    def kept(self):
        """Every kept file now in the Backups folder, by name (not Backups' own notes)."""
        return sorted(name for _, _, names in os.walk(self.backup) for name in names
                      if not name.startswith('.dragoncp-'))

    def put(self, root, rel, text='x'):
        full = os.path.join(root, *rel.split('/'))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, 'w', encoding='utf-8') as handle:
            handle.write(text)
        return full

    def there(self, root, rel):
        return os.path.lexists(os.path.join(root, *rel.split('/')))

    def run_it(self, service, typed=None, seen=None, **body):
        plan = service.review(body)['plan']
        job = service.start(body, plan['seen'] if seen is None else seen,
                            plan['confirm']['typed'] if typed is None else typed)
        service.wait(10)
        return self.store.get_job(job['job_id'])


class PathTests(unittest.TestCase):
    def test_a_path_is_folder_names_and_never_a_way_out(self):
        self.assertEqual(split(''), [])
        self.assertEqual(split('Example Show/Season 01'), ['Example Show', 'Season 01'])
        # A title ending in dots is a name like any other.
        self.assertEqual(split('A.B.C.../Season 01'), ['A.B.C...', 'Season 01'])
        for bad in ('..', 'a/../b', 'a//b', './a', 'a/./b', 'a\x00b', 7, ['a']):
            with self.assertRaises(BadPath, msg=repr(bad)):
                split(bad)

    def test_a_typed_name_must_be_one_plain_name(self):
        self.assertEqual(clean_name('Season 01'), 'Season 01')
        self.assertEqual(clean_name('Alpha - Bravo, Charlie of the Delta...'),
                         'Alpha - Bravo, Charlie of the Delta...')
        for bad in ('', '   ', ' lead', 'trail ', 'a/b', 'a\\b', 'a\nb', '.hidden', '..',
                    'x' * 256, None, 5):
            with self.assertRaises(BadPath, msg=repr(bad)):
                clean_name(bad)


class ListTests(Base):
    def test_a_video_comes_with_every_episode_it_holds(self):
        """The Local list reads the names with the app's one reader; the screen does not."""
        from services.explore.identity import parse_episode_keys
        season = 'Example Show/Season 01'
        names = {
            'Example Show - S01E01-E03 - Range.mkv': ['S01E01', 'S01E02', 'S01E03'],
            'Example Show - S01E04 - 12 Examples.mkv': ['S01E04'],
            'Example Show - S01E05-7 Examples.mkv': None,
            'Example Show - S01E06 - E10 Things.mkv': None,
            'Example Show - Behind the Scenes.mkv': [],
        }
        for name in names:
            self.put(self.tv, f"{season}/{name}")
        self.put(self.tv, f"{season}/Example Show - S01E04 - 12 Examples.en.srt")
        self.put(self.movies, 'Example Film (2020)/Example Film (2020).mkv')
        rows = {e['name']: e for e in self.service().listing('tvshows', season)['entries']}
        for name, expected in names.items():
            read = [str(key) for key in parse_episode_keys(name, 1)]
            self.assertEqual(rows[name]['episodes'], read, name)
            if expected is not None:
                self.assertEqual(rows[name]['episodes'], expected, name)
        self.assertNotIn('episodes', rows['Example Show - S01E04 - 12 Examples.en.srt'])
        film = self.service().listing('movies', 'Example Film (2020)')['entries'][0]
        self.assertNotIn('episodes', film)

    def test_a_folder_lists_what_is_in_it_folders_first(self):
        self.put(self.tv, 'Example Show/Season 01/Example Show - S01E01 - Pilot.mkv', 'abcd')
        self.put(self.tv, 'Example Show/poster.jpg')
        got = self.service().listing('tvshows', 'Example Show')
        self.assertEqual([e['name'] for e in got['entries']], ['Season 01', 'poster.jpg'])
        self.assertEqual(got['entries'][0]['kind'], 'folder')
        self.assertEqual(got['entries'][0]['items'], 1)
        self.assertEqual(got['crumbs'], [{'name': 'Example Show', 'path': 'Example Show'}])
        inner = self.service().listing('tvshows', 'Example Show/Season 01')['entries'][0]
        self.assertTrue(inner['video'])
        self.assertEqual(inner['size'], 4)
        self.assertTrue(inner['modified'].endswith('Z'))

    def test_a_title_a_sync_is_using_is_marked(self):
        os.mkdir(os.path.join(self.tv, 'Example Show'))
        os.mkdir(os.path.join(self.tv, 'Other Show'))
        self.queue.active[os.path.join(self.tv, 'Example Show', 'Season 01')] = 't1'
        rows = {e['name']: e['busy'] for e in self.service().listing('tvshows')['entries']}
        self.assertEqual(rows, {'Example Show': True, 'Other Show': False})

    def test_nothing_outside_the_libraries_can_be_listed(self):
        service = self.service()
        for path in ('..', '../outside', 'a/../../outside'):
            with self.assertRaises(Refused):
                service.listing('tvshows', path)
        with self.assertRaises(Refused):
            service.listing('elsewhere', '')
        # A link out of the library is shown as a link and never entered.
        os.symlink(self.outside, os.path.join(self.tv, 'way out'))
        self.assertEqual(service.listing('tvshows')['entries'][0]['kind'], 'link')
        with self.assertRaises(Refused):
            service.listing('tvshows', 'way out')
        with self.assertRaises(Refused):
            service.listing('tvshows', 'way out/deeper')


class FactsTests(Base):
    """What the Local view says beside a title: on the remote server, nested files."""

    def test_on_the_remote_server_comes_from_the_saved_comparison(self):
        for title in ('Example Show', 'Other Show'):
            os.mkdir(os.path.join(self.tv, title))
        self.snapshots.saw('tvshows', 'Example Show')
        got = self.service().facts('tvshows')
        self.assertEqual(got['remote'], {'known': True, 'fresh': True, 'when': mock.ANY})
        self.assertIs(got['titles']['Example Show']['remote'], True)
        self.assertIs(got['titles']['Other Show']['remote'], False)

    def test_an_old_comparison_cannot_say_a_title_is_not_there(self):
        for title in ('Example Show', 'Other Show'):
            os.mkdir(os.path.join(self.tv, title))
        self.snapshots.saw('tvshows', 'Example Show', hours_ago=48)
        got = self.service().facts('tvshows')
        self.assertFalse(got['remote']['fresh'])
        self.assertIs(got['titles']['Example Show']['remote'], True)
        self.assertIsNone(got['titles']['Other Show']['remote'])

    def test_no_comparison_or_a_failed_one_is_not_known(self):
        os.mkdir(os.path.join(self.tv, 'Example Show'))
        got = self.service().facts('tvshows')
        self.assertEqual(got['remote'], {'known': False, 'fresh': False, 'when': None})
        self.assertIsNone(got['titles']['Example Show']['remote'])
        self.snapshots.saw('tvshows', 'Example Show', ok=False)
        self.assertIsNone(self.service().facts('tvshows')['titles']['Example Show']['remote'])

    def test_nested_files_are_counted_from_the_disk_by_season(self):
        name = 'Example Show - S01E01 - Pilot.mkv'
        self.put(self.tv, f'Example Show/Season 01/{name}/{name}')
        self.put(self.tv, 'Example Show/Season 01/Example Show - S01E02 - Second.mkv')
        self.put(self.tv, 'Other Show/Season 01/Other Show - S01E01 - Pilot.mkv')
        got = self.service().facts('tvshows')['titles']
        self.assertEqual(got['Example Show']['nested'], 1)
        self.assertEqual(got['Example Show']['seasons'], {'Season 01': 1})
        self.assertEqual(got['Other Show'], {'remote': None, 'nested': 0, 'seasons': {},
                                             'tba': 0, 'tba_seasons': {}})

    def test_episodes_still_named_tba_are_counted_from_the_disk(self):
        self.put(self.tv, 'Example Show/Season 01/Example Show - S01E01 - TBA [WEBDL-1080p].mkv')
        self.put(self.tv, 'Example Show/Season 01/Example Show - S01E02 - Second.mkv')
        self.put(self.tv, 'Example Show/Season 02/Example Show - S02E01 - TBA [WEBDL-1080p].mkv')
        got = self.service().facts('tvshows')
        self.assertTrue(got['read_at'].endswith('Z'))
        self.assertEqual(got['titles']['Example Show']['tba'], 2)
        self.assertEqual(got['titles']['Example Show']['tba_seasons'],
                         {'Season 01': 1, 'Season 02': 1})

    def test_only_title_folders_are_listed_and_links_are_left_out(self):
        os.mkdir(os.path.join(self.tv, 'Example Show'))
        self.put(self.tv, 'loose file.txt')
        os.symlink(self.outside, os.path.join(self.tv, 'way out'))
        self.assertEqual(list(self.service().facts('tvshows')['titles']), ['Example Show'])
        with self.assertRaises(Refused):
            self.service().facts('elsewhere')


class RenameTests(Base):
    def test_a_video_takes_its_companion_files_with_it(self):
        self.put(self.tv, 'Example Show/Season 01/Example Show - S01E01 - TBA.mkv')
        self.put(self.tv, 'Example Show/Season 01/Example Show - S01E01 - TBA.en.srt')
        self.put(self.tv, 'Example Show/Season 01/Example Show - S01E01 - TBA-thumb.jpg')
        self.put(self.tv, 'Example Show/Season 01/Example Show - S01E02 - Two.mkv')
        job = self.run_it(self.service(), action='rename', library='tvshows',
                          item='Example Show/Season 01/Example Show - S01E01 - TBA.mkv',
                          new_name='Example Show - S01E01 - Pilot.mkv')
        self.assertEqual(job['status'], DONE)
        self.assertEqual(job['steps'][0]['status'], 'done')
        season = os.path.join(self.tv, 'Example Show', 'Season 01')
        self.assertEqual(sorted(os.listdir(season)), [
            'Example Show - S01E01 - Pilot-thumb.jpg', 'Example Show - S01E01 - Pilot.en.srt',
            'Example Show - S01E01 - Pilot.mkv', 'Example Show - S01E02 - Two.mkv'])
        self.assertEqual(self.history.renamed_files, [(
            os.path.join(season, 'Example Show - S01E01 - TBA.mkv'),
            os.path.join(season, 'Example Show - S01E01 - Pilot.mkv'))])

    def test_a_name_that_is_taken_blocks_the_rename(self):
        self.put(self.tv, 'Example Show/Season 1/a.mkv')
        self.put(self.tv, 'Example Show/Season 01/b.mkv')
        service = self.service()
        body = dict(action='rename', library='tvshows', item='Example Show/Season 1',
                    new_name='Season 01')
        plan = service.review(body)['plan']
        self.assertEqual(plan['steps'][0]['state'], 'blocked')
        self.assertIn('already in this folder', plan['steps'][0]['why'])
        with self.assertRaises(Refused):
            service.start(body, plan['seen'])
        self.assertTrue(self.there(self.tv, 'Example Show/Season 1/a.mkv'))

    def test_a_video_keeps_its_ending(self):
        self.put(self.movies, 'Example Film (2020)/Example Film (2020).mkv')
        plan = self.service().review(dict(
            action='rename', library='movies',
            item='Example Film (2020)/Example Film (2020).mkv',
            new_name='Example Film (2020).mp4'))['plan']
        self.assertEqual(plan['steps'][0]['state'], 'blocked')

    def test_a_renamed_title_keeps_its_place_in_the_title_table(self):
        self.put(self.tv, 'Example.Show/Season 01/a.mkv')
        self.titles.know(7, 'tvshows', 'Example.Show')
        service = self.service()
        body = dict(action='rename', library='tvshows', item='Example.Show',
                    new_name='Example Show')
        plan = service.review(body)['plan']
        self.assertIn('title_followed', [w['kind'] for w in plan['warnings']])
        job = self.run_it(service, **body)
        self.assertEqual(job['steps'][0]['status'], 'done')
        self.assertEqual(self.titles.rows[7]['local_folder'], 'Example Show')
        self.assertEqual(self.history.renamed_files, [(
            os.path.join(self.tv, 'Example.Show', 'Season 01', 'a.mkv'),
            os.path.join(self.tv, 'Example Show', 'Season 01', 'a.mkv'))])

    def test_a_title_dragoncp_does_not_know_gets_a_warning(self):
        self.put(self.tv, 'Example.Show/Season 01/a.mkv')
        plan = self.service().review(dict(action='rename', library='tvshows',
                                          item='Example.Show', new_name='Example Show'))['plan']
        self.assertIn('title_unknown', [w['kind'] for w in plan['warnings']])

    def test_a_title_a_sync_is_using_is_left_alone(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        self.queue.active[os.path.join(self.tv, 'Example Show', 'Season 02')] = 't1'
        plan = self.service().review(dict(action='rename', library='tvshows',
                                          item='Example Show/Season 01',
                                          new_name='Season 1'))['plan']
        self.assertEqual(plan['steps'][0]['state'], 'blocked')
        self.assertIn('sync', plan['steps'][0]['why'])

    def test_a_waiting_sync_with_no_folder_yet_blocks_by_title_name(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        with self.db.get_connection() as conn:
            conn.execute(
                "INSERT INTO sync_run (run_id, kind, media_type, folder_name, state, "
                "created_at, updated_at) VALUES ('r1', 'webhook', 'tvshows', 'example show', "
                "'waiting', 'x', 'x')")
            conn.commit()
        plan = self.service().review(dict(action='rename', library='tvshows',
                                          item='Example Show', new_name='Example'))['plan']
        self.assertEqual(plan['steps'][0]['state'], 'blocked')

    def test_the_folder_is_held_against_syncs_while_it_changes(self):
        self.put(self.tv, 'Example Show/Season 1/a.mkv')
        self.run_it(self.service(), action='rename', library='tvshows',
                    item='Example Show/Season 1', new_name='Season 01')
        title = os.path.join(self.tv, 'Example Show')
        self.assertEqual(self.queue.held, [title])
        self.assertEqual(self.queue.released, [title])
        self.assertEqual(self.queue.active, {})


class NewFolderTests(Base):
    def test_a_new_folder_is_made_where_it_was_asked(self):
        os.mkdir(os.path.join(self.tv, 'Example Show'))
        job = self.run_it(self.service(), action='mkdir', library='tvshows',
                          path='Example Show', new_name='Season 02')
        self.assertEqual(job['message'], 'Folder made.')
        self.assertTrue(os.path.isdir(os.path.join(self.tv, 'Example Show', 'Season 02')))

    def test_a_name_that_is_taken_is_refused(self):
        os.makedirs(os.path.join(self.tv, 'Example Show', 'Season 02'))
        plan = self.service().review(dict(action='mkdir', library='tvshows',
                                          path='Example Show', new_name='Season 02'))['plan']
        self.assertEqual(plan['steps'][0]['state'], 'blocked')


class MoveTests(Base):
    def test_files_move_into_another_folder(self):
        self.put(self.tv, 'Example Show/a.mkv')
        self.put(self.tv, 'Example Show/b.mkv')
        os.mkdir(os.path.join(self.tv, 'Example Show', 'Season 01'))
        job = self.run_it(self.service(), action='move', library='tvshows',
                          items=['Example Show/a.mkv', 'Example Show/b.mkv'],
                          to_library='tvshows', to_path='Example Show/Season 01')
        self.assertEqual([s['status'] for s in job['steps']], ['done', 'done'])
        self.assertEqual(sorted(os.listdir(os.path.join(self.tv, 'Example Show', 'Season 01'))),
                         ['a.mkv', 'b.mkv'])
        self.assertEqual(len(self.history.renamed_files), 2)

    def test_a_title_can_move_to_another_library(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        self.titles.know(3, 'tvshows', 'Example Show')
        job = self.run_it(self.service(), action='move', library='tvshows',
                          items=['Example Show'], to_library='anime', to_path='')
        self.assertEqual(job['steps'][0]['status'], 'done')
        self.assertTrue(self.there(self.anime, 'Example Show/Season 01/a.mkv'))
        self.assertFalse(self.there(self.tv, 'Example Show'))
        self.assertEqual(self.titles.rows[3], {'id': 3, 'media_type': 'anime',
                                               'local_folder': 'Example Show',
                                               'source': 'sonarr'})

    def test_nothing_is_written_over(self):
        self.put(self.tv, 'Example Show/a.mkv', 'new')
        self.put(self.tv, 'Example Show/Season 01/a.mkv', 'old')
        service = self.service()
        body = dict(action='move', library='tvshows', items=['Example Show/a.mkv'],
                    to_library='tvshows', to_path='Example Show/Season 01')
        plan = service.review(body)['plan']
        self.assertEqual(plan['steps'][0]['state'], 'blocked')
        self.assertIn('Merge', plan['steps'][0]['why'])
        with open(os.path.join(self.tv, 'Example Show', 'Season 01', 'a.mkv')) as handle:
            self.assertEqual(handle.read(), 'old')

    def test_a_file_that_appears_after_the_review_is_not_written_over(self):
        self.put(self.tv, 'Example Show/a.mkv', 'new')
        os.mkdir(os.path.join(self.tv, 'Example Show', 'Season 01'))
        service = self.service()
        body = dict(action='move', library='tvshows', items=['Example Show/a.mkv'],
                    to_library='tvshows', to_path='Example Show/Season 01')
        plan = service.review(body)['plan']
        with mock.patch('services.local_files.service.threading.Thread') as thread:
            job = service.start(body, plan['seen'])
        late = self.put(self.tv, 'Example Show/Season 01/a.mkv', 'arrived first')
        service._run(*thread.call_args.kwargs['args'])
        saved = self.store.get_job(job['job_id'])
        self.assertEqual(saved['steps'][0]['status'], 'failed')
        self.assertIn('Nothing was written over', saved['steps'][0]['message'])
        with open(late) as handle:
            self.assertEqual(handle.read(), 'arrived first')
        self.assertTrue(self.there(self.tv, 'Example Show/a.mkv'))

    def test_a_folder_cannot_go_into_itself_or_where_it_already_is(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        service = self.service()
        inside = service.review(dict(action='move', library='tvshows', items=['Example Show'],
                                     to_library='tvshows',
                                     to_path='Example Show/Season 01'))['plan']
        self.assertEqual(inside['steps'][0]['state'], 'blocked')
        same = service.review(dict(action='move', library='tvshows',
                                   items=['Example Show/Season 01'], to_library='tvshows',
                                   to_path='Example Show'))['plan']
        self.assertIn('already in that folder', same['steps'][0]['why'])

    def test_the_library_folder_and_links_are_never_moved(self):
        os.symlink(self.outside, os.path.join(self.tv, 'way out'))
        os.mkdir(os.path.join(self.tv, 'Example Show'))
        plan = self.service().review(dict(action='move', library='tvshows',
                                          items=['', 'way out'], to_library='tvshows',
                                          to_path='Example Show'))['plan']
        self.assertEqual([s['state'] for s in plan['steps']], ['blocked', 'blocked'])
        with self.assertRaises(Refused):
            self.service().review(dict(action='move', library='tvshows',
                                       items=['../outside'], to_library='tvshows',
                                       to_path=''))
        into_link = self.service().review(dict(
            action='move', library='tvshows', items=['Example Show'],
            to_library='tvshows', to_path='way out'))['plan']
        self.assertIn('is a link', into_link['stop'])
        with self.assertRaises(Refused):
            self.service().review(dict(action='move', library='tvshows',
                                       items=['Example Show'], to_library='tvshows',
                                       to_path='way out/deeper'))

    def test_a_run_is_refused_when_the_disk_is_not_as_reviewed(self):
        self.put(self.tv, 'Example Show/a.mkv')
        os.mkdir(os.path.join(self.tv, 'Example Show', 'Season 01'))
        service = self.service()
        body = dict(action='move', library='tvshows', items=['Example Show/a.mkv'],
                    to_library='tvshows', to_path='Example Show/Season 01')
        seen = service.review(body)['plan']['seen']
        self.put(self.tv, 'Example Show/a.mkv', 'now it is bigger')
        with self.assertRaises(Refused) as caught:
            service.start(body, seen)
        self.assertEqual(caught.exception.code, 'REVIEW_CHANGED')
        with self.assertRaises(Refused):
            service.start(body, None)


class AcrossDisksTests(Base):
    """A move to another disk: copy, check the copy, then remove the original."""

    def across(self):
        real = disk.rename_noreplace

        def rename(src, dst):
            if not os.path.basename(src).endswith('.dragoncp-move'):
                raise OSError(errno.EXDEV, 'Invalid cross-device link', src)
            real(src, dst)
        return mock.patch('services.local_files.disk.rename_noreplace', side_effect=rename)

    def test_a_folder_is_copied_checked_and_only_then_removed(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv', 'aaaa')
        self.put(self.tv, 'Example Show/Season 01/a.en.srt', 'subs')
        with self.across():
            job = self.run_it(self.service(), action='move', library='tvshows',
                              items=['Example Show'], to_library='anime', to_path='')
        self.assertEqual(job['steps'][0]['status'], 'done')
        self.assertFalse(self.there(self.tv, 'Example Show'))
        with open(os.path.join(self.anime, 'Example Show', 'Season 01', 'a.mkv')) as handle:
            self.assertEqual(handle.read(), 'aaaa')
        self.assertEqual(os.listdir(self.anime), ['Example Show'])

    def test_a_copy_that_does_not_match_leaves_the_original(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv', 'aaaa')
        real_open = open

        class Wrapper:
            def __init__(self, handle):
                self.handle = handle

            def write(self, block):
                return self.handle.write(block[:-1] + b'!')

            def __getattr__(self, name):
                return getattr(self.handle, name)

            def __enter__(self):
                self.handle.__enter__()
                return self

            def __exit__(self, *exc):
                return self.handle.__exit__(*exc)

        def opened(path, mode='r', *args, **kwargs):
            handle = real_open(path, mode, *args, **kwargs)
            return Wrapper(handle) if mode == 'xb' else handle

        with self.across(), mock.patch('services.local_files.disk.open', opened, create=True):
            job = self.run_it(self.service(), action='move', library='tvshows',
                              items=['Example Show'], to_library='anime', to_path='')
        self.assertEqual(job['steps'][0]['status'], 'failed')
        self.assertTrue(self.there(self.tv, 'Example Show/Season 01/a.mkv'))
        self.assertEqual(os.listdir(self.anime), [])

    def test_stop_ends_a_copy_and_leaves_the_original(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv', 'aaaa')
        service = self.service()
        body = dict(action='move', library='tvshows', items=['Example Show'],
                    to_library='anime', to_path='')
        plan = service.review(body)['plan']
        with mock.patch('services.local_files.service.threading.Thread') as thread:
            job = service.start(body, plan['seen'])
        service.stop(job['job_id'])
        # Stop pressed before the step began: it is never started.
        with self.across():
            service._run(*thread.call_args.kwargs['args'])
        saved = self.store.get_job(job['job_id'])
        self.assertEqual(saved['steps'][0]['status'], 'skipped')
        self.assertTrue(self.there(self.tv, 'Example Show/Season 01/a.mkv'))
        self.assertEqual(os.listdir(self.anime), [])

    def test_stop_in_the_middle_of_a_file_clears_the_half_made_copy(self):
        source = self.put(self.tv, 'Example Show/a.mkv', 'aaaa')
        target = os.path.join(self.anime, 'a.mkv')
        with self.assertRaises(disk.Stopped):
            disk.copy_across(source, target, lambda count: None, lambda: True)
        self.assertTrue(os.path.exists(source))
        self.assertEqual(os.listdir(self.anime), [])


class CopyTests(Base):
    """A copy: the original stays, the copy is checked, nothing is written over."""

    def test_a_file_is_copied_and_the_original_stays(self):
        src = self.put(self.tv, 'Example Show/Season 01/a.mkv', 'aaaa')
        os.mkdir(os.path.join(self.tv, 'Example Show', 'Season 02'))
        job = self.run_it(self.service(), action='copy', library='tvshows',
                          items=['Example Show/Season 01/a.mkv'],
                          to_library='tvshows', to_path='Example Show/Season 02')
        self.assertEqual(job['status'], DONE)
        self.assertEqual(job['steps'][0]['status'], 'done')
        copy = os.path.join(self.tv, 'Example Show', 'Season 02', 'a.mkv')
        with open(copy) as handle:
            self.assertEqual(handle.read(), 'aaaa')
        self.assertTrue(os.path.exists(src))
        self.assertEqual(self.history.arrived_files, [copy])
        self.assertEqual(self.history.renamed_files, [])
        self.assertEqual(self.history.removed_files, [])

    def test_a_title_is_copied_to_another_library_whole(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv', 'aaaa')
        self.put(self.tv, 'Example Show/Season 01/a.en.srt', 'subs')
        os.mkdir(os.path.join(self.tv, 'Example Show', 'Extras'))
        self.titles.know(7, 'tvshows', 'Example Show')
        plan = self.service().review({
            'action': 'copy', 'library': 'tvshows', 'items': ['Example Show'],
            'to_library': 'anime', 'to_path': ''})['plan']
        self.assertEqual([w['kind'] for w in plan['warnings']], ['copy_takes_space'])
        job = self.run_it(self.service(), action='copy', library='tvshows',
                          items=['Example Show'], to_library='anime', to_path='')
        self.assertEqual(job['steps'][0]['status'], 'done')
        for rel in ('Season 01/a.mkv', 'Season 01/a.en.srt', 'Extras'):
            self.assertTrue(self.there(self.tv, f'Example Show/{rel}'))
            self.assertTrue(self.there(self.anime, f'Example Show/{rel}'))
        # The title DragonCP knows is still the original.
        self.assertEqual(self.titles.rows[7]['media_type'], 'tvshows')
        self.assertEqual(self.titles.rows[7]['local_folder'], 'Example Show')
        self.assertEqual(os.listdir(self.anime), ['Example Show'])

    def test_nothing_is_written_over(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv', 'new')
        kept = self.put(self.tv, 'Example Show/Season 02/a.mkv', 'old')
        plan = self.service().review({
            'action': 'copy', 'library': 'tvshows',
            'items': ['Example Show/Season 01/a.mkv'],
            'to_library': 'tvshows', 'to_path': 'Example Show/Season 02'})['plan']
        self.assertEqual(plan['steps'][0]['state'], 'blocked')
        self.assertIn('Nothing is written over', plan['steps'][0]['why'])
        self.assertEqual(plan['totals']['ready'], 0)
        with open(kept) as handle:
            self.assertEqual(handle.read(), 'old')

    def test_a_file_that_appears_after_the_review_is_not_written_over(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv', 'new')
        os.mkdir(os.path.join(self.tv, 'Example Show', 'Season 02'))
        service = self.service()
        body = {'action': 'copy', 'library': 'tvshows',
                'items': ['Example Show/Season 01/a.mkv'],
                'to_library': 'tvshows', 'to_path': 'Example Show/Season 02'}
        plan = service.review(body)['plan']
        late = self.put(self.tv, 'Example Show/Season 02/a.mkv', 'late')
        with self.assertRaises(Refused):
            service.start(body, plan['seen'], '')
        with open(late) as handle:
            self.assertEqual(handle.read(), 'late')

    def test_a_copy_cannot_go_into_itself_or_next_to_itself(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        service = self.service()
        inside = service.review({
            'action': 'copy', 'library': 'tvshows', 'items': ['Example Show'],
            'to_library': 'tvshows', 'to_path': 'Example Show/Season 01'})['plan']
        self.assertIn('into itself', inside['steps'][0]['why'])
        beside = service.review({
            'action': 'copy', 'library': 'tvshows', 'items': ['Example Show/Season 01'],
            'to_library': 'tvshows', 'to_path': 'Example Show'})['plan']
        self.assertEqual(beside['steps'][0]['state'], 'blocked')

    def test_a_folder_with_a_link_in_it_is_not_copied(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        os.symlink(self.outside, os.path.join(self.tv, 'Example Show', 'way out'))
        plan = self.service().review({
            'action': 'copy', 'library': 'tvshows', 'items': ['Example Show'],
            'to_library': 'anime', 'to_path': ''})['plan']
        self.assertEqual(plan['steps'][0]['state'], 'blocked')
        self.assertIn('links', plan['steps'][0]['why'])

    def test_a_disk_without_room_blocks_the_copy(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv', 'aaaa')
        usage = mock.Mock(free=1, total=10, used=9)
        with mock.patch('services.local_files.service.shutil.disk_usage', return_value=usage):
            plan = self.service().review({
                'action': 'copy', 'library': 'tvshows', 'items': ['Example Show'],
                'to_library': 'anime', 'to_path': ''})['plan']
        self.assertEqual(plan['steps'][0]['state'], 'blocked')
        self.assertIn('Not enough room', plan['steps'][0]['why'])

    def test_a_title_a_sync_is_using_is_not_copied_from_or_into(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        os.mkdir(os.path.join(self.anime, 'Other Show'))
        for busy in (os.path.join(self.tv, 'Example Show'),
                     os.path.join(self.anime, 'Other Show')):
            self.queue.active = {busy: 'sync-1'}
            plan = self.service().review({
                'action': 'copy', 'library': 'tvshows',
                'items': ['Example Show/Season 01'],
                'to_library': 'anime', 'to_path': 'Other Show'})['plan']
            self.assertEqual(plan['steps'][0]['state'], 'blocked', busy)

    def test_a_copy_that_does_not_match_is_cleared_away(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv', 'aaaa')
        real_open = open

        class Wrapper:
            def __init__(self, handle):
                self.handle = handle

            def write(self, block):
                return self.handle.write(block[:-1] + b'!')

            def __getattr__(self, name):
                return getattr(self.handle, name)

            def __enter__(self):
                self.handle.__enter__()
                return self

            def __exit__(self, *exc):
                return self.handle.__exit__(*exc)

        def opened(path, mode='r', *args, **kwargs):
            handle = real_open(path, mode, *args, **kwargs)
            return Wrapper(handle) if mode == 'xb' else handle

        with mock.patch('services.local_files.disk.open', opened, create=True):
            job = self.run_it(self.service(), action='copy', library='tvshows',
                              items=['Example Show'], to_library='anime', to_path='')
        self.assertEqual(job['steps'][0]['status'], 'failed')
        self.assertEqual(os.listdir(self.anime), [])
        self.assertTrue(self.there(self.tv, 'Example Show/Season 01/a.mkv'))
        self.assertEqual(self.history.arrived_files, [])

    def test_test_mode_copies_nothing(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        job = self.run_it(self.service(rehearse=True), action='copy', library='tvshows',
                          items=['Example Show'], to_library='anime', to_path='')
        self.assertTrue(job['rehearsal'])
        self.assertEqual(os.listdir(self.anime), [])


class IndexTests(Base):
    """The media index after each change: the real file table and title table."""

    def setUp(self):
        super().setUp()
        from actor import admin_actor
        from models.media_title import MediaTitleStore
        from services.media_files.service import MediaFilesService
        self.titles = MediaTitleStore(self.db)
        self.index = MediaFilesService(
            self.db, FakeConfig({'TVSHOW_DEST_PATH': self.tv, 'ANIME_DEST_PATH': self.anime,
                                 'MOVIE_DEST_PATH': self.movies}), test_mode=lambda: False)
        patcher = mock.patch('services.media_files.recorder', return_value=self.index)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.admin = admin_actor('admin', 1)

    def video(self, root, rel, text='video'):
        """A video on the disk that the index already knows."""
        full = self.put(root, rel, text)
        self.assertIsNotNone(self.index.arrived(full, actor=self.admin))
        return full

    def row(self, library, rel):
        return self.index.store.get_by_path(library, rel)

    def live(self, library):
        with self.db.get_connection() as conn:
            return sorted(r[0] for r in conn.execute(
                "SELECT rel_path FROM media_file WHERE media_type = ? AND state != 'removed'",
                (library,)))

    def title_rows(self):
        with self.db.get_connection() as conn:
            return sorted((r['media_type'], r['local_folder'], r['source']) for r in conn.execute(
                'SELECT media_type, local_folder, source FROM media_title '
                'WHERE local_folder IS NOT NULL'))

    def assert_index_matches_disk(self):
        """What an index check would report: nothing."""
        listed = self.index._list_libraries()
        for library in ('movies', 'tvshows', 'anime'):
            found = self.index._findings(library, listed.get(library, {}))
            self.assertEqual({kind: found[kind] for kind in found if found[kind]}, {}, library)

    def test_a_renamed_file_keeps_its_row_and_history(self):
        self.video(self.tv, 'Example Show/Season 01/Example Show - S01E01 - TBA.mkv')
        before = self.row('tvshows', 'Example Show/Season 01/Example Show - S01E01 - TBA.mkv')
        self.run_it(self.service(), action='rename', library='tvshows',
                    item='Example Show/Season 01/Example Show - S01E01 - TBA.mkv',
                    new_name='Example Show - S01E01 - One.mkv')
        after = self.row('tvshows', 'Example Show/Season 01/Example Show - S01E01 - One.mkv')
        self.assertEqual(after['id'], before['id'])
        self.assertEqual(before['placeholder'], 1)
        self.assertEqual(after['placeholder'], 0)
        self.assertEqual([e['kind'] for e in self.index.store.events(after['id'])][0], 'renamed')
        self.assert_index_matches_disk()

    def test_a_renamed_season_folder_takes_its_rows_with_it(self):
        self.video(self.tv, 'Example Show/Season 1/a.mkv')
        self.video(self.tv, 'Example Show/Season 1/b.mkv')
        self.run_it(self.service(), action='rename', library='tvshows',
                    item='Example Show/Season 1', new_name='Season 01')
        self.assertEqual(self.live('tvshows'),
                         ['Example Show/Season 01/a.mkv', 'Example Show/Season 01/b.mkv'])
        self.assert_index_matches_disk()

    def test_a_renamed_title_keeps_its_sonarr_row_and_its_files(self):
        title_id = self.titles.upsert('sonarr', 101, title='Example Show', media_type='tvshows',
                                      local_folder='Example Show')
        self.video(self.tv, 'Example Show/Season 01/a.mkv')
        self.run_it(self.service(), action='rename', library='tvshows',
                    item='Example Show', new_name='Example Show (2020)')
        self.assertEqual(self.title_rows(), [('tvshows', 'Example Show (2020)', 'sonarr')])
        self.assertEqual(self.row('tvshows', 'Example Show (2020)/Season 01/a.mkv')['media_title_id'],
                         title_id)
        self.assert_index_matches_disk()

    def test_a_renamed_title_nobody_lists_is_still_one_title(self):
        self.video(self.tv, 'Example Show/Season 01/a.mkv')
        self.assertEqual(self.title_rows(), [('tvshows', 'Example Show', 'local')])
        title_id = self.row('tvshows', 'Example Show/Season 01/a.mkv')['media_title_id']
        self.run_it(self.service(), action='rename', library='tvshows',
                    item='Example Show', new_name='Example Show (2020)')
        self.assertEqual(self.title_rows(), [('tvshows', 'Example Show (2020)', 'local')])
        self.assertEqual(self.row('tvshows', 'Example Show (2020)/Season 01/a.mkv')['media_title_id'],
                         title_id)
        self.assert_index_matches_disk()

    def test_a_title_moved_to_another_library_keeps_its_rows(self):
        title_id = self.titles.upsert('sonarr', 101, title='Example Show', media_type='tvshows',
                                      local_folder='Example Show')
        self.video(self.tv, 'Example Show/Season 01/a.mkv')
        before = self.row('tvshows', 'Example Show/Season 01/a.mkv')
        self.run_it(self.service(), action='move', library='tvshows', items=['Example Show'],
                    to_library='anime', to_path='')
        after = self.row('anime', 'Example Show/Season 01/a.mkv')
        self.assertIsNotNone(after)
        self.assertEqual(after['id'], before['id'], 'the same row, so the history is one')
        self.assertEqual(after['media_title_id'], title_id)
        self.assertEqual(self.live('tvshows'), [])
        self.assertEqual(self.title_rows(), [('anime', 'Example Show', 'sonarr')])
        self.assert_index_matches_disk()

    def test_a_file_moved_to_another_title_belongs_to_that_title(self):
        self.video(self.tv, 'Example Show/Season 01/a.mkv')
        self.video(self.tv, 'Other Show/Season 01/b.mkv')
        other = self.row('tvshows', 'Other Show/Season 01/b.mkv')['media_title_id']
        self.run_it(self.service(), action='move', library='tvshows',
                    items=['Example Show/Season 01/a.mkv'],
                    to_library='tvshows', to_path='Other Show/Season 01')
        self.assertEqual(self.row('tvshows', 'Other Show/Season 01/a.mkv')['media_title_id'], other)
        self.assert_index_matches_disk()

    def test_merged_folders_leave_one_set_of_rows_and_one_title(self):
        self.video(self.tv, 'Example Show/Season 01/a.mkv')
        self.video(self.tv, 'Example.Show/Season 01/b.mkv')
        self.run_it(self.service(), action='merge', library='tvshows', items=['Example.Show'],
                    to_library='tvshows', to_path='Example Show')
        self.assertEqual(self.live('tvshows'),
                         ['Example Show/Season 01/a.mkv', 'Example Show/Season 01/b.mkv'])
        self.assertEqual(self.title_rows(), [('tvshows', 'Example Show', 'local')])
        self.assert_index_matches_disk()

    def test_a_copy_gets_rows_of_its_own(self):
        self.video(self.tv, 'Example Show/Season 01/a.mkv')
        before = self.row('tvshows', 'Example Show/Season 01/a.mkv')
        self.run_it(self.service(), action='copy', library='tvshows', items=['Example Show'],
                    to_library='anime', to_path='')
        copy = self.row('anime', 'Example Show/Season 01/a.mkv')
        self.assertIsNotNone(copy)
        self.assertNotEqual(copy['id'], before['id'])
        self.assertEqual(self.row('tvshows', 'Example Show/Season 01/a.mkv')['state'], 'arrived')
        self.assertEqual(self.title_rows(), [('anime', 'Example Show', 'local'),
                                             ('tvshows', 'Example Show', 'local')])
        self.assert_index_matches_disk()

    def last_event(self, row):
        with self.db.get_connection() as conn:
            return dict(conn.execute(
                'SELECT kind, summary, backup_capture_id FROM media_file_event '
                'WHERE media_file_id = ? ORDER BY id DESC LIMIT 1', (row['id'],)).fetchone())

    def test_a_delete_marks_the_file_removed_and_points_at_its_backup(self):
        rel = 'Example Show/Season 01/Example Show - S01E01 - One.mkv'
        self.video(self.tv, rel)
        self.video(self.tv, 'Other Show/Season 01/b.mkv')
        self.run_it(self.service(), action='delete', library='tvshows', items=['Example Show'])
        row = self.row('tvshows', rel)
        self.assertEqual(row['state'], 'removed')
        capture, = self.captures.recent()
        self.assertEqual(self.last_event(row), {
            'kind': 'removed', 'summary': 'Deleted in Explore, kept in Backups',
            'backup_capture_id': capture['capture_id']})
        self.assertEqual(self.live('tvshows'), ['Other Show/Season 01/b.mkv'])
        self.assertEqual(self.title_rows(), [('tvshows', 'Other Show', 'local')])
        self.assert_index_matches_disk()

    def test_a_delete_for_good_marks_the_file_removed(self):
        self.video(self.tv, 'Example Show/Season 01/a.mkv')
        self.run_it(self.service(), action='delete', library='tvshows', items=['Example Show'],
                    for_good=True)
        row = self.row('tvshows', 'Example Show/Season 01/a.mkv')
        self.assertEqual(row['state'], 'removed')
        self.assertIsNone(self.last_event(row)['backup_capture_id'])
        self.assertEqual(self.title_rows(), [])
        self.assert_index_matches_disk()

    def test_a_deleted_title_sonarr_lists_keeps_its_identity_without_a_folder(self):
        self.video(self.tv, 'Example Show/Season 01/a.mkv')
        title_id = self.titles.upsert('sonarr', 41, media_type='tvshows', title='Example Show')
        self.titles.set_folder(title_id, 'tvshows', 'Example Show')
        self.run_it(self.service(), action='delete', library='tvshows', items=['Example Show'])
        self.assertEqual(self.title_rows(), [])
        with self.db.get_connection() as conn:
            kept = conn.execute('SELECT source, local_folder FROM media_title WHERE id = ?',
                                (title_id,)).fetchone()
        self.assertEqual(tuple(kept), ('sonarr', None))
        self.assert_index_matches_disk()

    def test_a_title_moved_down_inside_another_is_no_longer_a_title(self):
        self.video(self.tv, 'Example Specials/a.mkv')
        self.video(self.tv, 'Example Show/Season 01/b.mkv')
        self.run_it(self.service(), action='move', library='tvshows',
                    items=['Example Specials'], to_library='tvshows', to_path='Example Show')
        moved = self.row('tvshows', 'Example Show/Example Specials/a.mkv')
        self.assertEqual(moved['media_title_id'],
                         self.row('tvshows', 'Example Show/Season 01/b.mkv')['media_title_id'])
        self.assertEqual(self.title_rows(), [('tvshows', 'Example Show', 'local')])
        self.assert_index_matches_disk()


class MergeTests(Base):
    def test_two_halves_of_a_season_become_one_folder(self):
        self.put(self.tv, 'Example Show/Season 1/Example Show - S01E01 - One.mkv')
        self.put(self.tv, 'Example Show/Season 1/extras/clip.mkv')
        self.put(self.tv, 'Example Show/Season 01/Example Show - S01E02 - Two.mkv')
        job = self.run_it(self.service(), action='merge', library='tvshows',
                          items=['Example Show/Season 1'], to_library='tvshows',
                          to_path='Example Show/Season 01')
        step = job['steps'][0]
        self.assertEqual(step['status'], 'done')
        self.assertTrue(step['removed_folder'])
        self.assertFalse(self.there(self.tv, 'Example Show/Season 1'))
        season = os.path.join(self.tv, 'Example Show', 'Season 01')
        self.assertEqual(sorted(os.listdir(season)), [
            'Example Show - S01E01 - One.mkv', 'Example Show - S01E02 - Two.mkv', 'extras'])
        self.assertEqual(len(self.history.renamed_files), 2)

    def test_a_file_with_a_name_already_taken_stays_and_is_never_written_over(self):
        self.put(self.tv, 'Example Show/Season 1/a.mkv', 'from the split folder')
        self.put(self.tv, 'Example Show/Season 1/b.mkv')
        self.put(self.tv, 'Example Show/Season 01/a.mkv', 'already here')
        service = self.service()
        body = dict(action='merge', library='tvshows', items=['Example Show/Season 1'],
                    to_library='tvshows', to_path='Example Show/Season 01')
        plan = service.review(body)['plan']
        self.assertEqual(plan['steps'][0]['stay_count'], 1)
        self.assertEqual(plan['steps'][0]['stays'], [{'path': 'a.mkv', 'same_size': False}])
        self.assertIn('merge_stays', [w['kind'] for w in plan['warnings']])
        job = self.run_it(service, **body)
        self.assertEqual(job['steps'][0]['status'], 'done')
        self.assertFalse(job['steps'][0]['removed_folder'])
        with open(os.path.join(self.tv, 'Example Show', 'Season 01', 'a.mkv')) as handle:
            self.assertEqual(handle.read(), 'already here')
        self.assertEqual(os.listdir(os.path.join(self.tv, 'Example Show', 'Season 1')),
                         ['a.mkv'])

    def test_two_title_folders_merge_and_the_title_follows(self):
        self.put(self.tv, 'Example.Show/Season 01/a.mkv')
        self.put(self.tv, 'Example Show/Season 02/b.mkv')
        self.titles.know(5, 'tvshows', 'Example.Show')
        job = self.run_it(self.service(), action='merge', library='tvshows',
                          items=['Example.Show'], to_library='tvshows', to_path='Example Show')
        self.assertEqual(job['steps'][0]['status'], 'done')
        self.assertEqual(sorted(os.listdir(os.path.join(self.tv, 'Example Show'))),
                         ['Season 01', 'Season 02'])
        self.assertEqual(self.titles.rows[5]['local_folder'], 'Example Show')

    def test_a_folder_cannot_merge_into_itself_or_into_its_own_inside(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        service = self.service()
        for items, target in ((['Example Show/Season 01'], 'Example Show/Season 01'),
                              (['Example Show'], 'Example Show/Season 01'),
                              (['Example Show/Season 01/a.mkv'], 'Example Show')):
            plan = service.review(dict(action='merge', library='tvshows', items=items,
                                       to_library='tvshows', to_path=target))['plan']
            self.assertEqual(plan['steps'][0]['state'], 'blocked', (items, target))
        with self.assertRaises(Refused):
            service.review(dict(action='merge', library='tvshows',
                                items=['Example Show'], to_library='tvshows', to_path=''))

    def test_a_folder_nested_in_its_double_is_flattened(self):
        self.put(self.tv, 'Example Show/Season 01/Season 01/a.mkv')
        job = self.run_it(self.service(), action='merge', library='tvshows',
                          items=['Example Show/Season 01/Season 01'], to_library='tvshows',
                          to_path='Example Show/Season 01')
        self.assertEqual(job['steps'][0]['status'], 'done')
        self.assertEqual(os.listdir(os.path.join(self.tv, 'Example Show', 'Season 01')),
                         ['a.mkv'])


class DeleteTests(Base):
    EPISODE = 'Example Show/Season 01/Example Show - S01E01 - One'

    def body(self, *items, **more):
        return dict(action='delete', library='tvshows', items=list(items), **more)

    def test_a_delete_goes_to_backups_and_asks_for_the_password_only(self):
        self.put(self.tv, self.EPISODE + '.mkv')
        self.put(self.tv, self.EPISODE + '.en.srt')
        self.put(self.tv, 'Example Show/poster.jpg')
        plan = self.service().review(self.body('Example Show'))['plan']
        self.assertEqual(plan['confirm'], {'typed': None, 'password': True})
        self.assertFalse(plan['for_good'])
        self.assertEqual(plan['backups'], {'ready': True, 'why': '', 'keep': 2})
        step, = plan['steps']
        self.assertEqual((step['mode'], step['state']), ('backup', 'ready'))
        self.assertEqual(step['kept'], {'restorable': 2, 'aside': 1, 'links': 0})
        kinds = {w['kind']: w['level'] for w in plan['warnings']}
        self.assertEqual(kinds['to_backups'], 'note')
        self.assertEqual(kinds['backups_aside'], 'note')
        self.assertEqual(kinds['backups_keep'], 'note')
        # A review looks; it changes nothing.
        self.assertEqual(os.listdir(self.backup), [])

    def test_a_title_is_moved_to_backups_and_recorded(self):
        self.put(self.tv, self.EPISODE + '.mkv', 'abcd')
        self.put(self.tv, self.EPISODE + '.en.srt', 'ab')
        self.put(self.tv, 'Example Show/poster.jpg', 'p')
        self.put(self.tv, 'Other Show/Season 01/b.mkv')
        self.titles.know(9, 'tvshows', 'Example Show')
        job = self.run_it(self.service(), **self.body('Example Show'))
        step, = job['steps']
        self.assertEqual(step['status'], 'done')
        self.assertEqual(step['message'], '3 files kept in Backups.')
        self.assertEqual(step['kept'], {'restorable': 2, 'aside': 1})
        self.assertEqual(job['message'], 'Deleted 1 item: 3 files, 7 B, kept in Backups.')
        self.assertFalse(self.there(self.tv, 'Example Show'))
        self.assertTrue(self.there(self.tv, 'Other Show/Season 01/b.mkv'))
        self.assertEqual(self.kept(), ['Example Show - S01E01 - One.en.srt',
                                       'Example Show - S01E01 - One.mkv', 'poster.jpg'])
        self.assertFalse(os.path.exists(os.path.join(self.backup, '.staging',
                                                     f"{job['job_id']}-fmremove")))
        self.assertEqual(self.history.removed_files,
                         [os.path.join(self.tv, *self.EPISODE.split('/')) + '.mkv'])
        self.assertEqual(self.titles.forgotten, [9])
        (args, kwargs), = self.recorded
        self.assertEqual(args[0], 'files.delete')
        self.assertIn('kept in Backups', args[1])

    def test_what_was_kept_is_listed_in_backups_as_an_admin_delete(self):
        self.put(self.tv, self.EPISODE + '.mkv', 'abcd')
        self.run_it(self.service(), **self.body(self.EPISODE + '.mkv'))
        capture, = self.captures.recent()
        self.assertEqual(capture['reason'], 'file_manager_delete')
        self.assertEqual(capture['kind'], 'slot')
        self.assertEqual(capture['title'], 'Example Show')
        # The reason is in the folder name, so it survives a rebuilt index.
        self.backups.rebuild_index()
        self.assertEqual(self.captures.recent()[0]['reason'], 'file_manager_delete')
        # And Backups can plan putting it back where it was.
        plan = self.backups.plan_restore(capture['capture_id'])
        self.assertIsNone(plan['blocked'])
        self.assertEqual(plan['target_dir'], os.path.join(self.tv, 'Example Show', 'Season 01'))
        self.assertEqual([op['target'] for op in plan['operations']],
                         [os.path.join(self.tv, *self.EPISODE.split('/')) + '.mkv'])

    def test_several_steps_of_one_run_are_each_kept(self):
        self.put(self.tv, self.EPISODE + '.mkv')
        self.put(self.tv, 'Other Show/Season 01/Other Show - S01E01 - One.mkv')
        service = self.service()
        body = self.body(self.EPISODE + '.mkv', 'Example Show', 'Other Show')
        plan = service.review(body)['plan']
        self.assertEqual([s['label'] for s in plan['steps']], ['Example Show', 'Other Show'])
        job = self.run_it(service, **body)
        self.assertEqual([s['status'] for s in job['steps']], ['done', 'done'])
        self.assertEqual(os.listdir(self.tv), [])
        self.assertEqual(sorted(c['title'] for c in self.captures.recent()),
                         ['Example Show', 'Other Show'])

    def test_no_older_backup_is_cleared_to_make_room(self):
        for number in range(3):
            self.put(self.tv, self.EPISODE + '.mkv', f'version {number}')
            self.run_it(self.service(), **self.body(self.EPISODE + '.mkv'))
        # The rule keeps the newest 2 of one episode. A delete here never applies it.
        self.assertEqual(len(self.captures.recent()), 3)
        self.assertEqual(len(self.kept()), 3)

    def test_with_no_backups_folder_the_default_delete_is_blocked(self):
        self.put(self.tv, self.EPISODE + '.mkv')
        for service in (self.service(backups=False), self.unset()):
            plan = service.review(self.body('Example Show'))['plan']
            self.assertEqual(plan['backups']['ready'], False)
            self.assertEqual(plan['steps'][0]['state'], 'blocked')
            self.assertIn('Delete for good', plan['steps'][0]['why'])
            with self.assertRaises(Refused):
                service.start(self.body('Example Show'), plan['seen'])
            # Deleting for good is still there to choose.
            good = service.review(self.body('Example Show', for_good=True))['plan']
            self.assertEqual(good['steps'][0]['state'], 'ready')
        self.assertTrue(self.there(self.tv, self.EPISODE + '.mkv'))

    def unset(self):
        self.config.paths['BACKUP_PATH'] = ''
        self.addCleanup(self.config.paths.__setitem__, 'BACKUP_PATH', self.backup)
        return self.service()

    def test_a_file_that_cannot_be_kept_stays_where_it_was(self):
        one = 'Example Show - S01E01 - One.mkv'
        two = 'Example Show - S01E02 - Two.mkv'
        self.put(self.tv, f'Example Show/Season 01/{one}', 'one')
        self.put(self.tv, f'Example Show/Season 01/{two}', 'two')
        from services.backups import files as file_facts
        real = file_facts.move_file

        def move(src, dst, *args, **kwargs):
            if src.endswith(two):
                raise OSError(errno.EIO, 'Input/output error')
            return real(src, dst, *args, **kwargs)

        with mock.patch('services.backup_engine.intake.file_facts.move_file', side_effect=move):
            job = self.run_it(self.service(), **self.body('Example Show'))
        # Each file goes straight into its own kept version, so the one that
        # moved is restorable and the one that could not is still in the library.
        self.assertEqual(os.listdir(os.path.join(self.tv, 'Example Show', 'Season 01')), [two])
        self.assertEqual(self.kept(), [one])
        self.assertEqual(self.history.removed_files,
                         [os.path.join(self.tv, 'Example Show', 'Season 01', one)])
        # And the step is not reported as a finished delete.
        self.assertEqual(job['steps'][0]['status'], 'failed')
        self.assertIn('1 file kept in Backups, 1 file could not be kept there and is '
                      'still where it was', job['steps'][0]['message'])
        self.assertEqual(job['message'], '1 step stopped on an error and may be partly done.')
        version, = self.captures.recent()
        self.assertEqual(version['reason'], 'file_manager_delete')
        self.assertEqual(self.stack.store.get(job['steps'][0]['backup_run_id'])['state'],
                         'partial')

    def test_a_file_someone_is_watching_is_not_deleted(self):
        path = self.put(self.tv, self.EPISODE + '.mkv')
        self.stack.guard.watched.add(os.path.normpath(path))
        job = self.run_it(self.service(), **self.body('Example Show'))
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(self.kept(), [])
        self.assertEqual(self.history.removed_files, [])
        self.assertEqual(job['steps'][0]['status'], 'failed')
        self.assertIn('someone', job['steps'][0]['message'])
        self.assertIn('watch', job['steps'][0]['message'])

    def test_a_link_is_removed_not_followed_and_not_kept(self):
        keep = self.put(self.outside, 'keep.mkv')
        self.put(self.tv, 'Example Show/a.mkv')
        os.symlink(self.outside, os.path.join(self.tv, 'Example Show', 'way out'))
        os.symlink(keep, os.path.join(self.tv, 'Example Show', 'linked.mkv'))
        service = self.service()
        plan = service.review(self.body('Example Show'))['plan']
        self.assertEqual(plan['steps'][0]['kept']['links'], 2)
        job = self.run_it(service, **self.body('Example Show'))
        self.assertEqual(job['steps'][0]['status'], 'done')
        self.assertFalse(self.there(self.tv, 'Example Show'))
        self.assertTrue(os.path.exists(keep))
        self.assertEqual(self.kept(), ['a.mkv'])

    def test_an_empty_folder_or_a_half_made_copy_is_just_removed(self):
        os.makedirs(os.path.join(self.tv, 'Example Show', 'Season 02'))
        self.put(self.tv, 'Example Show/.b.mkv.dragoncp-move', 'half')
        service = self.service()
        body = self.body('Example Show/Season 02', 'Example Show/.b.mkv.dragoncp-move')
        plan = service.review(body)['plan']
        self.assertEqual([s['mode'] for s in plan['steps']], ['delete', 'delete'])
        self.assertEqual(plan['warnings'], [])
        job = self.run_it(service, **body)
        self.assertEqual([s['status'] for s in job['steps']], ['done', 'done'])
        self.assertEqual(os.listdir(os.path.join(self.tv, 'Example Show')), [])
        self.assertEqual(self.kept(), [])

    def test_backups_on_another_disk_needs_the_room_there(self):
        self.put(self.tv, self.EPISODE + '.mkv', 'x' * 100)
        real = disk.device

        def device(path):
            return 999 if path.startswith(self.backup) else real(path)

        usage = mock.Mock(free=10)
        service = self.service()
        with mock.patch('services.local_files.disk.device', side_effect=device), \
                mock.patch('services.local_files.service.shutil.disk_usage',
                           return_value=usage):
            plan = service.review(self.body('Example Show'))['plan']
            self.assertEqual(plan['steps'][0]['state'], 'blocked')
            self.assertIn('Not enough room on the Backups disk', plan['steps'][0]['why'])
            usage.free = 10_000
            plan = service.review(self.body('Example Show'))['plan']
        self.assertEqual(plan['steps'][0]['state'], 'ready')
        self.assertTrue(plan['steps'][0]['across'])
        self.assertIn('across_disks', [w['kind'] for w in plan['warnings']])

    def test_for_good_needs_the_name_typed(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        service = self.service()
        body = self.body('Example Show', for_good=True)
        plan = service.review(body)['plan']
        self.assertTrue(plan['for_good'])
        self.assertEqual(plan['confirm'], {'typed': 'Example Show', 'password': True})
        self.assertEqual(plan['steps'][0]['mode'], 'delete')
        self.assertEqual(plan['warnings'][0]['kind'], 'delete_for_good')
        self.assertEqual(plan['warnings'][0]['level'], 'warn')
        for typed in (None, '', 'Example'):
            with self.assertRaises(Refused) as caught:
                service.start(body, plan['seen'], typed)
            self.assertEqual(caught.exception.code, 'CONFIRM_NEEDED')
        self.assertTrue(self.there(self.tv, 'Example Show/Season 01/a.mkv'))

    def test_for_good_removes_it_and_keeps_nothing(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv', 'abcd')
        self.put(self.tv, 'Example Show/Season 01/a.en.srt', 'ab')
        self.titles.know(9, 'tvshows', 'Example Show')
        job = self.run_it(self.service(), **self.body('Example Show', for_good=True))
        self.assertEqual(job['steps'][0]['status'], 'done')
        self.assertEqual(job['message'], 'Deleted 1 item: 2 files, 6 B freed.')
        self.assertFalse(self.there(self.tv, 'Example Show'))
        self.assertEqual(self.kept(), [])
        self.assertEqual(self.history.removed_files,
                         [os.path.join(self.tv, 'Example Show', 'Season 01', 'a.mkv')])
        self.assertEqual(self.titles.forgotten, [9])
        self.assertIn('for good', self.recorded[0][0][1])

    def test_for_good_only_counts_when_it_is_exactly_true(self):
        self.put(self.tv, self.EPISODE + '.mkv')
        service = self.service()
        for value in ('true', 1, 'yes', None, False):
            plan = service.review(self.body('Example Show', for_good=value))['plan']
            self.assertFalse(plan['for_good'], value)
            self.assertEqual(plan['steps'][0]['mode'], 'backup', value)

    def test_a_review_of_one_kind_cannot_run_the_other(self):
        self.put(self.tv, self.EPISODE + '.mkv')
        service = self.service()
        kept = service.review(self.body('Example Show'))['plan']
        with self.assertRaises(Refused) as caught:
            service.start(self.body('Example Show', for_good=True), kept['seen'], 'Example Show')
        self.assertEqual(caught.exception.code, 'REVIEW_CHANGED')
        self.assertTrue(self.there(self.tv, self.EPISODE + '.mkv'))

    def test_several_for_good_need_the_count_typed(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        self.put(self.tv, 'Other Show/Season 01/b.mkv')
        plan = self.service().review(
            self.body('Example Show', 'Other Show', for_good=True))['plan']
        self.assertEqual(plan['confirm']['typed'], 'delete 2 items')

    def test_the_library_folder_and_a_busy_title_are_never_deleted(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        self.queue.active[os.path.join(self.tv, 'Example Show')] = 't1'
        service = self.service()
        for more in ({}, {'for_good': True}):
            plan = service.review(self.body('Example Show', **more))['plan']
            self.assertEqual(plan['steps'][0]['state'], 'blocked')
            self.assertIsNone(plan['confirm']['typed'])
            with self.assertRaises(Refused):
                service.start(self.body('Example Show', **more), plan['seen'], 'Example Show')
            root = service.review(self.body('', **more))['plan']
            self.assertEqual(root['steps'][0]['state'], 'blocked')
        self.assertTrue(self.there(self.tv, 'Example Show/Season 01/a.mkv'))
        self.assertEqual(self.kept(), [])

    def test_a_sync_that_starts_after_the_review_stops_the_step(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        service = self.service()
        plan = service.review(self.body('Example Show'))['plan']
        with mock.patch('services.local_files.service.threading.Thread') as thread:
            job = service.start(self.body('Example Show'), plan['seen'])
        self.queue.active[os.path.join(self.tv, 'Example Show', 'Season 01')] = 't9'
        service._run(*thread.call_args.kwargs['args'])
        saved = self.store.get_job(job['job_id'])
        self.assertEqual(saved['steps'][0]['status'], 'skipped')
        self.assertEqual(saved['message'], 'Nothing was changed.')
        self.assertTrue(self.there(self.tv, 'Example Show/Season 01/a.mkv'))
        self.assertEqual(self.kept(), [])


class WarningTests(Base):
    """What the review says a later sync does with the change."""

    def kinds(self, **body):
        plan = self.service().review(body)['plan']
        for warning in plan['warnings']:
            self.assertIn(warning['level'], ('warn', 'note'), warning)
            self.assertTrue(warning['title'] and warning['text'], warning)
        return {w['kind']: w for w in plan['warnings']}

    def test_a_delete_of_something_still_on_the_remote_server_says_it_comes_back(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        self.snapshots.saw('tvshows', 'Example Show')
        found = self.kinds(action='delete', library='tvshows', items=['Example Show'])
        self.assertEqual(found['sync_brings_back']['level'], 'warn')
        self.assertIn('is on the remote server (last looked 1 h ago)',
                      found['sync_brings_back']['text'])

    def test_nothing_is_said_when_a_recent_look_did_not_find_it_there(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        self.snapshots.saw('tvshows', 'Other Show')
        found = self.kinds(action='delete', library='tvshows', items=['Example Show'])
        self.assertNotIn('sync_brings_back', found)

    def test_an_old_or_failed_or_missing_look_is_not_trusted_to_mean_gone(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        body = dict(action='delete', library='tvshows', items=['Example Show'])
        self.assertIn('may still be on the remote server',
                      self.kinds(**body)['sync_brings_back']['text'])
        self.snapshots.saw('tvshows', 'Other Show', hours_ago=48)
        self.assertIn('may still be', self.kinds(**body)['sync_brings_back']['text'])
        self.snapshots.saw('tvshows', 'Other Show', ok=False)
        self.assertIn('may still be', self.kinds(**body)['sync_brings_back']['text'])

    def test_a_renamed_title_sonarr_lists_is_followed_but_explore_is_not(self):
        self.put(self.tv, 'A.B.C./Season 01/a.mkv')
        self.titles.know(7, 'tvshows', 'A.B.C.')
        found = self.kinds(action='rename', library='tvshows', item='A.B.C.', new_name='A B C')
        self.assertEqual(found['title_followed']['level'], 'note')
        self.assertIn('Sonarr', found['title_followed']['text'])
        self.assertEqual(found['remote_name']['level'], 'warn')
        self.assertIn('old_name_kept', found)
        self.assertNotIn('title_unknown', found)

    def test_a_title_no_service_lists_is_found_by_name_only(self):
        self.put(self.tv, 'A.B.C./Season 01/a.mkv')
        for know in (False, True):
            if know:
                self.titles.know(7, 'tvshows', 'A.B.C.', source='local')
            found = self.kinds(action='rename', library='tvshows', item='A.B.C.',
                               new_name='A B C')
            self.assertEqual(found['title_unknown']['level'], 'warn')
            self.assertNotIn('title_followed', found)

    def test_a_title_moved_to_another_library_is_made_again_by_its_service(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        self.titles.know(7, 'tvshows', 'Example Show')
        found = self.kinds(action='move', library='tvshows', items=['Example Show'],
                           to_library='anime', to_path='')
        self.assertEqual(found['library_changed']['level'], 'warn')
        self.assertEqual(found['library_changed']['title'], 'Sonarr still files it under TV Shows')
        self.assertIn('change it in Sonarr first', found['library_changed']['text'])
        self.assertIn('remote_name', found)
        self.assertNotIn('title_followed', found)

    def test_a_renamed_season_and_a_renamed_episode_each_say_their_own_thing(self):
        self.put(self.tv, 'Example Show/Season 1/Example Show - S01E01 - TBA.mkv')
        self.put(self.tv, 'Example Show/Season 1/notes.txt')
        season = self.kinds(action='rename', library='tvshows', item='Example Show/Season 1',
                            new_name='Season 01')
        self.assertEqual(list(season), ['season_renamed'])
        episode = self.kinds(action='rename', library='tvshows',
                             item='Example Show/Season 1/Example Show - S01E01 - TBA.mkv',
                             new_name='Example Show - S01E01 - One.mkv')
        self.assertEqual(list(episode), ['sync_copies_again'])
        self.assertEqual(episode['sync_copies_again']['level'], 'warn')
        other = self.kinds(action='rename', library='tvshows',
                           item='Example Show/Season 1/notes.txt', new_name='read me.txt')
        self.assertEqual(other, {})

    def test_a_copy_and_a_new_folder_change_nothing_a_sync_looks_for(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        os.mkdir(os.path.join(self.tv, 'Example Show', 'Extras'))
        copied = self.kinds(action='copy', library='tvshows',
                            items=['Example Show/Season 01/a.mkv'],
                            to_library='tvshows', to_path='Example Show/Extras')
        self.assertEqual([k for k in copied if k != 'copy_takes_space'], [])
        made = self.kinds(action='mkdir', library='tvshows', path='Example Show',
                          new_name='Specials')
        self.assertEqual(made, {})

    def test_the_review_never_asks_the_remote_server_anything(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        service = self.service()
        service.review(dict(action='delete', library='tvshows', items=['Example Show']))
        # The only thing asked of the sync side is which folders are busy.
        asked = {call[0] for call in service.coordinator.method_calls}
        self.assertEqual(asked, set())


class AttachedDiskTests(Base):
    def test_a_folder_with_another_disk_attached_inside_is_left_alone(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        pool = os.path.join(self.tv, 'Example Show', 'Season 01')
        real = disk.device

        def device(path):
            return 999 if path == pool else real(path)

        service = self.service()
        with mock.patch('services.local_files.disk.device', side_effect=device):
            for body in (dict(action='delete', library='tvshows', items=['Example Show']),
                         dict(action='rename', library='tvshows', item='Example Show',
                              new_name='Example'),
                         dict(action='move', library='tvshows', items=['Example Show'],
                              to_library='anime', to_path='')):
                plan = service.review(body)['plan']
                self.assertEqual(plan['steps'][0]['state'], 'blocked', body)
                self.assertIn('Another disk is attached', plan['steps'][0]['why'])
        self.assertTrue(self.there(self.tv, 'Example Show/Season 01/a.mkv'))


class RehearsalTests(Base):
    def test_test_mode_runs_every_check_and_touches_nothing(self):
        self.put(self.tv, 'Example Show/Season 01/a.mkv')
        self.titles.know(9, 'tvshows', 'Example Show')
        service = self.service(rehearse=True)
        plan = service.review(dict(action='delete', library='tvshows',
                                   items=['Example Show']))['plan']
        self.assertTrue(plan['rehearsal'])
        job = self.run_it(service, action='delete', library='tvshows', items=['Example Show'])
        self.assertTrue(job['rehearsal'])
        self.assertEqual(job['steps'][0]['status'], 'done')
        self.assertIn('Test mode', job['message'])
        self.assertTrue(self.there(self.tv, 'Example Show/Season 01/a.mkv'))
        self.assertEqual(self.history.removed_files, [])
        self.assertEqual(self.titles.forgotten, [])
        self.assertEqual(self.queue.held, [])
        self.assertEqual(self.kept(), [])
        self.assertEqual(self.captures.recent(), [])
        self.assertEqual(self.recorded[0][0][0], 'files.rehearsal')


class JobTests(Base):
    def test_one_run_at_a_time(self):
        os.mkdir(os.path.join(self.tv, 'Example Show'))
        service = self.service()
        body = dict(action='mkdir', library='tvshows', path='Example Show', new_name='Extras')
        plan = service.review(body)['plan']
        with mock.patch('services.local_files.service.threading.Thread'):
            service.start(body, plan['seen'])
        self.assertIn('in progress', service.review(body)['plan']['stop'])
        with self.assertRaises(Refused):
            service.start(body, plan['seen'])

    def test_a_run_cut_short_by_a_restart_is_closed_and_never_resumed(self):
        self.put(self.tv, 'Example Show/a.mkv')
        self.put(self.tv, 'Example Show/b.mkv')
        os.mkdir(os.path.join(self.tv, 'Example Show', 'Season 01'))
        service = self.service()
        body = dict(action='move', library='tvshows',
                    items=['Example Show/a.mkv', 'Example Show/b.mkv'],
                    to_library='tvshows', to_path='Example Show/Season 01')
        plan = service.review(body)['plan']
        with mock.patch('services.local_files.service.threading.Thread'):
            job = service.start(body, plan['seen'])
        saved = self.store.get_job(job['job_id'])
        saved['steps'][0]['status'] = 'running'
        self.store.save_job(saved)
        self.assertEqual(self.store.running_job()['status'], RUNNING)

        self.assertEqual(self.service().recover(), 1)
        closed = self.store.get_job(job['job_id'])
        self.assertEqual(closed['status'], INTERRUPTED)
        self.assertEqual([s['status'] for s in closed['steps']], ['failed', 'skipped'])
        self.assertIn('by hand', closed['steps'][0]['message'])
        self.assertTrue(self.there(self.tv, 'Example Show/b.mkv'))
        self.assertIsNone(self.store.running_job())

    def test_an_unknown_action_or_library_is_refused(self):
        service = self.service()
        for body in ({'action': 'chmod', 'library': 'tvshows'},
                     {'action': 'delete', 'library': 'elsewhere', 'items': ['a']},
                     {'action': 'delete', 'library': 'tvshows', 'items': []},
                     {'action': 'delete', 'library': 'tvshows', 'items': 'Example Show'},
                     {'action': 'delete', 'library': 'tvshows', 'items': [5]},
                     {'action': 'rename', 'library': 'tvshows', 'item': 'a', 'new_name': 'b/c'}):
            with self.assertRaises(Refused, msg=body):
                service.review(body)


class DiskTests(Base):
    def test_a_rename_fails_when_the_name_is_taken(self):
        first = self.put(self.tv, 'a.mkv', 'first')
        second = self.put(self.tv, 'b.mkv', 'second')
        with self.assertRaises(FileExistsError):
            disk.rename_noreplace(first, second)
        with open(second) as handle:
            self.assertEqual(handle.read(), 'second')

    def test_changing_only_the_case_works_where_the_disk_ignores_case(self):
        first = self.put(self.tv, 'example.mkv')
        second = os.path.join(self.tv, 'Example.mkv')
        os.link(first, second)  # one file under both spellings, as such a disk sees it
        with mock.patch('services.local_files.disk._renameat2', return_value=-1), \
                mock.patch('services.local_files.disk.ctypes.get_errno',
                           return_value=errno.EEXIST):
            disk.rename_noreplace(first, second)
        self.assertTrue(self.there(self.tv, 'Example.mkv'))

    def test_the_fallback_also_refuses_a_taken_name(self):
        first = self.put(self.tv, 'a.mkv', 'first')
        second = self.put(self.tv, 'b.mkv', 'second')
        with mock.patch('services.local_files.disk._renameat2', None):
            with self.assertRaises(FileExistsError):
                disk.rename_noreplace(first, second)
            disk.rename_noreplace(first, os.path.join(self.tv, 'c.mkv'))
        self.assertTrue(self.there(self.tv, 'c.mkv'))


class RouteTests(unittest.TestCase):
    IDENTITY = {'account_id': 1, 'username': 'tester', 'role': 'admin', 'token_version': 1,
                'must_change_password': False, 'source': 'db'}

    def setUp(self):
        import auth
        import login_guard
        import routes.local_files as routes
        from flask import Flask
        self.guard = login_guard
        before = login_guard.current_config()
        self.addCleanup(lambda: login_guard.configure(**before))
        login_guard.configure(max_attempts=5, window_seconds=900, lockout_seconds=900,
                              enabled=True)
        login_guard.reset()
        self.addCleanup(login_guard.reset)
        self.service = mock.Mock()
        self.service.start.return_value = {'job_id': 'j1'}
        self.service.review.return_value = {'plan': {}}
        routes.init_local_files_routes(self.service)
        self.addCleanup(routes.init_local_files_routes, None)
        app = Flask(__name__)
        app.register_blueprint(routes.local_files_bp, url_prefix='/api')
        self.client = app.test_client()
        self.password = 'the right one'
        self.refusals = []
        for target, value in (
                ('auth.get_token_from_request', lambda: 'token'),
                ('auth.validate_token', lambda *a, **k: {'sub': 'tester', 'type': 'access'}),
                ('auth.resolve_identity', lambda payload: (self.IDENTITY, auth.REASON_OK)),
                ('routes.remote_space.authenticate',
                 lambda name, password: self.IDENTITY if password == self.password else None),
                ('routes.remote_space.record_refusal',
                 lambda *a, **k: self.refusals.append((a, k)))):
            patcher = mock.patch(target, side_effect=value)
            self.addCleanup(patcher.stop)
            patcher.start()

    def run_it(self, **body):
        return self.client.post('/api/file-manager/run', json=body)

    def test_facts_are_read_for_one_library(self):
        self.service.facts.return_value = {'library': 'tvshows', 'titles': {}}
        got = self.client.get('/api/file-manager/facts?library=tvshows')
        self.assertEqual(got.status_code, 200)
        self.assertEqual(got.get_json()['titles'], {})
        self.service.facts.assert_called_once_with('tvshows')

    def test_a_delete_needs_the_password_and_a_wrong_one_is_logged(self):
        body = dict(action='delete', library='tvshows', items=['Example Show'], seen='abc',
                    typed='Example Show')
        self.assertEqual(self.run_it(**body).status_code, 400)
        wrong = self.run_it(**body, password='typo')
        # 403, not 401: a 401 would sign the admin out and lose what they ticked.
        self.assertEqual(wrong.status_code, 403)
        self.assertEqual(wrong.get_json()['code'], 'INVALID_CREDENTIALS')
        self.service.start.assert_not_called()
        self.assertEqual(self.refusals[0][0][0], 'files.delete')
        self.assertEqual(self.refusals[0][1], {'target_type': 'local_files'})
        self.assertEqual(self.guard.failure_count('tester', '127.0.0.1'), 1)

        right = self.run_it(**body, password=self.password)
        self.assertEqual(right.status_code, 200)
        sent, seen, typed = self.service.start.call_args.args
        self.assertEqual((sent['items'], seen, typed), (['Example Show'], 'abc', 'Example Show'))

    def test_a_delete_kept_in_backups_needs_the_password_just_the_same(self):
        for more in ({}, {'for_good': True}):
            body = dict(action='delete', library='tvshows', items=['Example Show'], seen='abc',
                        **more)
            self.service.start.reset_mock()
            self.assertEqual(self.run_it(**body).status_code, 400)
            self.service.start.assert_not_called()
            self.assertEqual(self.run_it(**body, password=self.password).status_code, 200)
            sent = self.service.start.call_args.args[0]
            self.assertEqual(sent.get('for_good'), more.get('for_good'))

    def test_too_many_wrong_passwords_lock_the_delete(self):
        body = dict(action='delete', library='tvshows', items=['Example Show'])
        for _ in range(5):
            self.run_it(**body, password='typo')
        locked = self.run_it(**body, password=self.password)
        self.assertEqual(locked.status_code, 429)
        self.service.start.assert_not_called()

    def test_other_actions_need_no_password(self):
        answer = self.run_it(action='rename', library='tvshows', item='a', new_name='b',
                             seen='abc')
        self.assertEqual(answer.status_code, 200)
        self.service.start.assert_called_once()

    def test_a_body_that_is_not_what_the_page_sends_is_a_400(self):
        for path in ('review', 'run'):
            for body in ([1, 2], 'text', 7):
                answer = self.client.post(f'/api/file-manager/{path}', json=body)
                self.assertEqual(answer.status_code, 400, (path, body))

    def test_a_refusal_reaches_the_page_as_its_sentence(self):
        self.service.review.side_effect = Refused('That library does not exist.', 404)
        answer = self.client.post('/api/file-manager/review', json={'action': 'delete'})
        self.assertEqual(answer.status_code, 404)
        self.assertEqual(answer.get_json()['error'], 'That library does not exist.')

    def test_every_route_needs_a_sign_in(self):
        with mock.patch('auth.get_token_from_request', return_value=None):
            for method, path in (('get', '/api/file-manager'),
                                 ('post', '/api/file-manager/review'),
                                 ('post', '/api/file-manager/run'),
                                 ('get', '/api/file-manager/jobs/latest'),
                                 ('get', '/api/file-manager/jobs/x'),
                                 ('post', '/api/file-manager/jobs/x/stop')):
                answer = getattr(self.client, method)(path)
                self.assertEqual(answer.status_code, 401, path)


if __name__ == '__main__':
    unittest.main()
