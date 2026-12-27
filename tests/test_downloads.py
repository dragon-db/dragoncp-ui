#!/usr/bin/env python3
"""
Leftover downloads (2.4.1): the two clients, the remote measurement, the
verdicts, and the remove run.

What these hold down:

  1. Nothing is removed without a review and a run an admin started.
  2. A private-tracker torrent is never removed, and one whose tracker type is
     not known is treated as private.
  3. A download the library still uses is never removed from this list.
  4. The one direct delete on the remote server takes one checked path, never
     a library folder, never a link, never something that changed today.
  5. A wrong qBittorrent password is tried once, not again.
  6. Test mode changes nothing on either client or on the remote server.

The measure and delete commands are the real ones, run here against a scratch
folder that stands in for the remote server. Every name is made up.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from models.database import DatabaseManager  # noqa: E402
from models.downloads import DownloadsStore  # noqa: E402
from models.remote_space import KIND_DOWNLOADS, RemoteSpaceStore  # noqa: E402
from services.connectors import transport  # noqa: E402
from services.connectors.adapters import qbittorrent as qbit  # noqa: E402
from services.connectors.adapters.qbittorrent import Answer, QBittorrentConnector  # noqa: E402
from services.connectors.adapters.sabnzbd import SabnzbdConnector  # noqa: E402
from services.downloads import Downloads, Refused  # noqa: E402
from services.downloads import clients as c  # noqa: E402
from services.downloads import entries as e  # noqa: E402
from services.downloads import measure as m  # noqa: E402
from services.downloads import remove  # noqa: E402
from services.storage.service import StorageMonitor  # noqa: E402

GIB = 1024 ** 3
DAY = 86400
OLD = 100 * DAY


def result(ok=True, status=200, body='', parsed=None, cookies=None, error=None):
    return transport.TransportResult(ok=ok, status_code=status, body=body, parsed=parsed,
                                     cookies=cookies or {}, error=error)


# --------------------------------------------------------------- qBittorrent


class QBittorrentAdapterTests(unittest.TestCase):
    def setUp(self):
        qbit._reset_sessions()
        self.addCleanup(qbit._reset_sessions)
        self.calls = []
        self.password_ok = True
        self.expire_once = False

    def adapter(self, password='right'):
        return QBittorrentConnector(
            config={'base_url': 'https://box.example/qbittorrent/', 'username': 'admin'},
            secrets=lambda name: password if name == 'password' else '')

    def send(self, method, url, **kwargs):
        self.calls.append((method, url.split('/api/v2')[-1], kwargs.get('data')))
        if url.endswith('/auth/login'):
            if not self.password_ok:
                return result(body='Fails.')
            return result(body='Ok.', cookies={'SID': 'abc'})
        if self.expire_once:
            self.expire_once = False
            return result(ok=False, status=403, error='HTTP 403')
        if '/torrents/info' in url:
            return result(parsed=[{'hash': 'AA11', 'name': 'Example.Pack'}])
        if '/app/version' in url:
            return result(body='v5.0.2')
        return result(body='')

    def patched(self):
        return mock.patch.object(transport, 'send', side_effect=self.send)

    def logins(self):
        return [call for call in self.calls if call[1] == '/auth/login']

    def test_one_sign_in_serves_many_reads(self):
        with self.patched():
            adapter = self.adapter()
            self.assertTrue(adapter.torrents().ok)
            self.assertTrue(adapter.torrents().ok)
            self.assertTrue(self.adapter().torrents().ok)   # a new object, the same details
        self.assertEqual(len(self.logins()), 1)

    def test_a_refused_sign_in_is_not_tried_again(self):
        self.password_ok = False
        with self.patched():
            adapter = self.adapter('wrong')
            first = adapter.torrents()
            self.assertFalse(first.ok)
            self.assertIn('rejected the user name or password', first.error)
            for _ in range(5):
                self.assertFalse(adapter.torrents().ok)
            self.assertEqual(len(self.logins()), 1)
            # Pressing Test asks once more, and so do changed details.
            self.assertFalse(adapter.check().ok)
            self.assertEqual(len(self.logins()), 2)
            self.password_ok = True
            self.assertTrue(self.adapter('right').torrents().ok)
        self.assertEqual(len(self.logins()), 3)

    def test_a_sign_in_that_ran_out_is_renewed_once(self):
        with self.patched():
            adapter = self.adapter()
            adapter.torrents()
            self.expire_once = True
            self.assertTrue(adapter.torrents().ok)
        self.assertEqual(len(self.logins()), 2)

    def test_remove_names_the_torrents_and_asks_for_their_files(self):
        with self.patched(), mock.patch.object(qbit, 'test_mode_enabled', return_value=False):
            done, _ = self.adapter().remove(['aa11', 'bb22'])
        self.assertTrue(done)
        self.assertEqual(self.calls[-1], ('POST', '/torrents/delete',
                                          {'hashes': 'aa11|bb22', 'deleteFiles': 'true'}))

    def test_remove_is_refused_in_test_mode(self):
        with self.patched(), mock.patch.object(qbit, 'test_mode_enabled', return_value=True):
            done, words = self.adapter().remove(['aa11'])
        self.assertFalse(done)
        self.assertIn('Test mode', words)
        self.assertEqual(self.calls, [])

    def test_the_private_flag_under_each_of_its_names(self):
        self.assertIs(qbit.private_flag({'private': True}), True)
        self.assertIs(qbit.private_flag({'isPrivate': False}), False)
        self.assertIs(qbit.private_flag({'is_private': True}), True)
        self.assertIsNone(qbit.private_flag({'name': 'x'}))
        self.assertIsNone(qbit.private_flag({'private': 'yes'}))

    def test_the_tracker_list_only_counts_when_it_is_clear(self):
        def special(status, msg=''):
            return [{'url': f"** [{name}] **", 'status': status, 'msg': msg}
                    for name in ('DHT', 'PeX', 'LSD')]
        self.assertIs(qbit.private_from_trackers(special(0, 'This torrent is private')), True)
        self.assertIs(qbit.private_from_trackers(special(2)), False)
        # Switched off for every torrent: says nothing about this one.
        self.assertIsNone(qbit.private_from_trackers(special(0)))
        self.assertIsNone(qbit.private_from_trackers([{'url': 'https://tracker.example/a'}]))

    def test_a_tracker_row_that_cannot_be_read_never_means_public(self):
        def special(*states):
            return [{'url': f"** [{name}] **", 'status': status, 'msg': ''}
                    for name, status in zip(('DHT', 'PeX', 'LSD'), states)]
        self.assertIsNone(qbit.private_from_trackers(special(None, None, None)))
        self.assertIsNone(qbit.private_from_trackers(special('working', 0, 0)))
        # One row in use does not outweigh one that could not be read.
        self.assertIsNone(qbit.private_from_trackers(special(2, None, 0)))
        rows = special(0, 0, 0)
        for row in rows:
            del row['status']
        self.assertIsNone(qbit.private_from_trackers(rows))


# ------------------------------------------------------------------- SABnzbd


class SabnzbdAdapterTests(unittest.TestCase):
    def adapter(self):
        return SabnzbdConnector(config={'base_url': 'https://box.example/sabnzbd/api'},
                                secrets=lambda name: 'the-key')

    def test_a_wrong_key_is_said_plainly(self):
        with mock.patch.object(transport, 'send', return_value=result(
                parsed={'status': False, 'error': 'API Key Incorrect'})):
            check = self.adapter().check()
        self.assertFalse(check.ok)
        self.assertEqual(check.message, 'SABnzbd rejected the API key')

    def test_the_queue_answers_the_test(self):
        seen = []

        def send(method, url, **kwargs):
            seen.append(url)
            return result(parsed={'queue': {'version': '4.3.2', 'paused': False, 'slots': []}})
        with mock.patch.object(transport, 'send', side_effect=send):
            check = self.adapter().check()
        self.assertTrue(check.ok)
        self.assertIn('4.3.2', check.message)
        self.assertIn('https://box.example/sabnzbd/api?', seen[0])
        self.assertIn('mode=queue', seen[0])

    def test_history_is_read_in_pages(self):
        pages = {0: [{'nzo_id': f"job{i}"} for i in range(500)], 500: [{'nzo_id': 'last'}]}

        def send(method, url, **kwargs):
            start = int(url.split('start=')[1].split('&')[0]) if 'start=' in url else 0
            return result(parsed={'history': {'noofslots': 501, 'slots': pages.get(start, [])}})
        with mock.patch.object(transport, 'send', side_effect=send):
            history = self.adapter().history()
        self.assertTrue(history.ok)
        self.assertEqual(len(history.data), 501)

    def test_forget_is_refused_in_test_mode(self):
        from services.connectors.adapters import sabnzbd
        with mock.patch.object(transport, 'send') as send, \
                mock.patch.object(sabnzbd, 'test_mode_enabled', return_value=True):
            done, words = self.adapter().forget(['job1'], delete_files=True)
        self.assertFalse(done)
        self.assertIn('Test mode', words)
        send.assert_not_called()


# --------------------------------------------------------------- the measure


class MeasureTests(unittest.TestCase):
    def test_library_and_shallow_folders_are_never_download_folders(self):
        roots, skipped = m.plan_roots(
            {'tvshows': '/home/someone/media/tv', 'movies': '/home/someone/media/movies'},
            {'qbittorrent': ['/home/someone/torrents', '/home/someone/torrents/tv',
                             '/home/someone', '/home/someone/media',
                             '/home/someone/media/tv/Example Show'],
             'sabnzbd': ['/home/someone/torrents/tv', '/home/someone/usenet/complete']})
        downloads = [(r['path'], r['owners']) for r in roots if r['kind'] == m.DOWNLOADS]
        self.assertEqual(downloads, [
            ('/home/someone/torrents', ['qbittorrent', 'sabnzbd']),
            ('/home/someone/usenet/complete', ['sabnzbd'])])
        self.assertEqual(sorted(row['path'] for row in skipped),
                         ['/home/someone', '/home/someone/media',
                          '/home/someone/media/tv/Example Show'])

    def test_the_command_reads_names_sizes_and_shared_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            library, downloads = f"{tmp}/library/tv", f"{tmp}/dl/torrents"
            os.makedirs(f"{library}/Example Show/Season 01")
            os.makedirs(f"{downloads}/Example.Pack")
            Path(f"{downloads}/Example.Pack/a b.mkv").write_bytes(b'x' * 5000)
            os.link(f"{downloads}/Example.Pack/a b.mkv",
                    f"{library}/Example Show/Season 01/Example Show - S01E01.mkv")
            Path(f"{library}/Example Show/Season 01/only.mkv").write_bytes(b'y' * 100)
            done = subprocess.run(['bash', '-c', m.command([library, downloads])],
                                  capture_output=True, text=True)
            files, complete, states = m.parse(done.stdout)
        self.assertTrue(complete)
        self.assertEqual(states, {library: m.WHOLE, downloads: m.WHOLE})
        self.assertFalse(m.parse(done.stdout.rsplit('END', 1)[0])[1])
        self.assertEqual(sorted(files), [downloads, library])
        (rel, size, disk, names, file_id, changed), = files[downloads]
        self.assertEqual((rel, size, names), ('Example.Pack/a b.mkv', 5000, 2))
        self.assertGreaterEqual(disk, 4096)
        linked = [row for row in files[library] if row[3] == 2]
        self.assertEqual(linked[0][4], file_id)     # two names, one file
        taken = m.Measure(at='2026-12-01T00:00:00+00:00', files=files, roots=[
            {'path': library, 'kind': m.LIBRARY, 'media_type': 'tvshows', 'owners': []},
            {'path': downloads, 'kind': m.DOWNLOADS, 'media_type': '', 'owners': []}])
        self.assertEqual(taken.library_files()[file_id][:3],
                         ('tvshows', f"{library}/Example Show", 1))
        self.assertEqual(taken.link_folders(),
                         {f"{library}/Example Show": {'1': [2, 5100, 5000]}})
        again = m.Measure.from_dict(taken.as_dict())
        self.assertEqual(again.files, files)

    @unittest.skipIf(os.geteuid() == 0, 'root can read every folder')
    def test_the_command_says_which_folders_it_could_not_read_whole(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ('whole/x', 'partly/x', 'partly/shut', 'shut/x'):
                os.makedirs(f"{tmp}/{name}")
                Path(f"{tmp}/{name}/a.mkv").write_bytes(b'x')
            roots = [f"{tmp}/{name}" for name in ('whole', 'partly', 'shut/x', 'gone/deeper')]
            closed = (f"{tmp}/partly/shut", f"{tmp}/shut")
            try:
                for path in closed:
                    os.chmod(path, 0)
                done = subprocess.run(['bash', '-c', m.command(roots)],
                                      capture_output=True, text=True)
            finally:
                for path in closed:
                    os.chmod(path, 0o755)
        files, complete, states = m.parse(done.stdout)
        self.assertTrue(complete)
        self.assertEqual([states[root] for root in roots],
                         [m.WHOLE, m.PARTLY, m.PARTLY, m.ABSENT])
        self.assertEqual([len(files[root]) for root in roots], [1, 1, 0, 0])
        kinds = [{'path': root, 'kind': m.DOWNLOADS} for root in roots]
        self.assertEqual(m.unread_roots(kinds, states), roots[1:3])
        # A library folder that is not there is a wrong path or a missing disk.
        self.assertEqual(m.unread_roots([{'path': roots[3], 'kind': m.LIBRARY}], states),
                         roots[3:])
        # A folder that said nothing about itself was not read whole.
        self.assertEqual(m.unread_roots(kinds[:1], {}), roots[:1])


# -------------------------------------------------------------- the verdicts

NOW = 1_800_000_000.0
ROOT = '/remote/someone/torrents'
USENET = '/remote/someone/usenet/complete'
LIBRARY = '/remote/someone/media/tv'


def torrent(hash_, name, **extra):
    row = {'hash': hash_, 'name': name, 'state': 'stalledUP', 'progress': 1.0,
           'size': 1000, 'save_path': ROOT, 'content_path': f"{ROOT}/{name}",
           'added_on': NOW - OLD - 10, 'completion_on': NOW - OLD, 'last_activity': NOW - 50,
           'tracker': 'https://tracker.example/announce', 'private': False}
    row.update(extra)
    return c.torrent(row)


def read(client, downloads, folders, **extra):
    return c.ClientRead(client, connected=True, live=True, downloads=downloads,
                        folders=folders, **extra)


def measured(files, at=NOW - 3600):
    return m.Measure(
        at=datetime.fromtimestamp(at, timezone.utc).isoformat(), files=files,
        roots=[{'path': LIBRARY, 'kind': m.LIBRARY, 'media_type': 'tvshows', 'owners': []},
               {'path': ROOT, 'kind': m.DOWNLOADS, 'media_type': '', 'owners': ['qbittorrent']},
               {'path': USENET, 'kind': m.DOWNLOADS, 'media_type': '', 'owners': ['sabnzbd']}])


def one(rel, size=1000, names=1, file_id='', age=OLD):
    return (rel, size, 4096, names, file_id or f"1:{abs(hash(rel)) % 10 ** 9}", NOW - age)


class EntryTests(unittest.TestCase):
    def build(self, torrents, files, privacy=None, tracked=None, unread=(), lists=None,
              sab=None, live=True):
        reads = {'qbittorrent': read('qbittorrent', torrents, [ROOT])}
        if not live:
            reads['qbittorrent'] = c.ClientRead('qbittorrent', connected=True, live=False)
        if sab is not None:
            reads['sabnzbd'] = sab
        built = e.build(measured(files), reads, privacy or {}, lists or {}, tracked or {},
                        list(unread), NOW)
        return {entry['key']: entry for entry in built}, built

    def test_an_old_finished_torrent_nothing_uses_is_a_leftover(self):
        found, _ = self.build([torrent('aa', 'Old.Public')],
                              {ROOT: [one('Old.Public/x.mkv', 700)]})
        entry = found['qbittorrent:aa']
        self.assertEqual((entry['state'], entry['can_pick'], entry['old']),
                         (e.LEFTOVER, True, True))
        self.assertEqual((entry['files'], entry['frees_bytes'], entry['age_days']),
                         (1, 700, 100))

    def test_a_private_torrent_is_never_pickable_whatever_else_is_true(self):
        for extra in ({}, {'state': 'error'}, {'state': 'missingFiles'},
                      {'state': 'stalledDL', 'progress': 0.2}):
            found, _ = self.build([torrent('aa', 'Old.Private', private=True, **extra)],
                                  {ROOT: [one('Old.Private/x.mkv')]})
            entry = found['qbittorrent:aa']
            self.assertEqual((entry['state'], entry['can_pick']), (e.PRIVATE, False), extra)
        # Also when its files were not found, and when it has no folder of its own.
        found, _ = self.build([torrent('aa', 'Old.Private', private=True)], {ROOT: []})
        self.assertEqual(found['qbittorrent:aa']['state'], e.PRIVATE)
        found, _ = self.build([torrent('aa', 'Old.Private', private=True, content_path=ROOT)],
                              {ROOT: [one('loose.mkv')]})
        self.assertEqual(found['qbittorrent:aa']['state'], e.PRIVATE)

    def test_a_tracker_type_not_known_is_treated_as_private(self):
        rows = [torrent('aa', 'Old.Unknown', private=None)]
        files = {ROOT: [one('Old.Unknown/x.mkv')]}
        found, _ = self.build(rows, files)
        self.assertEqual((found['qbittorrent:aa']['state'], found['qbittorrent:aa']['can_pick']),
                         (e.UNCHECKED, False))
        # Once asked, the stored answer decides.
        found, _ = self.build(rows, files, privacy={'aa': False})
        self.assertEqual(found['qbittorrent:aa']['state'], e.LEFTOVER)
        found, _ = self.build(rows, files, privacy={'aa': True})
        self.assertEqual(found['qbittorrent:aa']['state'], e.PRIVATE)

    def test_a_download_the_library_uses_is_not_a_leftover(self):
        files = {ROOT: [one('Example.Pack/a.mkv', 900, names=2, file_id='1:77'),
                        one('Example.Pack/sample.mkv', 50)],
                 LIBRARY: [one('Example Show/Season 02/Example Show - S02E01.mkv', 900,
                               names=2, file_id='1:77')]}
        found, built = self.build([torrent('aa', 'Example.Pack')], files)
        entry = found['qbittorrent:aa']
        self.assertEqual((entry['state'], entry['can_pick']), (e.LIBRARY, False))
        self.assertEqual((entry['linked_bytes'], entry['frees_bytes']), (900, 50))
        self.assertEqual(entry['used_by'], [{'library': 'tvshows', 'title': 'Example Show',
                                             'season': 2}])
        self.assertIn('Example Show · Season 2', entry['why'])
        self.assertEqual(e.summary(built)['removable'], {'count': 0, 'bytes': 0})

    def test_anything_still_in_motion_is_left_alone(self):
        files = {ROOT: [one('Old.Public/x.mkv')]}
        cases = [
            (dict(state='downloading', progress=0.4), {}, (), 'Still downloading.'),
            (dict(completion_on=NOW - 3600), {}, (), 'Finished or changed in the last 24 hours.'),
            ({}, {'aa': {'holds': True, 'service': 'Sonarr', 'why': ''}}, (),
             'Sonarr is still downloading or importing it.'),
            ({}, {}, ('Radarr',), 'Radarr did not answer, so DragonCP cannot tell whether '
                                  'this is still being imported.'),
        ]
        for extra, tracked, unread, why in cases:
            found, _ = self.build([torrent('aa', 'Old.Public', **extra)], files,
                                  tracked=tracked, unread=unread)
            entry = found['qbittorrent:aa']
            self.assertEqual((entry['state'], entry['can_pick'], entry['why']),
                             (e.BUSY, False, why))

    def test_failed_and_stalled_downloads_are_stuck(self):
        files = {ROOT: [one('Old.Public/x.mkv')]}
        found, _ = self.build([torrent('aa', 'Old.Public', state='error')], files)
        self.assertEqual(found['qbittorrent:aa']['state'], e.STUCK)
        stalled = torrent('aa', 'Old.Public', state='stalledDL', progress=0.3,
                          completion_on=-1, last_activity=NOW - 9 * DAY)
        found, _ = self.build([stalled], files)
        self.assertEqual((found['qbittorrent:aa']['state'], found['qbittorrent:aa']['why']),
                         (e.STUCK, 'Not finished, and nothing has arrived for 9 days.'))
        found, _ = self.build([torrent('aa', 'Old.Public')], files,
                              tracked={'aa': {'holds': False, 'service': 'Sonarr',
                                              'why': 'No files found are eligible'}})
        self.assertEqual(found['qbittorrent:aa']['state'], e.STUCK)
        job = c.job({'nzo_id': 'SABnzbd_nzo_1', 'name': 'Old.Job', 'status': 'Failed',
                     'fail_message': 'Unpacking failed', 'storage': f"{USENET}/Old.Job",
                     'completed': NOW - OLD, 'bytes': 500})
        found, _ = self.build([], {USENET: [one('Old.Job/part.rar', 500)]},
                              sab=read('sabnzbd', [job], [USENET]))
        entry = found['sabnzbd:SABnzbd_nzo_1']
        self.assertEqual((entry['state'], entry['can_pick']), (e.STUCK, True))
        self.assertIn('Unpacking failed', entry['why'])

    def test_a_folder_no_client_lists_is_a_leftover_only_when_its_client_answered(self):
        files = {ROOT: [one('Orphan/z.mkv', 300), one('Old.Public/x.mkv')]}
        found, _ = self.build([torrent('aa', 'Old.Public')], files)
        key = e.folder_key(f"{ROOT}/Orphan")
        self.assertEqual((found[key]['state'], found[key]['kind'], found[key]['frees_bytes']),
                         (e.LEFTOVER, e.FOLDER, 300))
        found, _ = self.build([], files, live=False)
        self.assertEqual((found[key]['state'], found[key]['can_pick']), (e.UNREAD, False))
        self.assertIn('qBittorrent did not answer', found[key]['why'])

    def test_a_torrent_without_a_folder_needs_its_file_list(self):
        loose = torrent('aa', 'loose.mkv', content_path=ROOT)
        files = {ROOT: [one('loose.mkv', 400), one('other.mkv', 200)]}
        found, _ = self.build([loose], files)
        self.assertEqual(found['qbittorrent:aa']['state'], e.UNREAD)
        # With one torrent unlisted, nothing loose in that folder is offered.
        self.assertTrue(all(not entry['can_pick'] for entry in found.values()))
        found, _ = self.build([loose], files, lists={'aa': [f"{ROOT}/loose.mkv"]})
        self.assertEqual((found['qbittorrent:aa']['state'], found['qbittorrent:aa']['bytes']),
                         (e.LEFTOVER, 400))
        self.assertEqual(found[e.folder_key(f"{ROOT}/other.mkv")]['state'], e.LEFTOVER)

    def test_work_in_progress_no_row_names_is_protected(self):
        sab = read('sabnzbd', [], [USENET], protected=[f"{USENET}/Arriving.Job"])
        found, _ = self.build([], {USENET: [one('Arriving.Job/part.rar', 500)]}, sab=sab)
        entry = found[e.folder_key(f"{USENET}/Arriving.Job")]
        self.assertEqual((entry['state'], entry['can_pick']), (e.BUSY, False))

    def test_the_space_is_split_with_each_file_counted_once(self):
        files = {ROOT: [one('Example.Pack/a.mkv', 900, names=2, file_id='1:77'),
                        one('Old.Public/x.mkv'), one('Old.Private/y.mkv')],
                 LIBRARY: [one('Example Show/Season 02/a.mkv', 900, names=2, file_id='1:77'),
                           one('Example Show/Season 02/b.mkv', 100)]}
        rows = [torrent('aa', 'Example.Pack'), torrent('bb', 'Old.Public'),
                torrent('cc', 'Old.Private', private=True)]
        _, built = self.build(rows, files)
        buckets = {b['key']: b['bytes'] for b in e.breakdown(measured(files), built, True)}
        self.assertEqual(buckets, {'library': 4096, 'seeding': 4096, 'leftover': 4096,
                                   'private': 4096, 'downloads': 0})
        merged = {b['key']: b['bytes'] for b in e.breakdown(measured(files), built, False)}
        self.assertEqual(merged, {'library': 4096, 'seeding': 4096, 'downloads': 8192})


    def test_two_downloads_that_are_each_others_other_name_are_counted_once(self):
        files = {ROOT: [one('First.Copy/a.mkv', 900, names=2, file_id='1:55'),
                        one('Second.Copy/a.mkv', 900, names=2, file_id='1:55')]}
        rows = [torrent('aa', 'First.Copy'), torrent('bb', 'Second.Copy')]
        _, built = self.build(rows, files)
        buckets = {b['key']: b['bytes'] for b in e.breakdown(measured(files), built, True)}
        self.assertEqual(buckets, {'library': 0, 'seeding': 0, 'leftover': 4096,
                                   'private': 0, 'downloads': 0})
        # With a private torrent on one of the names, the file is kept: it is
        # counted there, and still only once.
        rows = [torrent('aa', 'First.Copy'), torrent('bb', 'Second.Copy', private=True)]
        _, built = self.build(rows, files)
        buckets = {b['key']: b['bytes'] for b in e.breakdown(measured(files), built, True)}
        self.assertEqual(buckets, {'library': 0, 'seeding': 0, 'leftover': 0,
                                   'private': 4096, 'downloads': 0})


# ------------------------------------------------------- the one direct delete


class RemoveGuardTests(unittest.TestCase):
    ROOTS = ['/remote/someone/torrents', '/remote/someone/usenet/complete']
    LIBRARY = ['/remote/someone/media/tv']

    def refused(self, path, roots=None, library=None):
        with self.assertRaises(remove.Unsafe):
            remove.check_target(path, self.ROOTS if roots is None else roots,
                                self.LIBRARY if library is None else library)

    def test_only_a_path_inside_a_measured_download_folder(self):
        ok = '/remote/someone/torrents/Old.Folder'
        self.assertEqual(remove.check_target(ok, self.ROOTS, self.LIBRARY), ok)
        self.refused('/remote/someone/torrents')                # the folder itself
        self.refused('/remote/someone')                         # above it
        self.refused('/remote/someone/other/Old.Folder')        # somewhere else
        self.refused('/remote/someone/torrents/../media/tv/x')  # not a plain path
        self.refused('relative/path')
        self.refused('')
        self.refused('/remote/someone/torrents/Old*')           # never a pattern
        self.refused('/remote/someone/torrents/Old\nFolder')
        self.refused('/remote/x', roots=['/remote'])            # a folder that shallow is no root

    def test_brackets_and_question_marks_in_a_release_name_are_plain_characters(self):
        for name in ('[Group] Example Show [1080p]', 'Example Show - Who Is It?'):
            path = f"/remote/someone/torrents/{name}"
            self.assertEqual(remove.check_target(path, self.ROOTS, self.LIBRARY), path)
        with tempfile.TemporaryDirectory() as tmp:
            # As patterns these names would match their neighbours.
            old = time.time() - OLD
            for name in ('[ab] Show?', 'a ShowX', 'b Show1'):
                os.makedirs(f"{tmp}/dl/{name}")
                Path(f"{tmp}/dl/{name}/x.mkv").write_bytes(b'x')
                os.utime(f"{tmp}/dl/{name}/x.mkv", (old, old))
            self.assertEqual(self.run_delete(f"{tmp}/dl/[ab] Show?"), remove.DONE)
            self.assertEqual(sorted(os.listdir(f"{tmp}/dl")), ['a ShowX', 'b Show1'])

    def test_never_a_library_folder_or_anything_around_one(self):
        roots = ['/remote/someone/media']
        self.refused('/remote/someone/media/tv', roots)
        self.refused('/remote/someone/media/tv/Example Show', roots)
        self.refused('/remote/someone/media', ['/remote/someone'])

    def run_delete(self, path):
        done = subprocess.run(['bash', '-c', remove.delete_command(path)],
                              capture_output=True, text=True)
        return done.stdout.strip()

    def test_a_test_instance_gets_no_command(self):
        with mock.patch.object(remove, 'test_mode_enabled', return_value=True):
            with self.assertRaises(remove.Unsafe):
                remove.delete_command('/remote/someone/downloads/Example')

    def test_the_command_deletes_one_old_folder_and_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = f"{tmp}/dl/it's an Old Folder"
            os.makedirs(f"{folder}/sub")
            old = time.time() - OLD
            for name in ('a.mkv', 'sub/b.mkv'):
                Path(f"{folder}/{name}").write_bytes(b'x')
                os.utime(f"{folder}/{name}", (old, old))
            kept = f"{tmp}/library.mkv"
            os.link(f"{folder}/a.mkv", kept)
            beside = f"{tmp}/dl/it's an Old Folder 2"
            os.makedirs(beside)
            self.assertEqual(self.run_delete(folder), remove.DONE)
            self.assertFalse(os.path.exists(folder))
            self.assertTrue(os.path.exists(beside))
            # The library's name for the same file keeps it.
            self.assertEqual(Path(kept).read_bytes(), b'x')
            self.assertEqual(self.run_delete(folder), remove.GONE)

    def test_the_command_leaves_links_and_anything_that_changed_today(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = f"{tmp}/elsewhere"
            os.makedirs(target)
            Path(f"{target}/keep.mkv").write_bytes(b'x')
            os.symlink(target, f"{tmp}/link")
            self.assertEqual(self.run_delete(f"{tmp}/link"), remove.LINK)
            self.assertTrue(os.path.exists(f"{target}/keep.mkv"))
            fresh = f"{tmp}/fresh"
            os.makedirs(fresh)
            Path(f"{fresh}/new.mkv").write_bytes(b'x')
            self.assertEqual(self.run_delete(fresh), remove.RECENT)
            self.assertTrue(os.path.exists(f"{fresh}/new.mkv"))


# ---------------------------------------------------------------- the service


class LocalSession:
    """The remote server: runs each command here, on the scratch folder."""

    def __init__(self):
        self.commands = []
        self.down = False

    def ensure(self):
        if self.down:
            raise RuntimeError('no route to the remote server')
        return self

    def run_command(self, command, timeout=60, max_bytes=0):
        self.commands.append(command)
        done = subprocess.run(['bash', '-c', command], capture_output=True, text=True)
        return done.returncode, done.stdout.strip(), done.stderr.strip()


class FakeQbit:
    def __init__(self, save_path):
        self.save_path = save_path
        self.rows = []
        self.removed = []
        self.asked_private = []
        self.private_now = {}
        self.down = False
        self.keeps_files = False
        #: {hash: whether its files were asked to go with it}
        self.removed_with_files = {}
        #: {hash: the names of its files}; a torrent not here cannot be listed
        self.file_lists = {}
        self.asked_files = []

    def add(self, hash_, name, private=False, **extra):
        row = {'hash': hash_, 'name': name, 'state': 'stalledUP', 'progress': 1.0,
               'save_path': self.save_path, 'content_path': f"{self.save_path}/{name}",
               'added_on': time.time() - OLD - 10, 'completion_on': time.time() - OLD,
               'last_activity': time.time() - 60, 'tracker': 'https://tracker.example/a'}
        if private is not None:
            row['private'] = private
        row.update(extra)
        self.rows.append(row)

    def torrents(self, hashes=()):
        if self.down:
            return Answer(False, error='Could not reach qBittorrent')
        wanted = set(hashes)
        return Answer(True, data=[dict(row) for row in self.rows
                                  if not wanted or row['hash'] in wanted])

    def version(self):
        return Answer(True, data='v5.0.2')

    def preferences(self):
        return Answer(True, data={'save_path': self.save_path})

    def categories(self):
        return Answer(True, data={})

    def transfer_info(self):
        return Answer(True, data={'connection_status': 'connected'})

    def files(self, torrent_hash):
        self.asked_files.append(torrent_hash)
        if torrent_hash not in self.file_lists:
            return Answer(False, error='not listed')
        return Answer(True, data=[{'name': name} for name in self.file_lists[torrent_hash]])

    def is_private(self, torrent_hash, row=None):
        self.asked_private.append(torrent_hash)
        if torrent_hash in self.private_now:
            return self.private_now[torrent_hash]
        return qbit.private_flag(row)

    def remove(self, hashes, delete_files=True):
        for torrent_hash in hashes:
            self.removed.append(torrent_hash)
            self.removed_with_files[torrent_hash] = delete_files
            row = next(r for r in self.rows if r['hash'] == torrent_hash)
            self.rows.remove(row)
            if delete_files and not self.keeps_files:
                shutil.rmtree(row['content_path'], ignore_errors=True)
        return True, 'qBittorrent accepted it'


class FakeSab:
    def __init__(self, complete, incomplete):
        self.complete, self.incomplete = complete, incomplete
        self.jobs = []
        self.slots = []
        self.paused = False
        self.forgotten = []
        self.down = False

    def queue(self, limit=200):
        if self.down:
            return Answer(False, error='Could not reach SABnzbd')
        return Answer(True, data={'version': '4.3.2', 'paused': self.paused,
                                  'slots': list(self.slots), 'status': 'Idle'})

    def history(self):
        return Answer(True, data=[dict(job) for job in self.jobs])

    def folders(self):
        return Answer(True, data={'complete': self.complete, 'incomplete': self.incomplete})

    def category_folders(self, complete):
        return []

    def warnings(self):
        return Answer(True, data=[{'text': 'Disk full! Forcing Pause', 'type': 'WARNING'}])

    def forget(self, job_ids, delete_files=False):
        self.forgotten.append((tuple(job_ids), delete_files))
        self.jobs = [job for job in self.jobs if job['nzo_id'] not in job_ids]
        return True, 'SABnzbd accepted it'


class FakeIndex:
    def __init__(self, adapters):
        self.adapters = adapters

    def _adapter(self, connector_id):
        return self.adapters.get(connector_id)


class FakeAlerts:
    def __init__(self):
        self.open = {}

    def storage_open(self, key, title, message, severity='warning'):
        self.open.setdefault(key, title)

    def storage_clear(self, key):
        self.open.pop(key, None)


class Settings:
    def __init__(self):
        self.alerts = True

    def get_bool(self, key, default=False):
        return self.alerts


class ServiceTests(unittest.TestCase):
    """A scratch remote server: a library, a torrent folder, a usenet folder."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = os.path.realpath(self.tmp.name)
        self.library = f"{root}/media/tv"
        self.torrents = f"{root}/dl/torrents"
        self.complete = f"{root}/dl/usenet/complete"
        self.incomplete = f"{root}/dl/usenet/incomplete"
        for folder in (self.library, self.torrents, self.complete, self.incomplete):
            os.makedirs(folder)

        self.put(f"{self.torrents}/Old.Public/x.mkv", 3000)
        self.put(f"{self.torrents}/Old.Private/y.mkv", 2000)
        self.put(f"{self.torrents}/Linked.Pack/a.mkv", 5000)
        self.put(f"{self.torrents}/Linked.Pack/sample.mkv", 100)
        self.put(f"{self.torrents}/Orphan.Folder/z.mkv", 700)
        self.put(f"{self.complete}/Old.Job/j.mkv", 900)
        self.season = f"{self.library}/Example Show/Season 01"
        os.makedirs(self.season)
        os.link(f"{self.torrents}/Linked.Pack/a.mkv", f"{self.season}/a.mkv")
        self.put(f"{self.season}/b.mkv", 400)

        self.qbit = FakeQbit(self.torrents)
        self.qbit.add('aa', 'Old.Public')
        self.qbit.add('bb', 'Old.Private', private=True)
        self.qbit.add('cc', 'Linked.Pack')
        self.sab = FakeSab(self.complete, self.incomplete)
        self.sab.jobs.append({'nzo_id': 'SABnzbd_nzo_1', 'name': 'Old.Job',
                              'status': 'Completed', 'bytes': 900,
                              'storage': f"{self.complete}/Old.Job",
                              'completed': time.time() - OLD})
        self.orphan = e.folder_key(f"{self.torrents}/Orphan.Folder")

        self.db = DatabaseManager(os.path.join(root, 'downloads.db'))
        self.store = DownloadsStore(self.db)
        self.jobs = RemoteSpaceStore(self.db)
        self.session = LocalSession()
        self.alerts = FakeAlerts()
        self.settings = Settings()
        self.sent = []
        self.clock = None

    @staticmethod
    def put(path, size, age=OLD):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Path(path).write_bytes(b'x' * size)
        moment = time.time() - age
        os.utime(path, (moment, moment))

    def service(self, rehearse=False, adapters=None):
        config = mock.Mock()
        config.get_all_config.return_value = {'TVSHOW_PATH': self.library}
        if adapters is None:
            adapters = {'qbittorrent': self.qbit, 'sabnzbd': self.sab}
        return Downloads(
            config, self.store, self.jobs, index=FakeIndex(adapters), session=self.session,
            alerts=self.alerts, settings=self.settings, notify=self.sent.append,
            test_mode=rehearse, sleep=lambda seconds: None,
            clock=self.clock or (lambda: datetime.now(timezone.utc)))

    def measured(self, **kwargs):
        service = self.service(**kwargs)
        self.assertTrue(service.measure()['ok'])
        return service

    def states(self, service):
        return {item['key']: item['state'] for item in service.overview(refresh=True)['items']}

    def run_and_wait(self, service, keys):
        seen = {item['key']: item['seen'] for item in service.review(keys)['items']}
        job = service.start(keys, seen)
        service._thread.join(15)
        return self.jobs.get_job(job['job_id'])

    # ---- the list

    def test_nothing_is_listed_as_removable_before_a_measurement(self):
        overview = self.service().overview()
        self.assertIsNone(overview['measured_at'])
        self.assertEqual(overview['removable'], {'count': 0, 'bytes': 0})
        self.assertTrue(all(not item['can_pick'] for item in overview['items']))

    def test_the_measurement_sorts_every_download(self):
        service = self.measured()
        self.assertEqual(self.states(service), {
            'qbittorrent:aa': e.LEFTOVER, 'qbittorrent:bb': e.PRIVATE,
            'qbittorrent:cc': e.LIBRARY, self.orphan: e.LEFTOVER,
            'sabnzbd:SABnzbd_nzo_1': e.LEFTOVER})
        overview = service.overview()
        self.assertEqual(overview['removable'], {'count': 3, 'bytes': 3000 + 700 + 900})
        self.assertEqual(overview['old']['count'], 3)
        linked = next(i for i in overview['items'] if i['key'] == 'qbittorrent:cc')
        self.assertEqual(linked['used_by'][0]['title'], 'Example Show')
        self.assertFalse(any(key.startswith('_') for item in overview['items'] for key in item))
        # One command for the whole measurement, and Remote space's figures with it.
        self.assertEqual(len(self.session.commands), 1)
        self.assertEqual(self.jobs.links()['folders'],
                         {f"{self.library}/Example Show": {'1': [2, 5400, 5000]}})

    def shut(self, path):
        """A folder this account cannot look into, until the test is over."""
        os.chmod(path, 0)
        self.addCleanup(os.chmod, path, 0o755)

    @unittest.skipIf(os.geteuid() == 0, 'root can read every folder')
    def test_a_folder_that_could_not_be_read_offers_nothing_for_removal(self):
        for shut, root in ((f"{self.library}/Example Show", self.library),
                           (f"{self.torrents}/Orphan.Folder", self.torrents)):
            service = self.measured()
            seen = {item['key']: item['seen']
                    for item in service.review(['qbittorrent:aa'])['items']}
            links_before = self.jobs.links()['folders']
            os.chmod(shut, 0)
            try:
                answer = service.measure()
                overview = service.overview(refresh=True)
                states = self.states(service)
                with self.assertRaises(Refused):
                    service.start(['qbittorrent:aa'], seen)
            finally:
                os.chmod(shut, 0o755)
            self.assertTrue(answer['ok'])
            self.assertIn('could not be read', answer['message'])
            self.assertEqual(overview['unread_folders'], [root])
            self.assertEqual(overview['removable'], {'count': 0, 'bytes': 0})
            self.assertTrue(all(not item['can_pick'] for item in overview['items']))
            self.assertEqual(states['qbittorrent:aa'], e.UNREAD)
            self.assertEqual(states['qbittorrent:bb'], e.PRIVATE)
            self.assertEqual(states['qbittorrent:cc'], e.UNREAD)
            self.assertEqual(self.qbit.removed, [])
            # What the library still shares is not guessed from half a library.
            if root == self.library:
                self.assertEqual(self.jobs.links()['folders'], links_before)
        service = self.measured()
        self.assertEqual(service.overview()['unread_folders'], [])
        self.assertEqual(self.states(service)['qbittorrent:aa'], e.LEFTOVER)

    @unittest.skipIf(os.geteuid() == 0, 'root can read every folder')
    def test_a_download_is_not_offered_with_a_season_after_a_partial_listing(self):
        self.shut(f"{self.torrents}/Orphan.Folder")
        service = self.measured()
        plan, ids = self.plan()
        service.holders([plan], ids)
        self.assertEqual([row['action'] for row in plan['downloads']], ['keep'])

    def test_a_download_folder_not_made_yet_is_not_an_unread_one(self):
        shutil.rmtree(self.complete)
        self.assertEqual(self.measured().overview()['unread_folders'], [])

    def test_a_client_that_did_not_answer_keeps_the_last_measurement(self):
        service = self.measured()
        at = self.store.measure_at()
        self.qbit.down = True
        again = service.measure()
        self.assertFalse(again['ok'])
        self.assertIn('qBittorrent did not answer', again['message'])
        self.assertEqual(self.store.measure_at(), at)
        states = self.states(service)
        # Its torrents are not listed, and its folders are not offered as nobody's.
        self.assertNotIn('qbittorrent:aa', states)
        self.assertEqual(states[e.folder_key(f"{self.torrents}/Old.Private")], e.UNREAD)
        self.assertEqual(states['sabnzbd:SABnzbd_nzo_1'], e.LEFTOVER)

    def test_a_person_can_measure_only_every_ten_minutes(self):
        service = self.measured()
        with self.assertRaises(Refused) as refused:
            service.measure_now()
        self.assertEqual(refused.exception.status, 429)

    def test_it_says_measuring_from_the_press_until_it_is_done(self):
        """The clients are asked first. A page told "no" meanwhile stops looking."""
        service = self.service()
        service.scheduler = mock.Mock()
        self.assertFalse(service.overview()['measuring'])
        service.measure_now()
        self.assertTrue(service.overview()['measuring'])
        service.check()
        self.assertFalse(service.overview()['measuring'])

    def test_the_scheduler_measures_only_when_one_is_due(self):
        service = self.service()
        service.check()
        self.assertEqual(len(self.session.commands), 1)
        service.check()
        self.assertEqual(len(self.session.commands), 1)
        # With no client connected, nothing is measured by itself.
        other = Downloads(mock.Mock(), DownloadsStore(DatabaseManager(
            os.path.join(self.tmp.name, 'other.db'))), self.jobs, index=FakeIndex({}),
            session=self.session)
        other.check()
        self.assertEqual(len(self.session.commands), 1)

    def test_an_unknown_tracker_type_is_asked_in_the_background_and_remembered(self):
        self.qbit.rows[0].pop('private')
        service = self.measured()
        self.assertEqual(self.states(service)['qbittorrent:aa'], e.UNCHECKED)
        self.assertEqual(self.qbit.asked_private, [])       # never while a page waits
        self.qbit.private_now['aa'] = True
        service.check()
        self.assertEqual(self.qbit.asked_private, ['aa'])
        self.assertEqual(self.states(service)['qbittorrent:aa'], e.PRIVATE)
        service.check()
        self.assertEqual(self.qbit.asked_private, ['aa'])

    def test_what_was_kept_about_a_torrent_goes_when_qbittorrent_drops_it(self):
        self.loose('dd', self.torrents)
        self.qbit.file_lists['dd'] = ['loose.mkv']
        self.store.set_privacy('dd', False)
        self.store.set_privacy('zz', False)          # qBittorrent no longer has it
        service = self.measured()
        service._file_names['zz'] = ['old.mkv']
        service.check()
        self.assertEqual(self.store.privacy(), {'dd': False})
        self.assertEqual(sorted(service._file_names), ['dd'])
        # A client that does not answer, or answers with nothing, forgets nothing.
        self.qbit.down = True
        service.check()
        self.qbit.down = False
        self.qbit.rows = []
        service.check()
        self.assertEqual(self.store.privacy(), {'dd': False})

    # ---- the review and the run

    def test_the_review_reads_each_download_again(self):
        service = self.measured()
        self.put(f"{self.torrents}/Orphan.Folder/new.mkv", 50, age=60)
        review = service.review(['qbittorrent:aa', 'qbittorrent:bb', self.orphan, 'nothing:1'])
        public, private, orphan, unknown = review['items']
        self.assertEqual((public['stop'], public['frees_bytes']), ('', 3000))
        self.assertIn('Private tracker', private['stop'])
        self.assertIn('changed in the last 24 hours', orphan['stop'])
        self.assertTrue(unknown['gone'])
        self.assertEqual(review['totals'], {'count': 1, 'bytes': 3000, 'frees_bytes': 3000,
                                            'stays_bytes': 0, 'seeding_bytes': 0,
                                            'seeding_known': True})
        self.assertEqual(self.qbit.removed, [])

    def test_a_run_removes_what_was_picked_and_never_the_private_one(self):
        service = self.measured()
        keys = ['qbittorrent:aa', 'qbittorrent:bb', self.orphan, 'sabnzbd:SABnzbd_nzo_1']
        job = self.run_and_wait(service, keys)
        self.assertEqual(job['kind'], KIND_DOWNLOADS)
        self.assertEqual([item['status'] for item in job['items']],
                         ['deleted', 'skipped', 'deleted', 'deleted'])
        self.assertEqual(job['freed_bytes'], 3000 + 700 + 900)
        self.assertEqual(self.qbit.removed, ['aa'])
        self.assertFalse(os.path.exists(f"{self.torrents}/Old.Public"))
        self.assertFalse(os.path.exists(f"{self.torrents}/Orphan.Folder"))
        self.assertFalse(os.path.exists(f"{self.complete}/Old.Job"))
        self.assertEqual(self.sab.forgotten, [(('SABnzbd_nzo_1',), False)])
        # Kept: the private torrent, the pack the library uses, the library itself.
        self.assertTrue(os.path.exists(f"{self.torrents}/Old.Private/y.mkv"))
        self.assertTrue(os.path.exists(f"{self.torrents}/Linked.Pack/a.mkv"))
        self.assertTrue(os.path.exists(f"{self.season}/a.mkv"))
        self.assertTrue(os.path.exists(f"{self.season}/b.mkv"))
        self.assertEqual([event.key for event in self.sent], ['storage.cleanup'])
        self.assertIn('3 leftover downloads', self.sent[0].summary)

    # ---- torrents that seed the same files

    def test_two_torrents_on_the_same_files_are_both_read_and_counted_once(self):
        self.qbit.add('dd', 'Old.Public', tracker='https://other.example/a')
        service = self.measured()
        overview = service.overview()
        both = {item['key']: item for item in overview['items']
                if item['key'] in ('qbittorrent:aa', 'qbittorrent:dd')}
        self.assertEqual({item['state'] for item in both.values()}, {e.LEFTOVER})
        self.assertEqual([item['files'] for item in both.values()], [1, 1])
        self.assertEqual([item['shared_with'] for item in both.values()], [1, 1])
        self.assertIn('1 other torrent seeds the same files', both['qbittorrent:aa']['why'])
        # The space is on one of them, so the totals are not doubled.
        self.assertEqual(sorted(item['frees_bytes'] for item in both.values()), [0, 3000])
        self.assertEqual(overview['removable'], {'count': 4, 'bytes': 3000 + 700 + 900})
        # Reviewed alone, it frees nothing: the other one still seeds the files.
        alone = service.review(['qbittorrent:aa'])
        self.assertEqual(alone['totals']['frees_bytes'], 0)
        self.assertIn('still seeds the same files', alone['items'][0]['warnings'][0]['text'])
        together = service.review(['qbittorrent:aa', 'qbittorrent:dd'])
        self.assertEqual(together['totals']['frees_bytes'], 3000)

    def test_files_stay_until_the_last_torrent_seeding_them_is_removed(self):
        self.qbit.add('dd', 'Old.Public', tracker='https://other.example/a')
        service = self.measured()
        job = self.run_and_wait(service, ['qbittorrent:aa'])
        self.assertEqual(job['items'][0]['status'], 'deleted')
        self.assertIn('Its files stay', job['items'][0]['message'])
        self.assertEqual(job['freed_bytes'], 0)
        self.assertEqual(self.qbit.removed_with_files, {'aa': False})
        self.assertTrue(os.path.exists(f"{self.torrents}/Old.Public/x.mkv"))
        # The last one takes the files with it.
        job = self.run_and_wait(service, ['qbittorrent:dd'])
        self.assertEqual(job['items'][0]['status'], 'deleted')
        self.assertEqual(job['freed_bytes'], 3000)
        self.assertEqual(self.qbit.removed_with_files, {'aa': False, 'dd': True})
        self.assertFalse(os.path.exists(f"{self.torrents}/Old.Public"))

    def test_a_group_picked_together_frees_its_files_once(self):
        self.qbit.add('dd', 'Old.Public', tracker='https://other.example/a')
        service = self.measured()
        job = self.run_and_wait(service, ['qbittorrent:aa', 'qbittorrent:dd'])
        self.assertEqual([item['status'] for item in job['items']], ['deleted', 'deleted'])
        self.assertEqual(job['freed_bytes'], 3000)
        self.assertEqual(self.qbit.removed_with_files, {'aa': False, 'dd': True})
        self.assertFalse(os.path.exists(f"{self.torrents}/Old.Public"))

    def test_a_public_torrent_on_a_private_torrents_files_is_kept(self):
        self.qbit.add('dd', 'Old.Private', tracker='https://other.example/a')
        service = self.measured()
        overview = service.overview()
        public = next(i for i in overview['items'] if i['key'] == 'qbittorrent:dd')
        self.assertEqual(public['state'], e.PRIVATE)
        self.assertFalse(public['can_pick'])
        self.assertIn('A private torrent seeds the same files', public['why'])
        with self.assertRaises(Refused):
            service.start(['qbittorrent:dd'], {})
        # And if it were ever asked for, the files would still stay.
        entry = service._current()['by_key']['qbittorrent:dd']
        done, _words, kept = service._remove(entry)
        self.assertTrue(done and kept)
        self.assertEqual(self.qbit.removed_with_files, {'dd': False})
        self.assertTrue(os.path.exists(f"{self.torrents}/Old.Private/y.mkv"))

    def test_a_single_file_inside_another_torrents_folder_counts_as_shared(self):
        self.qbit.add('dd', 'One.Episode',
                      content_path=f"{self.torrents}/Old.Private/y.mkv")
        service = self.measured()
        states = self.states(service)
        self.assertEqual(states['qbittorrent:dd'], e.PRIVATE)
        self.assertEqual(states['qbittorrent:bb'], e.PRIVATE)

    def loose(self, hash_, folder, **extra):
        """A torrent with no folder of its own: its files sit loose in `folder`."""
        self.qbit.add(hash_, 'Loose.Files', save_path=folder, content_path=folder, **extra)

    def test_a_loose_torrent_that_cannot_be_listed_keeps_the_files_it_may_share(self):
        service = self.measured()
        entry = service._current()['by_key']['qbittorrent:aa']
        # Added after the list was read, into the same folder, private, and
        # qBittorrent will not list its files.
        self.loose('dd', f"{self.torrents}/Old.Public", private=True)
        done, _words, kept = service._remove(entry)
        self.assertTrue(done and kept)
        self.assertEqual(self.qbit.asked_files, ['dd'])
        self.assertEqual(self.qbit.removed_with_files, {'aa': False})
        self.assertTrue(os.path.exists(f"{self.torrents}/Old.Public/x.mkv"))

    def test_a_loose_torrent_is_listed_on_the_spot_before_files_are_deleted(self):
        service = self.measured()
        entry = service._current()['by_key']['qbittorrent:aa']
        self.loose('dd', f"{self.torrents}/Old.Public")
        self.qbit.file_lists['dd'] = ['x.mkv']
        done, _words, kept = service._remove(entry)
        self.assertTrue(done and kept)
        self.assertEqual(self.qbit.removed_with_files, {'aa': False})

    def test_a_loose_torrent_with_other_files_does_not_keep_these(self):
        service = self.measured()
        entry = service._current()['by_key']['qbittorrent:aa']
        self.loose('dd', self.torrents)
        self.qbit.file_lists['dd'] = ['somewhere.else.mkv']
        self.loose('ee', f"{self.complete}")         # nowhere near: never asked
        done, _words, kept = service._remove(entry)
        self.assertTrue(done)
        self.assertFalse(kept)
        self.assertEqual(self.qbit.asked_files, ['dd'])
        self.assertEqual(self.qbit.removed_with_files, {'aa': True})

    def test_a_moved_torrent_is_read_where_it_is_now(self):
        self.loose('dd', self.torrents)
        self.qbit.file_lists['dd'] = ['x.mkv']
        service = self.measured()
        entry = service._current()['by_key']['qbittorrent:aa']
        asked = len(self.qbit.asked_files)
        # Moved into this torrent's folder since its files were listed.
        self.qbit.rows[-1].update(save_path=f"{self.torrents}/Old.Public",
                                  content_path=f"{self.torrents}/Old.Public")
        done, _words, kept = service._remove(entry)
        self.assertTrue(done and kept)
        self.assertEqual(len(self.qbit.asked_files), asked)     # the names were kept

    # ---- torrents and jobs with nothing on the disk

    def test_a_torrent_whose_files_are_missing_is_stuck_and_can_be_taken_off(self):
        self.qbit.add('dd', 'Gone.Public', state='missingFiles')
        self.qbit.add('ee', 'Gone.Private', state='missingFiles', private=True)
        service = self.measured()
        states = self.states(service)
        self.assertEqual(states['qbittorrent:dd'], e.STUCK)
        self.assertEqual(states['qbittorrent:ee'], e.PRIVATE)
        review = service.review(['qbittorrent:dd'])['items'][0]
        self.assertFalse(review['gone'])
        self.assertIn('no files on the remote server', review['does'])
        job = self.run_and_wait(service, ['qbittorrent:dd', 'qbittorrent:ee'])
        self.assertEqual([item['status'] for item in job['items']], ['deleted', 'skipped'])
        self.assertEqual(self.qbit.removed, ['dd'])
        self.assertEqual(job['freed_bytes'], 0)

    def test_a_download_that_never_got_a_file_is_judged_by_its_client(self):
        self.qbit.add('dd', 'Just.Added', state='stalledDL', progress=0.0,
                      completion_on=-1, last_activity=time.time() - 3600)
        self.qbit.add('ee', 'Dead.Since', state='stalledDL', progress=0.0, completion_on=-1,
                      last_activity=time.time() - 30 * 86400)
        states = self.states(self.measured())
        self.assertEqual(states['qbittorrent:dd'], e.BUSY)
        self.assertEqual(states['qbittorrent:ee'], e.STUCK)

    def test_a_finished_job_that_left_nothing_behind_is_not_listed(self):
        self.sab.jobs.append({'nzo_id': 'SABnzbd_nzo_2', 'name': 'Imported.Job',
                              'status': 'Completed', 'bytes': 900,
                              'storage': f"{self.complete}/tv/Imported.Job",
                              'completed': time.time() - OLD})
        service = self.measured()
        self.assertNotIn('sabnzbd:SABnzbd_nzo_2', self.states(service))
        self.assertEqual(service.overview()['counts'][e.UNREAD], 0)

    def test_test_mode_checks_everything_and_changes_nothing(self):
        service = self.measured(rehearse=True)
        job = self.run_and_wait(service, ['qbittorrent:aa', self.orphan])
        self.assertTrue(job['rehearsal'])
        self.assertEqual([item['status'] for item in job['items']], ['rehearsed', 'rehearsed'])
        self.assertEqual(self.qbit.removed, [])
        self.assertTrue(os.path.exists(f"{self.torrents}/Old.Public/x.mkv"))
        self.assertTrue(os.path.exists(f"{self.torrents}/Orphan.Folder/z.mkv"))
        self.assertEqual(self.sent, [])
        self.assertFalse(any(' rm ' in command for command in self.session.commands))

    def test_only_private_or_used_downloads_start_nothing(self):
        service = self.measured()
        with self.assertRaises(Refused) as refused:
            service.start(['qbittorrent:bb', 'qbittorrent:cc'], {})
        self.assertIn('Private tracker', refused.exception.message)
        self.assertIsNone(self.jobs.latest_job())

    def test_a_download_that_changed_since_the_review_is_refused(self):
        service = self.measured()
        seen = {item['key']: item['seen']
                for item in service.review(['qbittorrent:aa'])['items']}
        self.put(f"{self.torrents}/Old.Public/more.mkv", 10)
        with self.assertRaises(Refused) as refused:
            service.start(['qbittorrent:aa'], seen)
        self.assertEqual(refused.exception.code, 'REVIEW_CHANGED')
        with self.assertRaises(Refused):
            service.start(['qbittorrent:aa'], {})        # never reviewed at all
        self.assertEqual(self.qbit.removed, [])

    def test_a_torrent_found_private_at_the_last_moment_is_kept(self):
        service = self.measured()
        self.qbit.private_now['aa'] = True
        job = self.run_and_wait(service, ['qbittorrent:aa'])
        self.assertEqual(job['items'][0]['status'], 'failed')
        self.assertIn('private', job['items'][0]['message'])
        self.assertEqual(self.qbit.removed, [])
        self.assertTrue(os.path.exists(f"{self.torrents}/Old.Public/x.mkv"))

    def test_an_answer_kept_from_before_is_not_used_to_delete_by(self):
        # An older qBittorrent: no flag on the row, so it was asked once and
        # the answer was kept. At the removal it gives no clear answer.
        self.qbit.rows[0].pop('private')
        self.store.set_privacy('aa', False)
        service = self.measured()
        self.assertEqual(self.states(service)['qbittorrent:aa'], e.LEFTOVER)
        self.qbit.private_now['aa'] = None
        job = self.run_and_wait(service, ['qbittorrent:aa'])
        self.assertEqual(job['items'][0]['status'], 'failed')
        self.assertIn('could not be confirmed as public', job['items'][0]['message'])
        self.assertEqual(self.qbit.removed, [])
        self.assertTrue(os.path.exists(f"{self.torrents}/Old.Public/x.mkv"))

    def test_a_torrent_that_changed_today_is_left_alone_in_the_review(self):
        service = self.measured()
        self.put(f"{self.torrents}/Old.Public/new.mkv", 50, age=60)
        item = service.review(['qbittorrent:aa'])['items'][0]
        self.assertEqual(item['state'], e.BUSY)
        self.assertIn('changed in the last 24 hours', item['stop'])
        with self.assertRaises(Refused):
            service.start(['qbittorrent:aa'], {'qbittorrent:aa': item['seen']})
        self.assertEqual(self.qbit.removed, [])

    def test_a_folder_named_like_a_release_group_is_deleted_and_only_that_one(self):
        name = '[Group] Example Show - 01 [1080p]'
        self.put(f"{self.torrents}/{name}/z.mkv", 600)
        self.put(f"{self.torrents}/G/z.mkv", 10)
        service = self.measured()
        key = e.folder_key(f"{self.torrents}/{name}")
        self.assertEqual(service.review([key])['items'][0]['stop'], '')
        job = self.run_and_wait(service, [key])
        self.assertEqual(job['items'][0]['status'], 'deleted')
        self.assertEqual(job['freed_bytes'], 600)
        self.assertFalse(os.path.exists(f"{self.torrents}/{name}"))
        self.assertTrue(os.path.exists(f"{self.torrents}/G/z.mkv"))

    def test_a_folder_dragoncp_would_refuse_is_said_in_the_review(self):
        self.put(f"{self.torrents}/Odd*Name/z.mkv", 600)
        service = self.measured()
        key = e.folder_key(f"{self.torrents}/Odd*Name")
        item = service.review([key])['items'][0]
        self.assertIn('DragonCP will not delete it', item['stop'])
        with self.assertRaises(Refused):
            service.start([key], {key: item['seen']})
        self.assertTrue(os.path.exists(f"{self.torrents}/Odd*Name/z.mkv"))

    def test_a_failed_job_is_not_touched_when_its_folder_would_be_refused(self):
        self.put(f"{self.complete}/Failed*Job/part.mkv", 300)
        self.sab.jobs.append({'nzo_id': 'SABnzbd_nzo_9', 'name': 'Failed*Job',
                              'status': 'Failed', 'bytes': 300,
                              'storage': f"{self.complete}/Failed*Job",
                              'completed': time.time() - OLD})
        service = self.measured()
        entry = service._current()['by_key']['sabnzbd:SABnzbd_nzo_9']
        done, words, _kept = service._remove(entry)
        self.assertFalse(done)
        self.assertIn('DragonCP will not delete it', words)
        # SABnzbd was never asked: nothing is half removed.
        self.assertEqual(self.sab.forgotten, [])
        self.assertTrue(os.path.exists(f"{self.complete}/Failed*Job/part.mkv"))

    def test_a_removal_that_left_its_files_is_not_called_done(self):
        service = self.measured()
        self.qbit.keeps_files = True
        job = self.run_and_wait(service, ['qbittorrent:aa'])
        self.assertEqual(job['items'][0]['status'], 'failed')
        self.assertIn('still on the remote server', job['items'][0]['message'])
        self.assertEqual(job['freed_bytes'], 0)

    def silent_after_the_removal(self):
        """qBittorrent accepts the removal, then answers nothing more."""
        accept = self.qbit.remove

        def remove_and_go(hashes, delete_files=True):
            done = accept(hashes, delete_files)
            self.qbit.down = True
            return done
        self.qbit.remove = remove_and_go

    def test_a_removal_that_kept_the_files_is_not_done_until_qbittorrent_says_so(self):
        self.qbit.add('dd', 'Old.Public')           # seeds the same files
        service = self.measured()
        self.silent_after_the_removal()
        with mock.patch('services.downloads.service.record_failure') as failed, \
                mock.patch('services.downloads.service.record') as done:
            job = self.run_and_wait(service, ['qbittorrent:aa'])
        item = job['items'][0]
        self.assertEqual(item['status'], 'failed')
        self.assertIn('could not be confirmed', item['message'])
        self.assertIn('qBittorrent did not answer', item['message'])
        self.assertEqual(job['freed_bytes'], 0)
        self.assertIn('Could not confirm', failed.call_args.args[1])
        self.assertNotIn('storage.download_remove', [call.args[0] for call in done.call_args_list])

    def test_a_holder_taken_off_without_an_answer_afterwards_is_not_called_removed(self):
        self.qbit.add('dd', 'Linked.Pack', private=True)    # so its files stay
        service = self.measured()
        os.remove(f"{self.season}/a.mkv")
        entry = service._current(refresh=True)['by_key']['qbittorrent:cc']
        entry.update(state=e.LEFTOVER, private=False)
        self.silent_after_the_removal()
        with mock.patch('services.downloads.service.record_failure') as failed:
            answer = service.remove_holder('qbittorrent:cc', False)
        self.assertEqual(self.qbit.removed_with_files, {'cc': False})
        self.assertEqual(answer['status'], 'failed')
        self.assertIn('could not be confirmed', answer['words'])
        self.assertTrue(failed.call_args.kwargs['detail']['unconfirmed'])

    # ---- torrents that seed from the library folder itself

    def in_place(self, hash_, **extra):
        self.qbit.add(hash_, 'Example Show', save_path=self.library,
                      content_path=f"{self.library}/Example Show", **extra)

    def test_a_torrent_seeding_the_library_files_themselves_is_named(self):
        paths = [f"{self.season}/a.mkv", f"{self.season}/b.mkv"]
        service = self.service()
        self.assertEqual(service.seeding_in_place(paths), ([], ''))
        self.in_place('dd')
        self.qbit.file_lists['dd'] = ['Example Show/Season 01/a.mkv']
        (found,), why = service.seeding_in_place(paths)
        self.assertEqual((found['name'], found['paths'], found['private'], why),
                         ('Example Show', {paths[0]}, False, ''))
        # Its files are elsewhere in that folder: not these.
        self.assertEqual(service.seeding_in_place(paths[1:]), ([], ''))
        # A file list that cannot be read counts as holding them.
        self.qbit.file_lists.clear()
        self.assertEqual(service.seeding_in_place(paths)[0][0]['paths'], set(paths))

    def test_only_a_torrent_public_beyond_doubt_is_called_public(self):
        self.in_place('dd', private=None)
        service = self.service()
        for now, expected in ((None, True), (True, True), (False, False)):
            self.qbit.private_now['dd'] = now
            found, _why = service.seeding_in_place([f"{self.season}/a.mkv"])
            self.assertEqual(found[0]['private'], expected, now)

    def test_a_silent_qbittorrent_is_not_an_answer_about_library_files(self):
        self.qbit.down = True
        found, why = self.service().seeding_in_place([f"{self.season}/a.mkv"])
        self.assertEqual(found, [])
        self.assertIn('qBittorrent did not answer', why)
        nothing = self.service(adapters={'sabnzbd': self.sab})
        self.assertEqual(nothing.seeding_in_place([f"{self.season}/a.mkv"]), ([], ''))

    def test_a_stuck_torrent_inside_the_library_never_takes_its_files_with_it(self):
        self.in_place('dd', state='error')
        self.qbit.file_lists['dd'] = ['Example Show/Season 01/a.mkv']
        service = self.measured()
        job = self.run_and_wait(service, ['qbittorrent:dd'])
        self.assertEqual(self.qbit.removed_with_files, {'dd': False})
        self.assertIn('inside a library folder', job['items'][0]['message'])
        self.assertTrue(os.path.exists(f"{self.season}/a.mkv"))

    def test_a_folder_a_client_started_using_is_not_deleted(self):
        service = self.measured()
        seen = {item['key']: item['seen'] for item in service.review([self.orphan])['items']}
        with mock.patch('services.downloads.service.threading.Thread') as thread:
            job = service.start([self.orphan], seen)
        # A torrent is added into that folder before the run reaches it.
        self.qbit.add('dd', 'Orphan.Folder')
        service._built = None
        service._run(*thread.call_args.kwargs['args'])
        item = self.jobs.get_job(job['job_id'])['items'][0]
        self.assertEqual(item['status'], 'skipped')
        self.assertTrue(os.path.exists(f"{self.torrents}/Orphan.Folder/z.mkv"))

    def test_one_run_at_a_time_with_remote_space(self):
        service = self.measured()
        self.jobs.create_job({'job_id': 'library-run', 'status': 'running', 'items': []})
        with self.assertRaises(Refused) as refused:
            service.start(['qbittorrent:aa'], {})
        self.assertEqual(refused.exception.status, 409)

    # ---- downloads that hold a season being deleted on the Library tab

    def plan(self):
        paths = [f"{self.season}/a.mkv", f"{self.season}/b.mkv"]
        ids = {path: f"{os.stat(path).st_dev}:{os.stat(path).st_ino}" for path in paths}
        return {'key': 'sonarr:900:1', '_paths': paths}, ids

    def test_the_download_holding_a_season_is_offered_with_it(self):
        service = self.measured()
        plan, ids = self.plan()
        self.assertEqual(service.holders([plan], ids), {'known': True, 'why': ''})
        holder, = plan['downloads']
        self.assertEqual((holder['key'], holder['action'], holder['bytes']),
                         ('qbittorrent:cc', 'remove', 5100))
        # A private one is shown and kept.
        self.qbit.rows[2]['private'] = True
        service.holders([plan], ids)
        self.assertEqual((plan['downloads'][0]['action'], plan['downloads'][0]['why']),
                         ('keep', 'Private tracker: kept seeding.'))

    def test_a_download_another_season_uses_is_kept(self):
        other = f"{self.library}/Example Show/Season 02"
        os.makedirs(other)
        os.link(f"{self.torrents}/Linked.Pack/sample.mkv", f"{other}/c.mkv")
        service = self.measured()
        plan, ids = self.plan()
        service.holders([plan], ids)
        self.assertEqual(plan['downloads'][0]['action'], 'keep')
        self.assertIn('not in this cleanup', plan['downloads'][0]['why'])

    def test_a_season_the_cleanup_stops_on_still_uses_its_download(self):
        other = f"{self.library}/Example Show/Season 02"
        os.makedirs(other)
        os.link(f"{self.torrents}/Linked.Pack/sample.mkv", f"{other}/c.mkv")
        service = self.measured()
        plan, ids = self.plan()
        ids[f"{other}/c.mkv"] = (f"{os.stat(f'{other}/c.mkv').st_dev}:"
                                 f"{os.stat(f'{other}/c.mkv').st_ino}")
        second = {'key': 'sonarr:900:2', '_paths': [f"{other}/c.mkv"], 'stop': '', 'gone': False}
        service.holders([plan, second], ids)
        self.assertEqual(plan['downloads'][0]['action'], 'remove')
        # The second season is in the review but will not be deleted.
        for left in ({'stop': 'Still airing.'}, {'gone': True}):
            stopped = dict(second, **left)
            service.holders([plan, stopped], ids)
            self.assertEqual(plan['downloads'][0]['action'], 'keep')
            self.assertIn('not in this cleanup', plan['downloads'][0]['why'])

    def test_a_holder_goes_only_after_its_library_files_are_gone(self):
        service = self.measured()
        waiting = service.remove_holder('qbittorrent:cc', False)
        self.assertEqual(waiting['status'], 'pending')
        self.assertEqual(self.qbit.removed, [])
        os.remove(f"{self.season}/a.mkv")           # what Sonarr's delete does
        self.assertEqual(service.remove_holder('qbittorrent:cc', True)['status'], 'rehearsed')
        self.assertEqual(self.qbit.removed, [])
        done = service.remove_holder('qbittorrent:cc', False)
        self.assertEqual((done['status'], done['freed']), ('removed', 5100))
        self.assertEqual(self.qbit.removed, ['cc'])
        self.assertEqual(service.remove_holder('qbittorrent:bb', False)['status'], 'kept')

    # ---- cross-seeds on hard links, each torrent in a folder of its own

    def copy(self, private=False):
        """A second torrent with hard links to the pack's file, as a cross-seed tool makes."""
        os.makedirs(f"{self.torrents}/Linked.Copy")
        os.link(f"{self.torrents}/Linked.Pack/a.mkv", f"{self.torrents}/Linked.Copy/a.mkv")
        self.qbit.add('dd', 'Linked.Copy', private=private)

    def test_hard_linked_downloads_know_each_other(self):
        self.copy()
        service = self.measured()
        items = {item['key']: item for item in service.overview()['items']}
        self.assertEqual((items['qbittorrent:cc']['linked_with'],
                          items['qbittorrent:dd']['linked_with']), (1, 1))
        self.assertEqual(items['qbittorrent:cc']['shared_with'], 0)
        details = service.details('qbittorrent:cc')
        self.assertEqual([(other['key'], other['how']) for other in details['linked']],
                         [('qbittorrent:dd', 'links')])
        self.assertEqual(details['shared'], [])

    def test_a_season_on_two_hard_linked_torrents_is_counted_once(self):
        self.copy()
        service = self.measured()
        plan, ids = self.plan()
        service.holders([plan], ids)
        rows = {row['key']: row for row in plan['downloads']}
        self.assertEqual({key: row['action'] for key, row in rows.items()},
                         {'qbittorrent:cc': 'remove', 'qbittorrent:dd': 'remove'})
        self.assertEqual(rows['qbittorrent:cc']['linked_keys'], ['qbittorrent:dd'])
        self.assertEqual(rows['qbittorrent:cc']['linked_kept'], 0)
        self.assertEqual(rows['qbittorrent:dd']['linked_keys'], ['qbittorrent:cc'])
        self.assertEqual(rows['qbittorrent:cc']['shared_keys'], [])
        # The file both hold is freed once, when both have gone.
        self.assertEqual(sorted(row['bytes'] for row in rows.values()), [0, 5100])

    def test_two_hard_linked_torrents_both_go_with_their_season(self):
        self.copy()
        service = self.measured()
        # The season still has its name for the file: nothing goes yet.
        self.assertEqual(service.remove_holder('qbittorrent:cc', False)['status'], 'pending')
        os.remove(f"{self.season}/a.mkv")           # what Sonarr's delete does
        first = service.remove_holder('qbittorrent:cc', False)
        self.assertEqual((first['status'], first['freed']), ('removed', 100))
        self.assertFalse(os.path.exists(f"{self.torrents}/Linked.Pack"))
        self.assertTrue(os.path.exists(f"{self.torrents}/Linked.Copy/a.mkv"))
        second = service.remove_holder('qbittorrent:dd', False)
        self.assertEqual((second['status'], second['freed']), ('removed', 5000))
        self.assertEqual(self.qbit.removed_with_files, {'cc': True, 'dd': True})

    def test_a_private_torrent_on_hard_links_keeps_the_space_and_its_files(self):
        self.copy(private=True)
        service = self.measured()
        plan, ids = self.plan()
        service.holders([plan], ids)
        rows = {row['key']: row for row in plan['downloads']}
        self.assertEqual((rows['qbittorrent:dd']['action'], rows['qbittorrent:dd']['bytes']),
                         ('keep', 0))
        # The public one can go, and frees only what is its alone.
        self.assertEqual((rows['qbittorrent:cc']['action'], rows['qbittorrent:cc']['bytes'],
                          rows['qbittorrent:cc']['linked_keys'],
                          rows['qbittorrent:cc']['linked_kept']),
                         ('remove', 100, [], 1))
        os.remove(f"{self.season}/a.mkv")
        done = service.remove_holder('qbittorrent:cc', False)
        self.assertEqual((done['status'], done['freed']), ('removed', 100))
        self.assertEqual(service.remove_holder('qbittorrent:dd', False)['status'], 'kept')
        self.assertEqual(self.qbit.removed, ['cc'])
        self.assertTrue(os.path.exists(f"{self.torrents}/Linked.Copy/a.mkv"))

    def test_a_name_no_download_accounts_for_still_holds_a_torrent_back(self):
        self.copy()
        elsewhere = f"{os.path.dirname(self.torrents)}/kept-by-hand"
        os.makedirs(elsewhere)
        os.link(f"{self.torrents}/Linked.Pack/a.mkv", f"{elsewhere}/a.mkv")
        service = self.measured()
        os.remove(f"{self.season}/a.mkv")
        self.assertEqual(service.remove_holder('qbittorrent:cc', False)['status'], 'pending')
        self.assertEqual(self.qbit.removed, [])

    def test_the_review_says_what_really_stays_of_a_cross_seed(self):
        self.qbit.add('dd', 'Old.Public')
        service = self.measured()
        both = service.review(['qbittorrent:aa', 'qbittorrent:dd'])['totals']
        self.assertEqual((both['bytes'], both['frees_bytes'], both['stays_bytes']),
                         (6000, 3000, 0))
        one = service.review(['qbittorrent:aa'])['totals']
        self.assertEqual((one['frees_bytes'], one['stays_bytes']), (0, 3000))
        held = service.review([self.orphan])['totals']
        self.assertEqual(held['stays_bytes'], 0)

    # ---- health

    def at(self, minutes):
        return self.start + timedelta(minutes=minutes)

    def test_a_client_down_for_half_an_hour_is_announced_once(self):
        self.start = datetime.now(timezone.utc)
        now = [self.start]
        self.clock = lambda: now[0]
        service = self.service()
        self.qbit.down = True
        for minutes in (0, 15):
            now[0] = self.at(minutes)
            service.check()
        self.assertEqual(self.sent, [])
        self.assertEqual(service.health()[0]['kind'], 'down')
        for minutes in (30, 45):
            now[0] = self.at(minutes)
            service.check()
        self.assertEqual([event.key for event in self.sent], ['downloads.client_down'])
        self.assertEqual(self.sent[0].title, 'qBittorrent is not answering')
        self.assertIn('client_down:qbittorrent', self.alerts.open)
        self.qbit.down = False
        now[0] = self.at(60)
        service.check()
        self.assertEqual([event.key for event in self.sent],
                         ['downloads.client_down', 'downloads.client_recovered'])
        # Only the one an alert was opened for leads to the alerts.
        self.assertEqual([event.link_path for event in self.sent], ['/notifications', ''])
        self.assertEqual(self.alerts.open, {})
        self.assertEqual(service.health(), [])

    def test_missing_files_are_listed_but_only_real_errors_are_announced(self):
        self.start = datetime.now(timezone.utc)
        now = [self.start]
        self.clock = lambda: now[0]
        self.qbit.add('dd', 'Gone.Public', state='missingFiles')
        service = self.service()
        for minutes in (0, 15, 30, 45):
            now[0] = self.at(minutes)
            service.check()
        self.assertEqual(self.sent, [])
        self.assertEqual(service.health(), [])
        self.qbit.add('ee', 'Broken.Public', state='error')
        for minutes in (60, 75, 90, 105):
            now[0] = self.at(minutes)
            service.check()
        self.assertEqual([event.key for event in self.sent], ['downloads.client_problem'])
        self.assertIn('1 torrent in error', self.sent[0].title)

    def test_a_paused_client_with_jobs_waiting_is_announced(self):
        self.start = datetime.now(timezone.utc)
        now = [self.start]
        self.clock = lambda: now[0]
        service = self.service()
        self.sab.paused = True
        service.check()
        self.assertEqual(service.health(), [])      # paused with nothing waiting is a choice
        self.sab.slots = [{'filename': 'Arriving.Job', 'nzo_id': 'x'}]
        for minutes in (15, 30, 45, 60):
            now[0] = self.at(minutes)
            service.check()
        self.assertEqual([event.key for event in self.sent], ['downloads.client_problem'])
        self.assertIn('Disk full', self.sent[0].summary)
        self.settings.alerts = False
        self.sab.paused = False
        now[0] = self.at(75)
        service.check()
        self.assertEqual(len(self.sent), 1)         # alerts off: nothing more is sent
        self.assertEqual(self.alerts.open, {})

    # ---- the totals

    def test_the_totals_feed_the_dashboard_and_the_storage_reminder(self):
        big = f"{self.torrents}/Old.Public/x.mkv"
        os.truncate(big, 3 * GIB)
        os.utime(big, (time.time() - OLD, time.time() - OLD))
        service = self.measured()
        self.assertIsNone(service.reminder_hint())  # nothing worked out yet
        service.check()
        hint = service.reminder_hint()
        self.assertIn('3.0 GiB in 3 leftover downloads', hint)
        found = service.breakdown()
        self.assertEqual([bucket['key'] for bucket in found['buckets']],
                         ['library', 'seeding', 'leftover', 'private', 'downloads'])
        self.assertTrue(found['clients_live'])
        self.assertGreater(found['measured_bytes'], 0)
        monitor = StorageMonitor(mock.Mock(), mock.Mock(), mock.Mock(), test_mode=False)
        monitor.freeable = service.reminder_hint
        self.assertEqual(monitor._freeable(), hint)
        monitor.freeable = mock.Mock(side_effect=RuntimeError('boom'))
        self.assertEqual(monitor._freeable(), '')


class RouteTests(unittest.TestCase):
    IDENTITY = {'account_id': 1, 'username': 'tester', 'role': 'admin', 'token_version': 1,
                'must_change_password': False, 'source': 'db'}

    def setUp(self):
        import auth
        import login_guard
        import routes.downloads as routes
        from flask import Flask
        before = login_guard.current_config()
        self.addCleanup(lambda: login_guard.configure(**before))
        login_guard.configure(max_attempts=5, window_seconds=900, lockout_seconds=900,
                              enabled=True)
        login_guard.reset()
        self.addCleanup(login_guard.reset)
        self.service = mock.Mock()
        self.service.overview.return_value = {'items': []}
        self.service.review.return_value = {'items': []}
        self.service.measure_now.return_value = {'started': True, 'message': ''}
        self.service.start.return_value = {'job_id': 'j1'}
        routes.init_downloads_routes(self.service)
        self.addCleanup(routes.init_downloads_routes, None)
        app = Flask(__name__)
        app.register_blueprint(routes.downloads_bp, url_prefix='/api')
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

    def remove(self, **body):
        return self.client.post('/api/downloads/remove', json=body)

    def test_nothing_is_removed_without_the_right_password(self):
        for body in ({'items': ['folder:aa']},
                     {'items': ['folder:aa'], 'password': ''},
                     {'items': ['folder:aa'], 'password': 7}):
            self.assertEqual(self.remove(**body).status_code, 400, body)
        answer = self.remove(items=['folder:aa'], password='typo')
        self.assertEqual(answer.status_code, 403)
        self.assertEqual(answer.get_json()['code'], 'INVALID_CREDENTIALS')
        self.service.start.assert_not_called()

    def test_what_was_reviewed_reaches_the_service(self):
        answer = self.remove(items=['qbittorrent:aa'], seen={'qbittorrent:aa': 'leftover|1'},
                             password=self.password)
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.get_json()['job'], {'job_id': 'j1'})
        self.service.start.assert_called_once_with(['qbittorrent:aa'],
                                                   {'qbittorrent:aa': 'leftover|1'})

    def test_a_refusal_keeps_its_status_and_code(self):
        self.service.start.side_effect = Refused('Not as reviewed.', 409, code='REVIEW_CHANGED')
        answer = self.remove(items=['folder:aa'], password=self.password)
        self.assertEqual(answer.status_code, 409)
        self.assertEqual(answer.get_json()['code'], 'REVIEW_CHANGED')
        self.service.measure_now.side_effect = Refused('Measured a moment ago.', 429)
        self.assertEqual(self.client.post('/api/downloads/measure').status_code, 429)

    def test_a_body_that_is_not_what_the_page_sends_is_a_400(self):
        for path in ('review', 'remove'):
            for body in ([1, 2], 'text', 7):
                answer = self.client.post(f"/api/downloads/{path}", json=body)
                self.assertEqual(answer.status_code, 400, (path, body))
        for items in ('folder:aa', 5, [5], {'a': 1}):
            self.assertEqual(self.client.post('/api/downloads/review',
                                              json={'items': items}).status_code, 400, items)
        self.service.review.assert_not_called()

    def test_the_list_only_asks_the_clients_again_when_told_to(self):
        self.assertEqual(self.client.get('/api/downloads').status_code, 200)
        self.service.overview.assert_called_with(refresh=False)
        self.client.get('/api/downloads?refresh=1')
        self.service.overview.assert_called_with(refresh=True)

    def test_the_details_of_one_download(self):
        import routes.downloads as routes
        self.service.details.return_value = {'key': 'qbittorrent:aa', 'linked': []}
        answer = self.client.get('/api/downloads/details?key=qbittorrent:aa')
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.get_json()['key'], 'qbittorrent:aa')
        self.service.details.assert_called_once_with('qbittorrent:aa')
        self.assertEqual(self.client.get('/api/downloads/details').status_code, 400)
        self.service.details.side_effect = Refused('It is no longer on the list.', 404)
        self.assertEqual(self.client.get('/api/downloads/details?key=gone:1').status_code, 404)
        with mock.patch('auth.get_token_from_request', return_value=None):
            self.assertEqual(
                self.client.get('/api/downloads/details?key=qbittorrent:aa').status_code, 401)
        routes.init_downloads_routes(None)
        self.assertEqual(
            self.client.get('/api/downloads/details?key=qbittorrent:aa').status_code, 503)

    def test_a_crash_is_a_sentence_not_a_blank_500(self):
        self.service.overview.side_effect = RuntimeError('boom')
        answer = self.client.get('/api/downloads')
        self.assertEqual(answer.status_code, 500)
        self.assertNotIn('boom', answer.get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()
