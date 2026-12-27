#!/usr/bin/env python3
"""
Media tools ground work (TASK-029): which tools each server has, whether they
read the library, and one file's basic information.

Pins:
  * each tool's version line is read, including MediaInfo's last-line answer
    and a git build of FFmpeg that has no number;
  * mkvmerge, ffprobe and MediaInfo answers become one shape, and a value a
    tool does not report stays None rather than 0; each tool's codec name
    becomes the one a person knows (HEVC, DD+, SRT), and HDR, frame rate,
    the SDH / commentary / original flags and fonts are read where the tool
    reports them;
  * a one-file read with no check yet asks only which tools there are, not
    for the three sample reads;
  * a tool found outside DragonCP's own PATH (the production unit has no
    /snap/bin) is still found, and the snap's home-folder limit is said;
  * reads run at low priority, and a check reads one real file per library;
  * reading the status never runs anything; a page's own check never logs in
    to the remote server; a check by hand within 30 s is answered from the
    last; remote paths are shell-quoted and never leave the library folder;
  * the SSH command runner reads while the command runs and gives up at its
    deadline.
"""

import copy
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import auth  # noqa: E402
import routes.media_tools as media_tools_routes  # noqa: E402
from services.media_tools import readers  # noqa: E402
from services.media_tools.catalog import parse_version, tool  # noqa: E402
from services.media_tools.service import (  # noqa: E402
    REMOTE_CHECK_SPACING, MediaToolsError, MediaToolsService, _find_local_sample,
    _parse_remote,
)
from services.remote_session import SessionUnavailable  # noqa: E402
from ssh import SSHManager  # noqa: E402

SIGNED_IN_PAYLOAD = {'sub': 'tester', 'uid': 1, 'tv': 1, 'src': 'db', 'type': 'access'}
SIGNED_IN_IDENTITY = {
    'account_id': 1, 'username': 'tester', 'role': 'admin',
    'token_version': 1, 'must_change_password': False, 'source': 'db',
}

MKVMERGE_JSON = {
    'container': {'recognized': True, 'supported': True, 'type': 'Matroska',
                  'properties': {'duration': 1_420_512_000_000, 'title': 'Example Show - S01E01'}},
    'tracks': [
        {'id': 0, 'type': 'video', 'codec': 'HEVC/H.265/MPEG-H',
         'properties': {'language': 'und', 'default_track': True, 'forced_track': False,
                        'pixel_dimensions': '1920x1080'}},
        {'id': 1, 'type': 'audio', 'codec': 'Opus',
         'properties': {'language': 'jpn', 'track_name': 'Japanese', 'default_track': True,
                        'forced_track': False, 'audio_channels': 2}},
        {'id': 2, 'type': 'subtitles', 'codec': 'SubStationAlpha',
         'properties': {'language': 'eng', 'track_name': 'Signs & Songs [GRP]',
                        'default_track': False, 'forced_track': True}},
    ],
    'attachments': [{'id': 1}, {'id': 2}],
    'chapters': [{'num_entries': 6}],
    'errors': [], 'warnings': ['A synthetic warning'],
}

FFPROBE_JSON = {
    'streams': [
        {'index': 0, 'codec_type': 'video', 'codec_name': 'h264', 'width': 1280, 'height': 720,
         'disposition': {'default': 1, 'forced': 0}},
        {'index': 1, 'codec_type': 'audio', 'codec_name': 'aac', 'channels': 6,
         'tags': {'language': 'eng'}, 'disposition': {'default': 1, 'forced': 0}},
        {'index': 2, 'codec_type': 'subtitle', 'codec_name': 'mov_text',
         'tags': {'language': 'eng', 'title': 'English SDH'},
         'disposition': {'default': 0, 'forced': 0}},
        {'index': 3, 'codec_type': 'video', 'codec_name': 'mjpeg',
         'disposition': {'default': 0, 'attached_pic': 1}},
        {'index': 4, 'codec_type': 'attachment', 'codec_name': 'ttf'},
    ],
    'format': {'format_name': 'mov,mp4,m4a', 'format_long_name': 'QuickTime / MOV',
               'duration': '2615.250000', 'tags': {}},
    'chapters': [{}, {}],
}

MEDIAINFO_JSON = {
    'media': {'track': [
        {'@type': 'General', 'Format': 'Matroska', 'Duration': '1420.512', 'Title': 'Example'},
        {'@type': 'Video', 'StreamOrder': '0', 'Format': 'HEVC', 'Width': '1920',
         'Height': '1080', 'Default': 'Yes', 'Forced': 'No'},
        {'@type': 'Audio', 'StreamOrder': '1', 'Format': 'Opus', 'Language': 'ja',
         'Channels': '2', 'Default': 'Yes', 'Forced': 'No'},
        {'@type': 'Text', 'StreamOrder': '2', 'Format': 'ASS', 'Language': 'en',
         'Title': 'Full', 'Default': 'No', 'Forced': 'No'},
        {'@type': 'Menu', 'extra': {'_00_00_00_000': 'Prologue', '_00_01_30_000': 'Part A'}},
    ]},
}

VERSION_TEXT = {
    'mkvmerge': "mkvmerge v98.0 ('Chonks') 64-bit",
    'mkvinfo': "mkvinfo v98.0 ('Chonks') 64-bit",
    'mkvextract': "mkvextract v98.0 ('Chonks') 64-bit",
    'mkvpropedit': "mkvpropedit v98.0 ('Chonks') 64-bit",
    'ffprobe': 'ffprobe version 7.1.5-0+deb13u1 Copyright (c) 2007-2026 the FFmpeg developers',
    'ffmpeg': 'ffmpeg version 7.1.5-0+deb13u1 Copyright (c) 2000-2026 the FFmpeg developers',
    'mediainfo': 'MediaInfo Command line,\nMediaInfoLib - v26.10',
    'nice': 'nice (GNU coreutils) 9.4\nCopyright (C) 2023',
    'ionice': 'ionice from util-linux 2.39.3',
}


class Config:
    def __init__(self, **values):
        self.values = values

    def get(self, key, default=''):
        return self.values.get(key, default)


# ===================================================================== catalog

class VersionTests(unittest.TestCase):

    def test_each_tool_says_its_version_its_own_way(self):
        expected = {'mkvmerge': '98.0', 'ffprobe': '7.1.5', 'mediainfo': '26.10',
                    'nice': '9.4', 'ionice': '2.39.3'}
        for name, version in expected.items():
            with self.subTest(name):
                self.assertEqual(parse_version(tool(name), VERSION_TEXT[name])[0], version)

    def test_a_git_build_without_a_number_is_still_an_answer(self):
        version, line = parse_version(tool('ffprobe'), 'ffprobe version N-112233-gabc123 Copyright')
        self.assertIsNone(version)
        self.assertTrue(line.startswith('ffprobe version N-'))

    def test_no_answer_is_no_version(self):
        self.assertEqual(parse_version(tool('mkvmerge'), ''), (None, ''))


# ===================================================================== readers

class ReaderTests(unittest.TestCase):

    def test_mkvmerge_answer(self):
        info, problem = readers.parse('mkvmerge', 1, json.dumps(MKVMERGE_JSON), '')
        self.assertEqual(problem, '')
        self.assertEqual(info['container'], 'Matroska')
        self.assertEqual(info['duration_seconds'], 1420.512)
        self.assertEqual(info['counts'], {'video': 1, 'audio': 1, 'subtitles': 1})
        self.assertEqual((info['attachments'], info['chapters']), (2, 6))
        video, audio, subs = info['tracks']
        self.assertEqual((video['width'], video['height'], video['default']), (1920, 1080, True))
        self.assertEqual((audio['language'], audio['channels'], audio['name']), ('jpn', 2, 'Japanese'))
        self.assertEqual((subs['forced'], subs['name']), (True, 'Signs & Songs [GRP]'))
        self.assertEqual(info['warnings'], ['A synthetic warning'])

    def test_mkvmerge_not_recognising_the_file_is_a_failed_read(self):
        data = {'container': {'recognized': False}, 'errors': ['not a container']}
        info, problem = readers.parse('mkvmerge', 2, json.dumps(data), '')
        self.assertIsNone(info)
        self.assertIn('did not recognise', problem)

    def test_ffprobe_answer_keeps_cover_art_and_fonts_out_of_the_tracks(self):
        info, _ = readers.parse('ffprobe', 0, json.dumps(FFPROBE_JSON), '')
        self.assertEqual(info['counts'], {'video': 1, 'audio': 1, 'subtitles': 1})
        self.assertEqual(info['attachments'], 2)
        self.assertEqual(info['chapters'], 2)
        self.assertEqual(info['duration_seconds'], 2615.25)
        self.assertEqual(info['tracks'][1]['channels'], 6)
        self.assertEqual(info['tracks'][2]['name'], 'English SDH')

    def test_mediainfo_answer_and_what_it_does_not_count(self):
        info, _ = readers.parse('mediainfo', 0, json.dumps(MEDIAINFO_JSON), '')
        self.assertEqual(info['counts'], {'video': 1, 'audio': 1, 'subtitles': 1})
        self.assertEqual(info['chapters'], 2)
        self.assertIsNone(info['attachments'])
        self.assertEqual([t['index'] for t in info['tracks']], [0, 1, 2])
        self.assertEqual(info['tracks'][1]['language'], 'ja')

    def test_details_a_person_reads_from_mkvmerge(self):
        data = copy.deepcopy(MKVMERGE_JSON)
        video, audio, subs = (t['properties'] for t in data['tracks'])
        video.update({'color_transfer_characteristics': 16, 'default_duration': 41708333,
                      'tag_bps': '2964144'})
        audio.update({'language_ietf': 'ja', 'flag_original': True})
        subs.update({'flag_hearing_impaired': True, 'language_ietf': 'en-US'})
        data['attachments'] = [{'content_type': 'font/ttf', 'file_name': 'a.ttf'},
                               {'content_type': 'application/x-truetype-font'},
                               {'content_type': 'image/jpeg', 'file_name': 'cover.jpg'}]
        info, _ = readers.parse('mkvmerge', 0, json.dumps(data), '')
        video, audio, subs = info['tracks']
        self.assertEqual((video['format'], video['hdr'], video['frame_rate'], video['bitrate']),
                         ('HEVC', 'HDR10', 23.976, 2964144))
        self.assertEqual((audio['format'], audio['language_ietf'], audio['original']),
                         ('Opus', 'ja', True))
        self.assertEqual((subs['format'], subs['hearing_impaired'], subs['commentary']),
                         ('ASS', True, None))
        self.assertEqual((info['attachments'], info['fonts']), (3, 2))
        # BT.709 is not HDR, and a value the file does not state stays None.
        self.assertIsNone(readers.parse('mkvmerge', 0, json.dumps(MKVMERGE_JSON), '')[0]
                          ['tracks'][0]['hdr'])

    def test_details_a_person_reads_from_ffprobe(self):
        data = copy.deepcopy(FFPROBE_JSON)
        data['streams'][0].update({'codec_name': 'hevc', 'avg_frame_rate': '24000/1001',
                                   'color_transfer': 'smpte2084',
                                   'side_data_list': [{'side_data_type':
                                                       'DOVI configuration record'}]})
        data['streams'][1].update({'codec_name': 'eac3',
                                   'profile': 'Dolby Digital Plus + Dolby Atmos',
                                   'disposition': {'default': 1, 'comment': 1}})
        data['streams'][2]['disposition'] = {'default': 0, 'hearing_impaired': 1}
        data['streams'][4]['tags'] = {'mimetype': 'application/x-truetype-font'}
        info, _ = readers.parse('ffprobe', 0, json.dumps(data), '')
        video, audio, subs = info['tracks']
        self.assertEqual((video['format'], video['hdr'], video['frame_rate']),
                         ('HEVC', 'Dolby Vision', 23.976))
        self.assertEqual((audio['format'], audio['commentary']), ('DD+ Atmos', True))
        self.assertEqual((subs['format'], subs['hearing_impaired']), ('MP4 text', True))
        self.assertEqual(info['fonts'], 1)
        data['streams'][0].pop('side_data_list')
        data['streams'][0]['color_transfer'] = 'arib-std-b67'
        self.assertEqual(readers.parse('ffprobe', 0, json.dumps(data), '')[0]
                         ['tracks'][0]['hdr'], 'HLG')

    def test_details_a_person_reads_from_mediainfo(self):
        data = copy.deepcopy(MEDIAINFO_JSON)
        tracks = data['media']['track']
        tracks[1].update({'HDR_Format': 'SMPTE ST 2094 App 4', 'FrameRate': '25.000'})
        tracks[2].update({'Format': 'E-AC-3',
                          'Format_Commercial_IfAny': 'Dolby Digital Plus with Dolby Atmos'})
        info, _ = readers.parse('mediainfo', 0, json.dumps(data), '')
        video, audio, subs = info['tracks']
        self.assertEqual((video['hdr'], video['frame_rate']), ('HDR10+', 25.0))
        self.assertEqual(audio['format'], 'DD+ Atmos')
        # MediaInfo states neither fonts nor the hearing-impaired flag.
        self.assertEqual((info['fonts'], subs['hearing_impaired']), (None, None))

    def test_format_names(self):
        for kind, codec, expected in (
                ('video', 'AVC/H.264/MPEG-4p10', 'H.264'), ('video', 'h264', 'H.264'),
                ('video', 'HEVC/H.265/MPEG-H', 'HEVC'), ('video', 'AV1', 'AV1'),
                ('audio', 'E-AC-3', 'DD+'), ('audio', 'AC-3', 'DD'),
                ('audio', 'TrueHD Atmos', 'TrueHD Atmos'), ('audio', 'MLP FBA', 'TrueHD'),
                ('audio', 'DTS-HD Master Audio', 'DTS-HD MA'), ('audio', 'dts DTS-HD MA',
                                                                 'DTS-HD MA'),
                ('audio', 'DTS', 'DTS'), ('audio', 'aac LC', 'AAC'),
                ('subtitles', 'SubRip/SRT', 'SRT'), ('subtitles', 'UTF-8', 'SRT'),
                ('subtitles', 'HDMV PGS', 'PGS'), ('subtitles', 'hdmv_pgs_subtitle', 'PGS'),
                ('subtitles', 'VobSub', 'VobSub'), ('subtitles', 'SubStationAlpha', 'ASS'),
                ('video', 'Something/Else', 'Something'), ('audio', None, None)):
            with self.subTest(codec):
                self.assertEqual(readers.short_format(kind, codec), expected)

    def test_no_output_or_not_json_says_why(self):
        self.assertEqual(readers.parse('ffprobe', 1, '', 'Invalid data found\n')[1],
                         'Invalid data found')
        self.assertIn('JSON', readers.parse('mediainfo', 0, 'General\nFormat : x', '')[1])


# ===================================================================== local

class LocalFakes:
    """A `which` and a runner that answer like the real tools, and remember calls."""

    def __init__(self, found):
        self.found = found          # name -> path
        self.calls = []
        self.answers = {'mkvmerge': MKVMERGE_JSON, 'ffprobe': FFPROBE_JSON,
                        'mediainfo': MEDIAINFO_JSON}
        self.fail = set()

    def which(self, name, path):
        self.search = path
        return self.found.get(name)

    def run(self, argv, timeout):
        self.calls.append(argv)
        paths = {path: name for name, path in self.found.items()}
        # The last known binary in the line is the tool; nice and ionice come first.
        name = [paths[a] for a in argv if a in paths][-1]
        if argv[-1] in ('--version', '-version', '--Version'):
            return 0, VERSION_TEXT[name], '', 0.01
        if name in self.fail:
            return 2, '', f'{name}: cannot open the file', 0.02
        return 0, json.dumps(self.answers[name]), '', 0.05


ALL_LOCAL = {
    'mkvmerge': '/usr/bin/mkvmerge', 'mkvinfo': '/usr/bin/mkvinfo',
    'mkvextract': '/usr/bin/mkvextract', 'mkvpropedit': '/usr/bin/mkvpropedit',
    'ffprobe': '/usr/bin/ffprobe', 'ffmpeg': '/usr/bin/ffmpeg',
    'mediainfo': '/snap/bin/mediainfo', 'nice': '/usr/bin/nice', 'ionice': '/usr/bin/ionice',
}


class LocalTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.paths = {}
        for key, folder in (('MOVIE_DEST_PATH', 'movies'), ('TVSHOW_DEST_PATH', 'tv'),
                            ('ANIME_DEST_PATH', 'anime')):
            path = os.path.join(self.root, folder)
            os.makedirs(path)
            self.paths[key] = path
        season = os.path.join(self.paths['TVSHOW_DEST_PATH'], 'Example Show (2024)', 'Season 01')
        os.makedirs(season)
        Path(season, 'Example Show - S01E01 - Pilot.mkv').write_bytes(b'x' * 10)
        Path(season, '.Example Show - S01E02.mkv.Ab12Cd').write_bytes(b'partial')
        movie = os.path.join(self.paths['MOVIE_DEST_PATH'], 'Example Film (2020)')
        os.makedirs(movie)
        Path(movie, 'Example Film (2020).mp4').write_bytes(b'y' * 20)
        self.config = Config(**self.paths)
        patcher = patch.dict(os.environ, {'PATH': '/usr/local/bin:/usr/bin:/bin'})
        patcher.start()
        self.addCleanup(patcher.stop)

    def service(self, found=None):
        self.fakes = LocalFakes(dict(ALL_LOCAL if found is None else found))
        return MediaToolsService(self.config, run_local=self.fakes.run, which=self.fakes.which)

    def test_status_runs_nothing(self):
        service = self.service()
        status = service.status()
        self.assertEqual(status['local']['state'], 'not_checked')
        self.assertEqual(status['remote']['state'], 'not_checked')
        self.assertEqual(self.fakes.calls, [])

    def test_everything_found_reads_a_file_per_library(self):
        result = self.service().check('local')
        self.assertEqual(result['state'], 'ready')   # an empty library is not a tool problem
        self.assertIn('Nothing to try in: Anime', result['summary'])
        by_label = {s['label']: s for s in result['samples']}
        self.assertEqual(by_label['TV Shows']['file'],
                         os.path.join('Example Show (2024)', 'Season 01',
                                      'Example Show - S01E01 - Pilot.mkv'))
        self.assertEqual([r['tool'] for r in by_label['TV Shows']['reads']],
                         ['mkvmerge', 'ffprobe', 'mediainfo'])
        self.assertTrue(all(r['ok'] for r in by_label['TV Shows']['reads']))
        self.assertTrue(by_label['TV Shows']['writable'])
        self.assertEqual(by_label['TV Shows']['links'], 1)
        # A movie folder with only an MP4 still gets tried.
        self.assertTrue(by_label['Movies']['file'].endswith('.mp4'))
        self.assertEqual(by_label['Anime']['problem'], 'No video file found in this library.')

    def test_reads_run_at_low_priority(self):
        service = self.service()
        service.check('local')
        reads = [c for c in self.fakes.calls if '-J' in c]
        self.assertTrue(reads)
        self.assertEqual(reads[0][:6], ['/usr/bin/nice', '-n', '19', '/usr/bin/ionice', '-c', '3'])

    def test_a_snap_outside_the_own_path_is_found_and_its_limit_said(self):
        result = self.service().check('local')
        self.assertIn('/snap/bin', self.fakes.search.split(os.pathsep))
        mediainfo = next(t for t in result['tools'] if t['name'] == 'mediainfo')
        self.assertEqual(mediainfo['state'], 'ok')
        self.assertIn("Not on DragonCP's PATH", mediainfo['note'])
        self.assertIn('home folder', mediainfo['note'])
        self.assertNotIn('timeout', [h['name'] for h in result['helpers']])

    def test_missing_mkvtoolnix_is_not_ready(self):
        found = {k: v for k, v in ALL_LOCAL.items() if not k.startswith('mkv')}
        result = self.service(found).check('local')
        self.assertEqual(result['state'], 'not_ready')
        self.assertIn('MKVToolNix is not installed', result['summary'])
        mkvmerge = next(t for t in result['tools'] if t['name'] == 'mkvmerge')
        self.assertEqual((mkvmerge['state'], mkvmerge['install']),
                         ('missing', 'sudo apt install mkvtoolnix'))

    def test_mkvmerge_failing_on_an_mkv_is_not_ready(self):
        service = self.service()
        self.fakes.fail.add('mkvmerge')
        result = service.check('local')
        self.assertEqual(result['state'], 'not_ready')
        self.assertIn('could not read the file it tried in TV Shows', result['summary'])

    def test_missing_optional_tools_is_limited_and_named(self):
        found = {k: v for k, v in ALL_LOCAL.items() if k not in ('ffprobe', 'ffmpeg')}
        Path(self.paths['ANIME_DEST_PATH'], 'Example Anime - S01E01.mkv').write_bytes(b'z')
        result = self.service(found).check('local')
        self.assertEqual(result['state'], 'limited')
        self.assertIn('ffprobe, ffmpeg', result['summary'])

    def test_probe_reads_one_file_and_refuses_anything_outside_the_library(self):
        service = self.service()
        rel = os.path.join('Example Show (2024)', 'Season 01', 'Example Show - S01E01 - Pilot.mkv')
        result = service.probe('local', 'tvshows', rel)
        self.assertEqual((result['tool'], result['ok'], result['size']), ('mkvmerge', True, 10))
        self.assertEqual(result['info']['counts']['subtitles'], 1)
        mp4 = os.path.join('Example Film (2020)', 'Example Film (2020).mp4')
        self.assertEqual(service.probe('local', 'movies', mp4)['tool'], 'ffprobe')
        self.assertEqual(service.probe('local', 'tvshows', rel, tool='mediainfo')['tool'],
                         'mediainfo')

        outside = os.path.join(self.root, 'outside.mkv')
        Path(outside).write_bytes(b'o')
        link = os.path.join(self.paths['TVSHOW_DEST_PATH'], 'link.mkv')
        os.symlink(os.path.join(self.paths['TVSHOW_DEST_PATH'], rel), link)
        for bad, status in (('../outside.mkv', 403), ('link.mkv', 404), ('', 400),
                            ('Missing.mkv', 404)):
            with self.subTest(bad):
                with self.assertRaises(MediaToolsError) as caught:
                    service.probe('local', 'tvshows', bad)
                self.assertEqual(caught.exception.status, status)
        with self.assertRaises(MediaToolsError):
            service.probe('local', 'tvshows', rel, tool='mkvpropedit')

    def test_sample_search_is_name_ordered_and_skips_hidden_files(self):
        root = self.paths['ANIME_DEST_PATH']
        for name in ('B Show', 'A Show', '.hidden'):
            os.makedirs(os.path.join(root, name))
        Path(root, '.hidden', 'Z.mkv').write_bytes(b'1')
        Path(root, 'B Show', 'B.mkv').write_bytes(b'1')
        Path(root, 'A Show', 'A.mkv').write_bytes(b'1')
        self.assertEqual(_find_local_sample(root), os.path.join(root, 'A Show', 'A.mkv'))
        self.assertIsNone(_find_local_sample(root, limit=1))


# ===================================================================== remote

REMOTE_TOOL_LINES = '\n'.join([
    "@@TOOL mkvmerge|/usr/bin/mkvmerge|mkvmerge v100.0 ('Example') 64-bit",
    '@@TOOL ffprobe|/usr/bin/ffprobe|ffprobe version 7.1.5-0+deb13u1 Copyright',
    '@@TOOL mediainfo||',
    '@@TOOL nice|/usr/bin/nice|nice (GNU coreutils) 9.7',
    '@@TOOL ionice|/usr/bin/ionice|ionice from util-linux 2.41.5',
    '@@TOOL timeout|/usr/bin/timeout|timeout (GNU coreutils) 9.7',
])


def remote_read(name, data, code=0):
    return (f'@@BEGIN {name}\n{json.dumps(data, indent=2)}\n\n'
            f'@@END {name} {code} 1000000000 1250000000')


class FakeManager:
    def __init__(self):
        self.commands = []

    def run_command(self, command, timeout=60.0):
        self.commands.append(command)
        if '@@TOOL' in command:
            return 0, REMOTE_TOOL_LINES, ''
        if command.startswith('r='):
            if 'Anime' in command:
                return 0, '@@NOFILE', ''
            path = shlex.split(command.splitlines()[0][2:])[0] + '/Example Show/S01E01.mkv'
            return 0, '\n'.join([f'@@FILE {path}', '@@SIZE 1234',
                                 remote_read('mkvmerge', MKVMERGE_JSON),
                                 remote_read('ffprobe', FFPROBE_JSON)]), ''
        if command.startswith('f='):
            if 'Missing' in command:
                return 0, '@@NOFILE', ''
            return 0, '@@SIZE 99\n' + remote_read('mkvmerge', MKVMERGE_JSON), ''
        return 1, '', 'unexpected command'


class FakeSession:
    def __init__(self, alive=True, unavailable=None):
        self.is_alive = alive
        self.unavailable = unavailable
        self.manager = FakeManager()
        self.ensured = 0

    def alive(self):
        return self.is_alive

    def ensure(self):
        self.ensured += 1
        if self.unavailable:
            raise SessionUnavailable(self.unavailable, 'paused')
        self.is_alive = True
        return self.manager


class RemoteTests(unittest.TestCase):

    def setUp(self):
        self.now = [1_000_000.0]
        self.config = Config(MOVIE_PATH="/srv/media/Movies", TVSHOW_PATH="/srv/media/TV Shows",
                             ANIME_PATH="/srv/media/Anime")

    def service(self, session):
        return MediaToolsService(self.config, session, clock=lambda: self.now[0])

    def test_the_page_asking_never_logs_in(self):
        session = FakeSession(alive=False)
        result = self.service(session).check('remote', auto=True)
        self.assertEqual(result['state'], 'not_checked')
        self.assertEqual(session.ensured, 0)
        self.assertEqual(session.manager.commands, [])

    def test_a_session_that_cannot_open_says_why(self):
        session = FakeSession(alive=False, unavailable='Automatic connecting is paused.')
        service = self.service(session)
        result = service.check('remote')
        self.assertEqual((result['state'], result['summary']),
                         ('unavailable', 'Automatic connecting is paused.'))
        self.assertEqual(service.status()['remote']['state'], 'unavailable')

    def test_check_finds_the_readers_and_reads_a_file_per_library(self):
        session = FakeSession()
        result = self.service(session).check('remote')
        self.assertEqual(result['state'], 'limited')
        self.assertIn('MKVToolNix 100.0 reads your media on the remote server', result['summary'])
        self.assertIn('mediainfo', result['summary'])
        tools = {t['name']: t for t in result['tools']}
        self.assertEqual(set(tools), {'mkvmerge', 'ffprobe', 'mediainfo'})
        self.assertEqual(tools['mediainfo']['state'], 'missing')
        tv = next(s for s in result['samples'] if s['label'] == 'TV Shows')
        self.assertEqual((tv['file'], tv['size']), ('Example Show/S01E01.mkv', 1234))
        self.assertEqual([(r['tool'], r['ok'], r['seconds']) for r in tv['reads']],
                         [('mkvmerge', True, 0.25), ('ffprobe', True, 0.25)])
        anime = next(s for s in result['samples'] if s['label'] == 'Anime')
        self.assertEqual(anime['problem'], 'No video file found in this library.')
        # One detection and one script per library, all on the one session.
        self.assertEqual(len(session.manager.commands), 4)

    def test_remote_paths_are_quoted_and_reads_bounded(self):
        session = FakeSession()
        self.service(session).check('remote')
        tv_script = next(c for c in session.manager.commands if 'TV Shows' in c)
        self.assertTrue(tv_script.startswith("r='/srv/media/TV Shows'"))
        self.assertIn("/usr/bin/timeout 30 /usr/bin/nice -n 19 /usr/bin/ionice -c 3 "
                      "/usr/bin/mkvmerge -J \"$f\"", tv_script)
        self.assertNotIn('mediainfo', tv_script)   # not installed there

    def test_a_second_check_within_the_spacing_is_answered_from_the_first(self):
        session = FakeSession()
        service = self.service(session)
        service.check('remote')
        sent = len(session.manager.commands)
        self.now[0] += REMOTE_CHECK_SPACING - 1
        again = service.check('remote')
        self.assertTrue(again['throttled'])
        self.assertEqual(len(session.manager.commands), sent)
        self.now[0] += 2
        self.assertNotIn('throttled', service.check('remote'))
        self.assertGreater(len(session.manager.commands), sent)

    def test_probe_on_the_remote_server(self):
        session = FakeSession()
        service = self.service(session)
        result = service.probe('remote', 'tvshows', "Example Show/It's S01E01.mkv")
        self.assertEqual((result['tool'], result['ok'], result['size']), ('mkvmerge', True, 99))
        probe_script = session.manager.commands[-1]
        self.assertTrue(probe_script.startswith(
            'f=' + shlex.quote("/srv/media/TV Shows/Example Show/It's S01E01.mkv")))
        with self.assertRaises(MediaToolsError) as caught:
            service.probe('remote', 'tvshows', 'Missing.mkv')
        self.assertEqual(caught.exception.status, 404)

    def test_probe_with_no_check_yet_only_asks_which_tools_there_are(self):
        session = FakeSession()
        service = self.service(session)
        service.probe('remote', 'tvshows', 'Example Show/S01E01.mkv')
        service.probe('remote', 'tvshows', 'Example Show/S01E02.mkv')
        kinds = [c.split('\n', 1)[0][:2] for c in session.manager.commands]
        # One tool lookup, then one read each: no sample search (`r=`) at all.
        self.assertEqual(len(kinds), 3)
        self.assertIn('@@TOOL', session.manager.commands[0])
        self.assertEqual(kinds[1:], ['f=', 'f='])
        # Settings still says nothing was checked: a lookup is not a check.
        self.assertEqual(service.status()['remote']['state'], 'not_checked')

    def test_probe_says_why_when_the_remote_server_cannot_be_reached(self):
        session = FakeSession(alive=False, unavailable='Automatic connecting is paused.')
        with self.assertRaises(MediaToolsError) as caught:
            self.service(session).probe('remote', 'tvshows', 'Example Show/S01E01.mkv')
        self.assertEqual((caught.exception.status, caught.exception.message),
                         (409, 'Automatic connecting is paused.'))
        self.assertEqual(session.manager.commands, [])

    def test_probe_never_leaves_the_library_folder(self):
        session = FakeSession()
        service = self.service(session)
        service.check('remote')
        sent = len(session.manager.commands)
        for bad in ('../../etc/passwd', 'Example/../../Movies/x.mkv', 'a\nb.mkv'):
            with self.subTest(bad):
                with self.assertRaises(MediaToolsError):
                    service.probe('remote', 'tvshows', bad)
        self.assertEqual(len(session.manager.commands), sent)

    def test_a_linked_folder_does_not_lead_out_of_the_library(self):
        """Only the remote server can tell, so the command itself is run here."""
        with tempfile.TemporaryDirectory() as tmp:
            root, outside = os.path.join(tmp, "It's a library"), os.path.join(tmp, 'outside')
            os.makedirs(os.path.join(root, 'Example Show'))
            os.makedirs(outside)
            for folder in (os.path.join(root, 'Example Show'), outside):
                with open(os.path.join(folder, 'S01E01.mkv'), 'w', encoding='utf-8') as handle:
                    handle.write('x')
            os.symlink(outside, os.path.join(root, 'Linked'))

            session = FakeSession()
            service = self.service(session)
            service.check('remote')
            entry = {'name': 'mkvmerge', 'version': '1'}

            def run(rel):
                session.manager.commands.clear()
                service._probe_remote(root, ('tvshows', ''), rel, entry,
                                      {'tools': [], 'helpers': []}, False)
                command = session.manager.commands[0]
                return subprocess.run(['sh', '-c', command], capture_output=True, text=True).stdout

            self.assertIn('@@SIZE 1', run('Example Show/S01E01.mkv'))
            answer = run('Linked/S01E01.mkv')
            self.assertIn('@@NOFILE', answer)
            self.assertNotIn('@@SIZE', answer)

    def test_marker_parsing_survives_odd_output(self):
        parsed = _parse_remote('noise\n@@FILE /a/b c.mkv\n@@SIZE x\n@@BEGIN mkvmerge\n{}\n'
                               '@@END mkvmerge 2 1 N')
        self.assertEqual(parsed['file'], '/a/b c.mkv')
        self.assertIsNone(parsed['size'])
        self.assertEqual(parsed['reads']['mkvmerge'], (2, '{}', None))


# ===================================================================== routes

class RouteTests(unittest.TestCase):

    def setUp(self):
        fakes = LocalFakes(ALL_LOCAL)
        self.service = MediaToolsService(Config(), FakeSession(alive=False),
                                         run_local=fakes.run, which=fakes.which)
        media_tools_routes.init_media_tools_routes(self.service)
        app = Flask(__name__)
        app.register_blueprint(media_tools_routes.media_tools_bp, url_prefix='/api')
        self.client = app.test_client()

    def _sign_in(self):
        for target, value in (('auth.get_token_from_request', 'token'),
                              ('auth.validate_token', SIGNED_IN_PAYLOAD)):
            patcher = patch(target, return_value=value)
            self.addCleanup(patcher.stop)
            patcher.start()
        patcher = patch('auth.resolve_identity', return_value=(SIGNED_IN_IDENTITY, auth.REASON_OK))
        self.addCleanup(patcher.stop)
        patcher.start()

    def test_everything_needs_a_sign_in(self):
        self.assertEqual(self.client.get('/api/media-tools').status_code, 401)
        for path in ('/api/media-tools/check', '/api/media-tools/probe'):
            self.assertEqual(self.client.post(path, json={}).status_code, 401)

    def test_status_check_and_refusals(self):
        self._sign_in()
        status = self.client.get('/api/media-tools').get_json()
        self.assertEqual((status['local']['state'], status['remote']['state']),
                         ('not_checked', 'not_checked'))
        self.assertFalse(status['remote']['session']['connected'])
        checked = self.client.post('/api/media-tools/check', json={'side': 'local'}).get_json()
        self.assertTrue(checked['success'])
        self.assertEqual(len(checked['result']['tools']), 7)
        self.assertEqual(self.client.post('/api/media-tools/check',
                                          json={'side': 'elsewhere'}).status_code, 404)
        self.assertEqual(self.client.post('/api/media-tools/check', data='x').status_code, 400)
        refused = self.client.post('/api/media-tools/probe',
                                   json={'side': 'local', 'library': 'tvshows', 'path': 'a.mkv'})
        self.assertEqual(refused.status_code, 409)   # no local folder set
        self.assertIn('No local folder', refused.get_json()['error'])


# ===================================================================== real tool

@unittest.skipUnless(shutil.which('mkvmerge'), 'MKVToolNix is not installed')
class RealMkvmergeTests(unittest.TestCase):
    """A synthetic MKV made by mkvmerge itself, read back through the service."""

    def test_reads_a_file_mkvmerge_made(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = os.path.join(tmp, 'tv', 'Example Show (2024)', 'Season 01')
            os.makedirs(library)
            srt = os.path.join(tmp, 'sub.srt')
            Path(srt).write_text('1\n00:00:01,000 --> 00:00:02,000\nExample line\n')
            target = os.path.join(library, 'Example Show - S01E01 - Pilot.mkv')
            subprocess.run(['mkvmerge', '-q', '-o', target, '--language', '0:eng',
                            '--track-name', '0:English [GRP]', srt], check=True)
            service = MediaToolsService(Config(TVSHOW_DEST_PATH=os.path.join(tmp, 'tv')))
            result = service.probe('local', 'tvshows', os.path.relpath(target, os.path.join(tmp, 'tv')))
            self.assertTrue(result['ok'], result)
            (track,) = result['info']['tracks']
            self.assertEqual((track['type'], track['language'], track['name']),
                             ('subtitles', 'eng', 'English [GRP]'))


# ===================================================================== SSH runner

class FakeChannel:
    def __init__(self, chunks, exit_after=True):
        self.chunks = list(chunks)     # ('out'|'err', bytes)
        self.exit_after = exit_after
        self.closed = False

    def exec_command(self, command):
        self.command = command

    def recv_ready(self):
        return bool(self.chunks) and self.chunks[0][0] == 'out'

    def recv_stderr_ready(self):
        return bool(self.chunks) and self.chunks[0][0] == 'err'

    def recv(self, n):
        return self.chunks.pop(0)[1]

    recv_stderr = recv

    def exit_status_ready(self):
        return self.exit_after and not self.chunks

    def recv_exit_status(self):
        return 0

    def close(self):
        self.closed = True


class FakeTransport:
    def __init__(self, channel):
        self.channel = channel

    def is_active(self):
        return True

    def open_session(self, timeout=None):
        return self.channel


class FakeClient:
    def __init__(self, channel):
        self.transport = FakeTransport(channel)

    def get_transport(self):
        return self.transport


class RunCommandTests(unittest.TestCase):

    def manager(self, channel):
        manager = SSHManager('remote.example', 'media')
        manager.client = FakeClient(channel)
        manager.connected = True
        return manager

    def test_reads_both_streams_while_the_command_runs(self):
        channel = FakeChannel([('out', b'{"a":'), ('err', b'warn'), ('out', b' 1}')])
        code, out, err = self.manager(channel).run_command('true')
        self.assertEqual((code, out, err), (0, '{"a": 1}', 'warn'))
        self.assertTrue(channel.closed)

    def test_output_that_comes_after_the_exit_status_is_read(self):
        # The status can overtake the last of the output. Taking it as the end
        # made a listing that was cut short look complete.
        class Late(FakeChannel):
            asked = 0

            @property
            def eof_received(self):
                self.asked += 1
                if self.asked == 2:
                    self.chunks.append(('out', b' and the rest'))
                return self.asked > 2

        code, out, _ = self.manager(Late([('out', b'the first part')])).run_command('ls')
        self.assertEqual((code, out), (0, 'the first part and the rest'))

    def test_the_last_output_can_arrive_together_with_the_end(self):
        # Both just after a read that found nothing: the usual way a short
        # answer ends, because one network packet carries all of it.
        class Together(FakeChannel):
            eof_received = False

            def exit_status_ready(self):
                if not self.eof_received:
                    self.chunks.append(('out', b' and the rest'))
                    self.eof_received = True
                return True

        code, out, _ = self.manager(Together([('out', b'the first part')])).run_command('ls')
        self.assertEqual((code, out), (0, 'the first part and the rest'))

    def test_a_dropped_connection_is_reported_at_once(self):
        channel = FakeChannel([('out', b'the first part')])
        channel.eof_received, channel.closed = False, True
        channel.recv_exit_status = lambda: -1
        started = time.monotonic()
        code, out, _ = self.manager(channel).run_command('ls')
        self.assertEqual((code, out), (-1, 'the first part'))
        self.assertLess(time.monotonic() - started, 2)

    def test_a_program_left_in_the_background_is_not_waited_for(self):
        channel = FakeChannel([('out', b'started')])
        channel.eof_received = False
        with patch('ssh.LAST_OUTPUT_SECONDS', 0.05):
            code, out, _ = self.manager(channel).run_command('serve &')
        self.assertEqual((code, out), (0, 'started'))

    def test_a_listing_is_read_with_the_same_care(self):
        # `execute_command` used to wait for the exit status first, which never
        # comes once a long listing has filled the channel.
        line = b'x' * 1024
        channel = FakeChannel([('out', line)] * 4096)
        code, out, _ = self.manager(channel).execute_command('find')
        self.assertEqual((code, len(out)), (0, 4096 * 1024))

    def test_gives_up_at_the_deadline(self):
        channel = FakeChannel([], exit_after=False)
        code, _, err = self.manager(channel).run_command('sleep 100', timeout=0.05)
        self.assertEqual(code, 124)
        self.assertIn('No answer within', err)
        self.assertTrue(channel.closed)

    def test_not_connected(self):
        manager = SSHManager('remote.example', 'media')
        self.assertEqual(manager.run_command('true'), (1, '', 'Not connected'))


if __name__ == '__main__':
    unittest.main()
