#!/usr/bin/env python3
"""
A file is not replaced while someone is watching it (2.4.5).

Three layers, each with the real code of the one below it:

- `PlaybackGuard`: which of a sync's files Jellyfin is playing, matched across
  the container's path and this disk's;
- the sync engine: an upgrade waits before the queue while one of its files is
  being watched, asks Jellyfin again every minute, and checks the folder again
  before it copies;
- the copy's last step: an old version someone started watching during the
  copy stays where it is, and a later sync moves it.
"""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from services.jellyfin.playback import PlaybackGuard
from services.sync_engine import stages as S
from services.sync_engine.engine import (
    PLAYBACK_MODE, PLAYBACK_RECHECK_SECONDS, PLAYBACK_UNKNOWN_SECONDS,
    PLAYBACK_UNKNOWN_TRIES, SETTLE_SECONDS, SyncRequest)
from services.sync_engine.replacements import plan
from services.transfer_coordinator import TransferCoordinator
from tests.test_sync_engine import REMOTE_TV, EngineTestCase

OLD_E01 = 'Example Show - S01E01 - Alpha [WEBDL-1080p].mkv'
NEW_E01 = 'Example Show - S01E01 - Alpha [Bluray-1080p].mkv'
OLD_E02 = 'Example Show - S01E02 - Bravo [WEBDL-1080p].mkv'
NEW_E02 = 'Example Show - S01E02 - Bravo [Bluray-1080p].mkv'
E11 = 'Example Show - S01E11 - Kilo [WEBDL-1080p].mkv'

SHOW = 'Example Show (2020)'
#: How Jellyfin, in its container, names the season folder used below.
IN_JELLYFIN = f"/data/tvshows/{SHOW}/Season 01"


def write(path, text='x'):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write(text)
    return path


def playing(path, *, user='alex', device='Living room TV', paused=False, item_id='i1',
            with_path=True):
    """One Jellyfin session playing the file at `path` (Jellyfin's own path)."""
    item = {'Id': item_id, 'Type': 'Episode', 'Name': 'Alpha', 'SeriesName': 'Example Show'}
    if with_path:
        item['Path'] = path
    return {'Id': f"s-{user}", 'UserId': f"u-{user}", 'UserName': user,
            'DeviceId': f"d-{device}", 'DeviceName': device,
            'PlayState': {'IsPaused': paused, 'PlayMethod': 'DirectPlay'},
            'NowPlayingItem': item}


def idle(user='sam'):
    """Signed in, playing nothing."""
    return {'Id': f"s-{user}", 'UserId': f"u-{user}", 'UserName': user,
            'DeviceName': 'Phone', 'PlayState': {}}


class FakeJellyfin:
    """The Jellyfin adapter, as far as the guard uses it."""

    def __init__(self):
        self.now_playing = []
        self.hold = True
        self.error = ''
        self.raises = None
        self.asked = 0
        self.paths = {}          # item id -> path, for a session that carries none
        self.items_asked = []

    def hold_while_playing(self):
        return self.hold

    def sessions(self):
        self.asked += 1
        if self.raises:
            raise self.raises
        if self.error:
            return False, [], self.error
        return True, list(self.now_playing), ''

    def item_path(self, item_id):
        self.items_asked.append(item_id)
        return self.paths.get(item_id, '')


class GuardTests(unittest.TestCase):
    """Which files are being watched, across two names for the same folder."""

    def setUp(self):
        self.jellyfin = FakeJellyfin()
        self.adapter = self.jellyfin
        self.roots = ['/library/movies', '/library/tv_shows', '/library/anime']
        self.guard = PlaybackGuard(lambda: self.adapter, lambda: self.roots)
        self.season = f"/library/tv_shows/{SHOW}/Season 01"

    def here(self, name):
        return f"{self.season}/{name}"

    def test_a_file_playing_from_the_container_path_is_found(self):
        self.jellyfin.now_playing = [playing(f"{IN_JELLYFIN}/{OLD_E01}")]
        verdict = self.guard.watching(files=[self.here(OLD_E01), self.here(OLD_E02)])
        self.assertTrue(verdict.watched)
        self.assertEqual(verdict.files, [self.here(OLD_E01)])
        self.assertEqual(verdict.streams[0]['user'], 'alex')
        self.assertEqual(verdict.streams[0]['device'], 'Living room TV')

    def test_nobody_watching_is_clear(self):
        self.jellyfin.now_playing = [idle()]
        verdict = self.guard.watching(files=[self.here(OLD_E01)])
        self.assertEqual(verdict.state, 'clear')
        self.assertFalse(verdict.watched)

    def test_another_episode_of_the_season_does_not_count(self):
        self.jellyfin.now_playing = [playing(f"{IN_JELLYFIN}/{E11}")]
        self.assertEqual(self.guard.watching(files=[self.here(OLD_E01)]).state, 'clear')

    def test_the_same_file_name_in_another_show_does_not_count(self):
        elsewhere = f"/data/tvshows/Another Show (2021)/Season 01/{OLD_E01}"
        self.jellyfin.now_playing = [playing(elsewhere)]
        self.assertEqual(self.guard.watching(files=[self.here(OLD_E01)]).state, 'clear')

    def test_the_same_show_in_another_season_does_not_count(self):
        other = f"/data/tvshows/{SHOW}/Season 02/{OLD_E01}"
        self.jellyfin.now_playing = [playing(other)]
        self.assertEqual(self.guard.watching(files=[self.here(OLD_E01)]).state, 'clear')

    def test_a_paused_player_still_counts(self):
        self.jellyfin.now_playing = [playing(f"{IN_JELLYFIN}/{OLD_E01}", paused=True)]
        verdict = self.guard.watching(files=[self.here(OLD_E01)])
        self.assertTrue(verdict.watched)
        self.assertIn('(paused)', verdict.who())

    def test_two_people_on_two_files_are_both_named(self):
        self.jellyfin.now_playing = [
            playing(f"{IN_JELLYFIN}/{OLD_E01}", user='alex', device='TV'),
            playing(f"{IN_JELLYFIN}/{OLD_E02}", user='sam', device='Phone', item_id='i2'),
        ]
        verdict = self.guard.watching(files=[self.here(OLD_E01), self.here(OLD_E02)])
        self.assertEqual(sorted(verdict.files), [self.here(OLD_E01), self.here(OLD_E02)])
        self.assertIn('by alex on TV', verdict.who())
        self.assertIn('by sam on Phone', verdict.who())

    def test_two_people_on_one_file_is_one_file(self):
        self.jellyfin.now_playing = [
            playing(f"{IN_JELLYFIN}/{OLD_E01}", user='alex'),
            playing(f"{IN_JELLYFIN}/{OLD_E01}", user='sam'),
        ]
        verdict = self.guard.watching(files=[self.here(OLD_E01)])
        self.assertEqual(verdict.files, [self.here(OLD_E01)])
        self.assertEqual(len(verdict.streams), 2)

    def test_a_long_list_of_viewers_is_cut_short(self):
        self.jellyfin.now_playing = [
            playing(f"{IN_JELLYFIN}/{OLD_E01}", user=f"user{n}") for n in range(5)]
        self.assertTrue(self.guard.watching(files=[self.here(OLD_E01)]).who()
                        .endswith('and 2 more'))

    def test_a_windows_style_path_from_jellyfin_is_read(self):
        path = f"D:\\media\\tvshows\\{SHOW}\\Season 01\\{OLD_E01}"
        self.jellyfin.now_playing = [playing(path)]
        self.assertTrue(self.guard.watching(files=[self.here(OLD_E01)]).watched)

    def test_a_file_outside_every_library_is_matched_on_its_last_two_names(self):
        self.jellyfin.now_playing = [playing(f"/data/other/Season 01/{OLD_E01}")]
        outside = f"/somewhere/else/Season 01/{OLD_E01}"
        self.assertTrue(self.guard.watching(files=[outside]).watched)
        self.assertEqual(
            self.guard.watching(files=[f"/somewhere/else/Season 02/{OLD_E01}"]).state, 'clear')

    def test_a_session_without_a_path_is_looked_up_by_its_item(self):
        self.jellyfin.now_playing = [playing('', with_path=False, item_id='i9')]
        self.jellyfin.paths['i9'] = f"{IN_JELLYFIN}/{OLD_E01}"
        self.assertTrue(self.guard.watching(files=[self.here(OLD_E01)]).watched)
        self.assertEqual(self.jellyfin.items_asked, ['i9'])

    def test_a_session_nobody_can_place_does_not_count(self):
        self.jellyfin.now_playing = [playing('', with_path=False, item_id='i9')]
        self.assertEqual(self.guard.watching(files=[self.here(OLD_E01)]).state, 'clear')

    # -- a sync that does not know its files ---------------------------------

    def test_anything_playing_inside_a_folder_counts(self):
        self.jellyfin.now_playing = [playing(f"{IN_JELLYFIN}/{E11}")]
        verdict = self.guard.watching(folder=self.season)
        self.assertTrue(verdict.watched)
        self.assertEqual(verdict.files, [f"{self.season}/{E11}"])

    def test_a_whole_show_folder_covers_its_seasons(self):
        self.jellyfin.now_playing = [playing(f"{IN_JELLYFIN}/{E11}")]
        self.assertTrue(self.guard.watching(folder=f"/library/tv_shows/{SHOW}").watched)

    def test_playing_from_another_folder_does_not_count(self):
        self.jellyfin.now_playing = [playing(f"/data/tvshows/Another Show (2021)/Season 01/x.mkv")]
        self.assertEqual(self.guard.watching(folder=self.season).state, 'clear')

    # -- nobody is asked, or nobody answers ----------------------------------

    def test_a_sync_that_replaces_nothing_asks_nobody(self):
        self.assertEqual(self.guard.watching(files=[]).state, 'clear')
        self.assertEqual(self.jellyfin.asked, 0)

    def test_jellyfin_switched_off_is_off_not_clear(self):
        self.adapter = None
        verdict = self.guard.watching(files=[self.here(OLD_E01)])
        self.assertEqual(verdict.state, 'off')
        self.assertIn('switched off or not set up', verdict.reason)

    def test_the_switch_turned_off_asks_nobody(self):
        self.jellyfin.hold = False
        self.jellyfin.now_playing = [playing(f"{IN_JELLYFIN}/{OLD_E01}")]
        verdict = self.guard.watching(files=[self.here(OLD_E01)])
        self.assertEqual(verdict.state, 'off')
        self.assertEqual(self.jellyfin.asked, 0)

    def test_jellyfin_not_answering_is_unknown(self):
        self.jellyfin.error = 'Could not reach Jellyfin'
        verdict = self.guard.watching(files=[self.here(OLD_E01)])
        self.assertEqual(verdict.state, 'unknown')
        self.assertEqual(verdict.reason, 'Could not reach Jellyfin')

    def test_a_crash_while_asking_is_unknown_too(self):
        self.jellyfin.raises = RuntimeError('connection reset')
        verdict = self.guard.watching(files=[self.here(OLD_E01)])
        self.assertEqual(verdict.state, 'unknown')
        self.assertIn('connection reset', verdict.reason)


class GateTests(EngineTestCase):
    """An upgrade waits before the queue while its old file is being watched."""

    def setUp(self):
        super().setUp()
        self.jellyfin = FakeJellyfin()
        self.engine.playback_guard = PlaybackGuard(
            lambda: self.jellyfin, self.config.get_destination_paths)
        self.dest = f"{self.config.get('TVSHOW_DEST_PATH')}/{SHOW}/Season 01"
        self.dry_run(incoming=[NEW_E01, E11], local_only=[OLD_E01])

    def dry_run(self, incoming, local_only):
        """What the next safety check finds."""
        replace_plan = plan(incoming, local_only, media_type='tvshows', dest_path=self.dest)
        replaced = [item['old'] for item in replace_plan['replaced']]
        self.coordinator.transfer_service.result.update(
            incoming_count=len(incoming), incoming_files=list(incoming),
            replace_plan=replace_plan, replaced_count=len(replaced), replaced_files=replaced,
            kept_count=len(replace_plan['kept']), kept_files=list(replace_plan['kept']),
            deleted_count=len(replaced), deleted_files=replaced,
            server_file_count=len(incoming), local_file_count=len(local_only))

    def watch(self, name=OLD_E01, **who):
        self.jellyfin.now_playing = [playing(f"{IN_JELLYFIN}/{name}", **who)]

    def stop_watching(self):
        self.jellyfin.now_playing = []

    def upgrade(self):
        run = self.sonarr(self.series_webhook('e1', 1))
        self.clock.advance(SETTLE_SECONDS)
        self.tick()
        return run.run_id

    def dry_runs(self):
        return len(self.coordinator.transfer_service.calls)

    def messages(self, run_id):
        return [event['message'] for event in self.store.events(run_id)]

    def said(self, run_id, text):
        return any(text in message for message in self.messages(run_id))

    # -- waiting -------------------------------------------------------------

    def test_an_upgrade_waits_while_its_old_file_is_being_watched(self):
        self.watch()
        run_id = self.upgrade()
        run = self.get_run(run_id)
        self.assertEqual(run['state'], S.WAITING_STATE)
        self.assertEqual(run['ready_mode'], PLAYBACK_MODE)
        self.assertIsNone(run['transfer_id'], 'nothing was handed to the queue')
        self.assertEqual(self.coordinator.started, [])
        stage = self.stage(run_id, S.SAFETY)
        self.assertEqual(stage['status'], S.WAITING)
        self.assertIn('Waiting for playback to end', stage['summary'])
        self.assertIn(OLD_E01, stage['summary'])
        self.assertIn('by alex on Living room TV', stage['summary'])
        self.assertEqual(stage['detail']['watching'][0]['user'], 'alex')
        webhook = self.webhook('e1')
        self.assertEqual(webhook['status'], 'pending', 'not synced, not failed')
        self.assertTrue(webhook['auto_sync_scheduled_at'],
                        'the Webhooks page shows when it is looked at next')

    def test_a_paused_viewer_holds_it_too(self):
        self.watch(paused=True)
        run_id = self.upgrade()
        self.assertEqual(self.get_run(run_id)['state'], S.WAITING_STATE)
        self.assertIn('(paused)', self.stage(run_id, S.SAFETY)['summary'])

    def test_jellyfin_is_asked_again_once_a_minute_and_nothing_else_is(self):
        self.watch()
        run_id = self.upgrade()
        asked, dry = self.jellyfin.asked, self.dry_runs()
        self.clock.advance(PLAYBACK_RECHECK_SECONDS - 1)
        self.tick()
        self.assertEqual(self.jellyfin.asked, asked, 'not asked before the minute is up')
        self.clock.advance(1)
        self.tick()
        self.assertEqual(self.jellyfin.asked, asked + 1)
        self.assertEqual(self.dry_runs(), dry, 'the remote server is not asked while waiting')
        self.assertEqual(self.index.asked, 1, 'Sonarr is not asked again either')
        self.assertEqual(self.get_run(run_id)['state'], S.WAITING_STATE)

    def test_a_long_film_does_not_fill_the_log(self):
        self.watch()
        run_id = self.upgrade()
        before = len(self.messages(run_id))
        for _ in range(30):
            self.clock.advance(PLAYBACK_RECHECK_SECONDS)
            self.tick()
        self.assertEqual(len(self.messages(run_id)), before)
        self.assertEqual(self.get_run(run_id)['state'], S.WAITING_STATE)

    def test_when_playback_ends_the_folder_is_checked_again_and_the_copy_starts(self):
        self.watch()
        run_id = self.upgrade()
        self.assertEqual(self.dry_runs(), 1)
        self.stop_watching()
        self.clock.advance(PLAYBACK_RECHECK_SECONDS)
        self.tick()
        run = self.get_run(run_id)
        self.assertEqual(run['state'], S.TRANSFERRING)
        self.assertIsNone(run['ready_mode'])
        self.assertEqual(self.dry_runs(), 2, 'a fresh dry run after the wait')
        self.assertTrue(self.said(run_id, 'Nobody is watching any more (waited 60 s). Checking the '
                                          'folder again before copying.'))
        self.assertEqual(self.stage(run_id, S.SAFETY)['status'], S.PASSED)
        self.assertEqual(len(self.coordinator.started), 1)

    def test_the_plan_is_the_fresh_one(self):
        """Episode 2 was upgraded on the remote server during the wait."""
        self.watch()
        run_id = self.upgrade()
        self.stop_watching()
        self.dry_run(incoming=[NEW_E01, NEW_E02], local_only=[OLD_E01, OLD_E02])
        self.clock.advance(PLAYBACK_RECHECK_SECONDS)
        self.tick()
        run = self.get_run(run_id)
        self.assertEqual(run['state'], S.TRANSFERRING)
        transfer = self.coordinator.transfer_model.get(run['transfer_id'])
        found = self.engine.replace_plan_for(transfer)
        self.assertEqual([item['old'] for item in found['replaced']], [OLD_E01, OLD_E02])

    def test_someone_starting_another_of_its_files_during_the_wait_keeps_it_waiting(self):
        self.dry_run(incoming=[NEW_E01, NEW_E02], local_only=[OLD_E01, OLD_E02])
        self.watch(OLD_E01)
        run_id = self.upgrade()
        self.watch(OLD_E02, user='sam', device='Phone')
        self.clock.advance(PLAYBACK_RECHECK_SECONDS)
        self.tick()
        self.assertEqual(self.get_run(run_id)['state'], S.WAITING_STATE)
        summary = self.stage(run_id, S.SAFETY)['summary']
        self.assertIn(OLD_E02, summary)
        self.assertIn('by sam on Phone', summary)

    def test_watching_again_after_the_wait_holds_it_again(self):
        self.watch()
        run_id = self.upgrade()
        self.stop_watching()

        def someone_presses_play():
            self.watch(user='sam')
        self.coordinator.transfer_service.during = someone_presses_play
        self.clock.advance(PLAYBACK_RECHECK_SECONDS)
        self.tick()
        run = self.get_run(run_id)
        self.assertEqual(run['state'], S.WAITING_STATE)
        self.assertEqual(self.coordinator.started, [])
        self.assertIn('by sam', self.stage(run_id, S.SAFETY)['summary'])

    def test_a_webhook_that_arrives_during_the_wait_joins_the_same_sync(self):
        self.watch()
        run_id = self.upgrade()
        joined = self.sonarr(self.series_webhook('e2', 2))
        self.assertEqual(joined.action, 'joined')
        self.assertEqual(joined.run_id, run_id)
        self.assertEqual(self.store.count(), 1)
        self.assertEqual(self.get_run(run_id)['state'], S.WAITING_STATE)
        self.assertEqual(self.coordinator.started, [])
        self.stop_watching()
        self.clock.advance(PLAYBACK_RECHECK_SECONDS)
        self.tick()
        self.assertEqual(self.get_run(run_id)['state'], S.TRANSFERRING)
        self.assertEqual(len(self.coordinator.started), 1, 'one copy for both webhooks')

    def test_another_folder_is_not_held(self):
        self.watch()
        held = self.upgrade()
        other = self.sonarr(self.series_webhook('s2e1', 1, season=2))
        self.clock.advance(SETTLE_SECONDS)
        self.tick()
        self.assertEqual(self.get_run(held)['state'], S.WAITING_STATE)
        self.assertEqual(self.get_run(other.run_id)['state'], S.TRANSFERRING)

    def test_a_waiting_sync_can_be_cancelled(self):
        self.watch()
        run_id = self.upgrade()
        result = self.engine.cancel_run(run_id)
        self.assertTrue(result.ok, result.message)
        self.assertEqual(self.get_run(run_id)['state'], S.CANCELLED)
        asked = self.jellyfin.asked
        self.clock.advance(PLAYBACK_RECHECK_SECONDS)
        self.tick()
        self.assertEqual(self.jellyfin.asked, asked, 'a cancelled sync asks nothing more')

    # -- Go now --------------------------------------------------------------

    def test_go_now_skips_the_wait_and_says_so(self):
        self.watch()
        run_id = self.upgrade()
        result = self.engine.go_now(run_id)
        self.assertTrue(result.ok, result.message)
        run = self.get_run(run_id)
        self.assertEqual(run['state'], S.TRANSFERRING)
        self.assertEqual(self.dry_runs(), 2, 'still a fresh dry run before the copy')
        self.assertTrue(self.said(run_id, 'pressed Go now: going ahead without waiting for '
                                          'playback to end'))
        self.assertTrue(self.said(run_id, 'Not asked who is watching: Go now was pressed'))

    def test_go_now_is_for_that_sync_only(self):
        self.watch()
        first = self.upgrade()
        self.engine.go_now(first)
        transfer_id = self.get_run(first)['transfer_id']
        self.coordinator.finish(transfer_id, 'completed', 'Transfer completed successfully!')
        again = self.sonarr(self.series_webhook('e3', 1))
        self.clock.advance(SETTLE_SECONDS)
        self.tick()
        self.assertNotEqual(again.run_id, first)
        self.assertEqual(self.get_run(again.run_id)['state'], S.WAITING_STATE,
                         'the next sync of the folder asks again')

    # -- what does not wait --------------------------------------------------

    def test_a_sync_that_only_adds_files_asks_nobody(self):
        self.dry_run(incoming=[E11], local_only=[OLD_E01])
        self.watch()
        run_id = self.upgrade()
        self.assertEqual(self.get_run(run_id)['state'], S.TRANSFERRING)
        self.assertEqual(self.jellyfin.asked, 0)

    def test_someone_watching_another_episode_does_not_hold_it(self):
        self.watch(E11)
        run_id = self.upgrade()
        self.assertEqual(self.get_run(run_id)['state'], S.TRANSFERRING)
        self.assertTrue(self.said(run_id, 'Jellyfin: nobody is watching the 1 file(s) this '
                                          'sync replaces.'))

    def test_a_new_file_with_the_name_of_one_here_counts_as_replacing_it(self):
        """A same-name upgrade: rsync writes the new file where the old one is."""
        same = 'Example Show - S01E05 - Echo.mkv'
        write(os.path.join(self.dest, same))
        self.dry_run(incoming=[same], local_only=[])
        self.watch(same)
        run_id = self.upgrade()
        self.assertEqual(self.get_run(run_id)['state'], S.WAITING_STATE)
        self.assertIn(same, self.stage(run_id, S.SAFETY)['summary'])

    # -- a file edited here that the copy keeps is not one it replaces --------

    def edited_here(self, kept=(), written_over=(), sure=True):
        self.coordinator.transfer_service.result.update(
            edited_files=list(kept), edited_count=len(kept),
            edited_replaced_files=list(written_over),
            edited_replaced_count=len(written_over), edited_replaced_sure=sure)

    def test_someone_watching_a_kept_edited_file_does_not_hold_the_sync(self):
        """The copy leaves it alone, so the new episode next to it need not wait."""
        edited = 'Example Show - S01E05 - Echo.mkv'
        write(os.path.join(self.dest, edited))
        self.dry_run(incoming=[edited, E11], local_only=[])
        self.edited_here(kept=[edited])
        self.watch(edited)
        run_id = self.upgrade()
        self.assertEqual(self.get_run(run_id)['state'], S.TRANSFERRING)
        self.assertEqual(self.jellyfin.asked, 0, 'it replaces nothing: nobody is asked')
        self.assertNotIn(os.path.join(self.dest, edited),
                         (self.get_run(run_id).get('options') or {}).get('playback_files') or [])

    def test_a_kept_edited_file_is_left_out_and_the_old_version_still_counts(self):
        edited = 'Example Show - S01E05 - Echo.mkv'
        write(os.path.join(self.dest, edited))
        self.dry_run(incoming=[NEW_E01, edited], local_only=[OLD_E01])
        self.edited_here(kept=[edited])
        self.watch(edited)
        run_id = self.upgrade()
        self.assertEqual(self.get_run(run_id)['state'], S.TRANSFERRING)
        self.assertTrue(self.said(run_id, 'Jellyfin: nobody is watching the 1 file(s) this '
                                          'sync replaces.'))
        # The old version it does replace holds it as before.
        self.watch(OLD_E01)
        second = self.sonarr(self.series_webhook('e2', 2))
        self.clock.advance(SETTLE_SECONDS)
        self.tick()
        self.assertEqual(self.get_run(second.run_id)['state'], S.WAITING_STATE)

    def test_an_edited_file_the_copy_writes_over_still_holds_it(self):
        edited = 'Example Show - S01E05 - Echo.mkv'
        write(os.path.join(self.dest, edited))
        self.dry_run(incoming=[edited], local_only=[])
        self.edited_here(written_over=[edited])
        self.watch(edited)
        run_id = self.upgrade()
        self.assertEqual(self.get_run(run_id)['state'], S.WAITING_STATE)
        self.assertIn(edited, self.stage(run_id, S.SAFETY)['summary'])

    def test_an_edited_file_rsync_could_not_place_still_holds_it(self):
        edited = 'Example Show - S01E05 - Echo.mkv'
        write(os.path.join(self.dest, edited))
        self.dry_run(incoming=[edited], local_only=[])
        self.edited_here(written_over=[edited], sure=False)
        self.watch(edited)
        run_id = self.upgrade()
        self.assertEqual(self.get_run(run_id)['state'], S.WAITING_STATE)

    def test_with_the_switch_off_nothing_waits_and_the_sync_says_why(self):
        self.jellyfin.hold = False
        self.watch()
        run_id = self.upgrade()
        self.assertEqual(self.get_run(run_id)['state'], S.TRANSFERRING)
        self.assertTrue(self.said(run_id, 'Not asked who is watching: “Wait while a file is '
                                          'being watched” is switched off.'))

    def test_without_jellyfin_nothing_waits_and_the_sync_says_why(self):
        self.engine.playback_guard = PlaybackGuard(
            lambda: None, self.config.get_destination_paths)
        run_id = self.upgrade()
        self.assertEqual(self.get_run(run_id)['state'], S.TRANSFERRING)
        self.assertTrue(self.said(run_id, 'Not asked who is watching: Jellyfin is switched '
                                          'off or not set up.'))

    def test_a_guard_that_breaks_never_stops_a_sync(self):
        guard = MagicMock()
        guard.watching.side_effect = RuntimeError('boom')
        self.engine.playback_guard = guard
        run_id = self.upgrade()
        self.assertEqual(self.get_run(run_id)['state'], S.TRANSFERRING)
        self.assertTrue(self.said(run_id, 'Could not ask Jellyfin who is watching (boom); '
                                          'going ahead.'))

    def test_a_simulation_asks_nobody(self):
        self.watch()
        result = self.engine.submit(SyncRequest(
            kind=S.SIMULATION, media_type='tvshows', is_simulation=True,
            source_path=f"{REMOTE_TV}/{SHOW}/Season 01", dest_path=self.dest,
            folder_name=SHOW, season_name='Season 01', title='Example Show'), wait=True)
        self.assertTrue(result.ok, result.message)
        self.assertEqual(self.jellyfin.asked, 0)
        self.assertNotEqual(self.get_run(result.run_id)['state'], S.WAITING_STATE)

    # -- Jellyfin does not answer --------------------------------------------

    def test_jellyfin_not_answering_is_tried_three_times_then_the_sync_goes_ahead(self):
        self.jellyfin.error = 'Could not reach Jellyfin'
        run_id = self.upgrade()
        self.assertEqual(self.get_run(run_id)['state'], S.WAITING_STATE)
        self.assertIn('Could not ask Jellyfin who is watching (Could not reach Jellyfin)',
                      self.stage(run_id, S.SAFETY)['summary'])
        for _ in range(PLAYBACK_UNKNOWN_TRIES - 2):
            self.clock.advance(PLAYBACK_UNKNOWN_SECONDS)
            self.tick()
            self.assertEqual(self.get_run(run_id)['state'], S.WAITING_STATE)
        self.clock.advance(PLAYBACK_UNKNOWN_SECONDS)
        self.tick()
        self.assertEqual(self.jellyfin.asked, PLAYBACK_UNKNOWN_TRIES)
        self.assertEqual(self.get_run(run_id)['state'], S.TRANSFERRING)
        self.assertTrue(self.said(run_id, 'goes ahead without that check'))
        self.assertEqual(self.jellyfin.asked, PLAYBACK_UNKNOWN_TRIES,
                         'not asked a fourth time on the way to the queue')

    def test_jellyfin_coming_back_with_a_viewer_keeps_it_waiting(self):
        self.jellyfin.error = 'Could not reach Jellyfin'
        run_id = self.upgrade()
        self.jellyfin.error = ''
        self.watch()
        self.clock.advance(PLAYBACK_UNKNOWN_SECONDS)
        self.tick()
        self.assertEqual(self.get_run(run_id)['state'], S.WAITING_STATE)
        self.assertIn('Waiting for playback to end', self.stage(run_id, S.SAFETY)['summary'])
        # And the count of failed tries starts over.
        self.jellyfin.error = 'Could not reach Jellyfin'
        self.clock.advance(PLAYBACK_RECHECK_SECONDS)
        self.tick()
        self.assertEqual(self.get_run(run_id)['state'], S.WAITING_STATE)

    def test_jellyfin_coming_back_clear_lets_it_through(self):
        self.jellyfin.error = 'Could not reach Jellyfin'
        run_id = self.upgrade()
        self.jellyfin.error = ''
        self.clock.advance(PLAYBACK_UNKNOWN_SECONDS)
        self.tick()
        self.assertEqual(self.get_run(run_id)['state'], S.TRANSFERRING)

    def test_the_switch_turned_off_during_the_wait_lets_it_through(self):
        self.watch()
        run_id = self.upgrade()
        self.jellyfin.hold = False
        self.clock.advance(PLAYBACK_RECHECK_SECONDS)
        self.tick()
        self.assertEqual(self.get_run(run_id)['state'], S.TRANSFERRING)
        self.assertTrue(self.said(run_id, 'No longer waiting for playback'))


class LeftForAViewerTests(EngineTestCase):
    """Someone pressed play during the copy: the old file stays, a later sync moves it."""

    def setUp(self):
        super().setUp()
        self.jellyfin = FakeJellyfin()
        self.engine.playback_guard = PlaybackGuard(
            lambda: self.jellyfin, self.config.get_destination_paths)
        self.dest = f"{self.config.get('TVSHOW_DEST_PATH')}/{SHOW}/Season 01"
        write(os.path.join(self.dest, OLD_E01), 'old')
        self.first_plan = plan([NEW_E01], [OLD_E01], media_type='tvshows', dest_path=self.dest)
        self.coordinator.transfer_service.result.update(
            incoming_count=1, incoming_files=[NEW_E01], replace_plan=self.first_plan,
            replaced_count=1, replaced_files=[OLD_E01], kept_count=0, kept_files=[],
            deleted_count=1, deleted_files=[OLD_E01], server_file_count=1,
            local_file_count=1)

    def copying(self):
        run = self.sonarr(self.series_webhook('e1', 1))
        self.clock.advance(SETTLE_SECONDS)
        self.tick()
        run = self.get_run(run.run_id)
        self.assertEqual(run['state'], S.TRANSFERRING)
        return run['run_id'], run['transfer_id']

    def copy_ends_with_the_old_file_being_watched(self):
        """The copy brought the new file in; the old one was being watched and stayed."""
        run_id, transfer_id = self.copying()
        write(os.path.join(self.dest, NEW_E01), 'new')
        self.jellyfin.now_playing = [playing(f"{IN_JELLYFIN}/{OLD_E01}")]
        transfer = self.coordinator.transfer_model.get(transfer_id)
        found = self.engine.replace_plan_for(transfer)
        self.assertEqual(self.engine.watched_among(self.dest, [OLD_E01]), [OLD_E01])
        self.engine.left_while_watched(transfer, found['replaced'], found['planned_at'])
        self.coordinator.finish(transfer_id, 'completed', 'Transfer completed.')
        return run_id

    def follow_up_of(self, run_id):
        later = [r for r in self.store.recent_for_unit(self.get_run(run_id)['unit_key'],
                                                       exclude=run_id)]
        self.assertEqual(len(later), 1, 'one follow-up sync')
        return later[0]

    def test_which_of_a_folders_files_are_being_watched(self):
        self.jellyfin.now_playing = [playing(f"{IN_JELLYFIN}/{OLD_E01}")]
        self.assertEqual(self.engine.watched_among(self.dest, [OLD_E01, OLD_E02]), [OLD_E01])
        self.jellyfin.now_playing = []
        self.assertEqual(self.engine.watched_among(self.dest, [OLD_E01]), [])

    def test_no_answer_at_the_last_moment_means_nobody(self):
        self.jellyfin.error = 'Could not reach Jellyfin'
        self.assertEqual(self.engine.watched_among(self.dest, [OLD_E01]), [])
        self.jellyfin.error = ''
        self.jellyfin.hold = False
        self.jellyfin.now_playing = [playing(f"{IN_JELLYFIN}/{OLD_E01}")]
        self.assertEqual(self.engine.watched_among(self.dest, [OLD_E01]), [])
        self.engine.playback_guard = None
        self.assertEqual(self.engine.watched_among(self.dest, [OLD_E01]), [])

    def test_a_follow_up_sync_is_started_and_waits_for_the_viewer(self):
        run_id = self.copy_ends_with_the_old_file_being_watched()
        self.assertEqual(self.get_run(run_id)['state'], S.COMPLETED)
        self.assertTrue(any('were being watched and stayed in place' in e['message']
                            for e in self.store.events(run_id)))
        follow_up = self.follow_up_of(run_id)
        self.assertEqual(follow_up['parent_run_id'], run_id)
        self.assertEqual(follow_up['dest_path'], self.dest)
        self.assertEqual(follow_up['kind'], S.SONARR_WEBHOOK)

        # Its dry run: the new file is here now, so nothing arrives.
        self.coordinator.transfer_service.result.update(
            incoming_count=0, incoming_files=[], rsync_exit_code=0, change_count=0,
            replace_plan=plan([], [OLD_E01], media_type='tvshows', dest_path=self.dest),
            replaced_count=0, replaced_files=[], kept_count=1, kept_files=[OLD_E01])
        self.clock.advance(SETTLE_SECONDS)
        self.tick()
        follow_up = self.get_run(follow_up['run_id'])
        self.assertEqual(follow_up['state'], S.WAITING_STATE,
                         'still being watched: it waits rather than closing as in sync')
        self.assertEqual(follow_up['ready_mode'], PLAYBACK_MODE)
        self.assertIn(OLD_E01, self.stage(follow_up['run_id'], S.SAFETY)['summary'])

        self.jellyfin.now_playing = []
        self.clock.advance(PLAYBACK_RECHECK_SECONDS)
        self.tick()
        follow_up = self.get_run(follow_up['run_id'])
        self.assertEqual(follow_up['state'], S.TRANSFERRING)
        transfer = self.coordinator.transfer_model.get(follow_up['transfer_id'])
        found = self.engine.replace_plan_for(transfer)
        self.assertEqual([item['old'] for item in found['replaced']], [OLD_E01])
        self.assertEqual(found['replaced'][0]['by'], [NEW_E01])
        self.assertEqual(found['replaced'][0]['since'], self.first_plan['planned_at'],
                         'with the first sync\'s time: the proof the new file arrived')
        self.assertEqual(found['kept'], [])

    def test_whichever_sync_comes_next_takes_the_file_over(self):
        """A webhook for the folder joins the follow-up rather than racing it."""
        run_id = self.copy_ends_with_the_old_file_being_watched()
        follow_up = self.follow_up_of(run_id)
        joined = self.sonarr(self.series_webhook('e5', 5))
        self.assertEqual(joined.run_id, follow_up['run_id'])
        self.assertEqual(joined.action, 'joined')

    def test_once_the_file_has_gone_the_note_is_dropped(self):
        run_id = self.copy_ends_with_the_old_file_being_watched()
        follow_up = self.follow_up_of(run_id)
        self.assertTrue(self.get_run(run_id)['options'].get('left_watched'))
        self.jellyfin.now_playing = []
        self.coordinator.transfer_service.result.update(
            incoming_count=0, incoming_files=[],
            replace_plan=plan([], [OLD_E01], media_type='tvshows', dest_path=self.dest))
        self.clock.advance(SETTLE_SECONDS)
        self.tick()
        follow_up = self.get_run(follow_up['run_id'])
        self.assertEqual(follow_up['state'], S.TRANSFERRING)
        os.remove(os.path.join(self.dest, OLD_E01))     # the copy's last step moved it
        self.coordinator.finish(follow_up['transfer_id'], 'completed', 'Transfer completed.')
        self.assertIsNone(self.get_run(run_id)['options'].get('left_watched'),
                          'a restored copy of that file would otherwise be moved again')
        self.assertEqual(len(self.store.recent_for_unit(follow_up['unit_key'])), 2,
                         'and no third sync is started')

    def test_a_failed_copy_starts_no_follow_up(self):
        run_id, transfer_id = self.copying()
        transfer = self.coordinator.transfer_model.get(transfer_id)
        found = self.engine.replace_plan_for(transfer)
        self.engine.left_while_watched(transfer, found['replaced'], found['planned_at'])
        self.coordinator.finish(transfer_id, 'failed', 'rsync: connection reset')
        self.assertEqual(self.store.recent_for_unit(self.get_run(run_id)['unit_key'],
                                                    exclude=run_id), [])

    def test_a_copy_that_left_nothing_starts_no_follow_up(self):
        run_id, transfer_id = self.copying()
        self.coordinator.finish(transfer_id, 'completed', 'Transfer completed.')
        self.assertEqual(self.store.recent_for_unit(self.get_run(run_id)['unit_key'],
                                                    exclude=run_id), [])


class LastStepTests(unittest.TestCase):
    """`_replace_old_versions` with someone watching one of the old files."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dest = os.path.join(self.tmp.name, 'tv', 'Example Show', 'Season 01')
        self.staging = os.path.join(self.tmp.name, 'backups', '.staging', 't1')
        for name in (OLD_E01, OLD_E02):
            write(os.path.join(self.dest, name), 'old')
        self.plan = plan([NEW_E01, NEW_E02], [OLD_E01, OLD_E02], media_type='tvshows',
                         dest_path=self.dest)
        self.plan['planned_at'] = time.time() - 60
        for name in (NEW_E01, NEW_E02):
            write(os.path.join(self.dest, name), 'new')
        self.transfer = {'transfer_id': 't1', 'status': 'completed', 'dest_path': self.dest,
                         'operation_type': 'folder', 'is_simulation': 0,
                         'progress': 'Transfer completed successfully!'}
        self.me = MagicMock()
        self.me.transfer_model.get.side_effect = lambda _id: dict(self.transfer)
        self.me.sync_engine.replace_plan_for.return_value = self.plan
        self.me.sync_engine.watched_among.return_value = [OLD_E01]
        self.me._staging_dir.return_value = self.staging
        self.me._result_line = TransferCoordinator._result_line

    def run_step(self, test_mode=False):
        with patch('services.transfer_coordinator.test_mode_enabled', return_value=test_mode):
            return TransferCoordinator._replace_old_versions(self.me, 't1')

    def logged(self):
        return [call.args[1] for call in self.me.transfer_model.add_log.call_args_list]

    def test_the_watched_file_stays_and_the_other_is_moved(self):
        result = self.run_step()
        self.assertEqual(result['moved'], [OLD_E02])
        self.assertTrue(os.path.isfile(os.path.join(self.dest, OLD_E01)), 'left for its viewer')
        self.assertFalse(os.path.exists(os.path.join(self.dest, OLD_E02)))
        self.assertTrue(os.path.isfile(os.path.join(self.staging, OLD_E02)))
        self.assertFalse(os.path.exists(os.path.join(self.staging, OLD_E01)))
        self.assertIn(f"Left in place, it is being watched: {OLD_E01}", self.logged())
        self.assertEqual(result['left'], [{'old': OLD_E01, 'why': 'it is being watched'}])

    def test_jellyfin_is_asked_about_exactly_the_files_about_to_move(self):
        self.run_step()
        self.me.sync_engine.watched_among.assert_called_once_with(
            self.dest, [OLD_E01, OLD_E02])

    def test_the_sync_is_told_what_was_left_so_a_later_one_finishes_it(self):
        self.run_step()
        (transfer, items, planned_at), _ = self.me.sync_engine.left_while_watched.call_args
        self.assertEqual(transfer['transfer_id'], 't1')
        self.assertEqual([item['old'] for item in items], [OLD_E01])
        self.assertEqual(items[0]['by'], [NEW_E01])
        self.assertEqual(planned_at, self.plan['planned_at'])

    def test_the_copy_ends_saying_one_was_left(self):
        self.run_step()
        updates = [call.args[1]['progress']
                   for call in self.me.transfer_model.update.call_args_list
                   if 'progress' in call.args[1]]
        self.assertEqual(updates[-1], 'Transfer completed. 1 old version moved to Backups, '
                                      '1 old version left in place.')

    def test_nobody_watching_moves_everything_and_tells_the_sync_nothing(self):
        self.me.sync_engine.watched_among.return_value = []
        result = self.run_step()
        self.assertEqual(sorted(result['moved']), [OLD_E01, OLD_E02])
        self.me.sync_engine.left_while_watched.assert_not_called()

    def test_everything_being_watched_moves_nothing(self):
        self.me.sync_engine.watched_among.return_value = [OLD_E01, OLD_E02]
        result = self.run_step()
        self.assertEqual(result['moved'], [])
        self.assertEqual(len(result['left']), 2)
        for name in (OLD_E01, OLD_E02):
            self.assertTrue(os.path.isfile(os.path.join(self.dest, name)))

    def test_a_rehearsal_asks_nobody(self):
        self.run_step(test_mode=True)
        self.me.sync_engine.watched_among.assert_not_called()
        self.me.sync_engine.left_while_watched.assert_not_called()


if __name__ == '__main__':
    unittest.main()
