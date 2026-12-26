#!/usr/bin/env python3
"""
The settings boundary, in one place.

Two stores, and only two:

  ENV  — things that do not change once an installation is set up: where the
         media lives, how to reach the remote, and everything that is a
         security boundary. Editing these is a deliberate act on the server.
  DB   — things an operator changes while running it: automation toggles,
         notification targets, retention, timeouts. Editable from the UI,
         effective immediately, visible to background threads.

There used to be a third — a per-browser Flask session — and it was the source
of a persistent lie: `config.get()` only consulted it when an HTTP request was
in flight, so every background thread (the transfer monitor, the auto-sync
scheduler, the backup sorter) silently fell through to the env file. Sixteen
settings appeared editable in the UI and were ignored by the machinery that
used them. That store is gone; this registry replaces it.

Adding a setting means adding one row here. Nothing else needs to know where a
value lives — `SettingsResolver.get()` answers that from this table.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

ENV = 'env'
DB = 'db'


@dataclass(frozen=True)
class Setting:
    key: str
    store: str                      # ENV | DB
    group: str
    label: str
    description: str
    kind: str = 'text'              # text | password | number | boolean | path | times
    default: str = ''
    sensitive: bool = False
    #: Only meaningful for DB settings — the bounds the UI and the writer clamp to.
    minimum: Optional[int] = None
    maximum: Optional[int] = None
    #: ENV settings that are secrets are never sent to the client at all, not
    #: even redacted, because there is nothing a reader could do with them.
    hidden: bool = False
    aliases: Tuple[str, ...] = field(default_factory=tuple)

    @property
    def editable(self) -> bool:
        return self.store == DB


# ===========================================================================
# ENV — constant for an installation
# ===========================================================================

_ENV_SETTINGS: List[Setting] = [
    # ---- credentials and secrets -----------------------------------------
    # These stay in the env file deliberately. The database is not an
    # encrypted store, and a secret editable from a web form is a secret
    # editable by anyone who reaches that form — including with a session
    # minted by the very key they would be changing.
    Setting('SECRET_KEY', ENV, 'security', 'Flask session key',
            'Signs the session cookie. Read once at startup, so a change needs a restart.',
            kind='password', sensitive=True, hidden=True),
    Setting('JWT_SECRET_KEY', ENV, 'security', 'Token signing key',
            'Signs API tokens. Changing it logs everyone out.',
            kind='password', sensitive=True, hidden=True),
    Setting('JWT_EXPIRY_HOURS', ENV, 'security', 'Token lifetime (hours)',
            'How long a login lasts before it has to be refreshed.',
            kind='number', default='24'),
    Setting('DRAGONCP_USERNAME', ENV, 'security', 'Operator username',
            'The single admin login.'),
    Setting('DRAGONCP_PASSWORD', ENV, 'security', 'Operator password',
            'Plain-text password, used when no hash is set.',
            kind='password', sensitive=True, hidden=True),
    Setting('DRAGONCP_PASSWORD_HASH', ENV, 'security', 'Operator password hash',
            'Preferred over the plain-text password when present.',
            kind='password', sensitive=True, hidden=True),
    Setting('WEBHOOK_SECRET', ENV, 'security', 'Webhook signing secret',
            'Verifies Radarr/Sonarr requests. One of the two public-facing controls.',
            kind='password', sensitive=True, hidden=True),
    Setting('WEBHOOK_ALLOWED_IPS', ENV, 'security', 'Webhook IP allowlist',
            'The other public-facing control. Comma-separated.'),
    Setting('CORS_ORIGINS', ENV, 'security', 'Allowed origins',
            'Which origins may call the API. Read once at startup.'),
    Setting('SSH_HOST_KEY_CHECKING', ENV, 'security', 'SSH host-key policy',
            'strict | accept-new | auto-add. Protects against a substituted remote host.',
            default='accept-new'),
    Setting('SSH_KNOWN_HOSTS_FILE', ENV, 'security', 'Known hosts file',
            'Where verified remote host keys are kept.', kind='path'),

    # ---- the remote ------------------------------------------------------
    Setting('REMOTE_IP', ENV, 'remote', 'Remote host',
            'The media server this pulls from.'),
    Setting('REMOTE_USER', ENV, 'remote', 'Remote user', 'SSH username.'),
    Setting('REMOTE_PASSWORD', ENV, 'remote', 'Remote password',
            'Used when no SSH key is configured.', kind='password', sensitive=True, hidden=True),
    Setting('SSH_KEY_PATH', ENV, 'remote', 'SSH key', 'Private key used to connect.',
            kind='path'),

    # ---- the fast transfer route -----------------------------------------
    # The port is a constant of the installation. The address allowed to reach
    # it is the security boundary, and it is `hidden` rather than merely
    # sensitive: a redacted value tells a reader nothing they can use, so there
    # is no reason to send it at all. It stays out of the database for the same
    # reason — a value held in one place can only leak from one place.
    Setting('RSYNC_DAEMON_PORT', ENV, 'fast_transport', 'Transfer server port',
            'The port the transfer server listens on. Use one the host has allocated.',
            kind='number', default='52314'),
    Setting('RSYNC_DAEMON_ALLOWED_IP', ENV, 'fast_transport', 'Allowed address',
            'The only address permitted to reach the transfer server. Everything '
            'else is refused.',
            sensitive=True, hidden=True),

    # ---- where the media lives -------------------------------------------
    # These are the security boundary: `get_all_allowed_paths()` returns
    # exactly this set, and every traversal check validates against it. They
    # are read-only in the UI on purpose — widening the only boundary that
    # stops a crafted webhook writing outside the media directories should not
    # be possible from a browser.
    Setting('MOVIE_PATH', ENV, 'library', 'Movies (remote)',
            'Source directory on the remote host.', kind='path'),
    Setting('TVSHOW_PATH', ENV, 'library', 'TV Shows (remote)',
            'Source directory on the remote host.', kind='path'),
    Setting('ANIME_PATH', ENV, 'library', 'Anime (remote)',
            'Source directory on the remote host.', kind='path'),
    Setting('MOVIE_DEST_PATH', ENV, 'library', 'Movies (local)',
            'Where movies are written. Part of the path-traversal boundary.', kind='path'),
    Setting('TVSHOW_DEST_PATH', ENV, 'library', 'TV Shows (local)',
            'Where series are written. Part of the path-traversal boundary.', kind='path'),
    Setting('ANIME_DEST_PATH', ENV, 'library', 'Anime (local)',
            'Where anime is written. Part of the path-traversal boundary.', kind='path'),
    Setting('BACKUP_PATH', ENV, 'library', 'Backups',
            'Where displaced media is kept. Required — without it, transfers refuse to start.',
            kind='path'),

    # ---- disk reporting --------------------------------------------------
    Setting('DISK_PATH_1', ENV, 'disks', 'Disk 1', 'Local path to report usage for.',
            kind='path'),
    Setting('DISK_PATH_2', ENV, 'disks', 'Disk 2', 'Local path to report usage for.',
            kind='path'),
    Setting('DISK_PATH_3', ENV, 'disks', 'Disk 3', 'Local path to report usage for.',
            kind='path'),
    Setting('DISK_API_ENDPOINT', ENV, 'disks', 'Remote disk API',
            'Endpoint reporting the remote host’s free space.'),
    Setting('DISK_API_TOKEN', ENV, 'disks', 'Remote disk API token',
            'Bearer token for that endpoint.', kind='password', sensitive=True, hidden=True),
    Setting('DISK_API_RESTART_COMMAND', ENV, 'disks', 'Remote disk API restart command',
            'Run on the remote server, over SSH, by Dashboard → Storage → Restart disk API.',
            default='systemctl --user restart ultra-api'),

    # ---- runtime ---------------------------------------------------------
    Setting('TEST_MODE', ENV, 'runtime', 'Test mode',
            'Every write becomes a dry run. Read from the process environment at startup.',
            kind='boolean', default='0'),
]


# ===========================================================================
# DB — what an operator changes while running it
# ===========================================================================

_DB_SETTINGS: List[Setting] = [
    Setting('AUTO_SYNC_MOVIES', DB, 'automation', 'Auto-sync movies',
            'Start a transfer as soon as Radarr reports a new movie.',
            kind='boolean', default='false'),
    Setting('AUTO_SYNC_SERIES', DB, 'automation', 'Auto-sync TV shows',
            'Start a transfer once a season’s episodes have settled.',
            kind='boolean', default='false'),
    Setting('AUTO_SYNC_ANIME', DB, 'automation', 'Auto-sync anime',
            'Start a transfer once a season’s episodes have settled.',
            kind='boolean', default='false'),
    # SECONDS, not minutes. Since 2.3.0 this is the sync engine's fallback
    # timer: it decides when a season starts only when Sonarr cannot be asked
    # (not connected, or not answering). Each later webhook adds the same again,
    # never past 15 minutes from the first. When Sonarr answers, Sonarr's own
    # "time left" decides instead.
    Setting('SERIES_ANIME_SYNC_WAIT_TIME', DB, 'automation', 'Fallback wait (seconds)',
            'Used only when Sonarr cannot be asked: how long to wait for more episodes '
            'of a season before starting, plus this again for each later episode, at '
            'most 15 minutes. When Sonarr answers, it decides instead.',
            kind='number', default='60', minimum=30, maximum=900),

    # There is no switch for asking Sonarr. Whether its API is up decides
    # (decided 2026-10-02): up, the engine asks and waits as long as Sonarr says
    # is left; down, this timer decides. The scheduled auto-scanner's settings
    # live on the Sonarr and Radarr connectors, because two services can want
    # different schedules.

    # The five DISCORD_* settings that used to live here moved to the connector
    # layer in 2.3.0. They were never really settings: a webhook URL is one
    # *destination among several*, and this registry holds singleton keys whose
    # existence is known at import time. They are rows in `connector`,
    # `connector_secret` and `connector_target` now, migrated automatically on
    # first start by `DatabaseManager._migrate_discord_to_connector`.

    Setting('BACKUP_RETENTION_ENABLED', DB, 'backups', 'Prune old versions',
            'Remove old backup versions automatically once a new one is stored.',
            kind='boolean', default='true'),
    Setting('BACKUP_RETENTION_KEEP', DB, 'backups', 'Versions to keep',
            'How many previous versions of each movie or episode to keep.',
            kind='number', default='2', minimum=1, maximum=50),
    Setting('BACKUP_RETENTION_GRACE_HOURS', DB, 'backups', 'Grace period (hours)',
            'How long a new backup is protected before auto-delete can remove it.',
            kind='number', default='168', minimum=0, maximum=720),
    # The rest of the auto-delete rule (2.4.6). 0 is "off" for each of them,
    # which is how they start: the rule behaves as it did before.
    Setting('BACKUP_RETENTION_KEEP_MOVIES', DB, 'backups', 'Versions to keep (movies)',
            'A different number for movies. 0 uses the number above.',
            kind='number', default='0', minimum=0, maximum=50),
    Setting('BACKUP_RETENTION_KEEP_SHOWS', DB, 'backups', 'Versions to keep (TV shows)',
            'A different number for TV shows. 0 uses the number above.',
            kind='number', default='0', minimum=0, maximum=50),
    Setting('BACKUP_RETENTION_KEEP_ANIME', DB, 'backups', 'Versions to keep (anime)',
            'A different number for anime. 0 uses the number above.',
            kind='number', default='0', minimum=0, maximum=50),
    Setting('BACKUP_RETENTION_MAX_AGE_DAYS', DB, 'backups', 'Oldest version (days)',
            'Remove any version older than this, even the last one kept. 0: off.',
            kind='number', default='0', minimum=0, maximum=3650),
    Setting('BACKUP_RETENTION_EXTRAS_DAYS', DB, 'backups', 'Artwork and info files (days)',
            'Remove kept artwork and info files older than this. 0: off.',
            kind='number', default='0', minimum=0, maximum=3650),
    Setting('BACKUP_RETENTION_UNSORTED_DAYS', DB, 'backups', 'Unidentified files (days)',
            'Remove unidentified files older than this. 0: off.',
            kind='number', default='0', minimum=0, maximum=3650),
    Setting('BACKUP_RETENTION_MAX_GB', DB, 'backups', 'Size limit (GB)',
            'Keep the Backups folder under this size. Oldest versions go first, never '
            'the newest one of a file. 0: off.',
            kind='number', default='0', minimum=0, maximum=1000000),
    Setting('BACKUP_RETENTION_DAILY', DB, 'backups', 'Also run once a day',
            'Apply the rule once a day as well as after a sync.',
            kind='boolean', default='false'),

    # ---- the storage monitor (2.4.0) --------------------------------------
    # Where the messages go and who they ping is on the Discord page, like
    # every other message. These are only the lines and the times.
    Setting('STORAGE_ALERTS_ENABLED', DB, 'storage', 'Storage alerts',
            'Announce a disk that reaches the warning or critical line, and remind '
            'while it stays there. Off: disks are still read and shown.',
            kind='boolean', default='true'),
    Setting('STORAGE_WARNING_PERCENT', DB, 'storage', 'Warning line (%)',
            'A disk this full sends a warning. The dashboard bar turns amber here.',
            kind='number', default='90', minimum=50, maximum=98),
    Setting('STORAGE_CRITICAL_PERCENT', DB, 'storage', 'Critical line (%)',
            'A disk this full sends a critical alert. The dashboard bar turns red '
            'here. Always above the warning line.',
            kind='number', default='95', minimum=51, maximum=100),
    Setting('STORAGE_REMINDER_TIMES', DB, 'storage', 'Reminder times',
            'When to remind, each day, while a disk is at or above the warning '
            'line. 24-hour times in the media server\'s time zone, comma separated. '
            'Empty: no reminders.',
            kind='times', default='09:00,18:00'),
    Setting('STORAGE_TRAFFIC_WARNING_PERCENT', DB, 'storage', 'Traffic warning line (%)',
            'The remote server\'s monthly traffic this far used sends a warning, '
            'once per period.',
            kind='number', default='90', minimum=50, maximum=100),
    Setting('STORAGE_MUTED_DISKS', DB, 'storage', 'Disks without alerts',
            'Disks that are read and shown but never announced.'),

    Setting('WEBSOCKET_TIMEOUT_MINUTES', DB, 'runtime', 'Realtime idle timeout (minutes)',
            'How long the realtime connection stays open with no activity.',
            kind='number', default='30', minimum=5, maximum=60),

    # ---- the fast transfer route -----------------------------------------
    # These are in the database rather than the environment file on purpose.
    # The access mode is the fallback for a home address that changed: the whole
    # point is that it can be switched from the panel, without editing a file on
    # the server and restarting, at the moment transfers have already dropped
    # back to the slow route.
    Setting('SSH_AUTO_CONNECT', DB, 'remote_session', 'Auto-connect',
            'Open the SSH session to the remote server by itself whenever Explore '
            'needs it, and reopen it when it drops. Off: connect by hand.',
            kind='boolean', default='true'),

    Setting('FAST_TRANSPORT_ENABLED', DB, 'fast_transport', 'Use the fast route',
            'Pull media over the transfer server instead of SSH when it is available. '
            'Transfers fall back to SSH on their own whenever it is not.',
            kind='boolean', default='false'),
    Setting('FAST_TRANSPORT_ACCESS_MODE', DB, 'fast_transport', 'Access',
            'restricted = only the allowed address may connect. '
            'password = any address may, held off by the password alone — the '
            'fallback for when the allowed address is lost.',
            default='restricted'),
    Setting('FAST_TRANSPORT_LIFECYCLE', DB, 'fast_transport', 'When it runs',
            'on_demand = started when a transfer needs it and stopped afterwards. '
            'always = left running and started at boot.',
            default='on_demand'),
]


SETTINGS: Tuple[Setting, ...] = tuple(_ENV_SETTINGS + _DB_SETTINGS)
BY_KEY: Dict[str, Setting] = {s.key: s for s in SETTINGS}

#: Keys an operator may write. Everything else is refused, by key, at the route.
EDITABLE_KEYS: Tuple[str, ...] = tuple(s.key for s in SETTINGS if s.editable)

#: Keys that used to be settable through the removed session store and are now
#: read-only. Named so the API can say *why* rather than just refusing.
ENV_ONLY_KEYS: Tuple[str, ...] = tuple(s.key for s in SETTINGS if not s.editable)

GROUPS: Tuple[Tuple[str, str], ...] = (
    ('remote', 'Remote host'),
    # Shown on Settings → Connection beside Connect, not on the Config tab.
    ('remote_session', 'Remote session'),
    ('fast_transport', 'Fast transfers'),
    ('library', 'Media directories'),
    ('disks', 'Disk reporting'),
    ('security', 'Security'),
    ('automation', 'Automation'),
    # 'notifications' was here until Discord became a connector. Groups are
    # rendered from this list, so an empty one is an empty card on the screen.
    ('backups', 'Backups'),
    # Shown on the dashboard's Storage pop-up, not on the Config tab.
    ('storage', 'Storage alerts'),
    ('runtime', 'Runtime'),
)

REDACTED = '<redacted>'


def get(key: str) -> Optional[Setting]:
    return BY_KEY.get(key)


def is_editable(key: str) -> bool:
    setting = BY_KEY.get(key)
    return bool(setting and setting.editable)


def coerce(setting: Setting, value: Any) -> str:
    """
    Turn a submitted value into what gets stored, or raise ValueError.

    Numbers are clamped rather than rejected: an operator typing 999 into a
    field that tops out at 60 meant "as high as it goes", and refusing the
    whole save over it helps nobody.
    """
    if setting.kind == 'boolean':
        if isinstance(value, bool):
            return 'true' if value else 'false'
        return 'true' if str(value).strip().lower() in ('1', 'true', 'yes', 'on') else 'false'

    if setting.kind == 'number':
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError):
            raise ValueError(f"{setting.label} must be a number")
        if setting.minimum is not None:
            number = max(setting.minimum, number)
        if setting.maximum is not None:
            number = min(setting.maximum, number)
        return str(number)

    if setting.kind == 'times':
        # "9, 18:30" is stored as "09:00,18:30": in order, without repeats.
        times = set()
        for part in str(value or '').replace(';', ',').split(','):
            part = part.strip()
            if not part:
                continue
            hour, _, minute = part.partition(':')
            try:
                pair = (int(hour), int(minute or 0))
            except ValueError:
                raise ValueError(f"{setting.label}: “{part}” is not a time like 09:00")
            if not (0 <= pair[0] <= 23 and 0 <= pair[1] <= 59):
                raise ValueError(f"{setting.label}: “{part}” is not a time like 09:00")
            times.add(pair)
        if len(times) > 6:
            raise ValueError(f"{setting.label}: at most 6 times a day")
        return ','.join(f"{h:02d}:{m:02d}" for h, m in sorted(times))

    if value is None:
        return ''
    text = str(value)
    if '\0' in text:
        raise ValueError(f"{setting.label} contains an invalid character")
    return text.strip()
