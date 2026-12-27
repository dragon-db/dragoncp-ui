#!/usr/bin/env python3
"""
Track edits from Explore (TASK-029): tidy track names, remove subtitle tracks.

Pins:
  * cleaning drops credits, sites, an at-sign credit and the ticked words
    (with the brackets around them) and keeps what describes the track
    (SDH, Forced, a commentary's speakers, a bitrate after an at sign);
  * a rewrite names a track from its language, region and kind, and gives up
    (falls back to cleaning) when the language is unknown;
  * the release group comes from the file name's last bracket or scene
    suffix, and is pre-ticked only when a track name contains it;
  * the preview reads every file, says per track what changes, groups the
    subtitles for removal and decides per file: names only -> mkvpropedit in
    place; a removal, or a file a backup shares -> a rewrite;
  * applying renames in place without changing the size, rewrites a file
    with the removed tracks gone and the original kept in Backups, records
    both, and Undo puts each back;
  * test mode rehearses: the same report, no file touched, nothing recorded;
  * a file that changed since the preview is refused; a title a sync is
    copying into is refused, and the folder is held while a job runs;
  * Explore compares an edited file at its size before the edit, so a
    rewritten file is In sync, not Upgrade;
  * a job that cannot start gives its folder back and leaves nothing running;
  * edits stack: undoing a rename leaves the removal beneath it recognised
    and undoable, and Undo stays open until every file is back;
  * at start-up a job a restart cut short is closed and its files can be put
    back, and the work folder is left alone in test mode.

The MKV files are made here by mkvmerge from made-up subtitles; no real
media is involved. Those tests skip where MKVToolNix is not installed.
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from services.media_tools import track_names as tn  # noqa: E402
from services.media_tools.track_edits import (  # noqa: E402
    TrackEditError, TrackEditService, parse_overrides, parse_recipe,
)

HAVE_MKVTOOLNIX = bool(shutil.which('mkvmerge') and shutil.which('mkvpropedit'))
SHOW = 'Example Show (2024)'


# ------------------------------------------------------------------ names

class CleanTests(unittest.TestCase):
    def test_a_ticked_word_goes_with_its_brackets(self):
        self.assertEqual(tn.clean('[GROUP] English', ['GROUP']), 'English')
        self.assertEqual(tn.clean('Signs & Songs [GROUP]', ['GROUP']), 'Signs & Songs')
        self.assertEqual(tn.clean('Full Subtitles [GROUP Modified]', ['GROUP']), 'Full Subtitles')
        self.assertEqual(tn.clean('Full Subtitles [GROUP/OTHER]', ['GROUP']), 'Full Subtitles')

    def test_a_bracket_keeps_what_describes_the_track(self):
        self.assertEqual(tn.clean('English [SDH GROUP]', ['GROUP']), 'English [SDH]')
        self.assertEqual(tn.clean('English [Forced]', ['GROUP']), 'English [Forced]')

    def test_a_word_is_matched_whole(self):
        self.assertEqual(tn.clean('GRPS', ['GRP']), 'GRPS')
        self.assertEqual(tn.clean('grp subs', ['GRP']), 'subs')

    def test_sites_and_at_sign_credits_go_without_ticking(self):
        self.assertIsNone(tn.clean('uploader @ example.tv'))
        self.assertEqual(tn.clean('English Dub @ example.tv'), 'English Dub')
        self.assertIsNone(tn.clean('example.me'))
        self.assertEqual(tn.clean('Signs & Songs@GROUP'), 'Signs & Songs')
        self.assertEqual(tn.clean('example.com | English'), 'English')

    def test_a_bitrate_after_an_at_sign_stays(self):
        self.assertEqual(tn.clean('Japanese FLAC 2.0 @ 1418 Kbps'),
                         'Japanese FLAC 2.0 @ 1418 Kbps')
        self.assertEqual(tn.clean('AAC2.0@192Kbps'), 'AAC2.0@192Kbps')

    def test_encoder_credits_go_and_a_commentary_stays(self):
        self.assertIsNone(tn.clean('Encoded by somebody'))
        self.assertIsNone(tn.clean('Presented By GROUP'))
        self.assertIsNone(tn.clean('By somebody'))
        self.assertEqual(tn.clean('Commentary by the director'), 'Commentary by the director')

    def test_separators_and_empty_brackets_are_tidied(self):
        self.assertEqual(tn.clean('GROUP - English [Full]', ['GROUP']), 'English [Full]')
        self.assertEqual(tn.clean('GROUP - [AAC 2.0]', ['GROUP']), 'AAC 2.0')
        self.assertIsNone(tn.clean('[GROUP]', ['GROUP']))
        self.assertIsNone(tn.clean(None, ['GROUP']))

    def test_find_and_replace(self):
        self.assertEqual(tn.replace('English subs', [{'find': 'subs', 'replace': ''}]), 'English')
        self.assertEqual(tn.replace('Eng', [{'find': '^eng$', 'replace': 'English',
                                             'regex': True}]), 'English')
        self.assertIsNotNone(tn.check_rules([{'find': '(', 'regex': True}]))
        self.assertIsNone(tn.check_rules([{'find': '(', 'regex': False}]))


class EmbeddedTitleTests(unittest.TestCase):
    """The title stored inside a file: a release name goes, a plain name stays."""

    def test_release_names_and_credits_are_recognised(self):
        for title in ('Example.Show.S01E01.1080p.WEB-DL-GROUP', 'Example.Film.2024',
                      'Example_Show_01', 'Example Film 1080p BluRay x265',
                      'Example Show [OTHER]', 'Example Film.mkv', 'Encoded by X',
                      'By X', 'example.tv', 'www.example.com - Example Film'):
            self.assertTrue(tn.release_title(title), title)

    def test_a_plain_name_is_left_alone(self):
        for title in ('Example Film', 'Example Film (2024)', 'Episode Name', 'E.T.',
                      'S.W.A.T.', 'Mr. Example', 'Example: Part 2', 'Alpha-Bravo',
                      'Example Show - S01E01 - Episode Name', '', None):
            self.assertFalse(tn.release_title(title), title)

    def test_a_ticked_word_makes_it_a_release_name(self):
        self.assertFalse(tn.release_title('Example Film GROUP'))
        self.assertTrue(tn.release_title('Example Film GROUP', ['GROUP']))
        self.assertFalse(tn.release_title('Example Film GROUPS', ['GROUP']))


class RewriteTests(unittest.TestCase):
    def test_language_region_and_kind(self):
        self.assertEqual(tn.rewrite({'type': 'subtitles', 'language': 'por',
                                     'name': 'Brazilian | SDH'}), 'Portuguese (Brazil, SDH)')
        self.assertEqual(tn.rewrite({'type': 'subtitles', 'language': 'spa',
                                     'language_ietf': 'es-419', 'name': None}),
                         'Spanish (Latin America)')
        self.assertEqual(tn.rewrite({'type': 'subtitles', 'language': 'eng', 'forced': True,
                                     'name': 'Forced'}), 'English (Forced)')
        self.assertEqual(tn.rewrite({'type': 'subtitles', 'language': 'eng',
                                     'name': '[GROUP] English (Signs/Songs Only) ASS'}),
                         'English (Signs & Songs)')
        # Forced by nature: one word says it.
        self.assertEqual(tn.rewrite({'type': 'subtitles', 'language': 'eng', 'forced': True,
                                     'name': 'Signs & Songs'}), 'English (Signs & Songs)')
        self.assertEqual(tn.rewrite({'type': 'subtitles', 'language': 'chi',
                                     'language_ietf': 'zh-Hant', 'name': None}),
                         'Chinese (Traditional)')

    def test_audio_channels_and_commentary(self):
        track = {'type': 'audio', 'language': 'jpn', 'channels': 2, 'name': 'junk'}
        self.assertEqual(tn.rewrite(track), 'Japanese')
        self.assertEqual(tn.rewrite(track, channels=True), 'Japanese 2.0')
        self.assertEqual(tn.rewrite({'type': 'audio', 'language': 'eng', 'channels': 2,
                                     'name': 'Commentary with the cast'}),
                         'English (Commentary)')

    def test_unknown_language_gives_up(self):
        self.assertIsNone(tn.rewrite({'type': 'subtitles', 'language': 'und', 'name': 'x'}))

    def test_subtitle_kind(self):
        self.assertEqual(tn.subtitle_kind({'type': 'subtitles', 'forced': True}), 'forced')
        self.assertEqual(tn.subtitle_kind({'type': 'subtitles', 'name': 'English SDH'}), 'sdh')
        self.assertEqual(tn.subtitle_kind({'type': 'subtitles', 'name': 'Signs & Songs'}),
                         'signs')
        self.assertEqual(tn.subtitle_kind({'type': 'subtitles', 'forced': True,
                                           'name': 'Signs & Songs'}), 'signs')
        self.assertEqual(tn.subtitle_kind({'type': 'subtitles', 'name': 'Dialogue'}), 'full')


class SuggestionTests(unittest.TestCase):
    def test_release_group_forms(self):
        self.assertEqual(tn.release_group(f'{SHOW} - S01E01 - Pilot [WEBDL-1080p][GROUP-Tag].mkv'),
                         ['GROUP-Tag', 'GROUP'])
        self.assertEqual(tn.release_group('A.B.C.S01E01.1080p.x265-GROUP.mkv'), ['GROUP'])
        self.assertEqual(tn.release_group('no group here.mkv'), [])

    def test_only_words_a_track_name_holds_are_offered(self):
        files = [{'name': f'{SHOW} - S01E0{n} - Pilot [WEBDL-1080p][GROUP-Tag].mkv',
                  'tracks': [{'type': 'subtitles', 'name': '[GROUP] English'},
                             {'type': 'subtitles', 'name': 'English SDH'},
                             {'type': 'audio', 'name': 'Commentary by the director'},
                             {'type': 'video', 'name': 'Encoded by OTHER'}]} for n in (1, 2)]
        words = tn.suggest_words(files)
        self.assertEqual([w['word'] for w in words], ['GROUP'])
        self.assertTrue(words[0]['ticked'])
        self.assertEqual(words[0]['files'], 2)

    def test_a_bracketed_credit_is_ticked_even_when_it_is_another_group(self):
        files = [{'name': f'{SHOW} - S01E01 - Pilot [WEBDL-1080p][GROUP-Tag].mkv',
                  'tracks': [{'type': 'subtitles', 'name': 'Signs & Songs [OTHER]'},
                             {'type': 'subtitles', 'name': 'Dialogue@THIRD'},
                             {'type': 'audio', 'name': 'STREAMER - English'}]}]
        words = {w['word']: (w['ticked'], w['source']) for w in tn.suggest_words(files)}
        self.assertEqual(words, {'OTHER': (True, 'credit'), 'THIRD': (True, 'credit'),
                                 'STREAMER': (False, 'track names')})

    def test_saved_words_come_back_ticked(self):
        files = [{'name': 'x.mkv', 'tracks': [{'type': 'audio', 'name': 'English | OTHER'}]}]
        words = tn.suggest_words(files, saved=['OTHER'])
        self.assertEqual(words[0], {'word': 'OTHER', 'files': 1, 'ticked': True,
                                    'source': 'saved'})

    def test_descriptions_are_never_offered(self):
        files = [{'name': 'x.mkv', 'tracks': [
            {'type': 'subtitles', 'name': n} for n in (
                'Brazilian | SDH', 'Latin American', 'Español', 'English [CC]', '5.1 channels',
                'Commentary by the director and cast', 'Signs & Songs')]}]
        self.assertEqual(tn.suggest_words(files), [])


class RecipeTests(unittest.TestCase):
    def test_defaults_and_validation(self):
        recipe = parse_recipe({'names': {'video': 'clear'}, 'words': ['A', 'a', ' ']})
        self.assertEqual(recipe['names'], {'video': 'clear', 'audio': 'keep', 'subtitles': 'keep'})
        self.assertEqual(recipe['words'], ['A'])
        with self.assertRaises(TrackEditError):
            parse_recipe({'names': {'video': 'rewrite'}})
        self.assertEqual(recipe['title'], 'keep')
        self.assertEqual(parse_recipe({'title': 'clean'})['title'], 'clean')
        with self.assertRaises(TrackEditError):
            parse_recipe({'title': 'rewrite'})
        with self.assertRaises(TrackEditError):
            parse_recipe({'replace': [{'find': '(', 'regex': True}]})
        with self.assertRaises(TrackEditError):
            parse_recipe({'replace': [{'find': str(n)} for n in range(6)]})

    def test_overrides(self):
        self.assertEqual(parse_overrides({'a.mkv': {'1': {'name': '  ', 'remove': 1}}}),
                         {'a.mkv': {'1': {'name': None, 'remove': True}}})
        with self.assertRaises(TrackEditError):
            parse_overrides({'a.mkv': {'1': {'name': 'x' * 300}}})


# ------------------------------------------------------------------ files

class FakeQueue:
    def __init__(self):
        self.held = {}
        self.busy = set()
        self.released = []

    def check_duplicate_destination(self, path, _id=None):
        hit = any(path == b or path.startswith(b + '/') or b.startswith(path + '/')
                  for b in list(self.busy) + list(self.held.values()))
        return hit, ('other' if hit else None)

    def hold_folder(self, hold_id, path):
        if self.check_duplicate_destination(path)[0]:
            return False, 'other'
        self.held[hold_id] = path
        return True, None

    def unregister_transfer(self, hold_id, path=None):
        self.held.pop(hold_id, None)
        self.released.append(hold_id)


class Config(dict):
    """The settings as a plain mapping, with the one extra call the Backup Engine makes."""

    def get_destination_paths(self):
        return [value for key, value in self.items() if key.endswith('_DEST_PATH') and value]


class FakeCoordinator:
    """The queue's folder lock, and a real Backup Engine over the test's folders."""

    def __init__(self, tmp, config):
        from tests.test_backup_engine import Stack
        self.queue_manager = FakeQueue()
        self.stack = Stack(tmp, libraries=config, coordinator=self).attach(self)


def _srt(path, text):
    Path(path).write_text(f'1\n00:00:01,000 --> 00:00:03,000\n{text}\n\n'
                          f'2\n00:01:00,000 --> 00:01:02,000\n{text} again\n', encoding='utf-8')


@unittest.skipUnless(HAVE_MKVTOOLNIX, 'MKVToolNix is not installed')
class TrackEditFileTests(unittest.TestCase):
    def setUp(self):
        from models.database import DatabaseManager
        from services.media_tools.service import MediaToolsService

        self.tmp = tempfile.mkdtemp(prefix='dcp-track-edits-')
        self.library = os.path.join(self.tmp, 'tv')
        self.backup = os.path.join(self.tmp, 'backup')
        os.makedirs(self.backup)
        self.season = os.path.join(self.library, SHOW, 'Season 01')
        os.makedirs(self.season)
        subs = os.path.join(self.tmp, 'subs')
        os.makedirs(subs)
        for lang in ('en', 'fr', 'de'):
            _srt(os.path.join(subs, f'{lang}.srt'), f'Line {lang}')
        self.files = []
        for n in (1, 2):
            name = f'{SHOW} - S01E0{n} - Pilot [WEBDL-1080p][GROUP-Tag].mkv'
            out = os.path.join(self.season, name)
            subprocess.run([
                'mkvmerge', '-q', '-o', out, '--title', f'Example.Show.S01E0{n}-GROUP',
                '--language', '0:eng', '--track-name', '0:[GROUP] English',
                os.path.join(subs, 'en.srt'),
                '--language', '0:fre', '--track-name', '0:French',
                os.path.join(subs, 'fr.srt'),
                '--language', '0:ger', '--forced-display-flag', '0:1',
                '--track-name', '0:Forced@GROUP', os.path.join(subs, 'de.srt'),
            ], check=True)
            self.files.append(f'{SHOW}/Season 01/{name}')
        self.config = Config({'TVSHOW_DEST_PATH': self.library, 'BACKUP_PATH': self.backup})
        self.db = DatabaseManager(os.path.join(self.tmp, 'test.db'))
        # The engine reads test mode from the environment; the service is told
        # separately, below.
        env = patch.dict(os.environ, {'TEST_MODE': '0'})
        env.start()
        self.addCleanup(env.stop)
        self.coordinator = FakeCoordinator(self.tmp, self.config)
        self.test_mode = False
        self.service = TrackEditService(
            self.config, self.db, MediaToolsService(self.config),
            coordinator=self.coordinator, test_mode=lambda: self.test_mode)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------------------------------------------------------------- helpers

    def kept_path(self, version, full):
        """Where Backups holds this version's copy of the file."""
        return os.path.join(
            self.coordinator.stack.service.layout.absolute(version['capture_path']),
            os.path.basename(full))

    def recipe(self, **changes):
        base = {'names': {'video': 'clear', 'audio': 'clean', 'subtitles': 'clean'},
                'title': 'clear', 'words': ['GROUP']}
        base.update(changes)
        return parse_recipe(base)

    def stamps(self, preview):
        return {f['path']: {'size': f['size'], 'mtime': f['mtime']} for f in preview['files']}

    def wait(self, job):
        """The finished job, once its own worker has written its last record.

        The job reads "done" a moment before the worker stores that and lets
        go of the service, so the status alone is too early: the next step
        would find the edit "still running", and tearDown would remove the
        database under a worker that is still writing to it.
        """
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if self.service.job(job['id'])['status'] != 'running':
                break
            time.sleep(0.05)
        else:
            self.fail('the job did not finish')
        for worker in threading.enumerate():
            if worker.name == f"track-edit-{job['id']}":
                worker.join(max(0.0, deadline - time.monotonic()))
                self.assertFalse(worker.is_alive(), 'the job did not finish')
        return self.service.job(job['id'])

    def tracks(self, rel):
        out = subprocess.run(['mkvmerge', '-J', os.path.join(self.library, rel)],
                             capture_output=True, text=True, check=True).stdout
        data = json.loads(out)
        return (data['container']['properties'].get('title'),
                [(t['properties'].get('language'), t['properties'].get('track_name'))
                 for t in data['tracks']])

    def age(self, rel, seconds=10):
        """Files made a moment ago share a second; set mtimes apart so a change shows."""
        full = os.path.join(self.library, rel)
        st = os.stat(full)
        os.utime(full, (st.st_atime, st.st_mtime - seconds))

    # ---------------------------------------------------------------- preview

    def test_clean_clears_a_release_name_and_keeps_a_plain_title(self):
        plain = os.path.join(self.library, self.files[1])
        subprocess.run(['mkvpropedit', '-q', plain, '--edit', 'info',
                        '--set', 'title=Example Show'], check=True)
        recipe = self.recipe(title='clean', words=[])
        preview = self.service.preview('tvshows', self.files, recipe, {})
        release, kept = preview['files']
        self.assertEqual(release['title'],
                         {'old': 'Example.Show.S01E01-GROUP', 'new': None, 'changed': True})
        self.assertEqual(kept['title'],
                         {'old': 'Example Show', 'new': 'Example Show', 'changed': False})
        self.assertEqual(preview['totals']['title_changes'], 1)
        # Clear still removes both.
        cleared = self.service.preview('tvshows', self.files, self.recipe(), {})
        self.assertEqual(cleared['totals']['title_changes'], 2)

    def test_preview_says_what_changes_per_track(self):
        preview = self.service.preview('tvshows', self.files, self.recipe(), {})
        self.assertIsNone(preview['blocker'])
        first = preview['files'][0]
        self.assertEqual(first['action'], 'propedit')
        names = [(t['old_name'], t['new_name'], t['changed']) for t in first['tracks']]
        self.assertEqual(names, [('[GROUP] English', 'English', True),
                                 ('French', 'French', False),
                                 ('Forced@GROUP', 'Forced', True)])
        self.assertTrue(first['title']['changed'])
        self.assertIsNone(first['title']['new'])
        self.assertEqual(preview['totals']['renames'], 4)
        groups = {g['key']: g for g in preview['subtitle_groups']}
        self.assertEqual(set(groups), {'English|full', 'French|full', 'German|forced'})
        self.assertEqual(groups['French|full']['files'], 2)
        self.assertEqual(preview['suggestions'][0]['word'], 'GROUP')
        self.assertTrue(preview['suggestions'][0]['ticked'])
        self.assertNotIn('root', preview)

    def test_a_removal_or_a_shared_file_means_a_rewrite(self):
        preview = self.service.preview('tvshows', self.files,
                                       self.recipe(remove=['French|full']), {})
        self.assertEqual({f['action'] for f in preview['files']}, {'remux'})
        self.assertEqual(preview['totals']['removals'], 2)
        self.assertGreater(preview['totals']['remux_bytes'], 0)

        os.link(os.path.join(self.library, self.files[0]), os.path.join(self.tmp, 'shared.mkv'))
        preview = self.service.preview('tvshows', self.files[:1], self.recipe(), {})
        self.assertEqual((preview['files'][0]['action'], preview['files'][0]['why']),
                         ('remux', 'linked'))

    def test_overrides_win(self):
        preview = self.service.preview('tvshows', self.files[:1], self.recipe(), {})
        french = preview['files'][0]['tracks'][1]
        overrides = parse_overrides({self.files[0]: {french['key']: {'name': 'French (Paris)'},
                                     preview['files'][0]['tracks'][2]['key']: {'remove': True}}})
        preview = self.service.preview('tvshows', self.files[:1], self.recipe(), overrides)
        tracks = preview['files'][0]['tracks']
        self.assertEqual(tracks[1]['new_name'], 'French (Paris)')
        self.assertTrue(tracks[2]['remove'])
        self.assertEqual(preview['files'][0]['action'], 'remux')

    def test_not_mkv_and_outside_the_library_are_blocked(self):
        Path(self.season, 'clip.mp4').write_bytes(b'not really')
        preview = self.service.preview(
            'tvshows', [f'{SHOW}/Season 01/clip.mp4', f'{SHOW}/../../etc'], self.recipe(), {})
        self.assertIn('Only MKV', preview['files'][0]['blocked'])
        self.assertIsNotNone(preview['files'][1]['blocked'])
        with self.assertRaises(TrackEditError):
            self.service.preview('tvshows', [self.files[0], 'Other Show/x.mkv'], self.recipe(), {})

    # ---------------------------------------------------------------- apply

    def test_rename_in_place_then_undo(self):
        for rel in self.files:
            self.age(rel)
        sizes = [os.path.getsize(os.path.join(self.library, rel)) for rel in self.files]
        preview = self.service.preview('tvshows', self.files, self.recipe(), {})
        job = self.wait(self.service.apply('tvshows', self.files, self.recipe(), {},
                                           self.stamps(preview)))
        self.assertEqual((job['status'], job['done']), ('done', 2), job)
        self.assertTrue(job['can_undo'])
        title, tracks = self.tracks(self.files[0])
        self.assertIsNone(title)
        self.assertEqual(tracks, [('eng', 'English'), ('fre', 'French'), ('ger', 'Forced')])
        self.assertEqual([os.path.getsize(os.path.join(self.library, rel)) for rel in self.files],
                         sizes)
        self.assertEqual(self.coordinator.queue_manager.held, {})
        self.assertEqual(len(self.coordinator.queue_manager.released), 1)

        # Explore: still what the edit left, at its size before.
        entries = [(rel, os.path.getsize(os.path.join(self.library, rel)),
                    int(os.path.getmtime(os.path.join(self.library, rel)))) for rel in self.files]
        self.assertEqual(self.service.edited_sizes('tvshows', entries),
                         dict(zip(self.files, sizes)))
        self.assertEqual(self.service.saved_words(), ['GROUP'])

        undo = self.wait(self.service.undo(job['id']))
        self.assertEqual((undo['status'], undo['done']), ('done', 2), undo)
        title, tracks = self.tracks(self.files[0])
        self.assertEqual(title, 'Example.Show.S01E01-GROUP')
        self.assertEqual(tracks, [('eng', '[GROUP] English'), ('fre', 'French'),
                                  ('ger', 'Forced@GROUP')])
        self.assertFalse(self.service.job(job['id'])['can_undo'])
        with self.assertRaises(TrackEditError):
            self.service.undo(job['id'])

    # -- Jellyfin is told (2.4.5) ---------------------------------------------

    def jellyfin(self, wanted=True, error=None,
                 message='Jellyfin will be asked to scan "Shows" in a moment.'):
        from services.jellyfin import refresh

        class Refresher:
            paths = []

            def request(self, local_path, on_result=None):
                if error:
                    raise error
                self.paths.append(local_path)
                return refresh.Answer(wanted, message, 'Shows', wanted)

        refresher = Refresher()
        refresh.configure(refresher)
        self.addCleanup(refresh.configure, None)
        return refresher

    def edit_all(self, **recipe):
        for rel in self.files:
            self.age(rel)
        preview = self.service.preview('tvshows', self.files, self.recipe(**recipe), {})
        return self.wait(self.service.apply('tvshows', self.files, self.recipe(**recipe), {},
                                            self.stamps(preview)))

    def test_an_edit_has_jellyfin_scan_the_library_once_for_the_whole_job(self):
        refresher = self.jellyfin()
        job = self.edit_all()
        self.assertEqual((job['status'], job['done']), ('done', 2), job)
        self.assertEqual(refresher.paths, [os.path.join(os.path.realpath(self.library), SHOW)],
                         'one request for the title, not one per file')
        self.assertEqual(job['jellyfin'], 'Jellyfin will be asked to scan "Shows" in a moment.')
        self.assertTrue(job['summary'].endswith(job['jellyfin']), job['summary'])

    def test_putting_the_files_back_asks_again(self):
        refresher = self.jellyfin()
        job = self.edit_all()
        undo = self.wait(self.service.undo(job['id']))
        self.assertEqual(undo['status'], 'done', undo)
        self.assertEqual(len(refresher.paths), 2)
        self.assertIn('Jellyfin will be asked', undo['summary'])

    def test_a_rehearsed_edit_keeps_its_summary_and_carries_what_would_be_asked(self):
        self.test_mode = True
        self.jellyfin(wanted=True, message='Test mode: Jellyfin would be asked to scan "Shows".')
        job = self.edit_all(remove=['French|full'])
        self.assertTrue(job['dry_run'])
        self.assertTrue(job['summary'].endswith('Test mode: nothing was written.'))
        self.assertEqual(job['jellyfin'], 'Test mode: Jellyfin would be asked to scan "Shows".')

    def test_with_jellyfin_switched_off_the_summary_says_nothing_about_it(self):
        self.jellyfin(wanted=False, message='Jellyfin was not told: it is switched off.')
        job = self.edit_all()
        self.assertEqual(job['jellyfin'], '')
        self.assertNotIn('Jellyfin', job['summary'])

    def test_trouble_asking_jellyfin_never_fails_an_edit(self):
        self.jellyfin(error=RuntimeError('boom'))
        job = self.edit_all()
        self.assertEqual((job['status'], job['done']), ('done', 2), job)
        self.assertEqual(job['jellyfin'], '')
        self.assertEqual(self.coordinator.queue_manager.held, {}, 'the folder is given back')

    def test_an_edit_that_changed_no_file_asks_jellyfin_nothing(self):
        refresher = self.jellyfin()
        for rel in self.files:
            self.age(rel)
        preview = self.service.preview('tvshows', self.files, self.recipe(), {})
        stale = {path: {'size': stamp['size'] + 1, 'mtime': stamp['mtime']}
                 for path, stamp in self.stamps(preview).items()}
        try:
            job = self.wait(self.service.apply('tvshows', self.files, self.recipe(), {}, stale))
        except TrackEditError:
            job = None
        if job is not None:
            self.assertEqual(job['done'], 0, job)
        self.assertEqual(refresher.paths, [])

    def test_remove_subtitles_keeps_the_original_and_undo_puts_it_back(self):
        rel = self.files[0]
        full = os.path.join(self.library, rel)
        self.age(rel)
        size = os.path.getsize(full)
        recipe = self.recipe(remove=['French|full'])
        preview = self.service.preview('tvshows', [rel], recipe, {})
        job = self.wait(self.service.apply('tvshows', [rel], recipe, {}, self.stamps(preview)))
        self.assertEqual(job['status'], 'done', job)
        title, tracks = self.tracks(rel)
        self.assertEqual(tracks, [('eng', 'English'), ('ger', 'Forced')])
        self.assertIsNone(title)
        self.assertEqual(os.stat(full).st_nlink, 1)
        original, = self.coordinator.stack.versions()
        self.assertEqual(original['reason'], 'track_edit')
        self.assertEqual(self.coordinator.stack.kept_files(), [rel])
        self.assertEqual(os.path.getsize(self.kept_path(original, full)), size)
        self.assertEqual(os.listdir(os.path.join(self.backup, '.track-edits')), [])

        st = os.stat(full)
        self.assertEqual(self.service.edited_sizes('tvshows', [(rel, st.st_size, int(st.st_mtime))]),
                         {rel: size})

        undo = self.wait(self.service.undo(job['id']))
        self.assertEqual(undo['status'], 'done', undo)
        self.assertEqual(os.path.getsize(full), size)
        self.assertEqual(self.tracks(rel)[1][1], ('fre', 'French'))
        # The undo is a swap: the original is back, and the edited file is the
        # version kept now. Nothing was thrown away.
        edited, = self.coordinator.stack.versions()
        self.assertEqual(edited['reason'], 'restore_swap')
        self.assertEqual(edited['swap']['for'], original['capture_id'])
        self.assertEqual(self.coordinator.stack.kept_files(), [rel])
        self.assertEqual([(run['kind'], run['state']) for run in self.coordinator.stack.runs()],
                         [('restore', 'completed'), ('track_edit', 'completed')])
        self.assertEqual(os.stat(full).st_nlink, 1)
        st = os.stat(full)
        self.assertEqual(self.service.edited_sizes('tvshows', [(rel, st.st_size, int(st.st_mtime))]),
                         {})

    def test_a_file_someone_is_watching_is_not_edited(self):
        watched, other = self.files[0], self.files[1]
        full = os.path.join(self.library, watched)
        self.coordinator.stack.guard.watched.add(os.path.normpath(full))
        before = Path(full).read_bytes()
        job = self.edit_all(remove=['French|full'])
        self.assertEqual(Path(full).read_bytes(), before)
        self.assertIn('someone', json.dumps(job), 'the reason names who is watching')
        # The other file is edited as asked, and only its original is kept.
        self.assertEqual(self.coordinator.stack.kept_files(), [other])
        self.assertEqual(job['done'], 1, job)

    # -- a file renamed after its edit (2.4.5) ---------------------------------
    # An edit is recorded against the path the file had then. The file history
    # links it to the file's row, and that row moves with a rename.

    def with_file_history(self):
        from services import media_files
        from services.media_files.service import MediaFilesService
        history = MediaFilesService(self.db, self.config, test_mode=lambda: False)
        media_files.configure(history)
        self.addCleanup(media_files.configure, None)
        return history

    def edit_then_rename(self, history, recipe):
        from actor import admin_actor
        rel = self.files[0]
        full = os.path.join(self.library, rel)
        self.age(rel)
        size = os.path.getsize(full)
        history.arrived(full, actor=admin_actor('admin', 1))
        preview = self.service.preview('tvshows', [rel], recipe, {})
        job = self.wait(self.service.apply('tvshows', [rel], recipe, {}, self.stamps(preview)))
        self.assertEqual(job['status'], 'done', job)
        renamed = rel.replace('Pilot', 'The First One')
        os.rename(full, os.path.join(self.library, renamed))
        self.assertTrue(history.renamed(full, os.path.join(self.library, renamed),
                                        actor=admin_actor('admin', 1)))
        return job, rel, renamed, size

    def test_a_renamed_file_keeps_its_edit(self):
        history = self.with_file_history()
        job, rel, renamed, size = self.edit_then_rename(
            history, self.recipe(remove=['French|full']))
        st = os.stat(os.path.join(self.library, renamed))
        self.assertNotEqual(st.st_size, size, 'the rewrite made it smaller')
        self.assertEqual(
            self.service.edited_sizes('tvshows', [(renamed, st.st_size, int(st.st_mtime))]),
            {renamed: size}, 'Explore still reads it at its size before the edit')
        self.assertEqual(
            self.service.edited_sizes('tvshows', [(rel, st.st_size, int(st.st_mtime))]), {},
            'and nothing is claimed for the old name')
        rows = self.service.ledger_rows('tvshows')
        self.assertEqual([row['path'] for row in rows], [renamed])

    def test_undo_follows_the_renamed_file(self):
        history = self.with_file_history()
        job, rel, renamed, size = self.edit_then_rename(
            history, self.recipe(remove=['French|full']))
        undo = self.wait(self.service.undo(job['id']))
        self.assertEqual((undo['status'], undo['done']), ('done', 1), undo)
        self.assertEqual([f['name'] for f in undo['files']], [os.path.basename(renamed)])
        full = os.path.join(self.library, renamed)
        self.assertEqual(os.path.getsize(full), size, 'the original is back, under the new name')
        self.assertEqual(self.tracks(renamed)[1][1], ('fre', 'French'))
        self.assertFalse(os.path.exists(os.path.join(self.library, rel)),
                         'nothing was put back under the old name')

    def test_undo_of_names_follows_the_renamed_file(self):
        history = self.with_file_history()
        job, rel, renamed, size = self.edit_then_rename(history, self.recipe())
        self.assertEqual(self.tracks(renamed)[1][0], ('eng', 'English'))
        undo = self.wait(self.service.undo(job['id']))
        self.assertEqual((undo['status'], undo['done']), ('done', 1), undo)
        self.assertEqual(self.tracks(renamed)[1][0], ('eng', '[GROUP] English'))

    def test_a_second_edit_after_a_rename_keeps_the_first_original_size(self):
        history = self.with_file_history()
        job, rel, renamed, size = self.edit_then_rename(
            history, self.recipe(remove=['French|full']))
        self.age(renamed, seconds=5)
        # The first edit's record moves to the file's new time, as it would
        # after any touch the edit service itself makes.
        st = os.stat(os.path.join(self.library, renamed))
        with self.db.get_connection() as conn:
            conn.execute('UPDATE media_edit SET mtime_after = ? WHERE job_id = ?',
                         (int(st.st_mtime), job['id']))
            conn.commit()
        recipe = self.recipe(remove=['German|forced'])
        preview = self.service.preview('tvshows', [renamed], recipe, {})
        second = self.wait(self.service.apply('tvshows', [renamed], recipe, {},
                                              self.stamps(preview)))
        self.assertEqual(second['status'], 'done', second)
        st = os.stat(os.path.join(self.library, renamed))
        self.assertEqual(
            self.service.edited_sizes('tvshows', [(renamed, st.st_size, int(st.st_mtime))]),
            {renamed: size}, 'compared at the size the remote copy still has')

    def test_a_job_says_what_was_chosen_so_it_can_be_made_again(self):
        rel = self.files[0]
        self.age(rel)
        recipe = self.recipe(remove=['French|full'])
        preview = self.service.preview('tvshows', [rel], recipe, {})
        job = self.wait(self.service.apply('tvshows', [rel], recipe, {}, self.stamps(preview)))
        self.assertEqual(self.service.job(job['id'])['recipe'], recipe)
        listed = self.service.history('tvshows', SHOW)
        self.assertEqual(listed[0]['recipe'], recipe)
        undo = self.wait(self.service.undo(job['id']))
        self.assertIsNone(self.service.job(undo['id'])['recipe'], 'an undo chose nothing')

    def test_test_mode_rehearses(self):
        self.test_mode = True
        before = [self.tracks(rel) for rel in self.files]
        preview = self.service.preview('tvshows', self.files, self.recipe(remove=['French|full']), {})
        self.assertTrue(preview['test_mode'])
        job = self.wait(self.service.apply('tvshows', self.files, self.recipe(remove=['French|full']),
                                           {}, self.stamps(preview)))
        self.assertEqual(job['status'], 'done')
        self.assertTrue(job['dry_run'])
        self.assertIn('Test mode', job['summary'])
        self.assertEqual({f['status'] for f in job['files']}, {'rehearsed'})
        self.assertFalse(job['can_undo'])
        self.assertEqual([self.tracks(rel) for rel in self.files], before)
        self.assertEqual(self.coordinator.stack.versions(), [])
        with self.db.get_connection() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM media_edit').fetchone()[0], 0)

    def test_a_changed_file_is_refused(self):
        preview = self.service.preview('tvshows', self.files, self.recipe(), {})
        stamps = self.stamps(preview)
        stamps[self.files[0]]['size'] += 1
        with self.assertRaises(TrackEditError) as caught:
            self.service.apply('tvshows', self.files, self.recipe(), {}, stamps)
        self.assertEqual(caught.exception.status, 409)

    def test_a_title_being_synced_is_refused(self):
        self.coordinator.queue_manager.busy.add(os.path.join(os.path.realpath(self.library),
                                                             SHOW, 'Season 01'))
        preview = self.service.preview('tvshows', self.files, self.recipe(), {})
        self.assertIn('sync', preview['blocker'])
        with self.assertRaises(TrackEditError):
            self.service.apply('tvshows', self.files, self.recipe(), {}, self.stamps(preview))

    def test_nothing_to_change(self):
        recipe = self.recipe(names={'video': 'keep', 'audio': 'keep', 'subtitles': 'keep'},
                             title='keep')
        preview = self.service.preview('tvshows', self.files, recipe, {})
        self.assertEqual(preview['totals']['changed_files'], 0)
        with self.assertRaises(TrackEditError):
            self.service.apply('tvshows', self.files, recipe, {}, self.stamps(preview))

    # ---------------------------------------------------------------- a start that fails

    def test_a_job_that_cannot_start_gives_the_folder_back(self):
        queue = self.coordinator.queue_manager
        folder = os.path.join(os.path.realpath(self.library), SHOW)
        preview = self.service.preview('tvshows', self.files, self.recipe(), {})

        def apply():
            return self.service.apply('tvshows', self.files, self.recipe(), {},
                                      self.stamps(preview))

        with patch.object(self.service, '_insert_job',
                          side_effect=sqlite3.OperationalError('database is locked')):
            with self.assertRaises(sqlite3.OperationalError):
                apply()
        self.assertEqual(queue.held, {}, 'a sync to the title is not kept out')
        self.assertFalse(queue.check_duplicate_destination(folder)[0])
        self.assertIsNone(self.service._running)
        self.assertEqual(self.service._jobs, {})

        class NoThread:
            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                raise RuntimeError("can't start new thread")

        with patch('services.media_tools.track_edits.threading.Thread', NoThread):
            with self.assertRaises(RuntimeError):
                apply()
        self.assertEqual(queue.held, {})
        self.assertIsNone(self.service._running)
        with self.db.get_connection() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM media_edit_job').fetchone()[0], 0,
                             'no job left "running" for good')

        job = self.wait(apply())
        self.assertEqual((job['status'], job['done']), ('done', 2), job)

    # ---------------------------------------------------------------- stacked edits

    def edit(self, rel, recipe, overrides=None):
        overrides = parse_overrides(overrides or {})
        preview = self.service.preview('tvshows', [rel], recipe, overrides)
        job = self.wait(self.service.apply('tvshows', [rel], recipe, overrides,
                                           self.stamps(preview)))
        self.assertEqual(job['status'], 'done', job)
        return job, preview['files'][0]

    def edited_from(self, rel):
        st = os.stat(os.path.join(self.library, rel))
        return self.service.edited_sizes('tvshows', [(rel, st.st_size, int(st.st_mtime))])

    def next_second(self):
        """A file's time is kept in whole seconds; each step must land in its own."""
        time.sleep(1.1)

    def test_undoing_a_rename_keeps_the_removal_beneath_it(self):
        rel = self.files[0]
        full = os.path.join(self.library, rel)
        self.age(rel)
        size = os.path.getsize(full)
        keep = {'video': 'keep', 'audio': 'keep', 'subtitles': 'keep'}

        removal, plan = self.edit(rel, self.recipe(names=keep, title='keep',
                                                   remove=['French|full']))
        self.assertEqual(plan['action'], 'remux')
        self.next_second()
        tidy, plan = self.edit(rel, self.recipe())
        self.assertEqual(plan['action'], 'propedit')
        self.next_second()
        english = self.service.preview('tvshows', [rel], self.recipe(names=keep, title='keep'),
                                       {})['files'][0]['tracks'][0]
        rename, plan = self.edit(rel, self.recipe(names=keep, title='keep'),
                                 {rel: {english['key']: {'name': 'English (UK)'}}})
        self.assertEqual(plan['action'], 'propedit')
        self.assertEqual(self.tracks(rel)[1], [('eng', 'English (UK)'), ('ger', 'Forced')])

        # Newest first. Each Undo writes the file again; the edit beneath it
        # must still be the one the file is read as holding.
        for job, names in ((rename, [('eng', 'English'), ('ger', 'Forced')]),
                           (tidy, [('eng', '[GROUP] English'), ('ger', 'Forced@GROUP')])):
            self.next_second()
            undo = self.wait(self.service.undo(job['id']))
            self.assertEqual((undo['status'], undo['done']), ('done', 1), undo)
            self.assertEqual(self.tracks(rel)[1], names)
            self.assertEqual(self.edited_from(rel), {rel: size},
                             'still read as edited, at its size before the first edit')

        undo = self.wait(self.service.undo(removal['id']))
        self.assertEqual((undo['status'], undo['done']), ('done', 1), undo)
        self.assertEqual(os.path.getsize(full), size)
        self.assertEqual(self.tracks(rel)[1][1], ('fre', 'French'))
        self.assertEqual(self.edited_from(rel), {})

    def test_both_edits_can_be_undone_when_the_file_was_renamed_between_them(self):
        history = self.with_file_history()
        removal, _rel, renamed, size = self.edit_then_rename(
            history, self.recipe(remove=['French|full']))
        self.next_second()
        keep = self.recipe(names={'video': 'keep', 'audio': 'keep', 'subtitles': 'keep'},
                           title='keep')
        english = self.service.preview('tvshows', [renamed], keep, {})['files'][0]['tracks'][0]
        rename, plan = self.edit(renamed, keep,
                                 {renamed: {english['key']: {'name': 'English (UK)'}}})
        self.assertEqual(plan['action'], 'propedit')

        self.next_second()
        undo = self.wait(self.service.undo(rename['id']))
        self.assertEqual((undo['status'], undo['done']), ('done', 1), undo)
        self.assertEqual(self.edited_from(renamed), {renamed: size},
                         'still read as edited, at its size before the first edit')

        undo = self.wait(self.service.undo(removal['id']))
        self.assertEqual((undo['status'], undo['done']), ('done', 1), undo)
        self.assertEqual(os.path.getsize(os.path.join(self.library, renamed)), size)
        self.assertEqual(self.tracks(renamed)[1][1], ('fre', 'French'))

    # ---------------------------------------------------------------- the edit of these files

    def test_the_edit_offered_again_is_the_one_these_files_had(self):
        history = self.with_file_history()
        other = self.files[1]
        never = other.replace('S01E02', 'S01E03')
        shutil.copy2(os.path.join(self.library, other), os.path.join(self.library, never))
        recipe = self.recipe(remove=['French|full'])
        mine, _rel, renamed, _size = self.edit_then_rename(history, recipe)

        keep = self.recipe(names={'video': 'keep', 'audio': 'keep', 'subtitles': 'keep'},
                           title='keep')
        key = self.service.preview('tvshows', [other], keep, {})['files'][0]['tracks'][0]['key']
        for n in range(6):
            newest, _ = self.edit(other, keep, {other: {key: {'name': f'English {n}'}}})
        self.assertNotIn(mine['id'], [j['id'] for j in self.service.history('tvshows', SHOW)],
                         'too old for the short list of the title')

        def offered(*paths):
            return self.service.preview('tvshows', list(paths), recipe, {})['last_edit']

        self.assertEqual((offered(renamed)['id'], offered(renamed)['recipe']),
                         (mine['id'], recipe))
        self.assertEqual(offered(other)['id'], newest['id'])
        self.assertEqual(offered(renamed, other)['id'], newest['id'])
        self.assertIsNone(offered(never), "another file's edit is not offered")

    def test_an_edit_still_in_place_is_offered_before_an_undone_one(self):
        rel = self.files[0]
        self.age(rel)
        keep = self.recipe(names={'video': 'keep', 'audio': 'keep', 'subtitles': 'keep'},
                           title='keep')
        tidy, plan = self.edit(rel, self.recipe())
        key = plan['tracks'][0]['key']
        rename, _ = self.edit(rel, keep, {rel: {key: {'name': 'English (UK)'}}})
        for job, then in ((rename, tidy), (tidy, rename)):
            undo = self.wait(self.service.undo(job['id']))
            self.assertEqual((undo['status'], undo['done']), ('done', 1), undo)
            self.assertEqual(self.service.preview('tvshows', [rel], keep, {})['last_edit']['id'],
                             then['id'])

    # ---------------------------------------------------------------- the folder Undo holds

    def moved(self, history, rel, title):
        """The file, recorded as moved to the title folder `title`."""
        from actor import admin_actor
        now = rel.replace(SHOW + '/', title + '/', 1)
        full, target = (os.path.join(self.library, path) for path in (rel, now))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        os.rename(full, target)
        self.assertTrue(history.renamed(full, target, actor=admin_actor('admin', 1)))
        return now

    def test_undo_holds_every_folder_its_files_are_in_now(self):
        history = self.with_file_history()
        for rel in self.files:
            self.age(rel)
        preview = self.service.preview('tvshows', self.files, self.recipe(), {})
        job = self.wait(self.service.apply('tvshows', self.files, self.recipe(), {},
                                           self.stamps(preview)))
        self.assertEqual(job['done'], 2, job)
        titles = ('Example Show (2023)', 'Example Show Specials')
        now = [self.moved(history, rel, title) for rel, title in zip(self.files, titles)]
        queue = self.coordinator.queue_manager
        old, *new = (os.path.join(os.path.realpath(self.library), title)
                     for title in (SHOW, *titles))

        for folder in new:
            queue.busy = {os.path.join(folder, 'Season 01')}
            with self.assertRaises(TrackEditError) as caught:
                self.service.undo(job['id'])
            self.assertEqual(caught.exception.status, 409)
            # The same when the sync starts between the look and the hold.
            with patch.object(self.service, '_busy', return_value=None):
                with self.assertRaises(TrackEditError):
                    self.service.undo(job['id'])
            self.assertEqual(queue.held, {}, 'nothing stays closed after a refusal')

        # A sync into the folder they left is not in the way.
        queue.busy = {old}
        held = []
        propedit = self.service._propedit

        def watching(*args, **kwargs):
            held.append(sorted(queue.held.values()))
            return propedit(*args, **kwargs)

        with patch.object(self.service, '_propedit', watching):
            undo = self.wait(self.service.undo(job['id']))
        self.assertEqual((undo['status'], undo['done']), ('done', 2), undo)
        self.assertEqual(held, [sorted(new)] * 2)
        self.assertEqual(queue.held, {})
        for path in now:
            self.assertEqual(self.tracks(path)[1][0], ('eng', '[GROUP] English'))

    def test_undo_stays_open_until_every_file_is_back(self):
        for rel in self.files:
            self.age(rel)
        preview = self.service.preview('tvshows', self.files, self.recipe(), {})
        job = self.wait(self.service.apply('tvshows', self.files, self.recipe(), {},
                                           self.stamps(preview)))
        self.assertEqual((job['status'], job['done']), ('done', 2), job)
        propedit = self.service._propedit
        second = os.path.basename(self.files[1])

        def fails_on_the_second(plan, full, title, tracks, *, use_new):
            if not use_new and os.path.basename(full) == second:
                return 'mkvpropedit failed: made up for the test'
            return propedit(plan, full, title, tracks, use_new=use_new)

        with patch.object(self.service, '_propedit', fails_on_the_second):
            undo = self.wait(self.service.undo(job['id']))
        self.assertEqual((undo['status'], undo['done'], undo['failed']), ('partial', 1, 1), undo)
        self.assertEqual(self.tracks(self.files[0])[1][0], ('eng', '[GROUP] English'))
        self.assertEqual(self.tracks(self.files[1])[1][0], ('eng', 'English'), 'still edited')
        after = self.service.job(job['id'])
        self.assertTrue(after['can_undo'], 'one file is still to put back')
        self.assertIsNone(after['undone_by'])

        again = self.wait(self.service.undo(job['id']))
        self.assertEqual((again['status'], again['total'], again['done']), ('done', 1, 1), again)
        self.assertEqual([f['name'] for f in again['files']], [second], 'only the one left')
        self.assertEqual(self.tracks(self.files[1])[1][0], ('eng', '[GROUP] English'))
        after = self.service.job(job['id'])
        self.assertEqual(after['undone_by'], again['id'])
        self.assertFalse(after['can_undo'])
        with self.assertRaises(TrackEditError):
            self.service.undo(job['id'])

    # ---------------------------------------------------------------- start-up

    def restarted(self):
        """A new process: the same database, nothing in memory."""
        from services.media_tools.service import MediaToolsService
        return TrackEditService(self.config, self.db, MediaToolsService(self.config),
                                coordinator=self.coordinator, test_mode=lambda: self.test_mode)

    def test_a_job_cut_short_by_a_restart_is_closed_and_can_be_undone(self):
        rel = self.files[0]
        self.age(rel)
        job, _ = self.edit(rel, self.recipe())
        # As the row was when the process died: one of two files done.
        with self.db.get_connection() as conn:
            conn.execute("UPDATE media_edit_job SET status = 'running', total = 2, done = 0, "
                         "summary = NULL, finished_at = NULL WHERE id = ?", (job['id'],))
            conn.commit()
        self.service = self.restarted()
        stuck = self.service.job(job['id'])
        self.assertEqual(stuck['status'], 'running')
        self.assertFalse(stuck['can_undo'])
        with self.assertRaises(TrackEditError):
            self.service.undo(job['id'])

        self.assertEqual(self.service.recover_interrupted_jobs(), 1)
        closed = self.service.job(job['id'])
        self.assertEqual((closed['status'], closed['done'], closed['total']), ('partial', 1, 2))
        self.assertEqual(closed['summary'], 'Interrupted by a restart after 1 of 2 files.')
        self.assertIsNotNone(closed['finished_at'])
        self.assertTrue(closed['can_undo'])
        self.assertEqual(self.service.recover_interrupted_jobs(), 0, 'once')

        undo = self.wait(self.service.undo(job['id']))
        self.assertEqual((undo['status'], undo['done']), ('done', 1), undo)
        self.assertEqual(self.tracks(rel)[1][0], ('eng', '[GROUP] English'))

    def test_a_job_cut_short_before_any_file_has_failed(self):
        with self.db.get_connection() as conn:
            conn.execute("INSERT INTO media_edit_job (id, library, folder, kind, dry_run, status, "
                         "total, started_at) VALUES ('dead', 'tvshows', ?, 'apply', 0, 'running', "
                         "3, '2026-12-07T10:00:00+00:00')", (SHOW,))
            conn.commit()
        self.assertEqual(self.service.recover_interrupted_jobs(), 1)
        closed = self.service.job('dead')
        self.assertEqual((closed['status'], closed['done']), ('failed', 0))
        self.assertFalse(closed['can_undo'])

    def test_the_work_folder_is_left_alone_in_test_mode(self):
        # A test instance may share BACKUP_PATH with the one doing real edits.
        work = os.path.join(self.backup, '.track-edits', 'a-running-job')
        os.makedirs(work)
        rewrite = os.path.join(work, f'{SHOW} - S01E01 - Pilot.mkv')
        Path(rewrite).write_bytes(b'a rewrite in progress')
        self.test_mode = True
        self.restarted().purge_work_dir()
        self.assertTrue(os.path.isfile(rewrite), 'another instance may be writing it')
        self.test_mode = False
        self.restarted().purge_work_dir()
        self.assertFalse(os.path.exists(os.path.join(self.backup, '.track-edits')))


# ------------------------------------------------------------------ Explore + queue

class ExploreSeesEditsTests(unittest.TestCase):
    def test_an_edited_file_is_in_sync_and_marked(self):
        from services.explore import compare as cmp
        from services.explore.identity import EpisodeKey
        from services.explore.inventory import FileEntry

        def entry(size, edited_from=None):
            return FileEntry(
                relative_path=f'{SHOW}/Season 01/{SHOW} - S01E01.mkv', series=SHOW,
                season_folder='Season 01', season=1, name=f'{SHOW} - S01E01.mkv', size=size,
                mtime=1, is_media=True, is_ancillary=False, keys=(EpisodeKey(1, 1),),
                absolute_number=None, misplaced=False, edited_from=edited_from)

        diff = cmp.compare_season('tvshows', SHOW, 1, [entry(1000)], [entry(900, 1000)],
                                  'Season 01', 'Season 01')
        self.assertEqual(diff.episodes[0].label, cmp.IN_SYNC)
        self.assertTrue(diff.episodes[0].to_dict()['local_edited'])
        self.assertEqual(diff.episodes[0].to_dict()['local_size'], 900)

        diff = cmp.compare_season('tvshows', SHOW, 1, [entry(1000)], [entry(900)],
                                  'Season 01', 'Season 01')
        self.assertEqual(diff.episodes[0].label, cmp.UPGRADED)
        self.assertFalse(diff.episodes[0].to_dict()['local_edited'])


class HoldFolderTests(unittest.TestCase):
    def test_a_hold_keeps_syncs_out_without_a_slot(self):
        from services.queue_manager import QueueManager

        class Model:
            def get_all(self, statuses=None, include_logs=False):
                return []

        queue = QueueManager(Model())
        held, _ = queue.hold_folder('trackedit_1', '/lib/Show')
        self.assertTrue(held)
        self.assertEqual(queue.running_transfers, {})
        self.assertTrue(queue.check_duplicate_destination('/lib/Show/Season 01', 'sync')[0])
        self.assertFalse(queue.hold_folder('trackedit_2', '/lib/Show/Season 02')[0])
        queue.unregister_transfer('trackedit_1', '/lib/Show')
        self.assertFalse(queue.check_duplicate_destination('/lib/Show/Season 01', 'sync')[0])


if __name__ == '__main__':
    unittest.main()
