"""
The master media table's writer, reachable from every feature that changes a
video file on the media server.

The features that change files (the sync, Explore, Edit tracks, renames,
Restore) are built in many places and nested inside each other, so the one
writer is registered here at start-up instead of being handed down through
each of them. `recorder()` is None until then (and in tests that don't set
one), and every call site treats None as "nothing to record".

Rules, reasons and where to start: `docs/areas/file-history.md`.
"""

_service = None


def configure(service) -> None:
    global _service
    _service = service


def recorder():
    """The MediaFilesService, or None when none is registered."""
    return _service
