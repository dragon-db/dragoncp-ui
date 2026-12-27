#!/usr/bin/env python3
"""Which part of a remote path is the show and which is the season."""

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from services.path_service import PathService  # noqa: E402

SHOW = 'Example Show (2020)'
CONFIG = {'TVSHOW_PATH': '/remote/tv/', 'ANIME_PATH': '/remote/anime',
          'TVSHOW_DEST_PATH': '/library/tv', 'ANIME_DEST_PATH': '/library/anime',
          'MOVIE_DEST_PATH': '/library/movies'}


class ShowAndSeasonTests(unittest.TestCase):
    def setUp(self):
        self.paths = PathService(CONFIG)

    def test_inside_the_library_the_depth_decides(self):
        # Sonarr lets an admin name season folders, so no name can be relied on.
        for season in ('Season 01', 'Season 1', 'S01', 'Specials', 'Part One'):
            for media_type, root in (('tvshows', '/remote/tv'), ('series', '/remote/tv'),
                                     ('anime', '/remote/anime')):
                with self.subTest(season=season, media_type=media_type):
                    self.assertEqual(
                        self.paths.extract_folder_components(f'{root}/{SHOW}/{season}', media_type),
                        (SHOW, season))

    def test_a_specials_folder_never_lands_at_the_top_of_the_library(self):
        self.assertEqual(
            self.paths.get_destination_path(f'/remote/tv/{SHOW}/Specials', 'tvshows'),
            f'/library/tv/{SHOW}/Specials')

    def test_the_show_itself_has_no_season(self):
        for folder in (SHOW, 'Season Of Examples', 'Specials'):
            with self.subTest(folder=folder):
                self.assertEqual(
                    self.paths.extract_folder_components(f'/remote/tv/{folder}/', 'tvshows'),
                    (folder, None))

    def test_a_path_under_another_root_is_judged_by_its_name(self):
        for season in ('Season 01', 'season 2', 'S01', 'Specials'):
            with self.subTest(season=season):
                self.assertEqual(
                    self.paths.extract_folder_components(f'/data/tv/{SHOW}/{season}', 'tvshows'),
                    (SHOW, season))
        self.assertEqual(
            self.paths.extract_folder_components(f'/data/tv/{SHOW}', 'tvshows'), (SHOW, None))


if __name__ == '__main__':
    unittest.main()
