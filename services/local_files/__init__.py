"""
The file manager: rename, move, merge, make and delete on the media server.

Rules, reasons and where to start: `docs/areas/file-manager.md`.
"""

from services.local_files.service import LocalFiles, Refused

__all__ = ['LocalFiles', 'Refused']
