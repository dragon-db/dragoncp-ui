#!/usr/bin/env python3
"""The file manager's uploads: which files go in, and how one is taken."""

import base64
import io
import os
import stat
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models.local_files import RUNNING  # noqa: E402
from services.local_files import Refused, disk, upload_rules as rules  # noqa: E402
from services.local_files.uploads import MAX_FILES  # noqa: E402
from tests.test_local_files import Base as FilesBase  # noqa: E402

MKV = b'\x1a\x45\xdf\xa3' + b'\x00' * 200
MP4 = b'\x00\x00\x00\x20ftypisom' + b'\x00' * 200
SRT = b'1\n00:00:01,000 --> 00:00:02,000\nHello there\n'
ASS = b'[Script Info]\nTitle: Example\n\n[V4+ Styles]\n'
PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64
JPG = b'\xff\xd8\xff\xe0' + b'\x00' * 64
NFO = b'<?xml version="1.0"?>\n<movie><title>Example Film</title></movie>\n'
STRM = b'https://media.example/stream/1.m3u8\n'
PROGRAM = b'\x7fELF\x02\x01\x01' + b'\x00' * 200
SCRIPT = b'#!/bin/sh\nrm -rf "$HOME"\n'

SHOW = 'Example Show'
SEASON = 'Example Show/Season 01'
EPISODE = 'Example Show - S01E01 - Pilot'


def problem(name, data):
    return (rules.name_problem(name) or rules.size_problem(name, len(data))
            or rules.content_problem(name, data[:rules.HEAD_BYTES]))


def chosen(name, data, **more):
    return dict(name=name, size=len(data),
                head=base64.b64encode(data[:rules.HEAD_BYTES]).decode(), **more)


def reader(data, give=None):
    """`read(count)` over `data`; hands over only `give` bytes of it when set."""
    stream = io.BytesIO(data if give is None else data[:give])
    return stream.read


class RuleTests(unittest.TestCase):
    def test_each_kind_goes_in_when_the_inside_matches_the_ending(self):
        ts = bytearray(600)
        for at in (0, 188, 376):
            ts[at] = 0x47
        good = {
            'a.mkv': MKV, 'a.webm': MKV, 'a.mp4': MP4, 'a.m4v': MP4, 'a.mov': MP4,
            'a.avi': b'RIFF\x00\x00\x00\x00AVI LIST', 'a.ts': bytes(ts),
            'a.mpg': b'\x00\x00\x01\xba' + b'\x00' * 20,
            'a.wmv': bytes.fromhex('3026b2758e66cf11a6d900aa0062ce6c'),
            'a.srt': SRT, 'a.ass': ASS, 'a.ssa': ASS, 'a.vtt': b'WEBVTT\n\n00:01.000 --> 00:02.000\nHi\n',
            'a.smi': b'<SAMI>\n<BODY>\n', 'a.sup': b'PG\x00\x00', 'a.mks': MKV,
            'a.idx': b'# VobSub index file, v7 (do not modify this line!)\n',
            'a.sub': b'\x00\x00\x01\xba' + b'\x00' * 20, 'b.sub': b'{0}{25}Hello\n',
            'a.mka': MKV, 'a.m4a': MP4, 'a.mp3': b'ID3\x04\x00', 'a.flac': b'fLaC\x00',
            'a.ac3': b'\x0b\x77\x00', 'a.eac3': b'\x0b\x77\x00', 'a.dts': b'\x7f\xfe\x80\x01',
            'a.opus': b'OggS\x00', 'a.wav': b'RIFF\x00\x00\x00\x00WAVEfmt ',
            'a.aac': b'\xff\xf1\x50\x80',
            'a.jpg': JPG, 'a.jpeg': JPG, 'a.png': PNG, 'a.tbn': JPG,
            'a.webp': b'RIFF\x00\x00\x00\x00WEBPVP8 ', 'a.gif': b'GIF89a\x00',
            'a.nfo': NFO, 'a.strm': STRM,
        }
        for name, data in good.items():
            self.assertEqual(problem(name, data), '', name)

    def test_the_ending_alone_is_never_enough(self):
        for name in ('a.mkv', 'a.mp4', 'a.avi', 'a.ts', 'a.srt', 'a.ass', 'a.vtt', 'a.sup',
                     'a.jpg', 'a.png', 'a.gif', 'a.webp', 'a.mp3', 'a.flac', 'a.nfo',
                     'a.strm', 'a.mka', 'a.wav'):
            self.assertIn('not', problem(name, PROGRAM), name)
        for name in ('a.srt', 'a.ass', 'a.vtt', 'a.mkv', 'a.jpg', 'a.strm'):
            self.assertTrue(problem(name, SCRIPT), name)

    def test_what_jellyfin_has_no_use_for_stays_out(self):
        for name in ('a.exe', 'a.sh', 'a.php', 'a.py', 'a.html', 'a.js', 'a.zip', 'a.rar',
                     'a.svg', 'a.iso', 'a.img', 'a.bin', 'a.txt', 'a.xml', 'a.pdf',
                     'a.mkv.exe', 'a.srt.sh', 'a.mkv' + '.dragoncp-move', 'noending'):
            self.assertTrue(rules.name_problem(name), name)
            self.assertIsNone(rules.kind_of(name), name)

    def test_the_ending_is_read_without_regard_to_case(self):
        self.assertEqual(problem('A.MKV', MKV), '')
        self.assertEqual(problem('A.Srt', SRT), '')

    def test_a_stream_link_holds_web_addresses_and_nothing_else(self):
        for good in (b'http://media.example/a.mp4', b'https://media.example:8443/a?b=c\n',
                     b'\xef\xbb\xbfhttps://media.example/a\r\n', b'rtsp://cam.example/live',
                     b'https://one.example/a\nhttps://two.example/b\n'):
            self.assertEqual(problem('a.strm', good), '', good)
        for bad in (b'/etc/passwd', b'file:///etc/passwd', b'..\\..\\secret.mkv',
                    b'smb://box/share/a.mkv', b'https://', b'https://ok.example/a\n/etc/passwd',
                    b'javascript:alert(1)', b'https://ok.example/a b', b'   \n'):
            self.assertTrue(problem('a.strm', bad), bad)

    def test_a_stream_link_is_small_enough_to_be_read_whole(self):
        self.assertEqual(rules.most_bytes('a.strm'), rules.HEAD_BYTES)
        big = b'https://media.example/' + b'a' * rules.HEAD_BYTES
        self.assertIn('Too big', problem('a.strm', big))

    def test_subtitles_in_older_encodings_are_still_text(self):
        wide = '1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n'.encode('utf-16')
        self.assertEqual(problem('a.srt', wide), '')
        legacy = '1\n00:00:01,000 --> 00:00:02,000\nCafé à la crème\n'.encode('cp1252')
        self.assertEqual(problem('a.srt', legacy), '')
        self.assertTrue(problem('a.srt', SRT + b'\x00\x01\x02'))

    def test_a_details_file_is_xml_or_a_web_address(self):
        self.assertEqual(problem('a.nfo', b'https://www.example.org/title/tt0000001/\n'), '')
        self.assertTrue(problem('a.nfo', b'just some words'))

    def test_an_empty_file_is_refused(self):
        self.assertEqual(rules.size_problem('a.mkv', 0), 'This file is empty.')

    def test_text_and_pictures_have_a_size_limit_and_video_has_none(self):
        self.assertIsNone(rules.most_bytes('a.mkv'))
        self.assertIsNone(rules.most_bytes('a.flac'))
        self.assertTrue(rules.size_problem('a.srt', rules.most_bytes('a.srt') + 1))
        self.assertTrue(rules.size_problem('a.png', rules.most_bytes('a.png') + 1))
        self.assertGreater(rules.most_bytes('a.sup'), rules.most_bytes('a.srt'))

    def test_the_page_is_told_every_kind_and_its_endings(self):
        kinds = {kind['id']: kind for kind in rules.allowed()}
        self.assertEqual(sorted(kinds), ['audio', 'image', 'info', 'stream', 'subtitle', 'video'])
        self.assertIn('.mkv', kinds['video']['endings'])
        self.assertIn('.srt', kinds['subtitle']['endings'])
        self.assertEqual(kinds['stream']['endings'], ['.strm'])
        self.assertNotIn('.svg', kinds['image']['endings'])


class Base(FilesBase):
    def setUp(self):
        super().setUp()
        for name in ('record', 'record_refusal'):
            patcher = mock.patch(f'services.local_files.uploads.{name}',
                                 side_effect=lambda *a, **k: self.recorded.append((a, k)))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.video = self.put(self.tv, f'{SEASON}/{EPISODE}.mkv')
        self.season = os.path.dirname(self.video)

    def review(self, service, *files, path=SEASON, library='tvshows'):
        return service.uploads.review(dict(library=library, path=path, files=list(files)))

    def take(self, service, name, data, path=SEASON, library='tvshows', give=None, size=None):
        return service.uploads.take(library, path, name, len(data) if size is None else size,
                                    reader(data, give))

    def names(self, folder=None):
        return sorted(os.listdir(folder or self.season))


class ReviewTests(Base):
    def test_a_file_that_may_go_in_is_ready_and_nothing_is_written(self):
        before = self.names()
        got = self.review(self.service(), chosen(f'{EPISODE}.en.srt', SRT, key='k1'))
        self.assertEqual(got['stop'], '')
        self.assertEqual(got['where'], 'TV Shows / Example Show / Season 01')
        row = got['files'][0]
        self.assertEqual((row['key'], row['state'], row['kind'], row['notes']),
                         ('k1', 'ready', 'subtitle', []))
        self.assertEqual(got['totals'], {'ready': 1, 'blocked': 0, 'bytes': len(SRT)})
        self.assertEqual(self.names(), before)
        self.assertEqual(self.queue.held, [])

    def test_each_file_is_told_why_it_stays_out(self):
        self.put(self.tv, f'{SEASON}/poster.jpg')
        got = self.review(
            self.service(),
            chosen('tool.exe', PROGRAM), chosen('film.mkv', PROGRAM),
            chosen('poster.jpg', JPG), chosen('empty.srt', b''),
            chosen('.hidden.srt', SRT), chosen('a/b.srt', SRT),
            chosen('twice.srt', SRT), chosen('TWICE.srt', SRT),
            dict(name='nohead.srt', size=10))
        why = [row['why'] for row in got['files']]
        self.assertIn('not uploaded here', why[0])
        self.assertIn('does not match', why[1])
        self.assertIn('already in this folder', why[2])
        self.assertIn('empty', why[3])
        self.assertIn('dot', why[4])
        self.assertIn('slash', why[5])
        self.assertEqual(why[6], '')
        self.assertIn('Two of the files', why[7])
        self.assertIn('could not be read', why[8])
        self.assertEqual(got['totals']['ready'], 1)
        self.assertEqual(got['totals']['blocked'], 8)

    def test_subtitles_not_named_after_a_video_get_a_note(self):
        got = self.review(self.service(), chosen('whatever.srt', SRT),
                          chosen(f'{EPISODE}.en.forced.srt', SRT),
                          chosen(f'{EPISODE}.srt', SRT), chosen('fanart.jpg', JPG))
        notes = [bool(row['notes']) for row in got['files']]
        self.assertEqual(notes, [True, False, False, False])
        self.assertTrue(all(row['state'] == 'ready' for row in got['files']))

    def test_nothing_goes_loose_into_a_library_folder(self):
        got = self.review(self.service(), chosen('film.mkv', MKV), path='', library='movies')
        self.assertIn('Open a title first', got['stop'])
        self.assertEqual(got['totals']['ready'], 0)

    def test_a_title_a_sync_is_using_is_left_alone(self):
        self.queue.active[os.path.join(self.tv, SHOW)] = 'sync_1'
        got = self.review(self.service(), chosen(f'{EPISODE}.srt', SRT))
        self.assertIn('A sync is waiting on or copying into', got['stop'])

    def test_not_while_a_file_manager_run_is_going(self):
        service = self.service()
        with mock.patch.object(self.store, 'running_job', return_value={'status': RUNNING}):
            got = self.review(service, chosen(f'{EPISODE}.srt', SRT))
        self.assertIn('run is in progress', got['stop'])

    def test_files_that_do_not_fit_on_the_disk_are_blocked(self):
        usage = mock.Mock(free=10, total=1000, used=990)
        with mock.patch('services.local_files.uploads.shutil.disk_usage', return_value=usage):
            got = self.review(self.service(), chosen(f'{EPISODE}.srt', SRT))
        self.assertIn('Not enough room', got['files'][0]['why'])

    def test_a_review_takes_a_limited_number_of_files(self):
        many = [chosen(f'{index}.srt', SRT) for index in range(MAX_FILES + 1)]
        with self.assertRaises(Refused):
            self.review(self.service(), *many)
        with self.assertRaises(Refused):
            self.review(self.service())

    def test_a_path_out_of_the_library_is_refused(self):
        for path in ('../outside', 'Example Show/../../outside'):
            with self.assertRaises(Refused):
                self.review(self.service(), chosen('a.srt', SRT), path=path)

    def test_a_folder_reached_through_a_link_is_refused(self):
        os.symlink(self.outside, os.path.join(self.tv, SHOW, 'Linked'))
        with self.assertRaises(Refused):
            self.review(self.service(), chosen('a.srt', SRT), path=f'{SHOW}/Linked/deeper')
        got = self.review(self.service(), chosen('a.srt', SRT), path=f'{SHOW}/Linked')
        self.assertIn('not there', got['stop'])


class TakeTests(Base):
    def test_a_file_arrives_whole_under_its_name(self):
        socketio = mock.Mock()
        service = self.service()
        service.socketio = socketio
        name = f'{EPISODE}.en.srt'
        got = self.take(service, name, SRT)
        full = os.path.join(self.season, name)
        with open(full, 'rb') as handle:
            self.assertEqual(handle.read(), SRT)
        self.assertEqual(got['path'], f'{SEASON}/{name}')
        self.assertEqual((got['kind'], got['rehearsal']), ('subtitle', False))
        self.assertEqual(self.names(), [f'{EPISODE}.en.srt', f'{EPISODE}.mkv'])
        action, summary = self.recorded[-1][0][:2]
        self.assertEqual(action, 'files.upload')
        self.assertIn('TV Shows / Example Show / Season 01', summary)
        socketio.emit.assert_any_call('storage_changed', {})
        # A subtitle is not a video: file history has nothing to learn.
        self.assertEqual(self.history.arrived_files, [])

    # -- Jellyfin is told (2.4.5) ---------------------------------------------

    def jellyfin(self, asked=True, wanted=True,
                 message='Jellyfin will be asked to scan "Shows" in a moment.'):
        from services.jellyfin import refresh

        class Refresher:
            paths = []

            def request(self, local_path, on_result=None):
                self.paths.append(local_path)
                return refresh.Answer(asked, message, 'Shows', wanted)

        refresher = Refresher()
        refresh.configure(refresher)
        self.addCleanup(refresh.configure, None)
        return refresher

    def test_an_uploaded_subtitle_has_jellyfin_scan_its_library(self):
        refresher = self.jellyfin()
        name = f'{EPISODE}.en.srt'
        got = self.take(self.service(), name, SRT)
        self.assertEqual(refresher.paths, [os.path.join(self.season, name)])
        self.assertEqual(got['jellyfin'], 'Jellyfin will be asked to scan "Shows" in a moment.')
        self.assertEqual(got['message'], f"Saved in {got['where']}.")

    def test_each_file_of_an_upload_asks_and_the_refresher_makes_it_one_scan(self):
        refresher = self.jellyfin()
        for code in ('en', 'fr', 'de'):
            self.take(self.service(), f'{EPISODE}.{code}.srt', SRT)
        self.assertEqual(len(refresher.paths), 3)

    def test_with_jellyfin_switched_off_the_result_says_nothing_about_it(self):
        self.jellyfin(asked=False, wanted=False, message='Jellyfin was not told: it is '
                                                         'switched off or not set up.')
        got = self.take(self.service(), f'{EPISODE}.en.srt', SRT)
        self.assertEqual(got['jellyfin'], '')

    def test_a_scan_that_could_not_be_asked_for_is_said(self):
        self.jellyfin(asked=False, message='Jellyfin was not told: Could not reach Jellyfin.')
        got = self.take(self.service(), f'{EPISODE}.en.srt', SRT)
        self.assertIn('Could not reach Jellyfin', got['jellyfin'])
        self.assertTrue(os.path.exists(os.path.join(self.season, f'{EPISODE}.en.srt')),
                        'the upload is kept whatever Jellyfin says')

    def test_trouble_asking_jellyfin_never_fails_an_upload(self):
        from services.jellyfin import refresh

        class Broken:
            def request(self, local_path, on_result=None):
                raise RuntimeError('boom')

        refresh.configure(Broken())
        self.addCleanup(refresh.configure, None)
        got = self.take(self.service(), f'{EPISODE}.en.srt', SRT)
        self.assertEqual(got['jellyfin'], '')
        self.assertTrue(os.path.exists(os.path.join(self.season, f'{EPISODE}.en.srt')))

    def test_a_refused_upload_asks_jellyfin_nothing(self):
        refresher = self.jellyfin()
        with self.assertRaises(Refused):
            self.take(self.service(), f'{EPISODE}.en.srt', b'MZ' + b'\x00' * 64)
        self.assertEqual(refresher.paths, [])

    def test_with_no_refresher_an_upload_goes_as_before(self):
        got = self.take(self.service(), f'{EPISODE}.en.srt', SRT)
        self.assertEqual(got['jellyfin'], '')

    def test_a_video_is_told_to_file_history(self):
        data = MKV + os.urandom(3 * 1024 * 1024)
        self.take(self.service(), 'Example Show - S01E02 - Second.mkv', data)
        full = os.path.join(self.season, 'Example Show - S01E02 - Second.mkv')
        self.assertEqual(os.path.getsize(full), len(data))
        self.assertEqual(self.history.arrived_files, [full])

    def test_an_upload_can_never_be_run_as_a_program(self):
        os.chmod(self.season, 0o777)
        self.take(self.service(), 'poster.png', PNG)
        mode = stat.S_IMODE(os.stat(os.path.join(self.season, 'poster.png')).st_mode)
        self.assertEqual(mode & 0o111, 0)
        self.assertEqual(mode, 0o666)

    def test_nothing_is_written_over(self):
        service = self.service()
        with self.assertRaises(Refused) as refused:
            self.take(service, f'{EPISODE}.mkv', MKV)
        self.assertEqual(refused.exception.code, 'NAME_TAKEN')
        with open(self.video, encoding='utf-8') as handle:
            self.assertEqual(handle.read(), 'x')
        self.assertEqual(self.names(), [f'{EPISODE}.mkv'])

    def test_a_name_taken_while_the_file_was_arriving_is_still_safe(self):
        name = f'{EPISODE}.en.srt'
        with mock.patch.object(disk, '_take_name', side_effect=FileExistsError(17, 'x', name)):
            with self.assertRaises(Refused) as refused:
                self.take(self.service(), name, SRT)
        self.assertEqual(refused.exception.code, 'NAME_TAKEN')
        self.assertEqual(self.names(), [f'{EPISODE}.mkv'])

    def test_an_upload_cut_short_keeps_nothing(self):
        data = MKV + b'\x00' * (2 * 1024 * 1024)
        for give in (0, 10, len(data) - 1):
            with self.assertRaises(Refused) as refused:
                self.take(self.service(), 'cut.mkv', data, give=give)
            self.assertEqual(refused.exception.code, 'CUT_OFF')
            self.assertEqual(self.names(), [f'{EPISODE}.mkv'])
        self.assertEqual(self.queue.active, {})
        self.assertEqual(self.history.arrived_files, [])

    def test_a_connection_that_stalls_keeps_nothing_and_frees_the_upload(self):
        service = self.service()

        def stalled(count):
            raise TimeoutError('timed out')
        with self.assertRaises(Refused) as refused:
            service.uploads.take('tvshows', SEASON, 'cut.mkv', 500, stalled)
        self.assertEqual(refused.exception.code, 'CUT_OFF')
        self.assertFalse(service.uploads.active)
        self.assertEqual(self.queue.active, {})
        self.take(service, 'next.srt', SRT)

    def test_a_program_renamed_to_a_video_is_refused_from_what_arrives(self):
        with self.assertRaises(Refused) as refused:
            self.take(self.service(), 'film.mkv', PROGRAM)
        self.assertEqual(refused.exception.code, 'NOT_ALLOWED')
        self.assertEqual(self.names(), [f'{EPISODE}.mkv'])
        action, summary = self.recorded[-1][0][:2]
        self.assertEqual(action, 'files.upload')
        self.assertIn('Refused', summary)

    def test_a_text_file_is_text_to_its_last_byte(self):
        data = SRT + b'filler line\n' * 2000 + PROGRAM
        self.assertGreater(len(data), rules.HEAD_BYTES)
        with self.assertRaises(Refused) as refused:
            self.take(self.service(), 'tail.srt', data)
        self.assertEqual(refused.exception.code, 'NOT_ALLOWED')
        self.assertEqual(self.names(), [f'{EPISODE}.mkv'])

    def test_what_is_not_on_the_list_is_refused_before_a_byte_is_read(self):
        read = mock.Mock(side_effect=AssertionError('must not be read'))
        for name, data in (('tool.exe', PROGRAM), ('run.sh', SCRIPT), ('empty.srt', b'')):
            with self.assertRaises(Refused):
                self.service().uploads.take('tvshows', SEASON, name, len(data), read)
        with self.assertRaises(Refused):
            self.service().uploads.take('tvshows', SEASON, 'a.srt', None, read)
        with self.assertRaises(Refused):
            self.service().uploads.take('tvshows', '', 'a.mkv', 10, read)
        read.assert_not_called()

    def test_syncs_are_kept_out_of_the_title_while_a_file_arrives(self):
        service = self.service()
        seen = []

        def read(count, stream=io.BytesIO(SRT)):
            seen.append(dict(self.queue.active))
            return stream.read(count)
        service.uploads.take('tvshows', SEASON, f'{EPISODE}.srt', len(SRT), read)
        self.assertEqual(list(seen[0]), [os.path.join(self.tv, SHOW)])
        self.assertEqual(self.queue.active, {})
        self.assertEqual(self.queue.released, [os.path.join(self.tv, SHOW)])

    def test_a_title_a_sync_is_using_takes_no_upload(self):
        self.queue.active[os.path.join(self.tv, SHOW)] = 'sync_1'
        with self.assertRaises(Refused):
            self.take(self.service(), f'{EPISODE}.srt', SRT)
        self.assertEqual(self.names(), [f'{EPISODE}.mkv'])

    def test_one_upload_at_a_time_and_no_run_beside_it(self):
        service = self.service()
        inner = {}

        def read(count, stream=io.BytesIO(SRT)):
            if not inner:
                inner['active'] = service.uploads.active
                try:
                    self.take(service, 'second.srt', SRT)
                except Refused as refused:
                    inner['second'] = refused.code
                try:
                    service.start(dict(action='mkdir', library='tvshows', path=SHOW,
                                       new_name='Extras'), 'seen')
                except Refused as refused:
                    inner['run'] = refused.message
            return stream.read(count)
        service.uploads.take('tvshows', SEASON, 'first.srt', len(SRT), read)
        self.assertTrue(inner['active'])
        self.assertEqual(inner['second'], 'UPLOAD_BUSY')
        self.assertIn('being uploaded', inner['run'])
        self.assertFalse(service.uploads.active)
        self.assertEqual(self.names(), [f'{EPISODE}.mkv', 'first.srt'])

    def test_a_leftover_of_the_same_name_is_not_written_over(self):
        leftover = disk.moving_name(os.path.join(self.season, 'a.srt'))
        self.put(self.tv, f'{SEASON}/{os.path.basename(leftover)}', 'half')
        with self.assertRaises(Refused):
            self.take(self.service(), 'a.srt', SRT)
        with open(leftover, encoding='utf-8') as handle:
            self.assertEqual(handle.read(), 'half')

    def test_test_mode_reads_the_file_and_saves_nothing(self):
        service = self.service(rehearse=True)
        data = MKV + b'\x00' * (2 * 1024 * 1024)
        stream = io.BytesIO(data)
        got = service.uploads.take('tvshows', SEASON, 'new.mkv', len(data), stream.read)
        self.assertTrue(got['rehearsal'])
        self.assertIn('Nothing was saved', got['message'])
        self.assertEqual(got['jellyfin'], '', 'no refresher here: nothing to say')
        self.assertEqual(stream.tell(), len(data))
        self.assertEqual(self.names(), [f'{EPISODE}.mkv'])
        self.assertEqual(self.recorded[-1][0][0], 'files.rehearsal')
        self.assertEqual(self.history.arrived_files, [])
        self.assertEqual(self.queue.held, [])
        with self.assertRaises(Refused):
            service.uploads.take('tvshows', SEASON, 'bad.mkv', len(PROGRAM),
                                 io.BytesIO(PROGRAM).read)


class RouteTests(Base):
    """Through the real addresses, with the size limit every other request has."""

    def setUp(self):
        super().setUp()
        import auth
        import routes.local_files as routes
        from flask import Flask
        identity = {'account_id': 1, 'username': 'tester', 'role': 'admin', 'token_version': 1,
                    'must_change_password': False, 'source': 'db'}
        routes.init_local_files_routes(self.service())
        self.addCleanup(routes.init_local_files_routes, None)
        app = Flask(__name__)
        app.config['MAX_CONTENT_LENGTH'] = 1024 * 1024
        app.register_blueprint(routes.local_files_bp, url_prefix='/api')
        self.client = app.test_client()
        for target, value in (
                ('auth.get_token_from_request', lambda: 'token'),
                ('auth.validate_token', lambda *a, **k: {'sub': 'tester', 'type': 'access'}),
                ('auth.resolve_identity', lambda payload: (identity, auth.REASON_OK))):
            patcher = mock.patch(target, side_effect=value)
            self.addCleanup(patcher.stop)
            patcher.start()

    def send(self, name, data, path=SEASON):
        return self.client.put('/api/file-manager/upload', data=data,
                               query_string=dict(library='tvshows', path=path, name=name),
                               content_type='application/octet-stream')

    def test_the_kinds_are_listed(self):
        got = self.client.get('/api/file-manager/upload/types').get_json()
        self.assertTrue(got['success'])
        self.assertEqual(got['head_bytes'], rules.HEAD_BYTES)
        self.assertEqual(len(got['kinds']), 6)

    def test_a_review_changes_nothing(self):
        got = self.client.post('/api/file-manager/upload/review', json=dict(
            library='tvshows', path=SEASON, files=[chosen(f'{EPISODE}.srt', SRT)]))
        self.assertEqual(got.status_code, 200)
        self.assertEqual(got.get_json()['review']['files'][0]['state'], 'ready')
        self.assertEqual(self.names(), [f'{EPISODE}.mkv'])
        self.assertEqual(self.client.post('/api/file-manager/upload/review',
                                          data='nope').status_code, 400)

    def test_a_file_bigger_than_the_ordinary_limit_is_taken(self):
        data = MKV + os.urandom(3 * 1024 * 1024)
        got = self.send('Example Show - S01E02 - Second.mkv', data)
        self.assertEqual(got.status_code, 200, got.get_json())
        self.assertEqual(got.get_json()['file']['size'], len(data))
        full = os.path.join(self.season, 'Example Show - S01E02 - Second.mkv')
        with open(full, 'rb') as handle:
            self.assertEqual(handle.read(), data)

    def test_the_ordinary_limit_still_holds_for_everything_else(self):
        got = self.client.post('/api/file-manager/upload/review',
                               data=b'{"a":"' + b'x' * (2 * 1024 * 1024) + b'"}',
                               content_type='application/json')
        self.assertEqual(got.status_code, 413)
        self.assertEqual(self.names(), [f'{EPISODE}.mkv'])

    def test_a_name_with_spaces_and_other_alphabets_arrives_intact(self):
        name = f'{EPISODE}.日本語 [test] & more.srt'
        self.assertEqual(self.send(name, SRT).status_code, 200)
        self.assertIn(name, self.names())

    def test_refusals_come_back_as_sentences(self):
        got = self.send('tool.exe', PROGRAM)
        self.assertEqual(got.status_code, 415)
        self.assertEqual(got.get_json()['code'], 'NOT_ALLOWED')
        got = self.send(f'{EPISODE}.mkv', MKV)
        self.assertEqual(got.status_code, 409)
        self.assertIn('already in this folder', got.get_json()['error'])
        got = self.send('a.srt', SRT, path='../outside')
        self.assertEqual(got.status_code, 400)
        self.assertEqual(os.listdir(self.outside), [])

    def test_an_upload_must_say_how_big_it_is(self):
        got = self.client.put('/api/file-manager/upload',
                              query_string=dict(library='tvshows', path=SEASON, name='a.srt'),
                              headers={'Transfer-Encoding': 'chunked'}, data=SRT)
        self.assertEqual(got.status_code, 411)
        self.assertEqual(self.names(), [f'{EPISODE}.mkv'])


if __name__ == '__main__':
    unittest.main()
