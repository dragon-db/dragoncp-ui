#!/usr/bin/env python3
"""
Downloads: what DragonCP remembers about the remote server's download folders.

Four things, all rebuilt from the remote server and the clients, none of
them the truth about anything:

  * the last measurement of the remote folders, kept compressed in one row
    (it lists every file, so it is a few megabytes as text);
  * what that measurement added up to, for pages that only want the totals;
  * whether each torrent is from a private tracker, once it has been asked.
    A torrent's tracker type does not change, and on older qBittorrent
    versions asking costs a call per torrent;
  * what Prowlarr last said of each tracker's domain: its name, and whether
    it is private. Kept so the second check on privacy survives a restart
    and an hour of Prowlarr not answering.

The delete runs themselves live with the Remote space runs
(`models/remote_space.py`): one table, one run at a time for both.
"""

import base64
import json
import zlib
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional

MEASURE_STATE = 'remote_measure'
SUMMARY_STATE = 'downloads_summary'
CLIENTS_STATE = 'download_clients'
TRACKERS_STATE = 'download_trackers'


def _iso(moment: Optional[datetime] = None) -> str:
    return (moment or datetime.now(timezone.utc)).isoformat()


class DownloadsStore:
    def __init__(self, db_manager):
        self.db = db_manager

    # ---------------------------------------------------------------- state

    def _get(self, key: str) -> Dict[str, Any]:
        with self.db.get_connection() as conn:
            row = conn.execute("SELECT data FROM storage_state WHERE key = ?",
                               (key,)).fetchone()
        if not row:
            return {}
        try:
            data = json.loads(row[0] or '{}')
        except (TypeError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _set(self, key: str, data: Dict[str, Any]) -> None:
        with self.db.get_connection() as conn:
            conn.execute(
                "INSERT INTO storage_state (key, data, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET data = excluded.data, "
                "updated_at = excluded.updated_at",
                (key, json.dumps(data, default=str), _iso()))
            conn.commit()

    # ---------------------------------------------------------- the measure

    def measure_at(self) -> Optional[str]:
        """When the stored measurement was taken, without unpacking it."""
        return self._get(MEASURE_STATE).get('at') or None

    def measure(self) -> Optional[Dict[str, Any]]:
        packed = self._get(MEASURE_STATE).get('z')
        if not packed:
            return None
        try:
            return json.loads(zlib.decompress(base64.b64decode(packed)).decode('utf-8'))
        except Exception:  # noqa: BLE001 - a damaged row is the same as none
            return None

    def set_measure(self, data: Dict[str, Any]) -> None:
        packed = base64.b64encode(
            zlib.compress(json.dumps(data, separators=(',', ':')).encode('utf-8'), 6)
        ).decode('ascii')
        self._set(MEASURE_STATE, {'at': data.get('at'), 'z': packed})

    def summary(self) -> Dict[str, Any]:
        return self._get(SUMMARY_STATE)

    def set_summary(self, data: Dict[str, Any]) -> None:
        self._set(SUMMARY_STATE, data)

    def clients(self) -> Dict[str, Any]:
        return self._get(CLIENTS_STATE)

    def set_clients(self, data: Dict[str, Any]) -> None:
        self._set(CLIENTS_STATE, data)

    def trackers(self) -> Dict[str, Any]:
        """What Prowlarr said of each tracker's domain, and when (2.4.4)."""
        return self._get(TRACKERS_STATE)

    def set_trackers(self, data: Dict[str, Any]) -> None:
        self._set(TRACKERS_STATE, data)

    # -------------------------------------------------------------- privacy

    def privacy(self) -> Dict[str, bool]:
        """{torrent hash: private} for every torrent that has been asked."""
        with self.db.get_connection() as conn:
            rows = conn.execute("SELECT hash, private FROM download_privacy").fetchall()
        return {row[0]: bool(row[1]) for row in rows}

    def set_privacy(self, torrent_hash: str, private: bool) -> None:
        with self.db.get_connection() as conn:
            conn.execute(
                "INSERT INTO download_privacy (hash, private, checked_at) VALUES (?, ?, ?) "
                "ON CONFLICT(hash) DO UPDATE SET private = excluded.private, "
                "checked_at = excluded.checked_at",
                (str(torrent_hash).lower(), 1 if private else 0, _iso()))
            conn.commit()

    def forget_privacy(self, keep: Iterable[str]) -> int:
        """Drop torrents the client no longer has. Returns how many went."""
        wanted = {str(h).lower() for h in keep}
        with self.db.get_connection() as conn:
            known = [row[0] for row in conn.execute("SELECT hash FROM download_privacy")]
            gone = [h for h in known if h not in wanted]
            for start in range(0, len(gone), 500):
                chunk = gone[start:start + 500]
                conn.execute(
                    f"DELETE FROM download_privacy WHERE hash IN "
                    f"({', '.join('?' for _ in chunk)})", chunk)
            conn.commit()
        return len(gone)
