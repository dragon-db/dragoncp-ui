"""
Prowlarr: search every indexer from DragonCP, and see which are healthy.

Rules, reasons and where to start: `docs/areas/seerr-and-prowlarr.md`.
"""

from services.prowlarr.service import ProwlarrService

__all__ = ['ProwlarrService']
