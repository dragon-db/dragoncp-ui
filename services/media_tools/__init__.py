"""
Media tools: which are installed on each server, whether they read our media, and a file's basic information.

Rules, reasons and where to start: `docs/areas/media-tools.md`.
"""

from services.media_tools.service import MediaToolsError, MediaToolsService

__all__ = ['MediaToolsError', 'MediaToolsService']
