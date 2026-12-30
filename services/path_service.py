#!/usr/bin/env python3
"""
DragonCP Path Service
Centralized service for constructing destination paths from source paths.
Ensures consistency between dry-run validation and actual sync operations.

SECURITY: All path construction methods in this service validate that the
resulting paths stay within the configured directory boundaries. See
security.py for the core validation functions. If you add new path
construction methods, you MUST integrate bounds checking.
"""

import os
import re
from typing import Optional, Tuple

from security import (
    assert_path_within_bounds,
)


#: Where each library is on the remote server. A `series` webhook is TV.
REMOTE_ROOT_KEYS = {'tvshows': 'TVSHOW_PATH', 'series': 'TVSHOW_PATH', 'anime': 'ANIME_PATH'}

#: What a season folder may be called. Sonarr lets an admin choose the name, and
#: "Specials" is its own choice for season 0.
SEASON_FOLDER = re.compile(r'(season[ ._-]*\d+|s\d{1,3}|specials)', re.IGNORECASE)


class PathService:
    """
    Centralized service for path construction and manipulation.
    
    Core principle: the destination has the source's folder structure, with only
    the base path replaced. Exception: `settle_destination` sends a title to the
    folder it already has here, when that has another name. This ensures that:
    1. Folder names are identical (already sanitized by Radarr/Sonarr)
    2. Dry-run and actual sync use the same paths
    3. No issues with special characters in titles
    """
    
    def __init__(self, config):
        """Initialize with config for accessing destination base paths"""
        self.config = config
    
    def get_destination_path(self, source_path: str, media_type: str) -> str:
        """
        Convert a remote source path to local destination path.
        
        This is the main function that should be used everywhere for consistency.
        
        Algorithm:
        1. Extract the folder structure from source path
        2. Get the appropriate destination base path for media type
        3. Combine them to create destination path
        
        Args:
            source_path: Remote source path (e.g., "/remote/Movies/Title (2021)")
            media_type: Type of media ("movies", "tvshows", "anime")
        
        Returns:
            Local destination path (e.g., "/local/movies/Title (2021)")
        
        Examples:
            >>> get_destination_path("/remote/Movies/Alpha Bravo of the Delta (2021)", "movies")
            "/local/movies/Alpha Bravo of the Delta (2021)"
            
            >>> get_destination_path("/remote/TVShows/Example Show (2008)/Season 01", "tvshows")
            "/local/tvshows/Example Show (2008)/Season 01"
        """
        if not source_path:
            raise ValueError("source_path cannot be empty")
        
        # Get destination base path
        dest_base = self.get_base_destination(media_type)
        if not dest_base:
            raise ValueError(f"Destination path not configured for media type: {media_type}")
        
        # Extract relative folder structure
        relative_structure = self.extract_relative_structure(source_path, media_type)
        
        # Combine to create destination path
        dest_path = os.path.join(dest_base, relative_structure)

        # SECURITY: Validate the constructed path stays within the destination base.
        # This prevents path traversal via crafted source_path values from webhooks
        # or API requests (e.g., source paths containing ".." sequences).
        assert_path_within_bounds(dest_path, [dest_base])

        return dest_path
    
    def extract_relative_structure(self, source_path: str, media_type: str) -> str:
        """
        Extract the folder structure that should be preserved in destination.
        
        For movies: Just the movie folder name
        For series/anime: Series folder + Season folder (if season path provided)
        
        Args:
            source_path: Remote source path
            media_type: Type of media
        
        Returns:
            Relative folder structure to preserve
        
        Examples:
            >>> extract_relative_structure("/remote/Movies/Title (2021)", "movies")
            "Title (2021)"
            
            >>> extract_relative_structure("/remote/TVShows/Show (2020)/Season 01", "tvshows")
            "Show (2020)/Season 01"
            
            >>> extract_relative_structure("/remote/TVShows/Show (2020)", "tvshows")
            "Show (2020)"
        """
        # Normalize path (remove trailing slashes)
        source_path = source_path.rstrip('/')
        
        if media_type == 'movies':
            # For movies, just extract the movie folder name
            folder_name = os.path.basename(source_path)
            return folder_name
        
        elif media_type in ['tvshows', 'anime', 'series']:
            folder_name, season_name = self._series_and_season(source_path, media_type)
            return f"{folder_name}/{season_name}" if season_name else folder_name
        
        else:
            raise ValueError(f"Unknown media type: {media_type}")
    
    def _series_and_season(self, source_path: str, media_type: str
                           ) -> Tuple[str, Optional[str]]:
        """
        The show's folder and the season's, or None for the season when the path
        is the show itself.

        Inside the library as it is configured, the depth says which is which. A
        path from elsewhere (Sonarr may see its folders under another root) is
        judged by the last folder's name. Read as a show, a "Specials" folder
        would put the episodes of every show together at the top of the library.
        """
        source_path = source_path.rstrip('/')
        root = str(self.config.get(REMOTE_ROOT_KEYS.get(media_type, '')) or '').rstrip('/')
        if root and source_path.startswith(root + '/'):
            parts = [part for part in source_path[len(root):].split('/') if part]
            if len(parts) <= 2:
                return parts[0], (parts[1] if len(parts) == 2 else None)
        last = os.path.basename(source_path)
        parent = os.path.basename(os.path.dirname(source_path))
        if parent and SEASON_FOLDER.fullmatch(last.strip()):
            return parent, last
        return last, None

    def get_base_destination(self, media_type: str) -> Optional[str]:
        """
        Get the configured destination base path for a media type.
        
        Args:
            media_type: Type of media ("movies", "tvshows", "anime")
        
        Returns:
            Base destination path from config, or None if not configured
        """
        dest_map = {
            "movies": self.config.get("MOVIE_DEST_PATH"),
            "tvshows": self.config.get("TVSHOW_DEST_PATH"),
            "anime": self.config.get("ANIME_DEST_PATH"),
            "series": self.config.get("TVSHOW_DEST_PATH")  # Alias for tvshows
        }
        
        return dest_map.get(media_type)
    
    def extract_folder_components(self, source_path: str, media_type: str) -> Tuple[str, Optional[str]]:
        """
        Extract folder components for more detailed path manipulation.
        
        Args:
            source_path: Remote source path
            media_type: Type of media
        
        Returns:
            Tuple of (folder_name, season_name) where season_name is None for movies
        
        Examples:
            >>> extract_folder_components("/remote/Movies/Title (2021)", "movies")
            ("Title (2021)", None)
            
            >>> extract_folder_components("/remote/TVShows/Show/Season 01", "tvshows")
            ("Show", "Season 01")
        """
        source_path = source_path.rstrip('/')
        
        if media_type == 'movies':
            folder_name = os.path.basename(source_path)
            return (folder_name, None)
        
        elif media_type in ['tvshows', 'anime', 'series']:
            return self._series_and_season(source_path, media_type)
        
        else:
            raise ValueError(f"Unknown media type: {media_type}")
