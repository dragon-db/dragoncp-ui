#!/usr/bin/env python3
"""
Planning and safety — what a sync will actually do, before it does it.
"""

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from services.explore.compare import compare_library
from services.explore.inventory import StaticInventory
from services.explore.planner import (
    FETCH, SUPERSEDE,
    add_warnings, evaluate, plan_download, plan_replace, plan_season_sync, plan_seasons_sync,
    plan_series_sync,
)

GB = 1024 ** 3
REMOTE_ROOT = '/remote/tv'
LOCAL_ROOT = '/local/tv'


def ep(series, folder, code, quality='WEBDL-1080p', group='HONE'):
    return f"{series}/{folder}/{series} - {code} - Title [{quality}][{group}-Dragon DB].mkv"


def diff_for(remote_rows, local_rows, media_type='tvshows'):
    remote = StaticInventory(remote_rows, side='remote').read(media_type, REMOTE_ROOT)
    local = StaticInventory(local_rows, side='local').read(media_type, LOCAL_ROOT)
    return compare_library(media_type, remote, local)


class SeasonSyncTests(unittest.TestCase):
    def test_new_episodes_are_fetched_and_nothing_is_removed(self):
        # Scenario A: remote went 5 -> 10.
        remote = [(ep('Show', 'Season 01', f'S01E{i:02d}'), 2 * GB, 100) for i in range(1, 11)]
        local = [(ep('Show', 'Season 01', f'S01E{i:02d}'), 2 * GB, 100) for i in range(1, 6)]
        series = diff_for(remote, local).find('Show')

        plan = plan_season_sync('tvshows', series, series.seasons[0], REMOTE_ROOT, LOCAL_ROOT)
        evaluate(plan)

        self.assertEqual(len(plan.fetches), 5)
        self.assertEqual(len(plan.supersedes), 0)
        self.assertEqual(plan.backup_rels, [])
        self.assertTrue(plan.safe)
        self.assertEqual(plan.incoming_bytes, 10 * GB)
        self.assertEqual(plan.verdict(), 'This season sync downloads 5.')
        # rsync gets bare filenames relative to the season folder.
        self.assertTrue(all('/' not in rel for rel in plan.transfer_rels))

    def test_an_upgrade_backs_up_the_old_file_first(self):
        plan_series = diff_for(
            [(ep('Show', 'Season 01', 'S01E23', 'Bluray-2160p', 'NEW'), 8 * GB, 200)],
            [(ep('Show', 'Season 01', 'S01E23', 'WEBDL-1080p', 'OLD'), 2 * GB, 100)],
        ).find('Show')

        plan = plan_season_sync('tvshows', plan_series, plan_series.seasons[0],
                                REMOTE_ROOT, LOCAL_ROOT)

        self.assertEqual(len(plan.supersedes), 1)
        action = plan.supersedes[0]
        self.assertEqual(action.action, SUPERSEDE)
        self.assertIn('NEW', action.rel)          # what arrives
        self.assertIn('OLD', action.local_rel)    # what is backed up
        self.assertEqual(plan.backup_rels, [action.local_rel])

    def test_files_the_remote_dropped_are_kept_and_never_listed(self):
        # The remote was cleaned up: it holds 2, the media server holds 10.
        # That is the expected state, not a difference to settle.
        remote = [(ep('Show', 'Season 01', f'S01E{i:02d}'), 2 * GB, 100) for i in range(1, 3)]
        local = [(ep('Show', 'Season 01', f'S01E{i:02d}'), 2 * GB, 100) for i in range(1, 11)]
        series = diff_for(remote, local).find('Show')

        plan = plan_season_sync('tvshows', series, series.seasons[0], REMOTE_ROOT, LOCAL_ROOT)
        evaluate(plan)

        self.assertTrue(plan.is_empty)
        self.assertEqual(plan.backup_rels, [])
        self.assertFalse(plan.is_destructive)
        self.assertTrue(plan.safe)
        self.assertEqual(plan.kept_here, 8)
        self.assertEqual(plan.to_dict()['kept_here'], 8)
        self.assertEqual(
            plan.verdict(),
            'Nothing to do — everything the remote holds is already here. '
            '8 files kept only here are left as they are.')
        self.assertNotIn('remove', plan.to_dict()['counts'])

    def test_a_new_episode_arrives_beside_the_ones_kept_only_here(self):
        # The remote dropped E01-E03 and gained E05. E05 is fetched; the three
        # the remote no longer holds are not moved, listed or counted against it.
        remote = [(ep('Show', 'Season 01', f'S01E{i:02d}'), 2 * GB, 100) for i in (4, 5)]
        local = [(ep('Show', 'Season 01', f'S01E{i:02d}'), 2 * GB, 100) for i in range(1, 5)]
        series = diff_for(remote, local).find('Show')

        plan = plan_season_sync('tvshows', series, series.seasons[0], REMOTE_ROOT, LOCAL_ROOT)
        evaluate(plan)

        self.assertEqual([a.action for a in plan.actions], [FETCH])
        self.assertEqual(plan.actions[0].code, 'S01E05')
        self.assertEqual(plan.backup_rels, [])
        self.assertTrue(plan.safe)
        self.assertEqual(plan.verdict(),
                         'This season sync downloads 1. '
                         '3 files kept only here are left as they are.')

    def test_an_upgrade_is_still_replaced_beside_files_kept_only_here(self):
        # The one local file a plan may move: the copy an arriving file replaces.
        remote = [(ep('Show', 'Season 01', 'S01E02', 'Bluray-2160p', 'NEW'), 8 * GB, 200)]
        local = [(ep('Show', 'Season 01', 'S01E01'), 2 * GB, 100),
                 (ep('Show', 'Season 01', 'S01E02', 'WEBDL-1080p', 'OLD'), 2 * GB, 100)]
        series = diff_for(remote, local).find('Show')

        plan = plan_season_sync('tvshows', series, series.seasons[0], REMOTE_ROOT, LOCAL_ROOT)

        self.assertEqual([a.action for a in plan.actions], [SUPERSEDE])
        self.assertEqual(len(plan.backup_rels), 1)
        self.assertIn('OLD', plan.backup_rels[0])
        self.assertEqual(plan.kept_here, 1)

    def test_new_files_go_into_the_existing_local_season_folder(self):
        # Local spells it "Season 1"; a fetch must not create "Season 01"
        # alongside it and split the season across two folders.
        series = diff_for(
            [(ep('Show', 'Season 01', 'S01E02'), 2 * GB, 100),
             (ep('Show', 'Season 01', 'S01E01'), 2 * GB, 100)],
            [(ep('Show', 'Season 1', 'S01E01'), 2 * GB, 100)],
        ).find('Show')

        plan = plan_season_sync('tvshows', series, series.seasons[0], REMOTE_ROOT, LOCAL_ROOT)
        self.assertTrue(plan.dest_root.endswith('Season 1'))
        self.assertTrue(plan.source_root.endswith('Season 01'))


class SeriesSyncTests(unittest.TestCase):
    def test_one_plan_grouped_by_season(self):
        remote = (
            [(ep('Show', 'Season 01', f'S01E{i:02d}'), 2 * GB, 10) for i in range(1, 6)]
            + [(ep('Show', 'Season 02', 'S02E01'), 2 * GB, 99)]
        )
        local = (
            [(ep('Show', 'Season 01', f'S01E{i:02d}'), 2 * GB, 10) for i in range(1, 3)]
            + [(ep('Show', 'Season 02', f'S02E{i:02d}'), 2 * GB, 99) for i in range(1, 6)]
        )
        series = diff_for(remote, local).find('Show')

        plan = plan_series_sync('tvshows', series, REMOTE_ROOT, LOCAL_ROOT)
        evaluate(plan)

        self.assertEqual(len(plan.fetches), 3)   # S01E03..05
        self.assertEqual(plan.kept_here, 4)      # S02E02..05 stay where they are
        self.assertEqual(plan.backup_rels, [])

        groups = plan.grouped()
        self.assertEqual([g['season_label'] for g in groups], ['Season 01'])
        self.assertEqual(groups[0]['fetch'], 3)
        self.assertNotIn('remove', groups[0])
        # Each season is its own transfer, rooted at its own folder, so the
        # file list is bare names rather than season-prefixed paths. A season
        # holding only files the remote dropped has nothing to run.
        self.assertEqual([u.season_label for u in plan.units], ['Season 01'])
        self.assertTrue(all('/' not in rel for rel in plan.transfer_rels))


class DownloadTests(unittest.TestCase):
    def test_download_only_takes_the_selected_missing_episodes(self):
        remote = [(ep('Show', 'Season 01', f'S01E{i:02d}'), 2 * GB, 100) for i in range(1, 6)]
        series = diff_for(remote, []).find('Show')

        plan = plan_download('tvshows', series, series.seasons[0],
                             REMOTE_ROOT, LOCAL_ROOT, codes=['S01E02', 'S01E04'])

        self.assertEqual(len(plan.actions), 2)
        self.assertEqual({a.code for a in plan.actions}, {'S01E02', 'S01E04'})
        self.assertTrue(all(a.action == FETCH for a in plan.actions))
        self.assertFalse(plan.is_destructive)

    def test_download_will_not_replace_an_upgraded_episode(self):
        # An upgrade needs the local file moved aside; that is the replace
        # operation, and download must refuse to do it silently.
        series = diff_for(
            [(ep('Show', 'Season 01', 'S01E01', 'Bluray-2160p', 'NEW'), 8 * GB, 200)],
            [(ep('Show', 'Season 01', 'S01E01', 'WEBDL-1080p', 'OLD'), 2 * GB, 100)],
        ).find('Show')

        plan = plan_download('tvshows', series, series.seasons[0],
                             REMOTE_ROOT, LOCAL_ROOT, codes=['S01E01'])
        self.assertTrue(plan.is_empty)


class ReplaceTests(unittest.TestCase):
    def test_replace_touches_only_the_selected_episode(self):
        remote = [(ep('Show', 'Season 01', 'S01E23', 'Bluray-2160p', 'NEW'), 8 * GB, 200)]
        local = [(ep('Show', 'Season 01', f'S01E{i:02d}'), 2 * GB, 100) for i in range(1, 24)]
        local[-1] = (ep('Show', 'Season 01', 'S01E23', 'WEBDL-1080p', 'OLD'), 2 * GB, 100)
        series = diff_for(remote, local).find('Show')

        plan = plan_replace('tvshows', series, series.seasons[0],
                            REMOTE_ROOT, LOCAL_ROOT, codes=['S01E23'])
        evaluate(plan)

        self.assertEqual(len(plan.actions), 1)
        self.assertEqual(plan.actions[0].action, SUPERSEDE)
        self.assertEqual(len(plan.backup_rels), 1)
        # The other 22 local episodes are untouched.
        self.assertTrue(plan.safe)


class SharedFileTests(unittest.TestCase):
    """A local file that holds several episodes leaves only when all of them arrive."""

    def setUp(self):
        remote = [(ep('Show', 'Season 01', f'S01E{i:02d}', 'Bluray-1080p', 'NEW'), 3 * GB, 200)
                  for i in (1, 2, 3)]
        local = [(ep('Show', 'Season 01', 'S01E01-E03'), 6 * GB, 100)]
        self.series = diff_for(remote, local).find('Show')
        self.season = self.series.seasons[0]

    def test_one_episode_of_a_range_lands_beside_it(self):
        plan = plan_replace('tvshows', self.series, self.season,
                            REMOTE_ROOT, LOCAL_ROOT, codes=['S01E02'])
        evaluate(plan)
        self.assertEqual([action.action for action in plan.actions], [FETCH])
        self.assertEqual(plan.backup_rels, [])

    def test_every_episode_arriving_replaces_the_range(self):
        plan = plan_season_sync('tvshows', self.series, self.season, REMOTE_ROOT, LOCAL_ROOT)
        evaluate(plan)
        self.assertEqual({action.action for action in plan.actions}, {SUPERSEDE})
        self.assertEqual(len(set(plan.backup_rels)), 1)

    def test_replace_of_a_matching_file_checks_its_other_episodes_too(self):
        """E01 and E02 share the file here; there, E02 has one of its own."""
        double = ep('Show', 'Season 01', 'S01E01-E02')
        series = diff_for(
            [(ep('Show', 'Season 01', 'S01E01'), 4 * GB, 100),
             (ep('Show', 'Season 01', 'S01E02'), 3 * GB, 100)],
            [(double, 4 * GB, 100)]).find('Show')
        season = series.seasons[0]
        self.assertEqual(season.episodes[0].label, 'IN_SYNC')

        plan = plan_replace('tvshows', series, season, REMOTE_ROOT, LOCAL_ROOT, ['S01E01'])
        self.assertEqual([action.action for action in plan.actions], [FETCH])
        self.assertEqual(plan.backup_rels, [])

        both = plan_replace('tvshows', series, season, REMOTE_ROOT, LOCAL_ROOT,
                            ['S01E01', 'S01E02'])
        self.assertEqual({action.action for action in both.actions}, {SUPERSEDE})


class FreeSpaceTests(unittest.TestCase):
    def test_free_space_check_runs_against_a_real_directory(self):
        series = diff_for(
            [(ep('Show', 'Season 01', 'S01E01'), 2 * GB, 100)], []
        ).find('Show')
        plan = plan_season_sync('tvshows', series, series.seasons[0], REMOTE_ROOT, '/tmp')
        evaluate(plan)
        space = [c for c in plan.checks if c.id == 'free_space']
        self.assertEqual(len(space), 1)




class SelectedSeasonsTests(unittest.TestCase):
    """Ticking seasons in the list produces ONE plan, not one plan per season."""

    def setUp(self):
        remote = (
            [(ep('Show', 'Season 01', f'S01E{i:02d}'), 2 * GB, 100) for i in range(1, 4)]
            + [(ep('Show', 'Season 02', f'S02E{i:02d}'), 2 * GB, 100) for i in range(1, 4)]
            + [(ep('Show', 'Season 03', f'S03E{i:02d}'), 2 * GB, 100) for i in range(1, 4)]
        )
        local = [(ep('Show', 'Season 01', 'S01E01'), 2 * GB, 100)]
        self.series = diff_for(remote, local).find('Show')
        self.by_name = {s.display_name: s for s in self.series.seasons}

    def test_only_the_ticked_seasons_are_in_the_plan(self):
        picked = [self.by_name['Season 01'], self.by_name['Season 03']]
        plan = plan_seasons_sync('tvshows', self.series, picked, REMOTE_ROOT, LOCAL_ROOT)

        seasons_in_plan = {a.season_label for a in plan.actions}
        self.assertEqual(seasons_in_plan, {'Season 01', 'Season 03'})
        self.assertEqual(len(plan.fetches), 5, 'two from S01, three from S03')

    def test_each_ticked_season_becomes_its_own_transfer(self):
        picked = [self.by_name['Season 01'], self.by_name['Season 03']]
        plan = plan_seasons_sync('tvshows', self.series, picked, REMOTE_ROOT, LOCAL_ROOT)

        # The plan's own roots describe its scope; the work happens per season.
        self.assertTrue(plan.source_root.endswith('/Show'))
        self.assertEqual([u.season_label for u in plan.units], ['Season 01', 'Season 03'])
        for unit in plan.units:
            self.assertTrue(unit.dest_root.endswith(unit.season_label))
            self.assertTrue(all('/' not in rel for rel in unit.transfer_rels))

    def test_one_ticked_season_still_produces_one_plan(self):
        plan = plan_seasons_sync(
            'tvshows', self.series, [self.by_name['Season 02']], REMOTE_ROOT, LOCAL_ROOT)
        self.assertEqual(len(plan.fetches), 3)
        self.assertEqual({a.season_label for a in plan.actions}, {'Season 02'})


class SeveralCopiesTests(unittest.TestCase):
    """More than one file here for an episode: the review names every one that stays."""

    def plan(self, local, build_plan, codes=None, size=3 * GB):
        self.arriving = ep('Show', 'Season 01', 'S01E01', 'Bluray-1080p', 'NEW')
        series = diff_for([(self.arriving, size, 200)], local).find('Show')
        season = series.seasons[0]
        args = ('tvshows', series, season, REMOTE_ROOT, LOCAL_ROOT)
        plan = build_plan(*args, codes) if codes else build_plan(*args)
        add_warnings(plan, series, [season], codes)
        return plan

    def test_an_upgrade_names_the_copy_it_leaves(self):
        older = ep('Show', 'Season 01', 'S01E01', 'HDTV-720p', 'OLD')
        newer = ep('Show', 'Season 01', 'S01E01', 'WEBDL-1080p', 'MID')
        plan = self.plan([(older, GB, 50), (newer, 2 * GB, 90)], plan_season_sync)

        self.assertEqual(plan.backup_rels, [newer.rsplit('/', 1)[1]])
        self.assertEqual(len(plan.warnings), 1)
        self.assertIn('S01E01 will have 2 files here', plan.warnings[0])
        self.assertIn(older.split('/', 1)[1], plan.warnings[0])
        self.assertNotIn(newer.rsplit('/', 1)[1], plan.warnings[0])

    def test_the_copy_the_new_file_would_land_on_is_the_one_replaced(self):
        """rsync writes over a file of that name, so the plan has to name that one."""
        same_name = ep('Show', 'Season 01', 'S01E01', 'Bluray-1080p', 'NEW')
        newer = ep('Show', 'Season 01', 'S01E01', 'WEBDL-1080p', 'MID')
        plan = self.plan([(same_name, GB, 50), (newer, 2 * GB, 90)], plan_season_sync)
        self.assertEqual(plan.backup_rels, [same_name.rsplit('/', 1)[1]])
        self.assertIn(newer.split('/', 1)[1], plan.warnings[0])

    def test_a_copy_in_another_folder_stays_and_is_named(self):
        elsewhere = ep('Show', 'Season 1', 'S01E01', 'HDTV-720p', 'OLD')
        loose = ep('Show', 'Season 01', 'S01E01', 'HDTV-720p', 'OLD').replace('/Season 01/', '/')
        other = ep('Show', 'Season 01', 'S01E02')
        for here in (elsewhere, loose):
            with self.subTest(here):
                plan = self.plan([(here, GB, 50), (other, GB, 50)], plan_season_sync)
                self.assertEqual([a.action for a in plan.actions], [FETCH])
                self.assertEqual(plan.backup_rels, [])
                self.assertTrue(plan.dest_root.endswith('/Season 01'))
                self.assertIn(here.split('/', 1)[1], plan.warnings[0])

    def test_it_is_said_when_nothing_is_copied_too(self):
        matching = ep('Show', 'Season 01', 'S01E01', 'Bluray-1080p', 'NEW')
        other = ep('Show', 'Season 01', 'S01E01', 'HDTV-720p', 'OLD')
        plan = self.plan([(matching, 3 * GB, 50), (other, GB, 50)], plan_season_sync)
        self.assertTrue(plan.is_empty)
        self.assertIn('S01E01 has 2 files here', plan.warnings[0])

    def test_one_file_replaced_by_one_says_nothing(self):
        plan = self.plan([(ep('Show', 'Season 01', 'S01E01'), GB, 50)], plan_season_sync)
        self.assertEqual(plan.warnings, [])

    def test_only_the_picked_episodes_are_named(self):
        twice = [(ep('Show', 'Season 01', 'S01E01', q), GB, 50) for q in ('HDTV-720p', 'SDTV')]
        self.assertEqual(self.plan(twice, plan_replace, ['S01E02']).warnings, [])
        self.assertEqual(len(self.plan(twice, plan_replace, ['S01E01']).warnings), 1)


class ReplaceAnInSyncFileTests(unittest.TestCase):
    """Any file can be ticked, so replace has to mean something for all of them."""

    def setUp(self):
        row = [(ep('Show', 'Season 01', 'S01E01'), 2 * GB, 100)]
        self.series = diff_for(row, row).find('Show')
        self.season = self.series.seasons[0]

    def test_replacing_a_matching_file_backs_it_up_and_fetches_it_again(self):
        code = self.season.episodes[0].code
        plan = plan_replace('tvshows', self.series, self.season,
                            REMOTE_ROOT, LOCAL_ROOT, [code])

        self.assertEqual(len(plan.supersedes), 1)
        self.assertEqual(plan.kept_here, 0, 'a picked-file operation counts nothing kept')
        self.assertTrue(plan.supersedes[0].local_rel, 'the local copy is preserved first')
        self.assertIn('already matches', plan.supersedes[0].reason)

    def test_downloading_a_matching_file_is_still_a_no_op(self):
        # download is defined as "never overwrites"; that has not changed.
        code = self.season.episodes[0].code
        plan = plan_download('tvshows', self.series, self.season,
                             REMOTE_ROOT, LOCAL_ROOT, [code])
        self.assertTrue(plan.is_empty)

    def test_a_season_sync_never_re_fetches_a_matching_file(self):
        plan = plan_season_sync('tvshows', self.series, self.season, REMOTE_ROOT, LOCAL_ROOT)
        self.assertTrue(plan.is_empty, 'in-sync files are only re-fetched when asked for')


class NestedFileTests(unittest.TestCase):
    """A copy stranded in a nested folder: Repair's job, never a sync's."""

    def setUp(self):
        name = 'Show - S01E01 - Title [WEBDL-1080p][HONE-Dragon DB].mkv'
        self.series = diff_for(
            [(f'Show/Season 01/{name}', 2 * GB, 100)],
            [(f'Show/Season 01/{name}/{name}', 2 * GB, 100)],
        ).find('Show')
        self.season = self.series.seasons[0]
        self.name = name

    def test_a_sync_does_not_download_it_again_and_says_why(self):
        plan = plan_season_sync('tvshows', self.series, self.season, REMOTE_ROOT, LOCAL_ROOT)
        self.assertTrue(plan.is_empty)
        self.assertIn('nested folder', plan.verdict())
        self.assertIn('Repair', plan.verdict())

        series_plan = plan_series_sync('tvshows', self.series, REMOTE_ROOT, LOCAL_ROOT)
        self.assertIn('nested folder', series_plan.verdict())

    def test_a_download_does_not_either(self):
        plan = plan_download('tvshows', self.series, self.season,
                             REMOTE_ROOT, LOCAL_ROOT, ['S01E01'])
        self.assertTrue(plan.is_empty)
        self.assertEqual(plan.to_dict()['nested_files'], 1)
        self.assertIn('nested folder', plan.verdict())

    def test_a_download_only_counts_the_episodes_asked_for(self):
        plan = plan_download('tvshows', self.series, self.season,
                             REMOTE_ROOT, LOCAL_ROOT, ['S01E09'])
        self.assertEqual(plan.nested_files, 0)
        self.assertNotIn('nested folder', plan.verdict())

    def test_replace_backs_up_the_stranded_copy_from_where_it_really_is(self):
        plan = plan_replace('tvshows', self.series, self.season,
                            REMOTE_ROOT, LOCAL_ROOT, ['S01E01'])
        self.assertEqual(len(plan.supersedes), 1)
        self.assertEqual(plan.supersedes[0].local_rel, f'{self.name}/{self.name}')
        self.assertEqual(plan.supersedes[0].rel, self.name)
        self.assertIn('nested folder', plan.supersedes[0].reason)

class SeasonFanOutTests(unittest.TestCase):
    """
    A transfer is a season folder everywhere else in the app — it is what the
    queue locks on and what a webhook produces. So a plan spanning seasons is a
    plan for several transfers, one each, not one big one.
    """

    def setUp(self):
        remote = (
            [(ep('Show', 'Season 01', f'S01E{i:02d}'), 2 * GB, 100) for i in range(1, 3)]
            + [(ep('Show', 'Season 02', f'S02E{i:02d}'), 2 * GB, 100) for i in range(1, 3)]
            + [(ep('Show', 'Season 03', f'S03E{i:02d}'), 2 * GB, 100) for i in range(1, 3)]
        )
        self.series = diff_for(remote, []).find('Show')

    def test_a_series_sync_produces_one_unit_per_season(self):
        plan = plan_series_sync('tvshows', self.series, REMOTE_ROOT, LOCAL_ROOT)
        self.assertEqual(len(plan.units), 3)
        self.assertEqual([u.season_label for u in plan.units],
                         ['Season 01', 'Season 02', 'Season 03'])

    def test_each_unit_is_rooted_at_its_own_season_on_both_sides(self):
        plan = plan_series_sync('tvshows', self.series, REMOTE_ROOT, LOCAL_ROOT)
        for unit in plan.units:
            self.assertTrue(unit.source_root.endswith(unit.season_label))
            self.assertTrue(unit.dest_root.endswith(unit.season_label))
            self.assertTrue(all('/' not in rel for rel in unit.transfer_rels),
                            'bare filenames, so no path can recreate a folder')

    def test_the_plan_is_still_reviewed_as_one_decision(self):
        plan = plan_series_sync('tvshows', self.series, REMOTE_ROOT, LOCAL_ROOT)
        self.assertEqual(len(plan.fetches), 6, 'every season in one verdict')
        self.assertEqual({g['season_label'] for g in plan.grouped()},
                         {'Season 01', 'Season 02', 'Season 03'})

    def test_a_season_with_nothing_to_do_gets_no_transfer(self):
        # Season 02 already matches, so it should not produce a run at all.
        remote = (
            [(ep('Show', 'Season 01', 'S01E01'), 2 * GB, 100)]
            + [(ep('Show', 'Season 02', 'S02E01'), 2 * GB, 100)]
        )
        local = [(ep('Show', 'Season 02', 'S02E01'), 2 * GB, 100)]
        series = diff_for(remote, local).find('Show')

        plan = plan_series_sync('tvshows', series, REMOTE_ROOT, LOCAL_ROOT)
        self.assertEqual([u.season_label for u in plan.units], ['Season 01'])

    def test_ticked_seasons_fan_out_the_same_way(self):
        by_name = {s.display_name: s for s in self.series.seasons}
        plan = plan_seasons_sync('tvshows', self.series,
                                 [by_name['Season 01'], by_name['Season 03']],
                                 REMOTE_ROOT, LOCAL_ROOT)
        self.assertEqual([u.season_label for u in plan.units], ['Season 01', 'Season 03'])

    def test_a_single_season_plan_is_one_unit(self):
        plan = plan_season_sync('tvshows', self.series, self.series.seasons[0],
                                REMOTE_ROOT, LOCAL_ROOT)
        self.assertEqual(len(plan.units), 1)
        self.assertEqual(plan.units[0].source_root, plan.source_root)


class SeasonSpellingTests(unittest.TestCase):
    """
    "Season 01" remotely and "Season 1" locally is the same season. Because each
    unit is rooted at its own folder on each side, this needs no special case —
    the run reads from one and writes into the other.
    """

    def _series(self, remote_folder, local_folder):
        return diff_for(
            [(ep('Show', remote_folder, 'S01E01'), 2 * GB, 100)],
            [(ep('Show', local_folder, 'S01E02'), 2 * GB, 100)],
        ).find('Show')

    def test_a_series_sync_reads_the_remote_name_and_writes_the_local_one(self):
        series = self._series('Season 01', 'Season 1')
        plan = plan_series_sync('tvshows', series, REMOTE_ROOT, LOCAL_ROOT)

        self.assertEqual(len(plan.units), 1)
        unit = plan.units[0]
        self.assertTrue(unit.source_root.endswith('Season 01'), 'reads the remote name')
        self.assertTrue(unit.dest_root.endswith('Season 1'), 'writes into the local one')
        self.assertTrue(all('/' not in rel for rel in unit.transfer_rels),
                        'nothing in the list can recreate the remote folder name')

    def test_the_season_scoped_sync_behaves_identically(self):
        series = self._series('Season 01', 'Season 1')
        plan = plan_season_sync('tvshows', series, series.seasons[0], REMOTE_ROOT, LOCAL_ROOT)
        self.assertTrue(plan.source_root.endswith('Season 01'))
        self.assertTrue(plan.dest_root.endswith('Season 1'))

if __name__ == '__main__':
    unittest.main()
