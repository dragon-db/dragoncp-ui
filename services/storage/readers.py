#!/usr/bin/env python3
"""
How full a disk is, read three ways.

* A local disk: the filesystem's own counters (what `df` reads).
* The remote server through its disk API: one HTTPS call, which also carries
  the month's traffic.
* The remote server over SSH, `quota -w`: the fallback when the API is down.

The remote figure is the account's **quota**, never `df`: the remote server's
disk is shared between accounts, and `df` there reports the whole host.

Nothing here raises. Every reader answers with a `Reading` whose `ok` says
whether the numbers can be used and whose `error` is a sentence for a person.
"""

import os
import re
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Dict, Optional

SOURCE_LOCAL = 'local'
SOURCE_API = 'disk_api'
SOURCE_SSH = 'ssh'

KIB = 1024
#: The disk API reports whole numbers with a unit letter (`quota -s` units).
_UNIT_BYTES = {'K': KIB, 'M': KIB ** 2, 'G': KIB ** 3, 'T': KIB ** 4, 'P': KIB ** 5}


@dataclass
class Reading:
    ok: bool
    source: str
    used_bytes: Optional[int] = None
    total_bytes: Optional[int] = None
    free_bytes: Optional[int] = None
    error: str = ''
    #: Extra facts the source carried: traffic from the disk API, the device
    #: and mount point of a local disk.
    extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def percent(self) -> Optional[float]:
        return percent_used(self.used_bytes, self.free_bytes)


def percent_used(used: Optional[int], free: Optional[int]) -> Optional[float]:
    """Used as a share of what can be used, the way `df` counts it."""
    if used is None or free is None or used + free <= 0:
        return None
    return round(used * 100.0 / (used + free), 1)


_ADDRESS = re.compile(r'https?://\S+')


def without_addresses(text: str) -> str:
    """An error sentence with any web address taken out.

    The disk API's address names the remote server and the account on it, and
    these sentences are shown on the dashboard and sent to Discord.
    """
    return _ADDRESS.sub('the disk API', text or '').strip()


def failed(source: str, error: str) -> Reading:
    return Reading(ok=False, source=source, error=without_addresses(error))


# ------------------------------------------------------------------- local


def _mount_of(path: str) -> str:
    path = os.path.realpath(path)
    while path != '/' and not os.path.ismount(path):
        path = os.path.dirname(path)
    return path


def _device_of(mount: str) -> str:
    try:
        with open('/proc/mounts', encoding='utf-8') as mounts:
            device = ''
            for line in mounts:
                parts = line.split()
                if len(parts) >= 2 and parts[1].replace('\\040', ' ') == mount:
                    device = parts[0]
            return device
    except OSError:
        return ''


def read_local(path: str) -> Reading:
    if not path:
        return failed(SOURCE_LOCAL, 'No folder is configured for this disk')
    if not os.path.exists(path):
        return failed(SOURCE_LOCAL, 'The folder is not there (disk not mounted?)')
    try:
        stat = os.statvfs(path)
    except OSError as error:
        return failed(SOURCE_LOCAL, f"Could not read the disk: {error.strerror or error}")
    total = stat.f_blocks * stat.f_frsize
    if total <= 0:
        return failed(SOURCE_LOCAL, 'The disk reports no size')
    used = (stat.f_blocks - stat.f_bfree) * stat.f_frsize
    # What a normal user can still write: free space minus the reserved blocks.
    free = stat.f_bavail * stat.f_frsize
    mount = _mount_of(path)
    return Reading(ok=True, source=SOURCE_LOCAL, used_bytes=used, total_bytes=total,
                   free_bytes=free,
                   extra={'mount_point': mount, 'device': _device_of(mount)})


def same_filesystem(path_a: str, path_b: str) -> bool:
    try:
        return os.stat(path_a).st_dev == os.stat(path_b).st_dev
    except OSError:
        return False


# ---------------------------------------------------------------- disk API


def _amount(value: Any, unit: Any) -> Optional[int]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    size = _UNIT_BYTES.get(str(unit or 'G').strip().upper()[:1])
    if size is None or number < 0:
        return None
    return int(number * size)


def parse_disk_api(payload: Any) -> Reading:
    """The remote server's disk API answer, in bytes.

    Its figures are whole units (850 of 1000 G), so it is exact to about one
    GiB. `free_storage_bytes` is computed from the same rounded figures.
    """
    stats = payload.get('service_stats_info') if isinstance(payload, dict) else None
    if not isinstance(stats, dict):
        return failed(SOURCE_API, 'The disk API answered in a form DragonCP does not know')
    total = _amount(stats.get('total_storage_value'), stats.get('total_storage_unit'))
    used = _amount(stats.get('used_storage_value'), stats.get('used_storage_unit'))
    if not total or used is None:
        return failed(SOURCE_API, 'The disk API answer has no storage figures')
    extra: Dict[str, Any] = {}
    try:
        traffic = float(stats.get('traffic_used_percentage'))
        extra['traffic'] = {
            'used_percent': round(max(0.0, min(100.0, traffic)), 1),
            'last_reset': stats.get('last_traffic_reset') or None,
            'next_reset': stats.get('next_traffic_reset') or None,
        }
    except (TypeError, ValueError):
        pass
    return Reading(ok=True, source=SOURCE_API, used_bytes=used, total_bytes=total,
                   free_bytes=max(0, total - used), extra=extra)


def _no_figures(answer: Any) -> str:
    return '' if parse_disk_api(answer.json or {}).ok else 'unknown_answer'


def read_disk_api(endpoint: str, token: str = '', send=None) -> Reading:
    if not endpoint:
        return failed(SOURCE_API, 'No disk API is configured')
    if send is None:
        from services.connectors import transport
        send = partial(transport.send, service='disk_api', operation='GET usage', judge=_no_figures)
    headers = {'Authorization': f"Bearer {token}"} if token else {}
    try:
        response = send('GET', endpoint, headers=headers, timeout=10)
    except Exception as error:  # noqa: BLE001 - a reader never raises
        return failed(SOURCE_API, f"The disk API did not answer ({error})")
    if not getattr(response, 'ok', False):
        return failed(SOURCE_API, getattr(response, 'error', '') or 'The disk API did not answer')
    return parse_disk_api(getattr(response, 'json', None) or {})


# --------------------------------------------------------------------- SSH

#: `quota -w` keeps each filesystem on one line. KiB blocks, no rounding.
QUOTA_COMMAND = 'quota -w'
_NUMBER = re.compile(r'^(\d+)\*?$')


def parse_quota(text: str) -> Reading:
    """`quota -w` output: blocks used, soft quota and hard limit, in KiB.

    A figure over its quota carries a trailing `*`, which is the case that
    matters most and the one that crashed the remote server's own API.
    """
    best: Optional[Reading] = None
    for line in (text or '').splitlines():
        parts = line.split()
        if len(parts) < 4 or not parts[0].startswith('/'):
            continue
        numbers = [_NUMBER.match(part) for part in parts[1:4]]
        if not all(numbers):
            continue
        blocks, soft, hard = (int(match.group(1)) for match in numbers)
        limit = soft or hard
        if limit <= 0:
            continue
        reading = Reading(ok=True, source=SOURCE_SSH, used_bytes=blocks * KIB,
                          total_bytes=limit * KIB,
                          free_bytes=max(0, (limit - blocks) * KIB))
        # An account with several filesystems: the fullest one is the one that
        # stops the downloads.
        if best is None or (reading.percent or 0) > (best.percent or 0):
            best = reading
    if best is None:
        return failed(SOURCE_SSH, 'The remote server reported no quota for this account')
    return best


def read_quota_over_ssh(session) -> Reading:
    """`quota -w` over the shared browse session. One attempt, never a retry.

    The session's own rules decide whether a login may be tried now; when they
    say no, this is a failed reading and nothing is sent to the remote server.
    """
    if session is None:
        return failed(SOURCE_SSH, 'No SSH session to the remote server')
    try:
        manager = session.ensure()
    except Exception as error:  # noqa: BLE001 - SessionUnavailable carries the sentence
        return failed(SOURCE_SSH, getattr(error, 'message', '') or str(error))
    try:
        code, out, err = manager.run_command(QUOTA_COMMAND, timeout=20)
    except Exception as error:  # noqa: BLE001
        return failed(SOURCE_SSH, f"Could not run quota on the remote server ({error})")
    if code != 0 and not out:
        return failed(SOURCE_SSH, f"quota failed on the remote server ({err or f'exit {code}'})")
    return parse_quota(out)
