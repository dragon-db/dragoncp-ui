#!/usr/bin/env python3
"""
The two settings auto-delete has always had, and the free space on the disk.

`keep` (how many old versions of each movie and episode stay), the grace
period, and the on/off switch are read here. Which versions the rule picks,
and removing them, belong to the Backup Engine
(`services/backup_engine/housekeeping.py`): every auto-delete is one of its
runs, so each removed version is on record with the rule that removed it.
"""

import shutil
from typing import Dict, Optional

from .layout import BackupLayout

DEFAULT_KEEP = 2
DEFAULT_GRACE_HOURS = 168

# Guard rails. Keep-0 would delete every version the moment it was written,
# which is not a retention policy but a disabled backup system.
MIN_KEEP = 1
MAX_KEEP = 50


class RetentionPolicy:
    """Reads the saved rule. It removes nothing."""

    def __init__(self, config, layout: BackupLayout, capture_model, settings=None):
        self.config = config
        self.layout = layout
        self.captures = capture_model
        self.settings = settings

    # ---- settings ---------------------------------------------------------

    def keep(self) -> int:
        return self._clamp_int('BACKUP_RETENTION_KEEP', DEFAULT_KEEP, MIN_KEEP, MAX_KEEP)

    def grace_hours(self) -> int:
        return self._clamp_int('BACKUP_RETENTION_GRACE_HOURS', DEFAULT_GRACE_HOURS, 0, 24 * 30)

    def enabled(self) -> bool:
        raw = self._setting('BACKUP_RETENTION_ENABLED')
        if raw is None or raw == '':
            return True
        return str(raw).strip().lower() in ('1', 'true', 'yes', 'on')

    def _setting(self, key: str) -> Optional[str]:
        """
        The value from wherever it lives.

        `self.settings` is the settings resolver, which already knows this is a
        database setting and already applies the env file as its default. The
        `config` fallback below is only for a policy constructed without one —
        the tests do that, and so would any caller that has not been wired up.
        """
        if self.settings is not None:
            try:
                return self.settings.get(key)
            except Exception:  # noqa: BLE001 - fall through to config
                pass
        return self.config.get(key)

    def _clamp_int(self, key: str, default: int, low: int, high: int) -> int:
        raw = self._setting(key)
        try:
            value = int(str(raw).strip())
        except (TypeError, ValueError):
            return default
        return max(low, min(high, value))


    # ---- disk pressure ----------------------------------------------------

    def disk_usage(self) -> Optional[Dict]:
        """
        Free space on the backup device.

        Reported, never acted on. Pruning keyed to free space fires at
        unpredictable moments, which for a recovery tool is exactly the wrong
        property — the operator sees the number and decides.
        """
        base = self.layout.base_or_none()
        if not base:
            return None
        try:
            total, used, free = shutil.disk_usage(base)
        except OSError:
            return None
        return {
            'total': total,
            'used': used,
            'free': free,
            'percent_used': round(used / total * 100, 1) if total else 0,
        }
