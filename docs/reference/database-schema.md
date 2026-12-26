# DragonCP Database Schema v2 Documentation

Last updated: 2026-11-27

## Overview

This document describes the current SQLite schema used by DragonCP.

**Database System:** SQLite  
**Database File:** `dragoncp.db` (stored in project root)  
**Connection Manager:** `DatabaseManager` in `models/database.py`

## Current Schema Conventions

### Table Names In Current Code
- `transfers`
- `radarr_webhook`
- `sonarr_webhook`
- `rename_webhook`
- `backup_capture`
- `backup_capture_file`
- `backup_capture_key`
- `backup_run`, `backup_run_stage`, `backup_run_event`, `backup_run_item` *(the Backup Engine, 2.4.6)*
- `app_settings`
- `admin_account`
- `activity`
- `sync_run`, `sync_run_stage`, `sync_run_event` *(the sync engine, 2.3.0)*
- `alert` *(the Notifications page, 2.3.0)*
- `scheduled_job` *(the scheduler, 2.3.0)*
- `storage_reading`, `storage_state` *(the storage monitor, 2.4.0)*
- `remote_cleanup_job` *(delete runs from the Remote space page, 2.4.0)*
- `local_file_job` *(runs from Explore's Local view, 2.4.3)*
- `download_privacy` *(which torrents are from a private tracker, 2.4.1)*
- `sweep_finding` *(gaps the auto-scanner has seen)*
- `title_check`, `episode_title` *(renames from Explore)*
- `media_title`, `media_title_season` *(every show and film, with its TMDB id; `media_item` before)*
- `media_file`, `media_file_event`, `media_file_metadata` *(the master media table: every video file, its history, what an MKV tool read)*
- `jellyfin_play` *(every Jellyfin play, 2.3.4)*
- `seerr_title` *(names and posters of Seerr's requested titles, 2.3.4)*

### Column Renames
- `transfer_type` → `operation_type` (more descriptive)
- `process_id` → `rsync_process_id` (clearer purpose)
- `backup_dir` → `backup_path` (consistent with other path fields)

### Post-v2 Additions

Added through `DatabaseManager._ensure_column`, so existing databases pick them
up on startup without a migration script:

- `transfers`: `progress_percent`, `bytes_transferred`, `total_bytes`,
  `speed_bps`, `eta_seconds` (parsed rsync progress); `paused_at`
  (pause/resume); `is_simulation`, `simulation_bwlimit` (simulation tool)
- `radarr_webhook.is_simulation`, `sonarr_webhook.is_simulation` - notifications
  created by the simulation tool, removed by its cleanup
- `transfers`: `explore_files_from`, `explore_mode`, `explore_plan_id` - an
  Explore run copies an approved list of files rather than a whole directory, so
  rsync is given `--files-from` and never `--delete`. Stored on the row so a
  queued, promoted, resumed or restarted run rebuilds the same command.
- `transfers.transport` - which route reached the media host: `daemon` for the
  fast transfer server, `ssh` for the original route, `ssh_fallback` for a copy
  that failed on the fast transfer server and ran again over SSH, `NULL` for a run that
  predates the choice or never left this machine. Written when rsync starts,
  because the answer depends on what was true at that moment and cannot be
  reconstructed; without it a transfer that fell back to the slow route and one
  that never had a faster option look identical. See
  `../features/fast-transfers/README.md`.
- `sonarr_webhook.sync_run_id`, `sonarr_webhook.sync_attached_at`,
  `radarr_webhook.sync_run_id`, `radarr_webhook.sync_attached_at`,
  `transfers.sync_run_id` (2.3.0) - which sync run a webhook rides on, when it
  joined that run, and which run owns a transfer. A column rather than a join
  table because a webhook belongs to exactly one run at a time, and "webhooks
  that belong to no run" is the question restart recovery asks. Added by
  `DatabaseManager._create_sync_engine_tables`, together with an index on each.
- `radarr_webhook.requires_manual_sync` (`INTEGER DEFAULT 0`) and
  `radarr_webhook.manual_sync_reason` (`TEXT`) (2.3.0, added 2026-10-05) - the
  "needs a person" flag and its reason, which until then only `sonarr_webhook`
  had, so a movie the safety check stopped or a restart interrupted went back
  to `pending` with nothing saying why. Added by the same
  `_create_sync_engine_tables`.
- `rename_webhook`: `trigger_kind`, `triggered_by`, `undone_at`,
  `sonarr_message` (added 2026-10-23) - who started a rename run (Sonarr's
  webhook, someone in Explore, or the schedule), whether Undo has put the old
  names back, and what Sonarr said when asked to rename its own copies. Added
  by `DatabaseManager._create_title_tables`. Rows from before carry NULL, which
  reads as Sonarr's webhook — the only thing that wrote them.

### Explore Tables

Added in the same startup path, created with `CREATE TABLE IF NOT EXISTS`:
`explore_snapshot` (the cached comparison), `explore_plan` (an evaluated
operation awaiting approval) and `transfer_file` (what a run did, file by file).
Each is documented in full below.

### Title Tables

Added 2026-10-23 by `DatabaseManager._create_title_tables`, all with
`CREATE TABLE IF NOT EXISTS`: `title_check` (what the last title check found
for one series folder), `title_link` (which TMDB show a series folder is;
since folded into `media_title`) and `episode_title` (episodes renamed to a
TMDB title). An upgraded database picks
them up empty; the first title check fills `title_check`. See
`../features/renames/README.md`.

### Media Edit Tables

Added 2026-11-15 by `DatabaseManager._create_media_edit_tables` (TASK-029),
all with `CREATE TABLE IF NOT EXISTS`: `media_edit_job` (one Apply or Undo of
Edit tracks), `media_edit` (one edited file) and `media_name_word` (words to
strip from track names). See `../features/media-tools/README.md#edit-tracks`
and [the tables in full](#media-edit-tables-in-full).

### Master Media Table

Added 2026-11-27 by `DatabaseManager._create_media_file_tables` (TASK-034),
all with `CREATE TABLE IF NOT EXISTS`: `media_file` (one row per video file
on the media server), `media_file_event` (one row per change to one file)
and `media_file_metadata` (what an MKV tool read from a file). Also
`media_edit.media_file_id`. An upgraded database picks them up empty; Media
index → Index files fills them. See
[the tables in full](#master-media-table-in-full).

### Jellyfin Table

Added in 2.3.4 by `DatabaseManager._create_jellyfin_tables`, with
`CREATE TABLE IF NOT EXISTS`: `jellyfin_play`, one row per play DragonCP saw
while **Record plays** was on. An upgraded database picks it up empty. See
`../features/jellyfin/README.md`.

### Seerr Table

Added in 2.3.4 by `DatabaseManager._create_seerr_tables`, with
`CREATE TABLE IF NOT EXISTS`: `seerr_title`, the name, year, poster and season
episode counts of each title Seerr has a request or issue for. Everything else
about Seerr is read from Seerr when asked. See `../features/seerr/README.md`.

### Account Table

`admin_account` arrived with named administrators and is created the same way,
with `CREATE TABLE IF NOT EXISTS` at startup. An existing database picks it up
empty, and sign-in keeps using the environment-file credentials until the first
account is added — so the upgrade needs no migration step and changes nothing
until someone chooses to.

### Sync Engine Tables

Created in 2.3.0 by `DatabaseManager._create_sync_engine_tables`, which
`init_database` calls on every start, all with `CREATE TABLE IF NOT EXISTS`:
`sync_run` (one pass through the nine-stage pipeline), `sync_run_stage` (where
each stage of a run got to, and why), `sync_run_event` (each stage's log
lines), `alert` (the Notifications page) and `scheduled_job` (each background
job's last run). An upgraded database picks them up empty and nothing is
backfilled into them, though the first start's restart recovery may open
alerts for webhooks the old in-memory scheduler had taken and dropped (see
`sonarr_webhook.auto_sync_scheduled_at`). Each is documented in full below;
what the pipeline does is in `../features/sync-engine/README.md`.

Two times are stored differently from everything else here. The ready-check
columns on `sync_run` (`next_check_at`, `timer_due_at`, `ready_deadline_at`)
are `REAL` Unix epoch seconds, because the engine compares them with its own
clock. Every other time in these five tables is `TEXT` ISO-8601 in UTC with an
explicit offset (`datetime.now(timezone.utc).isoformat()`), unlike the older
tables' `DATETIME DEFAULT CURRENT_TIMESTAMP`. The API converts the epoch columns
to ISO strings before sending them.

### Backup Engine Tables

Created in 2.4.6 by `DatabaseManager._create_backup_engine_tables`, which
`init_database` calls on every start, all with `CREATE TABLE IF NOT EXISTS`:
`backup_run` (one request to the Backup Engine), `backup_run_stage` (where each
of its seven stages got to), `backup_run_event` (its records) and
`backup_run_item` (one line per file it touched). The same step adds
`run_id`, `origin`, `swap` and `checked_at` to `backup_capture`, and
`library_path`, `role`, `season_number`, `episode_number`, `media_file_id`,
`path_source` and `quick_hash` to `backup_capture_file`. Each is
documented in full below; what the engine does is in
`../features/backup-engine/README.md`.

Every time in these four tables is `TEXT` ISO-8601 in UTC.

### Queue-Related Additions/Changes
- `transfers.queue_reason` stores whether a queued transfer is blocked by `path` or `slot`
- manual-sync-required rows use `requires_manual_sync` + `manual_sync_reason`, on series/anime rows and, since 2026-10-05, on movie rows too
- timestamp usage is standardized around `created_at`, `updated_at`, and `completed_at`

---

## Table: `transfers`

**Purpose:** Tracks file transfer operations (rsync transfers)

**Schema:**
```sql
CREATE TABLE transfers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    transfer_id TEXT UNIQUE NOT NULL,
    media_type TEXT NOT NULL,
    folder_name TEXT NOT NULL,
    season_name TEXT,
    source_path TEXT NOT NULL,
    dest_path TEXT NOT NULL,
    operation_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    progress TEXT DEFAULT '',
    queue_reason TEXT,
    rsync_process_id INTEGER,
    logs TEXT DEFAULT '[]',
    parsed_title TEXT,
    parsed_season TEXT,
    start_time DATETIME,
    end_time DATETIME,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,

    -- Parsed rsync progress (added post-v2, via _ensure_column)
    progress_percent INTEGER,
    bytes_transferred INTEGER,
    total_bytes INTEGER,
    speed_bps INTEGER,
    eta_seconds INTEGER,

    -- Pause/resume
    paused_at DATETIME,

    -- Simulation tool
    is_simulation INTEGER DEFAULT 0,
    simulation_bwlimit INTEGER,

    -- Sync engine (2.3.0)
    sync_run_id TEXT
)
```

**Column Descriptions:**
- `id` - Primary key, auto-incrementing integer
- `transfer_id` - Unique identifier for the transfer. Not a UUID; the prefix
  records what created it: `transfer_<epoch>` (manual),
  `webhook_<notification_id>_<epoch>` (Radarr),
  `series_webhook_<notification_id>_<epoch>` (Sonarr),
  `simulation_<run_id>_<index>`, `restore_<backup_id>_<epoch>`
- `media_type` - Type of media: 'movies', 'tvshows', 'anime'
- `folder_name` - Name of the media folder
- `season_name` - Name of the season folder (for series/anime)
- `source_path` - Source path on remote server
- `dest_path` - Destination path on local machine
- `operation_type` - Type of operation: 'folder', 'file', etc. (renamed from `transfer_type`)
- `status` - Transfer status: 'pending', 'queued', 'running', 'paused', 'completed', 'failed', 'cancelled'
- `progress` - Latest rsync output line (text). The structured figures below are
  the ones the UI reads; this is the raw line.
- `queue_reason` - Queue reason for queued transfers: `path`, `slot`, or `NULL`
- `rsync_process_id` - Process ID of the rsync process (renamed from `process_id`)
- `logs` - JSON array of log entries
- `parsed_title` - Parsed title from folder name
- `parsed_season` - Parsed season number
- `start_time` - Transfer start timestamp
- `end_time` - Transfer end timestamp
- `created_at` - Record creation timestamp
- `updated_at` - Record last update timestamp

**Parsed progress columns** (populated from rsync's `--info=progress2` output by
`services/transfer_service.py`; see `parse_rsync_progress`):
- `progress_percent` - Percent complete for the whole transfer, 0-100
- `bytes_transferred` - Bytes copied so far
- `total_bytes` - Size of the transfer set. Derived from percent and bytes while
  running, then replaced with the exact figure from rsync's `--stats` summary
- `speed_bps` - Current throughput in bytes per second, 0 once finished
- `eta_seconds` - rsync's own estimate of seconds remaining, NULL once finished

**Pause/resume:**
- `paused_at` - When the transfer was paused, NULL otherwise. A pause stops the
  rsync process and keeps the partial files; resuming starts a new rsync run that
  continues from them via `--partial`/`--partial-dir`

**Simulation tool** (see `services/simulation_service.py`):
- `is_simulation` - 1 for rows created by the simulation tool. They run through
  the real pipeline, so they live in this table; the flag is what tells them
  apart from genuine history and what cleanup deletes by
- `simulation_bwlimit` - Speed ceiling in KB/s for a simulated transfer, so a
  scenario runs slowly enough to observe. NULL for real transfers

**Sync engine** (see `../features/sync-engine/README.md`):
- `sync_run_id` - the `sync_run` that owns this transfer. Written by
  `Transfer.create` when the engine hands a run to the queue, and rewritten by
  `TransferCoordinator.requeue_transfer` when a restart re-queues an existing
  row. It also decides how a finished transfer is closed: with it set, the
  engine's Finish and Tell stages mark the webhooks and announce the result;
  NULL (a transfer from before 2.3.0) is finished the old way, by
  `WebhookService.update_webhook_transfer_status` and a direct Discord message
  (`services/transfer_coordinator.py`). A restore's transfer row is created
  before its run, so it stays NULL here; the run still points at the transfer
  through `sync_run.transfer_id`

**Log storage note:** `logs` holds a JSON array, but rsync progress lines are not
accumulated into it. Consecutive progress lines collapse to the newest, so the
array holds the durable output - file names, the `--stats` block, warnings and
errors - plus at most one trailing progress line. Listing queries never select
this column; they count it in SQL instead. See
`../plans/rsync-log-streaming.md`.

**Indexes:**
- `idx_transfer_id` on `transfer_id` - Fast lookup by transfer ID
- `idx_status` on `status` - Filtering by status
- `idx_created_at` on `created_at` - Sorting by creation time
- `idx_dest_status` on `dest_path, status` - Duplicate detection queries
- `idx_transfers_sync_run` on `sync_run_id` - from a run to its transfer and back

**Model:** `Transfer` in `models/transfer.py`

---

## Table: `radarr_webhook`

**Purpose:** Movie webhook notifications from Radarr

**Schema:**
```sql
CREATE TABLE radarr_webhook (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    notification_id TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    year INTEGER,
    folder_path TEXT NOT NULL,
    poster_url TEXT,
    requested_by TEXT,
    file_path TEXT NOT NULL,
    quality TEXT,
    size INTEGER DEFAULT 0,
    languages TEXT DEFAULT '[]',
    subtitles TEXT DEFAULT '[]',
    release_title TEXT,
    release_indexer TEXT,
    release_size INTEGER DEFAULT 0,
    tmdb_id INTEGER,
    imdb_id TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    error_message TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    completed_at DATETIME,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    transfer_id TEXT,
    raw_webhook_data TEXT,

    -- Sync engine (2.3.0, via _ensure_column)
    sync_run_id TEXT,
    sync_attached_at TEXT,
    requires_manual_sync INTEGER DEFAULT 0,  -- 0=false, 1=true (added 2026-10-05)
    manual_sync_reason TEXT                  -- (added 2026-10-05)
)
```

**Column Descriptions:**
- `id` - Primary key, auto-incrementing integer
- `notification_id` - Unique identifier for the notification. Not a UUID;
  `movie_<movieId>_<epoch>` for Radarr, `<media_type>_<seriesId>_s<season>_ef<episodeFileId>`
  for Sonarr (falling back to a microsecond timestamp), `rename_<seriesId>_<epoch_ms>`
  for renames
- `title` - Movie title
- `year` - Release year
- `folder_path` - Server source path
- `poster_url` - Movie poster image URL
- `requested_by` - User who requested the movie
- `file_path` - Path to the movie file
- `quality` - Video quality (e.g., 'Bluray-1080p')
- `size` - File size in bytes
- `languages` - JSON array of audio languages
- `subtitles` - JSON array of subtitle languages
- `release_title` - Release title from indexer
- `release_indexer` - Indexer name
- `release_size` - Release size in bytes
- `tmdb_id` - The Movie Database ID
- `imdb_id` - Internet Movie Database ID
- `status` - Notification status: 'pending', 'syncing', 'completed', 'failed',
  'cancelled'. Since 2.3.0 the sync engine writes every webhook on a run the same
  way, so a movie row also passes through 'READY_FOR_TRANSFER', 'QUEUED_SLOT' and
  'QUEUED_PATH' (meanings under `sonarr_webhook` below). A movie sync the
  safety check stopped, or a restart interrupted, goes back to 'pending' with
  `requires_manual_sync` set, as a series row does. Before 2026-10-05 this table
  had no manual-sync columns, and the reason lived only on the run
  (`sync_run.outcome_message`) and in its alert
- `error_message` - Error details if failed
- `created_at` - Record creation timestamp
- `completed_at` - Timestamp when the notification completed. The engine also
  stamps it when the copy starts (status 'syncing')
- `transfer_id` - Associated transfer ID
- `raw_webhook_data` - Full webhook JSON payload
- `sync_run_id` - The `sync_run` this webhook rides on. Set when it opens or
  joins a batch, and re-pointed whenever it moves: carried to a follow-up
  because it arrived after the copy began, taken over by a restart, or synced
  again by an admin after its run ended. NULL for rows from before 2.3.0
- `sync_attached_at` - When the webhook joined its current run (ISO-8601 UTC).
  At the end of a successful copy the engine compares it with the moment rsync
  started; a webhook that joined later is moved to a follow-up batch, because
  the copy may already have listed the folder
- `requires_manual_sync` - 1 when the movie needs a person: set by the Safety
  check refusing its sync, or by restart recovery finding a batch a restart
  interrupted; cleared by **Sync anyway**, and by **Mark as done** on an *After
  a restart* alert. Added 2026-10-05 (`_ensure_column`, so older rows read 0).
  The Webhooks page's Manual filter reads it on both tables
- `manual_sync_reason` - why: the dry run's reason, or `DragonCP restarted
  before this was synced`. Added 2026-10-05

**Indexes:**
- `idx_radarr_webhook_notification_id` on `notification_id` - Fast lookup by notification ID
- `idx_radarr_webhook_status` on `status` - Filtering by status
- `idx_radarr_webhook_created_at` on `created_at` - Sorting by creation time
- `idx_radarr_webhook_transfer_id` on `transfer_id` - Lookup by transfer ID
- `idx_radarr_webhook_sync_run` on `sync_run_id` - The webhooks riding on a run

**Model:** `WebhookNotification` in `models/webhook.py`

---

## Table: `sonarr_webhook`

**Purpose:** Series/anime webhook notifications from Sonarr

**Schema:**
```sql
CREATE TABLE sonarr_webhook (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    notification_id TEXT UNIQUE NOT NULL,
    media_type TEXT NOT NULL,  -- 'tvshows' or 'anime'
    series_title TEXT NOT NULL,
    series_title_slug TEXT,
    series_id INTEGER,
    series_path TEXT NOT NULL,
    year INTEGER,
    tvdb_id INTEGER,
    tv_maze_id INTEGER,
    tmdb_id INTEGER,
    imdb_id TEXT,
    poster_url TEXT,  -- Poster image URL
    banner_url TEXT,  -- Banner image URL
    tags TEXT DEFAULT '[]',
    original_language TEXT,
    requested_by TEXT,
    season_number INTEGER,
    episode_count INTEGER DEFAULT 1,
    episodes TEXT DEFAULT '[]',  -- JSON array of episode details
    episode_files TEXT DEFAULT '[]',  -- JSON array of episode file details
    season_path TEXT NOT NULL,  -- Season-level destination path
    release_title TEXT,
    release_indexer TEXT,
    release_size INTEGER DEFAULT 0,
    download_client TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    error_message TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    completed_at DATETIME,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    transfer_id TEXT,
    -- Auto-sync related fields
    requires_manual_sync INTEGER DEFAULT 0,  -- 0=false, 1=true
    manual_sync_reason TEXT,
    auto_sync_scheduled_at DATETIME,
    dry_run_result TEXT,  -- JSON with dry-run validation results
    dry_run_performed_at DATETIME,
    raw_webhook_data TEXT,

    -- Sync engine (2.3.0, via _ensure_column)
    sync_run_id TEXT,
    sync_attached_at TEXT
)
```

**Column Descriptions:**
- `id` - Primary key, auto-incrementing integer
- `notification_id` - Unique identifier for the notification. Not a UUID;
  `movie_<movieId>_<epoch>` for Radarr, `<media_type>_<seriesId>_s<season>_ef<episodeFileId>`
  for Sonarr (falling back to a microsecond timestamp), `rename_<seriesId>_<epoch_ms>`
  for renames
- `media_type` - Type of media: 'tvshows' or 'anime'
- `series_title` - Series title
- `series_title_slug` - URL-safe series identifier
- `series_id` - Series ID from Sonarr
- `series_path` - Server source path for the series
- `year` - Series release year
- `tvdb_id` - TheTVDB ID
- `tv_maze_id` - TVMaze ID
- `tmdb_id` - The Movie Database ID
- `imdb_id` - Internet Movie Database ID
- `poster_url` - Series poster image URL
- `banner_url` - Series banner image URL
- `tags` - JSON array of series tags
- `original_language` - Original language of the series
- `requested_by` - User who requested the series
- `season_number` - Season number
- `episode_count` - Number of episodes in this notification
- `episodes` - JSON array of episode details
- `episode_files` - JSON array of episode file details
- `season_path` - Season-level source path from Sonarr event; also used to derive destination path
- `release_title` - Release title from indexer
- `release_indexer` - Indexer name
- `release_size` - Release size in bytes
- `download_client` - Download client name
- `status` - Notification status (see State Lifecycle below)
- `error_message` - Error details if failed
- `created_at` - Record creation timestamp
- `completed_at` - Timestamp when the notification completed or was marked syncing/completed by current flow
- `updated_at` - Timestamp of the last row update. The sync engine sets it on
  every change it makes to the webhooks of a run
- `transfer_id` - Associated transfer ID
- `requires_manual_sync` - Boolean flag (0=false, 1=true)
- `manual_sync_reason` - Reason why manual sync is required
- `auto_sync_scheduled_at` - Since 2.3.0, written by the sync engine as the
  time of the batch's **next ready-check step**: the first question to Sonarr
  after the 10-second settle, the next question after Sonarr's time-left
  estimate, or the end of the fallback timer (`_mark_webhooks_waiting` in
  `services/sync_engine/engine.py`). It moves on every step, so it says when
  DragonCP will next look, not when the copy will start. The engine writes ISO
  UTC with an offset; rows from the old in-memory scheduler hold local time with
  none. Restart recovery also reads it: a row with this set, no `sync_run_id`,
  still `pending` or `READY_FOR_TRANSFER`, not a simulation, not already
  flagged for a manual sync and created in the last 7 days is one the old
  scheduler took and a restart dropped. Recovery flags it and raises one alert
  per folder (`services/sync_engine/recovery.py`)
- `dry_run_result` - JSON with dry-run validation results. Written by the sync
  engine's Safety check to every series webhook on the run (`raw_output`
  removed)
- `dry_run_performed_at` - Timestamp when dry-run was performed
- `raw_webhook_data` - Full webhook JSON payload
- `sync_run_id` - The `sync_run` this webhook rides on. Same meaning as on
  `radarr_webhook` above: set on joining a batch, re-pointed when the webhook
  moves to a follow-up, a restart or a later manual sync, NULL before 2.3.0
- `sync_attached_at` - When the webhook joined its current run (ISO-8601 UTC);
  compared with the start of the copy to catch a webhook that joined too late
  to be in it

**Status Values In Current Code:**

Since 2.3.0 the sync engine writes these for every webhook on a run
(`SyncRunStore.update_webhooks`), and never moves a row that is already
`completed` to another status.
- `pending` - Initial state; also the state while the batch is held for a
  person or waiting in the ready check, and the state a manual-sync-required
  row is put back to
- `READY_FOR_TRANSFER` - Dry-run validation passed; the run is being handed to the queue
- `QUEUED_SLOT` - Blocked by max concurrent transfer limit
- `QUEUED_PATH` - Blocked by same destination path conflict
- `syncing` - Transfer actively in progress
- `completed` - Transfer finished successfully
- `failed` - Transfer failed or error occurred
- `cancelled` - User cancelled the transfer

**Manual-sync-required behavior today:**
- the code does not currently persist `MANUAL_SYNC_REQUIRED` as a status
- instead it keeps `status='pending'` and sets `requires_manual_sync=1`
- `manual_sync_reason`, `dry_run_result`, and `dry_run_performed_at` hold the safety decision details
- two things set it: the Safety check refusing a sync (`manual_sync_reason` is
  the dry run's reason), and restart recovery finding a batch a restart
  interrupted (`manual_sync_reason` is `DragonCP restarted before this was
  synced`). **Sync anyway** clears the flag on the run's webhooks. Since
  2026-10-05 the same is true of `radarr_webhook`, apart from the dry-run
  columns, which only this table has

**Indexes:**
- `idx_sonarr_webhook_notification_id` on `notification_id` - Fast lookup by notification ID
- `idx_sonarr_webhook_status` on `status` - Filtering by status
- `idx_sonarr_webhook_transfer_id` on `transfer_id` - Lookup by transfer ID
- `idx_sonarr_webhook_sync_run` on `sync_run_id` - The webhooks riding on a run

**Model:** `SeriesWebhookNotification` in `models/webhook.py`

---

## Table: `rename_webhook`

**Purpose:** File rename webhook notifications from Sonarr

**Schema:**
```sql
CREATE TABLE rename_webhook (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    notification_id TEXT UNIQUE NOT NULL,
    media_type TEXT NOT NULL,  -- 'tvshows' or 'anime'
    series_title TEXT NOT NULL,
    series_id INTEGER,
    series_path TEXT NOT NULL,
    renamed_files TEXT DEFAULT '[]',  -- JSON array of {previousPath, newPath, localPreviousPath, localNewPath, status, error}
    total_files INTEGER DEFAULT 0,
    success_count INTEGER DEFAULT 0,
    failed_count INTEGER DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',  -- 'pending', 'completed', 'partial', 'failed'
    error_message TEXT,
    raw_webhook_data TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    completed_at DATETIME,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    trigger_kind TEXT,      -- 'webhook', 'manual' or 'scheduled'; NULL = webhook
    triggered_by TEXT,      -- the admin who pressed Rename
    undone_at DATETIME,     -- set once Undo put the old names back
    sonarr_message TEXT     -- what Sonarr said when asked to rename its copies
)
```

**Column Descriptions:**
- `id` - Primary key, auto-incrementing integer
- `notification_id` - Unique identifier for the notification. Not a UUID;
  `movie_<movieId>_<epoch>` for Radarr, `<media_type>_<seriesId>_s<season>_ef<episodeFileId>`
  for Sonarr (falling back to a microsecond timestamp), `rename_<seriesId>_<epoch_ms>`
  for renames Sonarr's webhook asked for, `rename_manual_<epoch_ms>` for one
  started in Explore
- `media_type` - Type of media: 'tvshows' or 'anime'
- `series_title` - Series title
- `series_id` - Series ID from Sonarr (NULL for a series Sonarr does not have)
- `series_path` - Server source path for the series; for a run started in
  Explore, the series folder on this disk
- `renamed_files` - JSON array of rename operations with status. Each entry
  carries `previous_name`, `new_name`, `local_previous_path`,
  `local_new_path`, `status` (`success`, `failed`, or `not_here` for a file
  Sonarr renamed that this disk never had) and `message`; since 2026-10-23
  also `sidecars` (subtitles, `.nfo` and artwork that moved with the video),
  `dry_run`, and for a run started in Explore `code`, `title`, `source`
  (`sonarr` or `tmdb`) and `sonarr_rename`
- `total_files` - Total number of files to rename
- `success_count` - Number of successfully renamed files
- `failed_count` - Number of failed rename operations
- `status` - Notification status: 'pending', 'completed', 'partial', 'failed'
- `error_message` - Error details if failed
- `raw_webhook_data` - Full webhook JSON payload
- `created_at` - Record creation timestamp
- `completed_at` - Timestamp when processing completed
- `updated_at` - Timestamp of the last row update
- `trigger_kind` - who started the run: `webhook` (Sonarr), `manual` (Explore)
  or `scheduled`. NULL on rows from before 2026-10-23, which all came from the
  webhook
- `triggered_by` - the admin's name, for a run started in Explore
- `undone_at` - when Undo put the old names back; Undo refuses a second time
- `sonarr_message` - for a run started in Explore, whether Sonarr took the
  request to rename its own copies

**Indexes:**
- `idx_rename_webhook_notification_id` on `notification_id` - Fast lookup by notification ID
- `idx_rename_webhook_status` on `status` - Filtering by status
- `idx_rename_webhook_created_at` on `created_at` - Sorting by creation time

**Model:** `RenameNotification` in `models/webhook.py`

---

## Table: `app_settings`

**Purpose:** Key-value settings store for dynamic configuration

**Schema:**
```sql
CREATE TABLE app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
```

**Column Descriptions:**
- `key` - Setting key (primary key)
- `value` - Setting value (stored as text)
- `updated_at` - Last update timestamp

**Model:** `AppSettings` in `models/settings.py`

**Changed in 2.3.0:** the five `DISCORD_*` keys were removed. Discord became a
connector, and its webhook URL is a row in `connector_target` /
`connector_secret` rather than a settings key. Existing rows are migrated and
deleted automatically by `DatabaseManager._migrate_discord_to_connector`.

**Also changed in 2.3.0:**
- `AUTO_SCANNER_LAST_SCAN_SONARR` and `AUTO_SCANNER_LAST_SCAN_RADARR` are
  written by the auto-scanner (`services/auto_scanner.py`, `LAST_SCAN_KEY`)
  straight to this table, not through the settings registry, so they never
  appear on the Settings page. The value is an ISO-8601 UTC time: the start of
  the last scan of that service whose import history was fully dealt with. The
  next scan asks the service for imports since that moment; with no row, the
  first scan looks back 24 hours. It only moves on after a scan in which the
  service answered, its history was read, nothing was held back by the
  five-per-scan limit and no copy already under way may have missed an import;
  otherwise the next scan reads the same window again
- the three `AUTOSYNC_GATE_*` keys (`AUTOSYNC_GATE_ENABLED`,
  `AUTOSYNC_GATE_POLL_SECONDS`, `AUTOSYNC_GATE_SETTLE_SECONDS`) left the
  registry. Unlike the Discord keys, nothing migrates or deletes them: rows an
  installation already holds stay in the table and nothing reads them. The
  same goes for `AUTOSYNC_SWEEP_LAST_RUN`, which the removed library sweep
  wrote directly

---

## Table: `connector`

**Purpose:** one link to an outside service. Connectors are a *list*, not a
fixed set of keys, which is why they sit outside `settings_registry`.

**Schema:**
```sql
CREATE TABLE connector (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    connector_id TEXT UNIQUE NOT NULL,
    display_name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0,
    config TEXT NOT NULL DEFAULT '{}',
    last_check_at DATETIME,
    last_check_ok INTEGER,
    last_check_message TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
```

**Column Descriptions:**
- `connector_id` - stable id matching a registered adapter: `discord`, `sonarr`, `radarr`, `jellyfin`, `seerr`
- `enabled` - off means nothing is sent to or read from it
- `config` - JSON, **non-secret settings only**
- `last_check_*` - what the Test connection button last found

**Model:** `ConnectorStore` in `models/connector.py`. **Added in 2.3.0.**

---

## Table: `connector_secret`

**Purpose:** credentials, in their own table under one rule: **no read path
reaches a response body.** Not redacted, not partially shown — there is nothing
to call. Easier to keep true than remembering which keys inside a config blob
need masking.

**Schema:**
```sql
CREATE TABLE connector_secret (
    connector_id TEXT NOT NULL,
    name TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (connector_id, name)
)
```

**Column Descriptions:**
- `name` - either a config field name (`api_key`) or a destination reference (`target:tgt_abc123`)
- `value` - stored unencrypted, the same posture the Discord webhook URL had before this

**Added in 2.3.0.**

---

## Table: `connector_target`

**Purpose:** one destination belonging to a connector — a named Discord webhook.

**Schema:**
```sql
CREATE TABLE connector_target (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_id TEXT UNIQUE NOT NULL,
    connector_id TEXT NOT NULL,
    label TEXT NOT NULL,
    secret_ref TEXT NOT NULL,
    is_default INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_send_at DATETIME,
    last_send_ok INTEGER,
    last_send_error TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    mention_ids TEXT,
    UNIQUE (connector_id, label)
)
```

**Column Descriptions:**
- `label` - the operator's own name for it, unique per connector, offered by name in the routing table
- `mention_ids` - JSON list of `connector_mention.mention_id`: who every message sent here pings unless the route chooses others. NULL or `[]` is nobody. Added in 2.3.2.
- `secret_ref` - key into `connector_secret` holding the actual URL
- `is_default` - exactly one per connector; enforced in `update_target` / `create_target`, not by a constraint
- `enabled` - "out of service": messages routed here are held, **not** redirected

**Added in 2.3.0.**

---

## Table: `notification_route`

**Purpose:** which destination each announcement goes to.

**Schema:**
```sql
CREATE TABLE notification_route (
    event_key TEXT NOT NULL,
    connector_id TEXT NOT NULL,
    target_id TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    ping_when TEXT,
    mention_ids TEXT,
    PRIMARY KEY (event_key, connector_id)
)
```

**Column Descriptions:**
- `event_key` - one of the keys in `services/connectors/events.py`
- `ping_when` - `never`, `attention` (a warning or a failure) or `always`. NULL is the event's `default_ping`. Added in 2.3.2.
- `mention_ids` - JSON list of who it pings. **NULL means whoever the webhook pings**; `[]` is nobody. Added in 2.3.2.
- `target_id` - **NULL means "use the connector's default"**, which is also what a missing row means. That is the rule that keeps a notification added in a later version from shipping silent.
- `enabled` - off means this announcement is not made at all

Deliberately not a foreign key: deleting a destination sets pointing rows to
NULL rather than removing them, so those notifications fall back to the default
instead of going quiet.

**Added in 2.3.0.**

---

## Table: `connector_mention`

**Purpose:** who a message can ping — a Discord role, a user, `@here` or
`@everyone` — under a name the operator chose. Webhooks and routes hold its
`mention_id`, so fixing a wrong Discord ID is one edit.

**Schema:**
```sql
CREATE TABLE connector_mention (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mention_id TEXT UNIQUE NOT NULL,
    connector_id TEXT NOT NULL,
    label TEXT NOT NULL,
    kind TEXT NOT NULL,
    value TEXT NOT NULL DEFAULT '',
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (connector_id, label)
)
```

**Column Descriptions:**
- `kind` - `role`, `user`, `here` or `everyone` (the adapter's `mention_kinds`)
- `value` - the Discord ID for a role or a user; empty for `here` and `everyone`

Deleting one removes its id from every `connector_target.mention_ids` and
`notification_route.mention_ids`.

**Added in 2.3.2.**

---

## Table: `connector_delivery`

**Purpose:** what was actually sent and what happened to it — the whole answer
to "why didn't I get told about that", which previously required reading the
server console.

**Schema:**
```sql
CREATE TABLE connector_delivery (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    connector_id TEXT NOT NULL,
    target_id TEXT,
    target_label TEXT,
    event_key TEXT,
    title TEXT,
    ok INTEGER NOT NULL,
    skipped_reason TEXT,
    status_code INTEGER,
    error TEXT,
    duration_ms INTEGER DEFAULT 0,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    mentions TEXT
)
```

**Column Descriptions:**
- `skipped_reason` - set when the message was held back deliberately (switched off, destination out of service, no default)
- `mentions` - who the message pinged, by name, comma separated. Added in 2.3.2.
- `error` - set when it was attempted and failed. Already redacted; never contains a credential.

Trimmed to the last 100 rows per connector on every write, so there is no sweep
to schedule and the table cannot grow between sweeps.

**Added in 2.3.0.**

---

## Tables `backup` and `backup_file` *(removed)*

The previous per-transfer backup records. Since 2.4.3 the app no longer
creates, reads or writes them, and they were dropped from both databases.

---

## Table: `backup_capture`

**Purpose:** one kept version of one slot (a movie or an episode), kept at one
moment.

**None of the three `backup_capture*` tables is the source of truth.** The tree
under `BACKUP_PATH` is; these are a queryable index over it that can be dropped
and rebuilt by walking the disk (`POST /api/backups/rebuild`). Each version
folder holds a manifest (`.dragoncp-version.json`) with the facts a folder name
cannot carry, so a rebuilt index knows everything the old one did. Rows are
written by the Backup Engine only.

**Schema:**
```sql
CREATE TABLE backup_capture (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    capture_id TEXT UNIQUE NOT NULL,
    library TEXT,
    title TEXT,
    season_number INTEGER,
    episode_number INTEGER,
    release_year TEXT,
    slot_key TEXT,
    capture_path TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    source_transfer_id TEXT,
    source_ref TEXT,
    reason TEXT,
    kind TEXT NOT NULL DEFAULT 'slot',
    file_count INTEGER DEFAULT 0,
    total_size INTEGER DEFAULT 0,
    pinned INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'present',
    restored_at TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    -- added after creation:
    restored_by_kind TEXT,
    restored_by_name TEXT,
    restored_by_account_id INTEGER,
    media_title_id INTEGER,
    run_id TEXT,
    origin TEXT,
    swap TEXT,
    checked_at TEXT
)
```

**Column Descriptions:**
- `capture_id` - `<UTC timestamp>__<short tag>`, and the folder name on disk.
  The timestamp carries **milliseconds**: versions inside a slot are ordered by
  it. Unique across the **whole tree**, not just within a slot: one copy that
  replaces two episodes writes two version folders in two places and each
  needs its own id. A `__2` ending is added when a base id is already taken.
  The rebuild renames any folder it finds sharing a name with another
- `library` - `movies`, `shows` or `anime`
- `title` - the title's folder name when the version was kept
- `media_title_id` - the title in `media_title`. Set when the version is
  filed, from the title's stable reference or its folder, so a version still
  belongs to its title after the folder is renamed
- `season_number`, `episode_number` - integers; null for movies
- `release_year` - movies only
- `slot_key` - normalised match key, e.g. `shows|example_show|S01E01`
- `capture_path` - relative to `BACKUP_PATH`
- `captured_at` - explicit UTC, millisecond precision
- `source_transfer_id` - the transfer or job behind it
- `source_ref` - the short tag in `capture_id`
- `reason` - why it was kept: `sync_replace`, `explore_replace`,
  `explore_repair`, `track_edit`, `file_manager_delete`, `restore_swap`.
  Versions kept before 2.4.2 can carry `sync_delete` or `explore_prune`
- `origin` - the kind of Backup Engine run that made it (`sync`, `explore`,
  `repair`, `track_edit`, `file_delete`, `restore`, `undo`, `pickup`)
- `run_id` - that run, in `backup_run`
- `swap` - JSON, only on a version a restore swapped out: the details of the
  version that took its place, so Undo can give that version its old place,
  date and pin back
- `kind` - `slot` (restorable), `extras` (belongs to a title but no episode),
  `unsorted` (no usable identity)
- `pinned` - auto-delete never removes a pinned version. Also written to the
  version's manifest
- `status` - whether the **files** are still on disk, and nothing else:
  `present` or `files_removed`
- `checked_at` - when the index check last read this version's folder, UTC.
  A folder that has not changed since is not read again
- `restored_at`, `restored_by_*` - not written from 2.4.6. A restore is a
  swap: the restored version moves into the library and its row goes, and the
  restore itself is a row in `backup_run`

**Indexes:**
- `idx_backup_capture_slot` on `slot_key`
- `idx_backup_capture_library_title` on `(library, title)`
- `idx_backup_capture_captured_at` on `captured_at`
- `idx_backup_capture_kind` on `kind`
- `idx_backup_capture_transfer` on `source_transfer_id`
- `idx_backup_capture_media_title` on `media_title_id`
- `idx_backup_capture_run` on `run_id`

**Model:** `BackupCapture` in `models/backup_capture.py`

---

## Table: `backup_capture_file`

**Purpose:** the files inside one capture.

**Schema:**
```sql
CREATE TABLE backup_capture_file (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    capture_id TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    original_path TEXT NOT NULL,
    file_size INTEGER DEFAULT 0,
    modified_time INTEGER DEFAULT 0,
    is_media INTEGER NOT NULL DEFAULT 0,
    -- added in 2.4.6:
    library_path TEXT,
    role TEXT,
    season_number INTEGER,
    episode_number INTEGER,
    media_file_id INTEGER,
    path_source TEXT,
    quick_hash TEXT
)
```

**Column Descriptions:**
- `relative_path` - path within the version folder
- `original_path` - the full path it had in the library when it was kept
- `library_path` - its exact path inside its library, e.g.
  `Example Show (2024)/Season 01/Example Show (2024) - S01E01 - An Episode.mkv`.
  A restore puts the file back here, under the title's folder as it is named
  today. Null for a file nothing could place
- `path_source` - where `library_path` came from: `recorded` (written down
  by the engine as it kept the file) or `derived` (worked out later from the
  folder the version sits in; every version kept before 2.4.6). Null when
  there is no `library_path`
- `role` - `video`, `subtitle`, `metadata`, `artwork` or `other`
- `season_number`, `episode_number` - the episode this one file belongs to
- `media_file_id` - the row of `media_file` that holds this file's movie or
  episode in the library now. Filled by the index check; a hint that is
  looked up again when the library changes, not a foreign key
- `quick_hash` - the file's quick fingerprint, the same one `media_file` holds
  (size plus the first and last 1 MiB). It is how "this kept file is the very
  file the library holds" is proved. Dropped when the file's size or time
  changes
- `is_media` - `1` for video, `0` for anything else. A video only ever replaces
  a video, so restoring a subtitle can never remove an episode

**Indexes:**
- `idx_backup_capture_file_capture` on `capture_id`
- `idx_backup_capture_file_media` on `media_file_id`

---

## Table: `backup_capture_key`

**Purpose:** which slots a capture belongs to.

**Schema:**
```sql
CREATE TABLE backup_capture_key (
    capture_id TEXT NOT NULL,
    slot_key TEXT NOT NULL,
    PRIMARY KEY (capture_id, slot_key)
)
```

Normally one row per capture. A double episode (`S01E01E02`) has two, so the one
stored copy is reachable from both episodes rather than duplicated or findable
from only the first. Auto-delete reads this too: such a version is only removed
once it has fallen out of the rule in **every** slot it belongs to. A row for
an episode that no video name in the version holds is dropped at start-up
(`DatabaseManager._align_episode_reading`).

**Indexes:**
- `idx_backup_capture_key_slot` on `slot_key`

---

## Table: `backup_run`

**Purpose:** one request to the Backup Engine: a keep, a restore, an undo, a
delete, an auto-delete, a pickup or a rebuild. See
`../features/backup-engine/README.md`.

**Schema:**
```sql
CREATE TABLE backup_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT UNIQUE NOT NULL,
    kind TEXT NOT NULL,
    state TEXT NOT NULL,
    current_stage TEXT,
    outcome TEXT,
    outcome_message TEXT,
    label TEXT,
    library TEXT,
    title TEXT,
    season_number INTEGER,
    media_title_id INTEGER,
    source_ref TEXT,
    transfer_id TEXT,
    sync_run_id TEXT,
    parent_run_id TEXT,
    undone_by_run_id TEXT,
    requested_by_kind TEXT,
    requested_by_name TEXT,
    requested_by_account_id INTEGER,
    rehearsal INTEGER NOT NULL DEFAULT 0,
    expected_files INTEGER NOT NULL DEFAULT 0,
    actual_files INTEGER NOT NULL DEFAULT 0,
    failed_files INTEGER NOT NULL DEFAULT 0,
    skipped_files INTEGER NOT NULL DEFAULT 0,
    bytes_moved INTEGER NOT NULL DEFAULT 0,
    options TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT
)
```

**Column Descriptions:**
- `kind` - `sync`, `explore`, `repair`, `track_edit`, `track_rename`,
  `file_delete`, `restore`, `undo`, `auto_delete`, `manual_delete`, `pickup`,
  `rebuild`, `check` (the index compared with the folder), `leftovers`
  (leftovers removed from the Backups folder)
- `state` - `waiting` (for a copy to end), `running`, `completed`, `partial`,
  `failed`, `refused` (stopped before anything changed), `rehearsed` (test
  mode), `interrupted` (a restart cut it short)
- `current_stage` - `receive`, `identify`, `guard`, `move`, `file`, `verify`
  or `finish`
- `outcome`, `outcome_message` - how it ended, in a word and in a sentence
- `label` - what the run is about, as the screen names it
- `library`, `title`, `season_number`, `media_title_id` - the title the run is
  about, when it is about one
- `source_ref` - the job behind it (a track-edit job, a file-manager job, the
  restore an undo reverses)
- `transfer_id`, `sync_run_id` - the copy that ended, and its sync, for `sync`
  and `explore` runs
- `parent_run_id` - the run this one follows: an auto-delete after a keep, an
  undo after its restore
- `undone_by_run_id` - on a restore, the undo that reversed it
- `requested_by_*` - who asked: a person, or a named automation
- `rehearsal` - `1` when the run only rehearsed
- `expected_files`, `actual_files`, `failed_files`, `skipped_files` - the plan
  compared with the result
- `bytes_moved` - size of what moved
- `options` - JSON. On a restore it holds what Undo needs: the versions that
  were consumed, and the one that undid it

**Indexes:** `idx_backup_run_state` on `state`, `idx_backup_run_kind` on
`(kind, id DESC)`, `idx_backup_run_transfer` on `transfer_id`,
`idx_backup_run_title` on `(library, title, season_number)`.

**Model:** `BackupRunStore` in `models/backup_run.py`

---

## Table: `backup_run_stage`

**Purpose:** where each of a run's seven stages got to.

**Schema:**
```sql
CREATE TABLE backup_run_stage (
    run_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    status TEXT NOT NULL,
    summary TEXT,
    detail TEXT,
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, stage)
)
```

- `status` - `pending`, `running`, `waiting`, `passed`, `skipped`, `failed` or
  `refused`
- `summary` - one sentence saying what the stage did, or why it was skipped
- `detail` - JSON, the facts behind the sentence

---

## Table: `backup_run_event`

**Purpose:** the records a run wrote, in the format shared across DragonCP
(`services/records.py`).

**Schema:**
```sql
CREATE TABLE backup_run_event (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    event TEXT NOT NULL,
    outcome TEXT NOT NULL,
    reason TEXT,
    level TEXT NOT NULL DEFAULT 'info',
    message TEXT NOT NULL,
    data TEXT,
    created_at TEXT NOT NULL
)
```

- `event` - a fixed name from the engine's catalogue, e.g. `guard.arrival`,
  `move.kept`, `file.version`. Every run ends with `run.closed`
- `outcome` - `ok`, `failed` or `skipped`
- `reason` - why, when the outcome is not `ok`
- `message` - a sentence an operator can read
- `data` - JSON, the facts

**Indexes:** `idx_backup_run_event_run` on `(run_id, id)`,
`idx_backup_run_event_name` on `(event, outcome)`.

---

## Table: `backup_run_item`

**Purpose:** one line per file a run touched. This is where the engine writes
down which library, which path and which media each file belongs to.

**Schema:**
```sql
CREATE TABLE backup_run_item (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    action TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'planned',
    reason TEXT,
    library TEXT,
    library_path TEXT,
    title TEXT,
    season_number INTEGER,
    episode_number INTEGER,
    role TEXT,
    size INTEGER,
    from_path TEXT,
    to_path TEXT,
    capture_id TEXT,
    method TEXT,
    placed_size INTEGER,
    placed_mtime INTEGER,
    data TEXT,
    updated_at TEXT NOT NULL
)
```

- `action` - what happens to the file: `keep` (library to Backups), `aside`
  (set aside because it blocks a download), `place` (Backups to library),
  `return` (an undo putting a file back) or `remove` (a kept version deleted
  from Backups)
- `state` - `planned`, `done`, `failed` or `skipped`; `reason` says why for the
  last two
- `library`, `library_path` - the library, and the file's exact path inside it
- `title`, `season_number`, `episode_number` - the media it belongs to
- `role` - `video`, `subtitle`, `metadata`, `artwork` or `other`
- `from_path`, `to_path` - where it moved from and to
- `capture_id` - the version it became, or came from
- `method` - `rename` (same disk) or `copy`
- `placed_size`, `placed_mtime` - the file's size and time once placed in the
  library. Undo compares them with the disk to know the file is untouched

**Indexes:** `idx_backup_run_item_run` on `(run_id, seq)`,
`idx_backup_run_item_capture` on `capture_id`.

---

## Table: `explore_snapshot`

**Purpose:** The cached result of comparing one library's remote and local sides,
so the Explore page paints instantly and can say when it last checked.

**Schema:**
```sql
CREATE TABLE explore_snapshot (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_type TEXT NOT NULL,
    scope TEXT NOT NULL,
    payload TEXT NOT NULL,
    remote_ok INTEGER DEFAULT 1,
    local_ok INTEGER DEFAULT 1,
    error TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(media_type, scope)
)
```

**Column Descriptions:**
- `media_type` - `movies`, `tvshows` or `anime`
- `scope` - always `library` today; the column exists so a narrower cache can be
  added without a migration
- `payload` - the whole comparison as JSON: every series with its seasons
- `remote_ok` / `local_ok` - whether each side could be read at all
- `error` - why a side failed, when one did
- `created_at` - when the comparison ran; surfaced as "last checked"

One row per `(media_type, scope)`: `save_snapshot` upserts on that unique
constraint rather than accumulating history, so this table never grows.

**Model:** `ExploreStore` in `services/explore/store.py`

---

## Table: `explore_plan`

**Purpose:** An evaluated operation awaiting approval. This table is the
security boundary for destructive work — the client asks for a plan, the server
computes and stores it here, and execution quotes only its id.

**Schema:**
```sql
CREATE TABLE explore_plan (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id TEXT UNIQUE NOT NULL,
    media_type TEXT NOT NULL,
    operation TEXT NOT NULL,
    series TEXT NOT NULL,
    season_label TEXT,
    payload TEXT NOT NULL,
    safe INTEGER DEFAULT 0,
    consumed INTEGER DEFAULT 0,
    created_by TEXT,
    expires_at DATETIME NOT NULL,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
```

**Column Descriptions:**
- `plan_id` - `plan_<16 hex>`, the only handle the client ever holds
- `operation` - `sync_series`, `sync_seasons`, `sync_season`, `download`, `replace`
- `season_label` - the season the plan is scoped to; NULL for series-wide and
  multi-season plans
- `payload` - JSON holding both the reviewable plan and the frozen execution
  spec, so the run cannot drift from what was approved
- `safe` - whether every safety check passed; a `0` needs an explicit override
  and a typed confirmation to execute
- `consumed` - set to 1 by `take_plan` inside the same transaction that reads
  the row, which is what makes a plan single-use
- `created_by` - the authenticated user who asked for it
- `expires_at` - 15 minutes after creation (`PLAN_TTL_MINUTES`)

`peek_plan` reads a row **without** consuming it — used only by the dry run, so
rehearsing an operation does not spend it. Expired rows are deleted on the next
`save_plan`.

**Indexes:**
- `idx_explore_plan_expiry` on `expires_at` - purging expired plans

**Model:** `ExploreStore` in `services/explore/store.py`

---

## Table: `transfer_file`

**Purpose:** What one run did, file by file. Backs the per-series and per-season
history that Explore shows.

**Schema:**
```sql
CREATE TABLE transfer_file (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    transfer_id TEXT NOT NULL,
    action TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    size INTEGER DEFAULT 0,
    code TEXT,
    season_label TEXT,
    backup_path TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
```

**Column Descriptions:**
- `transfer_id` - the run these records belong to
- `action` - `fetch` (copied in), `supersede` (local copy backed up, then
  replaced) or `remove` (local copy backed up, nothing replaced it)
- `rel_path` - path relative to the run's source or destination root
- `code` - the episode identity, e.g. `S05E06`; NULL for files with no episode
- `season_label` - which season the file belongs to, for grouping a series run
- `backup_path` - where the displaced local copy was moved, for `supersede` and
  `remove`

**Indexes:**
- `idx_transfer_file_transfer` on `transfer_id` - fetching a run's records

**Model:** `ExploreStore` in `services/explore/store.py`

Distinct from `backup_capture_file`: this records what a run *did*, keyed by
transfer; `backup_capture_file` indexes what is *on disk* in the backup tree.

---

## Table: `admin_account`

**Purpose:** Who is allowed to sign in to the web interface. Created and
maintained from the server with `scripts/manage_admins.py`; there is no
account-management UI.

**Schema:**
```sql
CREATE TABLE admin_account (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'admin',
    is_active INTEGER NOT NULL DEFAULT 1,
    token_version INTEGER NOT NULL DEFAULT 1,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    last_login_at DATETIME,
    password_changed_at DATETIME,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
```

**Column Descriptions:**
- `id` - the stable identity. Usernames can be renamed, so anything recording
  who did something stores this alongside the name shown at the time
- `username` - `COLLATE NOCASE`, so `Alice` and `alice` are the same account and
  cannot both exist. Three to thirty-two characters, must start with a letter,
  and may not start with `auto` or `system` (those prefixes are reserved for
  automated actors, see `actor.py`)
- `password_hash` - `pbkdf2:sha256` via `werkzeug.security`
- `role` - reserved. Everyone is `'admin'` and nothing reads it; it exists so a
  narrower role can arrive later without migrating every account
- `is_active` - `0` disables sign-in without removing the row
- `token_version` - carried in every sign-in token and compared on every
  request. Incrementing it retires all tokens already issued for the account.
  Bumped by disable, password change and rename
- `must_change_password` - set when the password was chosen by whoever ran the
  script rather than by the person using it. The application holds them at a
  password screen until they replace it
- `last_login_at` - stamped on each successful sign-in

**Indexes:**
- `idx_admin_account_active` on `is_active` - counting who can sign in, which
  decides whether the environment-file fallback applies

**Model:** `AdminAccount` in `models/admin_account.py`

**Rows are never deleted.** The activity trail refers back to them, so a
departed administrator is disabled and keeps their history. `rename` preserves
`id` for the same reason — deleting and recreating would orphan the record.

While no row has `is_active = 1`, sign-in falls back to `DRAGONCP_USERNAME` /
`DRAGONCP_PASSWORD` from the environment file. See
`../operations/admin-accounts.md`.

---

## Table: `activity`

**Purpose:** Who did what, and when. Written for every consequential action;
reads are deliberately not recorded.

**Schema:**
```sql
CREATE TABLE activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    occurred_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    actor_kind TEXT NOT NULL,
    actor_name TEXT NOT NULL,
    actor_account_id INTEGER,
    action TEXT NOT NULL,
    target_type TEXT,
    target_id TEXT,
    target_label TEXT,
    summary TEXT NOT NULL,
    detail TEXT,
    outcome TEXT NOT NULL DEFAULT 'ok',
    request_ip TEXT
)
```

**Column Descriptions:**
- `actor_kind` - `admin` (a person), `automated` (a named background process),
  or `system` (nobody could be identified — which is a statement, not a blank)
- `actor_name` - the name as it read at the time. A rename does not rewrite it
- `actor_account_id` - the stable identity that survives a rename; NULL for
  automation
- `action` - from the closed vocabulary in `models/activity.py:ACTIONS`, e.g.
  `backup.restore`. A test asserts every action used in the codebase is declared
- `target_type` / `target_id` - what was acted on: `transfer`,
  `backup_capture`, `notification`, `setting`, `account`, `connection`,
  `simulation`, `explore_plan`, `explore_repair`, `connector`, and from the
  sync engine `sync_run` (Go now, Cancel, Sync anyway, a scanner-started sync),
  `alert` (acting on an alert) and `job` (Run now on a scheduled job). A scan
  itself is recorded against `connector`, with the service as `target_id`
- `target_label` - how that thing was named at the time. The only place the name
  survives once the thing itself is deleted
- `summary` - a finished sentence written at the call site, because the code
  doing the work is the only place that knows what it did
- `detail` - JSON extras, e.g. counts and bytes reclaimed
- `outcome` - `ok`, `failed`, or `refused`
- `request_ip` - honours one proxy hop via `X-Forwarded-For`

**Indexes:**
- `idx_activity_occurred` on `occurred_at DESC` - the default listing order
- `idx_activity_actor` on `actor_account_id` - "everything this person did"
- `idx_activity_action` on `action` - filtering by action and by family
- `idx_activity_target` on `(target_type, target_id)` - one thing's story

**Model:** `Activity` in `models/activity.py`

Nothing in the application edits or deletes an entry. An audit record alterable
from the console it audits is not worth keeping.

**Related ownership columns**, added post-v2 via `_ensure_column`:
- `transfers.started_by_kind` / `started_by_name` / `started_by_account_id` -
  who started a run, stamped at the single choke point every path funnels
  through (`Transfer.create`)
- `backup_run.requested_by_kind` / `requested_by_name` /
  `requested_by_account_id` - who asked the Backup Engine for a restore, an
  undo, a delete or any other run

Both are NULL on rows that predate attribution. Those read as "not recorded" in
the UI — unknown rather than nobody. Nothing was backfilled, because inventing
an owner for a past action is what an audit trail exists to prevent.

---

## Table: `sync_run`

**Purpose:** One pass through the sync pipeline: a batch of webhooks for one
folder, a press of Sync, an Explore plan, a restart, a restore, a simulation, or
something the auto-scanner found. Written as it changes, never reconstructed
afterwards, so a restart can see what was in flight. A request that names
nothing syncable is still recorded, as a `failed` run stopped at `identify`.

**Schema:**
```sql
CREATE TABLE sync_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT UNIQUE NOT NULL,
    kind TEXT NOT NULL,
    source TEXT,
    media_type TEXT,
    unit_key TEXT,
    mergeable INTEGER NOT NULL DEFAULT 1,
    title TEXT,
    season_number INTEGER,
    season_name TEXT,
    folder_name TEXT,
    source_path TEXT,
    dest_path TEXT,
    operation_type TEXT DEFAULT 'folder',
    state TEXT NOT NULL,
    current_stage TEXT,
    outcome TEXT,
    outcome_message TEXT,
    transfer_id TEXT,
    parent_run_id TEXT,
    parent_relation TEXT,
    requested_by_kind TEXT,
    requested_by_name TEXT,
    requested_by_account_id INTEGER,
    is_simulation INTEGER NOT NULL DEFAULT 0,
    ready_mode TEXT,
    next_check_at REAL,
    timer_due_at REAL,
    ready_deadline_at REAL,
    checks_made INTEGER NOT NULL DEFAULT 0,
    go_now INTEGER NOT NULL DEFAULT 0,
    force_safety INTEGER NOT NULL DEFAULT 0,
    options TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
)
```

**Column Descriptions:**
- `run_id` - `run_<12 hex>`, the handle the API, the alerts and the webhook and
  transfer rows use
- `kind` - what started it: `sonarr_webhook`, `radarr_webhook`,
  `auto_scanner`, `manual`, `explore`, `restart`, `restore`, `simulation`. What
  each kind does at each stage is `KINDS` in `services/sync_engine/stages.py`
- `source` - `sonarr` or `radarr` when a service is behind the request (a
  webhook, an auto-scanner find, Sync pressed on webhooks or on a Library tab
  title). NULL for a sync started from the media browser, Explore, a restore or
  a simulation; a restart keeps the value of the run it retries
- `media_type` - `tvshows`, `anime` or `movies`; a restore whose library cannot
  be named records `backup`
- `unit_key` - the destination folder in one comparable form (absolute,
  normalised, no trailing slash; `units.unit_key`). It identifies the work: a
  request for a folder joins the open batch with the same key, and the engine's
  per-folder lock is taken on it
- `mergeable` - 1 when later requests for the same folder may join this run; 0
  for Explore, restore and simulation runs, which always stand alone. Only
  mergeable runs are found as an open batch
- `title`, `season_number`, `season_name`, `folder_name` - what the run is
  about, as a person names it ("Example Show — Season 01")
- `source_path`, `dest_path` - the remote and local folders
- `operation_type` - handed to the transfer: `folder` by default, `file` for a
  single-file manual sync (which skips the safety check's dry run),
  `explore_<mode>` for Explore, `restore` for a restore
- `state` - where the run is. **Open**, so a new request for the folder joins
  it: `held` (automatic sync is off; waits for a person), `waiting` (in the
  ready check), `checking` (the safety dry run), `queued`. **Active**, so a new
  request goes to a follow-up batch instead: `transferring`, `paused`,
  `finishing`. **Finished**: `completed`, `failed`, `cancelled`, `refused` (the
  safety check stopped it for a person) and `interrupted` (a restart stopped it;
  an alert asks what to do)
- `current_stage` - one of `receive`, `identify`, `batch`, `ready`, `safety`,
  `queue`, `transfer`, `finish`, `tell`
- `outcome` - NULL while the run is live; then `completed`, `failed`,
  `cancelled`, `refused` or `interrupted`. Sync anyway clears it again
- `outcome_message` - the sentence behind the outcome, e.g. the transfer's last
  progress line or the dry run's reason. A failed run whose message starts with
  `Result unknown` (a restart lost how the copy ended) is reported by its own
  alert rather than as a failure
- `transfer_id` - the transfer the run became. Set when the run is handed to
  the queue; Explore, restores, simulations and restarts supply it up front
- `parent_run_id` / `parent_relation` - the run this one follows: `follow_up`
  (opened behind a copy of the same folder, or holding webhooks that joined that
  copy too late) or `retry` (a restart of that run's transfer)
- `requested_by_kind` / `requested_by_name` / `requested_by_account_id` - who
  asked, in the same vocabulary as the `activity` actor columns (`admin`,
  `automated` with a name such as `auto-scanner`, or `system`). Rewritten to the
  admin who presses Go now on a held batch, or Sync anyway. The engine does the
  run's later work as this actor, which is how the transfer it creates is
  attributed
- `is_simulation` - 1 for simulation runs, and for a restart of a simulated
  transfer, which takes it from the transfer row. The engine skips the safety
  check and Tell for any run carrying it, whatever its kind. The simulation
  cleanup deletes these runs with their stages and log lines
- `ready_mode` - how the ready check decides: NULL before its first look, `ask`
  (asking Sonarr) or `timer` (the fallback timer). `playback` (2.4.5) is a sync
  past the ready check that waits for someone to stop watching a file it
  replaces; `next_check_at` is then when Jellyfin is asked again
- `next_check_at` - epoch seconds when the ready check's next step is due. The
  engine's loop picks up `waiting` runs whose time has come
  (`SyncRunStore.due`); cleared when the ready check passes
- `timer_due_at` - epoch seconds when the fallback timer ends:
  `SERIES_ANIME_SYNC_WAIT_TIME` after the batch opened, plus the same again for
  every webhook that joins, never past 15 minutes after it opened. Kept on the
  row and re-read at every step, so an extension cannot be lost
- `ready_deadline_at` - epoch seconds 30 minutes after the batch opened: the
  longest the ready check waits on Sonarr. The engine also derives the opening
  time from it
- `checks_made` - how many times Sonarr has been asked
- `go_now` - 1 once an admin asks the batch to go now — Go now, Sync on one of
  its webhooks, or a restart joining it, while the run is `held` or `waiting`;
  the ready check passes on its next step. A `sonarr_webhook`, `radarr_webhook`
  or `auto_scanner` run with it set counts as started by a person: it is
  announced as a MANUAL SYNC, and a safety-check refusal of it is not announced
  on Discord
- `force_safety` - 1 when an admin chose to go ahead even if the dry run fails
  (a manual sync asked for it, or Sync anyway). Automatic syncs never set it
- `options` - JSON of kind-specific facts: the title's ids (`tvdb_id`,
  `tmdb_id`, `series_id`, `imdb_id`; the ready check asks Sonarr by `tvdb_id`),
  Explore's plan and transfer columns (`extra_fields`), `safety_summary`,
  `simulation_bwlimit`, the scanner's `finding` and `reasons`, a restore's
  `capture_id`, what the queue answered (`queue_state`), and when rsync last
  started (`transfer_started_at`)
- `created_at`, `updated_at` - ISO-8601 UTC
- `started_at` - when the copy first started; a resumed copy keeps the first time
- `finished_at` - when the run reached a finished state

**Indexes:**
- `idx_sync_run_state` on `state`
- `idx_sync_run_unit` on `(unit_key, state)` - the open or active batch for a folder
- `idx_sync_run_transfer` on `transfer_id` - from a transfer to its run
- `idx_sync_run_created` on `created_at DESC`
- `idx_sync_run_due` on `(state, next_check_at)` - ready checks that are due

**Model:** `SyncRunStore` in `models/sync_run.py`

Nothing prunes real runs: each sync adds one row here, nine to
`sync_run_stage` and up to 2,000 to `sync_run_event`. Only simulation runs are
ever deleted (`SyncRunStore.delete_simulation_runs`).

**Added in 2.3.0.**

---

## Table: `sync_run_stage`

**Purpose:** Where each of a run's nine stages got to, and a sentence saying
why — including, always, why a stage was skipped. The sentence is what the
interface shows under the stage.

**Schema:**
```sql
CREATE TABLE sync_run_stage (
    run_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    status TEXT NOT NULL,
    summary TEXT,
    detail TEXT,
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, stage)
)
```

**Column Descriptions:**
- `run_id`, `stage` - the key. All nine rows are inserted, `pending`, in the
  same transaction as the run
- `status` - `pending` (not reached), `running`, `waiting` (paused on purpose:
  a timer, Sonarr, the queue or a person), `passed`, `skipped`, `failed`, or
  `refused` (stopped on purpose, for a person to decide)
- `summary` - the one-line sentence. An update that brings no new sentence
  keeps the previous one
- `detail` - JSON, e.g. the dry run's counts and first 50 file names, Sonarr's
  answer, or the folders Identify settled on. Same keep-the-previous rule
- `started_at` - the first time the stage left `pending`; kept through later
  updates
- `finished_at` - set when the status becomes `passed`, `skipped`, `failed` or
  `refused`, NULL while `running` or `waiting`. Sync anyway puts Queue,
  Transfer, Finish and Tell back to `pending` and clears it

**Model:** `SyncRunStore` in `models/sync_run.py`. **Added in 2.3.0.**

---

## Table: `sync_run_event`

**Purpose:** The log, one line per row, each tagged with the stage it belongs
to. That tag is what lets a sync's page under Pipeline show each stage's own
output.

**Schema:**
```sql
CREATE TABLE sync_run_event (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    level TEXT NOT NULL DEFAULT 'info',
    message TEXT NOT NULL,
    data TEXT,
    created_at TEXT NOT NULL
)
```

**Column Descriptions:**
- `id` - also the read cursor: `GET /api/sync/runs/<run_id>/events?after=<id>`
  returns only newer lines
- `stage` - one of the nine stage ids
- `level` - `info` (the default), `success`, `warning` or `error`. A stage's
  own sentence is logged as `error` when the stage failed, `warning` when it
  refused and `success` when it passed, unless the engine names a level
- `message` - the line
- `data` - optional JSON
- `created_at` - ISO-8601 UTC

Capped at 2,000 lines per run (`MAX_EVENTS_PER_RUN`): writing one more deletes
the oldest, because the end of a run's story is the part a person opens it
for. Every new line is also broadcast as the `sync_run_event` socket event; see
[`realtime.md`](realtime.md).

**Indexes:**
- `idx_sync_event_run` on `(run_id, id)` - a run's lines, in order

**Model:** `SyncRunStore` in `models/sync_run.py`. **Added in 2.3.0.**

---

## Table: `alert`

**Purpose:** The Notifications page: everything that needs a person. Opened by
the sync engine, the auto-scanner and the scheduler; closed by an admin acting
on it, or by DragonCP itself for the two kinds that clear on their own.

**Schema:**
```sql
CREATE TABLE alert (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_id TEXT UNIQUE NOT NULL,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT,
    state TEXT NOT NULL DEFAULT 'open',
    dedupe_key TEXT,
    run_id TEXT,
    transfer_id TEXT,
    unit_key TEXT,
    link TEXT,
    actions TEXT NOT NULL DEFAULT '[]',
    data TEXT NOT NULL DEFAULT '{}',
    occurrences INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    resolved_at TEXT,
    resolved_action TEXT,
    resolved_by_kind TEXT,
    resolved_by_name TEXT,
    resolved_by_account_id INTEGER
)
```

**Column Descriptions:**
- `alert_id` - `alert_<12 hex>`
- `kind` - `restart_unfinished`, `transfer_unknown`, `stuck_download`,
  `ready_timeout`, `sync_refused`, `transfer_failed`, `scanner_gap`,
  `missed_sync`, `integration_down`, `job_failing`, `fast_route_failed`. Labels and wording are in
  `services/alert_service.py` (`KINDS` and one method per kind)
- `severity` - `warning`, or `failure` for a failed transfer. `info` is defined
  but no kind uses it
- `title`, `message` - what the Notifications page shows. A `transfer_failed`
  alert for a restore is titled "Restore failed: …", its message ends "Run it
  again from the Backups page.", and its `actions` are `["dismiss"]`
- `state` - `open`, then `done`, `wrong` (Mark as wrong) or `dismissed`
- `dedupe_key` - one open alert per subject, e.g. `restart:<unit_key>`,
  `failed:<transfer_id>`, `integration_down:sonarr`, `job:<job name>`. Raising
  an alert whose key already has an open one bumps that one instead of opening
  a second. For the three kinds that watch a condition — `scanner_gap`,
  `integration_down`, `job_failing` — a row with the same key that a person
  closed as `dismissed` or `wrong` within the last 24 hours (`resolved_at`)
  stops a new one opening at all (`AlertStore.closed_by_a_person_since`;
  2026-10-05)
- `run_id`, `transfer_id`, `unit_key` - what it is about. A bump replaces the
  message (and the data, when the new occurrence carries any) and can move
  `run_id` on to the newer run
- `link` - where the interface sends you: `/transfers?sync=<run_id>` (the sync
  panel on Transfers; `/pipeline/<run_id>` before 2026-10-06, still redirected)
  when the alert names a run, `/integrations/<service>` for an integration that stopped
  answering, otherwise NULL
- `actions` - JSON list of what may be done: `sync_now`, `retry`,
  `sync_anyway`, `run_now`, `mark_done`, `mark_wrong`, `dismiss`. Dismiss is
  accepted on every alert, listed or not
- `data` - JSON the actions need: the notification ids Sync now syncs, the
  folders of a scanner gap, the transfer to retry, the job to run, the dry-run
  counts
- `occurrences` - 1, plus one for every bump
- `resolved_at`, `resolved_action` - when and how it closed; `auto` when
  DragonCP closed it itself (Sonarr answered again, a failing job succeeded)
- `resolved_by_kind` / `resolved_by_name` / `resolved_by_account_id` - who
  closed it; the system actor for `auto`. An admin's action is also written to
  the activity trail as `alert.resolve`

**Indexes:**
- `idx_alert_state` on `(state, created_at DESC)` - the tab's listing
- `idx_alert_dedupe` on `(dedupe_key, state)` - the open alert for a subject

**Model:** `AlertStore` in `models/alert.py`; raised and acted on through
`AlertService` in `services/alert_service.py`. Nothing deletes an alert.

**Added in 2.3.0.**

---

## Table: `storage_reading`

**Purpose:** One row per disk per storage check (every 15 minutes), failed
ones included. The dashboard reads these and never asks a disk itself; they
also feed the change over 24 hours and the "full in about N days" forecast.
Rows older than 90 days are deleted by the check.

**Schema:**
```sql
CREATE TABLE storage_reading (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    disk_key TEXT NOT NULL,
    used_bytes INTEGER,
    total_bytes INTEGER,
    free_bytes INTEGER,
    source TEXT,
    ok INTEGER NOT NULL DEFAULT 1,
    error TEXT,
    at TEXT NOT NULL
)
```

**Column Descriptions:**
- `disk_key` - `local:1`..`local:3`, `local:backup` or `remote`
- `used_bytes`, `free_bytes` - the percentage shown is used / (used + free).
  For a local disk `free_bytes` is what a normal user can still write
- `total_bytes` - the filesystem's size, or the remote account's quota
- `source` - `local`, `disk_api` or `ssh` (`quota -w`)
- `ok` - 0 for a failed reading; the figures are then NULL and `error` holds
  the reason, with any web address removed
- `at` - ISO-8601 UTC

**Indexes:** `idx_storage_reading_disk` on `(disk_key, at DESC)`.

## Table: `storage_state`

**Purpose:** The storage monitor's memory across restarts, so a restart sends
no alert twice.

**Schema:**
```sql
CREATE TABLE storage_state (
    key TEXT PRIMARY KEY,
    data TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
```

**Column Descriptions:**
- `key` - a disk key, or `_monitor`
- `data` - JSON. Per disk: `band` (`ok`, `warning`, `critical`), `band_since`,
  `unreadable_since`, `unreadable_alerted`, `mount_point`, `device`. For
  `_monitor`: `last_reminder_slot` (`YYYY-MM-DD HH:MM`, local time),
  `api_down_since`, `api_answered_at`, `api_error`, `api_down_alerted`,
  `traffic` and `traffic_alerted_for`
- The key `remote_links` belongs to the Remote space page: `at` (when the
  remote library was last walked) and `folders` (per title folder and season:
  files, bytes, bytes a download still holds)
- Three keys belong to Leftover downloads (2.4.1, `models/downloads.py`).
  All three are rebuilt from the remote server and the clients; deleting them
  loses nothing but the wait for the next measurement:
  - `remote_measure`: `at`, and `z`, the last measurement of the remote
    library and download folders (every file's path, size, size on disk,
    link count, file id and change time), JSON compressed with zlib and
    base64-encoded
  - `downloads_summary`: `at`, `measured_at`, `removable` (`count`, `bytes`),
    `buckets` (the dashboard's split), `clients_connected`, `clients_live`.
    What the dashboard and the storage reminder read, so neither asks a client
  - `download_clients`: per client, since when it is not answering or has a
    problem and whether that was announced, so a restart announces nothing
    twice
  - `download_trackers`: `at` and `sites`, what Prowlarr last said of each
    tracker site (`name`, `privacy`), by domain. A second check on which
    torrents are private (2.4.4); an empty read never replaces it

---

## Table: `remote_cleanup_job`

**Purpose:** One row per delete run started from the Remote space page, so a
run can be followed live, read back later, and closed properly after a
restart. See `../features/storage/remote-space.md`.

**Schema:**
```sql
CREATE TABLE remote_cleanup_job (
    job_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    rehearsal INTEGER NOT NULL DEFAULT 0,
    actor_name TEXT,
    actor_account_id INTEGER,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    freed_bytes INTEGER NOT NULL DEFAULT 0,
    items TEXT NOT NULL,
    message TEXT,
    remote_percent REAL,
    kind TEXT NOT NULL DEFAULT 'library'
)
```

**Column Descriptions:**
- `kind` - `library` for a delete of seasons and films, `downloads` for a
  Leftover downloads removal (2.4.1; added by `_ensure_column`, so rows from
  2.4.0 read as `library`). One run at a time across both kinds
- `status` - `running`, `done`, or `interrupted` (a restart cut it short;
  nothing is resumed)
- `rehearsal` - 1 for a test-mode run, which changes nothing
- `actor_name`, `actor_account_id` - the admin who entered their password
- `freed_bytes` - what the deleted items freed; 0 for a rehearsal. An item
  deleted while the remote server could not be read adds nothing and carries
  `freed_known: false` in `items`
- `items` - JSON list, one per season or film: its key
  (`sonarr:<tvdb id>:<season>` or `radarr:<tmdb id>`), label, sizes, the
  advice at the time, `status` (`waiting`, `running`, `deleted`, `rehearsed`,
  `skipped`, `failed`), `step` and `message`. Since 2.4.1 an item may carry
  `downloads`, the downloads holding its files, each with its own `status`
  (`waiting`, `pending`, `removed`, `kept`, `failed`, `rehearsed`). In a
  `downloads` run each item is one download (`qbittorrent:<hash>`,
  `sabnzbd:<job id>` or `folder:<id>`)
- `message` - the run's one-line result
- `remote_percent` - how full the remote server was right after the run; null
  when nothing was deleted or the disk could not be read

---


## Table: `local_file_job`

**Purpose:** One row per run started from Explore's Local view (a rename,
move, copy, merge, new folder or delete on the media server), so a run can be
followed live, read back later, and closed properly after a restart. See
`../features/storage/file-manager.md`.

**Schema:**
```sql
CREATE TABLE local_file_job (
    job_id TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    status TEXT NOT NULL,
    rehearsal INTEGER NOT NULL DEFAULT 0,
    actor_name TEXT,
    actor_account_id INTEGER,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    title TEXT,
    steps TEXT NOT NULL,
    progress TEXT,
    message TEXT
)
```

**Column Descriptions:**
- `action` - `rename`, `move`, `copy`, `merge`, `mkdir` or `delete`
- `status` - `running`, `done`, or `interrupted` (a restart cut it short;
  nothing is resumed)
- `rehearsal` - 1 for a test-mode run, which changes nothing
- `actor_name`, `actor_account_id` - the admin who started it
- `created_at`, `finished_at` - UTC, zone-marked (`2026-12-06T07:29:00Z`)
- `title` - the run in one line, as the review headed it
- `steps` - JSON list, one entry per file or folder: where it was and where
  it went (each as library, path and readable text), files, bytes, `status`
  (`waiting`, `running`, `done`, `skipped`, `failed`) and `message`. Paths
  are inside a library, never absolute
- `progress` - JSON, bytes copied so far while files go to another disk;
  empty once the run is over
- `message` - the run's closing sentence

**Notes:**
- One run at a time. `LocalFilesStore.interrupt_running()` runs at start-up:
  a step left `running` becomes `failed` ("check it by hand"), a step left
  `waiting` becomes `skipped`.
- Rows are kept; nothing prunes them.

## Table: `download_privacy`

**Purpose:** Whether each torrent is from a private tracker, once qBittorrent
has been asked. A torrent's tracker type does not change, and on older
qBittorrent versions asking costs a call per torrent. A private torrent is
never removed; a torrent with no row here and no flag from the client is
treated as private. See `../features/storage/leftover-downloads.md`.

**Schema:**
```sql
CREATE TABLE download_privacy (
    hash TEXT PRIMARY KEY,
    private INTEGER NOT NULL,
    checked_at TEXT NOT NULL
)
```

**Column Descriptions:**
- `hash` - the torrent's hash, lower case
- `private` - 1 private, 0 public
- Rows for torrents the client no longer has are dropped by the downloads
  check, each time qBittorrent answers with its list
- The stored answer is for the list only. A removal asks qBittorrent again
  and does not fall back to this table

---

## Table: `scheduled_job`

**Purpose:** The scheduler's memory: one row per background job, saying when
it last ran, whether it worked and what it said, so the interface can show a
job's state after a restart and a job failing again and again is noticed.

**Schema:**
```sql
CREATE TABLE scheduled_job (
    name TEXT PRIMARY KEY,
    last_run_at TEXT,
    last_finished_at TEXT,
    last_ok INTEGER,
    last_result TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
)
```

**Column Descriptions:**
- `name` - the job. Two today: `sonarr_auto_scanner` and `radarr_auto_scanner`
- `last_run_at`, `last_finished_at` - ISO-8601 UTC
- `last_ok` - 1 or 0; NULL before the first run
- `last_result` - JSON: what the job returned (a `summary` sentence and, for
  the auto-scanner, its counts and every decision). The traceback the
  scheduler keeps in memory for a failure is left out
- `consecutive_failures` - reset by a success. At three
  (`FAILURES_BEFORE_ALERT`) a *Scheduler* alert opens; the next success closes it

Upserted after every run. Whether a job is running, and when it runs next, are
**not** stored: after a restart the next run is worked out from `last_run_at`
and the job's interval, and is never sooner than the job's first-run delay (60
seconds for the auto-scanners) after start-up.

**Model:** none; `SchedulerService` in `services/scheduler.py` reads and writes
it. **Added in 2.3.0.**

---

## Table: `media_title`

**Purpose:** One row per title (a show or a film): every title Sonarr or
Radarr lists, and every folder on the media server they do not. The one place
that records which local folder a title lives in, and the title's TMDB id.
Every other link between tables used to be a title string, and a folder name
cannot be turned back into the title it came from. The reasoning, with the
measurements behind it, is the docstring of `models/media_title.py`.

Called `media_item` until the file-history work (TASK-034 step 0), when it
held only what the services list and could not take a row without a service
id. A database from before is rebuilt into this table once at start-up,
keeping every row id, and `title_link`'s TMDB picks move onto their titles.

**Schema:**
```sql
CREATE TABLE media_title (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    external_id TEXT,
    media_type TEXT,
    service_item_id INTEGER,
    service_item_id_seen_at DATETIME,
    title TEXT,
    year INTEGER,
    title_slug TEXT,
    imdb_id TEXT,
    local_folder TEXT,
    present_in_service INTEGER DEFAULT 1,
    last_seen_in_service_at DATETIME,
    tmdb_kind TEXT,
    tmdb_id INTEGER,
    tmdb_name TEXT,
    tmdb_year INTEGER,
    tmdb_matched_by TEXT,
    tmdb_matched_at DATETIME,
    tmdb_picked_by TEXT,
    tmdb_searched_at DATETIME,
    tmdb_poster TEXT,
    first_seen_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    presence TEXT GENERATED ALWAYS AS (
        CASE WHEN local_folder IS NOT NULL THEN 'local'
             WHEN source = 'local' THEN 'gone' ELSE 'arr_only' END) VIRTUAL,
    tmdb_clash_kind TEXT,
    tmdb_clash_id INTEGER
)
```

**Column Descriptions:**
- `source` - `sonarr`, `radarr`, or `local` for a folder no service lists
  (added by the Media index scan)
- `external_id` - the service's durable id (`tvdbId` / `tmdbId`), stored as
  text; NULL for a local-only title
- `media_type` - `movies`, `tvshows` or `anime`: which library folder holds
  it. Radarr titles are always `movies`; a Sonarr title's is learned from
  where its folder is
- `service_item_id`, `service_item_id_seen_at` - the service's own row id
  (`seriesId` / `movieId`) and when it was last confirmed. A cache, never
  joined on: a title removed and re-added comes back with a new one, so it is
  re-resolved from `external_id` when the service answers 404
  (`forget_service_item_id`)
- `title`, `year`, `title_slug`, `imdb_id` - as the service or a webhook last
  reported them; for a local-only title, the folder name without its year
- `local_folder` - the folder this title lives in here. Learned, never guessed:
  from what a transfer actually used (`MediaIndex.note_transfer`), from
  matching the service's titles against the folders on disk, or from the
  folder scan. Cleared when the folder is gone (a local-only row with nothing
  attached is deleted instead)
- `present_in_service`, `last_seen_in_service_at` - 0 once a full read of the
  service no longer lists the title (`mark_absent_from_service`); the row is
  kept, because files synced from it may still be on the disk. Always 0 for a
  local-only title
- `tmdb_kind`, `tmdb_id` - the TMDB entry (`movie` or `tv`; anime is `tv`). A
  film and a show can share a number, so both together are unique
- `tmdb_name`, `tmdb_year` - TMDB's name and year, when it was asked
- `tmdb_matched_by` - how the id is known: `radarr` (its own id), `sonarr`
  (its catalogue, its webhooks, or TMDB's lookup by TVDB id), `auto` (a TMDB
  search found exactly one result with the same name and year) or `admin` (a
  person picked it). Something weaker never replaces something stronger.
  `admin` with no id: a person said the title is not on TMDB
- `tmdb_matched_at`, `tmdb_picked_by` - when, and which admin for a pick
- `tmdb_searched_at` - when a search last found no single clear match; the
  scan does not search it again until "search again" clears it
- `tmdb_poster` - the TMDB entry's poster path (`/abc123.jpg`), saved with the
  match from the answer that gave it. NULL: not looked up yet (the scan's
  poster pass reads it); `''`: TMDB has none. A new TMDB id resets it, and
  clearing the id clears it. A path rather than an address, so each screen
  asks TMDB's image host for the width it needs
- `presence` - where the title is, worked out by SQLite from `local_folder`
  and `source` on every read, so it cannot drift: `local` (a folder on the
  media server), `arr_only` (only in Sonarr's or Radarr's list: wanted, still
  downloading, or not synced yet) or `gone` (a local-only title whose folder
  was deleted, kept for its file history). The Media index lists, counts and
  fetches posters for `local` titles only. `arr_only` rows stay because the
  Library tab lists them as not here yet, a new download's webhook writes the
  row (with Sonarr's id for the sync's "still downloading?" check) before any
  file arrives, and a sync started by hand reaches Seerr's arrivals through
  it. Added with `ALTER TABLE … ADD COLUMN … VIRTUAL` on an existing database
- `tmdb_clash_kind`, `tmdb_clash_id` - the TMDB entry this title is but another
  title holds: set when a match is refused for that reason, or when a
  stronger match (a pick) takes the entry away from this title; cleared when
  the title gets a TMDB id or the id is cleared. While both titles have a
  folder here and this one has no id, they read as one show in two folders
  (`SPLIT_LOSER` / `SPLIT_HOLDER` in models/media_title.py): the Media index
  names them instead of calling this one "not looked up"

**Uniqueness:** `idx_media_title_identity` on `(source, external_id)` where
there is an id; `idx_media_title_disk` on `(media_type, local_folder)` where
both are known; `idx_media_title_tmdb` on `(tmdb_kind, tmdb_id)` where there
is an id. If old rows already repeat a value, that index waits (a warning at
start-up) and the store still refuses new duplicates.

**Merging:** when Sonarr or Radarr starts listing a local-only title (same
TMDB id, or the folder it names), the local row is taken over or merged into
the service row, and everything pointing at it (`transfers`,
`backup_capture`, `media_title_season`) moves with it.

**Written by:** `services/media_index.py` — from every Sonarr and Radarr
webhook (`TransferCoordinator.index_notification`) and from each read of a
service's library (the Library tabs, the auto-scanner, the Media index scan);
`services/media_titles.py` — the Media index scan (folders, TMDB) and a
person's pick; `models/title_store.py` — the renames screen's TMDB link.

**Model:** `MediaTitleStore` in `models/media_title.py`.

---

## Table: `media_title_season`

**Purpose:** How much of each season the service holds, with the time that was
true, so a reader can see how old the answer is.

**Schema:**
```sql
CREATE TABLE media_title_season (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_title_id INTEGER NOT NULL,
    season_number INTEGER NOT NULL,
    episodes_total INTEGER,
    episodes_with_file INTEGER,
    episodes_monitored INTEGER,
    refreshed_at DATETIME,
    last_synced_transfer_id TEXT,
    last_synced_at DATETIME,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(media_title_id, season_number)
)
```

**Not written today.** The only writer, `MediaIndex.refresh_season_counts`,
has no caller, so the table stays empty. The Library tabs take their season
counts from the service's live answer instead. (`media_item_season` before
the rename.)

---

## Links to the title table

- `transfers.media_title_id` - the title a transfer copied. Set by the sync
  engine since 2026-10-05 when the sync carries the title's TVDB or TMDB id
  (`SyncEngine._link_title` → `MediaIndex.note_transfer`): webhook and
  auto-scanner syncs, and manual syncs that name a title. Transfers from
  before, and syncs started from a bare path, are not linked. The Library
  tabs read it for "last synced". (`media_item_id` before the rename.)
- `backup_capture.media_title_id` - the title a kept version belongs to. Set by
  the Backup Engine when the version is filed (2.4.6).
- `backup_run.media_title_id` - the title a Backup Engine run is about.

All are plain nullable integers rather than declared foreign keys, like every
other relationship in this database.

**Indexes:** `idx_media_title_folder` on `media_title(local_folder)`,
`idx_media_title_service` on `media_title(source, service_item_id)`,
`idx_media_title_type` on `media_title(media_type)`,
`idx_media_title_season_title` on `media_title_season(media_title_id)`,
`idx_transfers_media_title` on `transfers(media_title_id)`,
`idx_backup_capture_media_title` on `backup_capture(media_title_id)`, plus
the three unique ones above.

---

## Table: `sweep_finding`

**Purpose:** One row per gap a service has that this disk does not, keyed by
what it is about rather than when it was seen, so the same gap seen again
updates a row instead of adding one. Created for the library sweep that 2.3.0
replaced; the auto-scanner reuses it as its memory of **how many times it has
tried to close each gap**.

**Schema:**
```sql
CREATE TABLE sweep_finding (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    season_number INTEGER,
    title TEXT,
    finding TEXT,
    detail TEXT,
    first_seen_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    last_seen_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    notified_at DATETIME,
    sync_started_at DATETIME,
    sync_attempts INTEGER DEFAULT 0,
    last_transfer_id TEXT,
    resolved_at DATETIME,
    UNIQUE(source, external_id, season_number)
)
```

**Column Descriptions** (as the auto-scanner uses them):
- `source` - `sonarr` or `radarr`
- `external_id`, `season_number` - the title's id at the service and the
  season; `season_number` is NULL for a movie and is matched with `IS`
- `title`, `detail` - the title and the scanner's reasons, refreshed every time
  the gap is seen
- `finding` - `scanner` on rows the scanner created; rows left by the sweep
  keep the sweep's own value
- `first_seen_at`, `last_seen_at` - when the gap was first and last seen
- `sync_attempts` - syncs the scanner has started for this gap. At two
  (`MAX_ATTEMPTS`) it stops starting them and opens an *Auto-scanner* alert
  instead
- `sync_started_at` - when the scanner last started one
- `last_transfer_id` - despite the name, the scanner stores the **sync run id**
  (`run_…`) it started here, not a transfer id
- `resolved_at` - set when a scan of that service no longer finds the gap.
  Seeing it again clears it and resets `sync_attempts` to 0
- `notified_at` - the sweep's reminder stamp; the scanner never writes it

**Indexes:**
- `idx_sweep_finding_open` on `(source, resolved_at)` - the open gaps for a service

**Model:** none; `services/auto_scanner.py` (`_remember`, `_stamp`,
`_resolve_absent`) reads and writes it directly.

---

## Table: `title_check`

**Purpose:** What the last title check found for one series folder: how many of
its episodes still named TBA have a real title waiting, and the proposed new
name for each, so Explore can show them without asking Sonarr on every view.

**Schema:**
```sql
CREATE TABLE title_check (
    media_type TEXT NOT NULL,
    folder TEXT NOT NULL,
    state TEXT NOT NULL,
    placeholders INTEGER DEFAULT 0,
    ready INTEGER DEFAULT 0,
    waiting INTEGER DEFAULT 0,
    skipped INTEGER DEFAULT 0,
    sonarr_series_id INTEGER,
    message TEXT,
    detail TEXT,
    notified_ready INTEGER DEFAULT 0,
    checked_at DATETIME,
    PRIMARY KEY (media_type, folder)
)
```

**Column Descriptions:**
- `media_type`, `folder` - the library (`tvshows` or `anime`) and the series
  folder on this disk
- `state` - `ready` (some can be renamed), `waiting` (no title anywhere yet),
  `not_in_sonarr` (Sonarr does not have the series and it is not linked to
  TMDB) or `unknown` (Sonarr is off or did not answer)
- `placeholders` - files still named TBA when it was checked
- `ready`, `waiting`, `skipped` - files that can be renamed, that have no title
  yet, and that cannot be renamed safely (a name already taken, a double
  episode)
- `sonarr_series_id` - Sonarr's id for the series, when it has one
- `message` - one line on how Sonarr stands for the series
- `detail` - JSON: `items` (per file: `code`, `season_folder`, `old_name`,
  `new_name`, `state`, `reason`, `source`, `retitle`), `seasons` (counts per
  season folder), `sonarr` and `tmdb` summaries
- `notified_ready` - how many ready files the scheduled check has already
  announced, so the same titles do not alert twice
- `checked_at` - when it was checked

Rows are replaced on every check of the folder and removed once the folder has
nothing left to rename.

**Model:** `TitleStore` in `models/title_store.py`

---

## Table: `title_link` (removed)

Held which TMDB show a series folder is, picked in Explore or matched from
Sonarr's ids. That is now the title's own TMDB id in `media_title`
(`tmdb_matched_by` = `admin` for a pick). Rows are moved there and the table
is dropped once at start-up.

---

## Table: `episode_title`

**Purpose:** Episodes renamed to a title from TMDB. The title check uses it to
offer Sonarr's own title once Sonarr has one, and never offers one TMDB title
over another.

**Schema:**
```sql
CREATE TABLE episode_title (
    media_type TEXT NOT NULL,
    folder TEXT NOT NULL,
    season INTEGER NOT NULL,
    episode INTEGER NOT NULL,
    title TEXT,
    source TEXT NOT NULL,
    file_name TEXT,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (media_type, folder, season, episode)
)
```

**Column Descriptions:**
- `media_type`, `folder`, `season`, `episode` - the episode
- `title`, `source` - the title it was given and where from (`tmdb`)
- `file_name` - the name it was given; a file renamed since by anything else no
  longer matches and is treated as an ordinary file

A row goes when the episode is renamed to Sonarr's title, or when Undo puts the
TBA name back.

**Model:** `TitleStore` in `models/title_store.py`

---

## Table: `jellyfin_play`

**Purpose:** Every Jellyfin play, the history Jellyfin does not keep: who
watched what, on which device, for how long, and — for a converted stream —
why Jellyfin converted it. Written from Jellyfin's live session list while
**Record plays** is on.

**Schema:**
```sql
CREATE TABLE jellyfin_play (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL DEFAULT 'live',
    session_id TEXT,
    user_id TEXT,
    user_name TEXT,
    client TEXT,
    app_version TEXT,
    device_id TEXT,
    device_name TEXT,
    address TEXT,
    network TEXT,
    item_id TEXT,
    item_type TEXT,
    title TEXT,
    series_name TEXT,
    series_id TEXT,
    season INTEGER,
    episode INTEGER,
    year INTEGER,
    runtime_seconds INTEGER,
    path TEXT,
    provider_ids TEXT,
    started_at TEXT NOT NULL,
    last_seen_at TEXT,
    ended_at TEXT,
    watched_seconds INTEGER DEFAULT 0,
    max_position_seconds INTEGER DEFAULT 0,
    paused INTEGER DEFAULT 0,
    play_method TEXT,
    video_transcoded INTEGER DEFAULT 0,
    audio_transcoded INTEGER DEFAULT 0,
    transcode_reasons TEXT,
    transcode TEXT,
    source_media TEXT,
    activity_log_id INTEGER UNIQUE
)
```

**Column Descriptions:**
- `source` - `live`: watched by DragonCP. Reserved for plays imported from
  Jellyfin's activity log, which carry no play method or reasons
- `session_id`, `item_id` - Jellyfin's ids; one play is one (session, item)
- `user_*`, `client`, `app_version`, `device_*` - who, with which app, on what
- `address`, `network` - where from; `network` is `local` (home network or
  tailnet), `remote`, or empty
- `item_type` … `provider_ids` - what was played, as Jellyfin names it;
  `path` is Jellyfin's own path, inside its container; `provider_ids` JSON
- `started_at`, `last_seen_at`, `ended_at` - UTC ISO. `ended_at` is NULL while
  the play is open and is set to its last sighting once it has been gone 45 s
- `watched_seconds` - time it was playing between sightings, at most 30 s per
  gap, so paused time and time DragonCP was not looking are not counted
- `max_position_seconds` - how far into the item it got
- `play_method` - the heaviest seen: `Transcode` > `DirectStream` > `DirectPlay`
- `video_transcoded`, `audio_transcoded` - whether the picture or the sound
  was converted at any point
- `transcode_reasons` - JSON list of every reason Jellyfin gave during the play
- `transcode`, `source_media` - JSON: the latest conversion details, and the
  file's playing tracks
- `activity_log_id` - unused until the activity-log import exists

**Model:** `PlayRecorder` in `services/jellyfin/recorder.py`

---

## Table: `seerr_title`

**Purpose:** The name, year, poster and season episode counts of each title
Seerr has a request or issue for. Seerr's request and issue rows carry only
the title's TMDB id, and the name is a second question per title (Seerr's
`/movie/{id}` or `/tv/{id}`, answered from TMDB). Kept here so a title is
asked about once every three days rather than on every page load, and a
restart starts warm.

```sql
CREATE TABLE seerr_title (
    media_type TEXT NOT NULL,
    tmdb_id INTEGER NOT NULL,
    title TEXT,
    year INTEGER,
    poster_path TEXT,
    seasons TEXT,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (media_type, tmdb_id)
)
```

**Columns:**
- `media_type` - `movie` or `tv`, as Seerr says
- `tmdb_id` - the title's TMDB id
- `title`, `year` - as TMDB names it, through Seerr
- `poster_path` - TMDB's path; the page loads it from `image.tmdb.org`
- `seasons` - JSON list of `[season number, episode count]` (series only)
- `fetched_at` - UTC ISO; older than three days is asked again

**Model:** `TitleCache` in `services/seerr/titles.py`

---

## Media edit tables in full

### Table: `media_edit_job`

**Purpose:** One press of Apply or Undo in Explore's Edit tracks: which
title, what was asked, by whom, and how it went. Undo is offered from here
after a reload.

```sql
CREATE TABLE media_edit_job (
    id TEXT PRIMARY KEY,
    library TEXT NOT NULL,
    folder TEXT NOT NULL,
    kind TEXT NOT NULL,
    undo_of TEXT,
    recipe TEXT,
    actor TEXT,
    dry_run INTEGER DEFAULT 0,
    status TEXT NOT NULL,
    total INTEGER DEFAULT 0,
    done INTEGER DEFAULT 0,
    failed INTEGER DEFAULT 0,
    skipped INTEGER DEFAULT 0,
    summary TEXT,
    started_at DATETIME,
    finished_at DATETIME,
    undone_by TEXT
)
```

**Columns:**
- `id` - 12 hex characters
- `library` - `movies`, `tvshows` or `anime`; `folder` - the series or movie folder
- `kind` - `apply` or `undo`; `undo_of` - the job an undo puts back
- `recipe` - the choices as JSON (apply only)
- `actor` - who pressed it, as the activity log names them
- `dry_run` - 1 for a test-mode rehearsal (nothing was written)
- `status` - `running`, `done`, `partial` or `failed`; `done`, `failed`, `skipped` - file counts
- `undone_by` - the undo job, once one has run

**Index:** `idx_media_edit_job_folder (library, folder, started_at DESC)`

### Table: `media_edit`

**Purpose:** One file an edit changed (or an undo put back). Holds the names
before and after for Undo, and the size and time the edit left, so Explore can
tell the file is still exactly that and compare it at its size before.

```sql
CREATE TABLE media_edit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    library TEXT NOT NULL,
    path TEXT NOT NULL,
    action TEXT NOT NULL,
    status TEXT NOT NULL,
    message TEXT,
    before TEXT,
    after TEXT,
    size_before INTEGER,
    mtime_before INTEGER,
    size_after INTEGER,
    mtime_after INTEGER,
    origin_size INTEGER,
    capture_id TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
```

**Columns:**
- `path` - relative to the library folder
- `action` - `propedit` (names in place), `remux` (rewritten), `revert` /
  `restore` (an undo of each)
- `status` - `done`, or `undone` once an undo put it back
- `before`, `after` - JSON: the file title and each track's key, UID, id,
  type, language and name; `after` also lists the removed tracks
- `size_after`, `mtime_after` - what the edit left; the row only counts while
  the file still has both
- `origin_size` - the size before the first of a run of edits: what Explore
  compares with the remote copy
- `capture_id` - the Backups copy of the original (rewrites only)

**Indexes:** `idx_media_edit_path (library, path, id DESC)`,
`idx_media_edit_job_id (job_id)`

### Table: `media_name_word`

**Purpose:** Words the operator strips from track names (release groups,
credits). Pre-ticked the next time Edit tracks finds them.

```sql
CREATE TABLE media_name_word (
    word TEXT PRIMARY KEY COLLATE NOCASE,
    added_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
```

**Model:** `TrackEditService` in `services/media_tools/track_edits.py`

`media_edit.media_file_id` (added 2026-11-27) - the file's row in the master
media table, set when the edit is recorded there.

---

## Master media table in full

Every video file on the media server, and what DragonCP did to it
(TASK-034). The reasons behind the shape are in the docstring of
`models/media_file.py`; the recording rules are in
`services/media_files/service.py`.

### Table: `media_file`

**Purpose:** One row per video file under the Movies, TV and Anime folders.
The row's `id` is the file's identity and never changes: a rename, an upgrade
to a new file for the same episode, an edit and a restore all update the
same row, so one episode keeps one history. A removed file keeps its row
(`state = removed`); a file that later appears at that path takes it back.

```sql
CREATE TABLE media_file (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_type TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    media_title_id INTEGER,
    slot_key TEXT,
    season INTEGER,
    episode INTEGER,
    episode_last INTEGER,
    absolute_episode INTEGER,
    size INTEGER NOT NULL,
    mtime INTEGER NOT NULL,
    inode INTEGER,
    device INTEGER,
    quick_hash TEXT,
    full_hash TEXT,
    full_hash_at DATETIME,
    segment_uid TEXT,
    arrived_at DATETIME,
    arrived_via TEXT,
    remote_size INTEGER,
    remote_mtime INTEGER,
    service_file_id INTEGER,
    quality TEXT,
    last_synced_at DATETIME,
    last_transfer_id TEXT,
    state TEXT NOT NULL DEFAULT 'arrived',
    last_recipe TEXT,
    placeholder INTEGER NOT NULL DEFAULT 0,
    first_seen_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    last_checked_at DATETIME,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (media_type, rel_path)
)
```

**Columns:**
- `media_type` - `movies`, `tvshows` or `anime`; `rel_path` - inside that
  library's folder, e.g. `Example Show (2020)/Season 01/Example Show - S01E01.mkv`
- `media_title_id` - the title (`media_title.id`) whose folder holds it. A
  folder no title holds yet gets a local-only title on the spot. Moves with
  the title when two title rows are merged.
- `slot_key` - the key Backups uses for the same episode or film
  (`shows|example_show|S01E01`, `movies|example_film_2024|Y2024`), so every
  old copy in Backups is one lookup; `season`, `episode`, `episode_last`
  (a double episode's or a range's last; rows written before 2.4.6 with a
  number-first title read as a second episode are put right at start-up,
  and the links kept versions made to such a row are cleared to be made again),
  `absolute_episode` (anime, when the name has one)
- `size`, `mtime` (whole seconds), `inode`, `device` - one `stat`
- `quick_hash` - SHA-256 of the size and the first and last 1 MiB (the whole
  file under 2 MiB). Changes with every edit, by design.
- `full_hash`, `full_hash_at` - SHA-256 of the whole file. Not filled yet (a
  background job comes later); cleared whenever the file changes.
- `segment_uid` - the MKV segment UID, read from the same first 1 MiB
- `arrived_at`, `arrived_via` (`sync`, `explore`, `index`, `restore`, `check`
  for a new file recorded from Check files),
  `remote_size`, `remote_mtime` - this version's arrival; the remote copy as
  it arrived
- `service_file_id`, `quality` - Sonarr's/Radarr's file id and quality, when known
- `last_synced_at`, `last_transfer_id` - the last sync that copied or
  confirmed the file
- `state` - `arrived`, `edited` (Edit tracks changed it) or `removed`
- `last_recipe` - JSON: the last Edit tracks recipe, for Re-apply
- `placeholder` - `1` while the file's name still has `TBA` where its episode
  title goes (2.4.0). It is read from the name in the same write that sets
  `rel_path`, so a rename that gives the file its title clears it, and it
  cannot disagree with the name. Rows from before are marked at start-up.
  What the new name would be is not stored here: that depends on Sonarr, and
  lives in `title_check`. Read by Explore's TBA tags, the title check's
  search for series, Remote space's list and Media index's **Named TBA**
  filter. A file renamed outside DragonCP keeps its old value until Check
  files records the move.
- `last_checked_at` - the last index run that saw it

**Indexes:** `idx_media_file_title (media_title_id, season, episode)`,
`idx_media_file_slot (slot_key)`, `idx_media_file_inode (device, inode)`,
`idx_media_file_quick (quick_hash)`, `idx_media_file_full (full_hash)`,
`idx_media_file_state (state)`,
`idx_media_file_placeholder (media_type) WHERE placeholder = 1`

### Table: `media_file_event`

**Purpose:** One row per change to one file, written in the same transaction
as the change to its `media_file` row, so the two never disagree. Filling a
checksum or metadata is not a change and writes no row.

```sql
CREATE TABLE media_file_event (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_file_id INTEGER NOT NULL,
    at DATETIME DEFAULT CURRENT_TIMESTAMP,
    kind TEXT NOT NULL,
    actor_kind TEXT NOT NULL,
    actor_name TEXT NOT NULL,
    actor_account_id INTEGER,
    summary TEXT NOT NULL,
    path_before TEXT,
    path_after TEXT,
    size_before INTEGER,
    size_after INTEGER,
    hash_before TEXT,
    hash_after TEXT,
    transfer_id TEXT,
    webhook_source TEXT,
    webhook_id INTEGER,
    backup_capture_id TEXT,
    edit_job_id TEXT,
    detail TEXT
)
```

**Columns:**
- `kind` - `indexed` (found by the first fill), `arrived`, `replaced` (a new
  copy with the same name), `upgraded` (a new file for the same episode,
  under a new name), `edited`, `undone`, `renamed`, `removed`, `restored`,
  `fixed` (a Check files finding an admin had recorded: `detail.finding` is
  `moved`, `new`, `missing` or `changed`; `missing` leaves the row removed,
  with `_after` empty as for a removal)
- `actor_kind`, `actor_name`, `actor_account_id` - as on the activity trail:
  the person, or the automation that started the sync (`webhook-series`, ...)
- `summary` - the one line a history shows
- `path_before` / `path_after`, `size_before` / `size_after`, `hash_before` /
  `hash_after` - the file before and after (quick hash); `_after` is empty for
  a removal
- `transfer_id` (the sync or Explore run), `webhook_source` (`rename` for a
  rename), `backup_capture_id` (the Backups copy of what was there before, or
  the version restored), `edit_job_id` (`media_edit_job.id`)
- `detail` - JSON. `before` holds the old file's other facts (state, quality,
  segment UID, last recipe, ...); `edit_replaced` is true when a sync
  replaced an edited file; `undo_of`, `rename` (the rename's
  `notification_id`), `displaced_to` (a restore's new Backups copy) and
  `merged_row` (a row folded into this one) when they apply.

**Indexes:** `idx_media_file_event_file (media_file_id, id DESC)`,
`idx_media_file_event_transfer (transfer_id)`,
`idx_media_file_event_backup (backup_capture_id)`,
`idx_media_file_event_edit (edit_job_id)`

### Table: `media_file_metadata`

**Purpose:** What an MKV tool read from a file, kept so Explore's What's
inside doesn't read it again. Saved when What's inside reads a file the
table knows; a row whose `for_size`/`for_mtime` no longer match the file is
stale and is read again. Deleted when the file changes.

```sql
CREATE TABLE media_file_metadata (
    media_file_id INTEGER NOT NULL,
    tool TEXT NOT NULL,
    tool_version TEXT,
    read_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    for_size INTEGER NOT NULL,
    for_mtime INTEGER NOT NULL,
    summary TEXT,
    raw TEXT,
    PRIMARY KEY (media_file_id, tool)
)
```

- `tool` - `mkvmerge`, `ffprobe` or `mediainfo`; `summary` - the parsed read
  (tracks, languages, bitrate) as JSON; `raw` - the tool's full output, only
  when it was asked for

The last index run (and which libraries had their first fill) is kept in
`scheduled_job` under the name `media_file_index`.

**Model:** `MediaFileStore` in `models/media_file.py`; written through
`MediaFilesService` in `services/media_files/service.py`.

---

## Database Indexes Summary

### Performance Indexes
All indexes are created with `CREATE INDEX IF NOT EXISTS` to allow safe re-execution.

**Transfer Indexes:**
- `idx_transfer_id` on `transfers(transfer_id)` - Primary lookup index
- `idx_status` on `transfers(status)` - Status filtering
- `idx_created_at` on `transfers(created_at)` - Time-based queries
- `idx_dest_status` on `transfers(dest_path, status)` - Duplicate detection
- `idx_transfers_sync_run` on `transfers(sync_run_id)` - Sync run linking

**Radarr Webhook Indexes:**
- `idx_radarr_webhook_notification_id` on `radarr_webhook(notification_id)` - Primary lookup
- `idx_radarr_webhook_status` on `radarr_webhook(status)` - Status filtering
- `idx_radarr_webhook_created_at` on `radarr_webhook(created_at)` - Time-based queries
- `idx_radarr_webhook_transfer_id` on `radarr_webhook(transfer_id)` - Transfer linking
- `idx_radarr_webhook_sync_run` on `radarr_webhook(sync_run_id)` - Sync run linking

**Sonarr Webhook Indexes:**
- `idx_sonarr_webhook_notification_id` on `sonarr_webhook(notification_id)` - Primary lookup
- `idx_sonarr_webhook_status` on `sonarr_webhook(status)` - Status filtering
- `idx_sonarr_webhook_transfer_id` on `sonarr_webhook(transfer_id)` - Transfer linking
- `idx_sonarr_webhook_sync_run` on `sonarr_webhook(sync_run_id)` - Sync run linking

**Sync Engine Indexes:**
- `idx_sync_run_state` on `sync_run(state)` - Listing by state
- `idx_sync_run_unit` on `sync_run(unit_key, state)` - The open or active batch for a folder
- `idx_sync_run_transfer` on `sync_run(transfer_id)` - From a transfer to its run
- `idx_sync_run_created` on `sync_run(created_at DESC)` - Newest first
- `idx_sync_run_due` on `sync_run(state, next_check_at)` - Ready checks that are due
- `idx_sync_event_run` on `sync_run_event(run_id, id)` - A run's log lines, in order

**Alert Indexes:**
- `idx_alert_state` on `alert(state, created_at DESC)` - The Notifications listing
- `idx_alert_dedupe` on `alert(dedupe_key, state)` - The open alert for a subject

**Auto-scanner Indexes:**
- `idx_sweep_finding_open` on `sweep_finding(source, resolved_at)` - Open gaps per service

**Rename Webhook Indexes:**
- `idx_rename_webhook_notification_id` on `rename_webhook(notification_id)` - Primary lookup
- `idx_rename_webhook_status` on `rename_webhook(status)` - Status filtering
- `idx_rename_webhook_created_at` on `rename_webhook(created_at)` - Time-based queries

**Connector Indexes:**
- `idx_connector_target_owner` on `connector_target(connector_id)` - Destination lookup
- `idx_connector_delivery_recent` on `connector_delivery(connector_id, id DESC)` - Recent-first history

**Jellyfin Indexes:**
- `idx_jellyfin_play_started` on `jellyfin_play(started_at DESC)` - Newest first
- `idx_jellyfin_play_open` on `jellyfin_play(ended_at)` where `ended_at IS NULL` - Open plays
- `idx_jellyfin_play_item` on `jellyfin_play(item_id)` - Plays of one item


## Related Documentation

- **Database Manager:** `models/database.py`
- **Transfer Model:** `models/transfer.py`
- **Backup Model:** `models/backup_capture.py`
- **Webhook Models:** `models/webhook.py`
- **Settings Model:** `models/settings.py`
- **Sync Run Store:** `models/sync_run.py`
- **Alert Store:** `models/alert.py`
- **Scheduler:** `services/scheduler.py` (owns `scheduled_job`)
- **Sync engine, auto-scanner, scheduler and alerts:** `../features/sync-engine/README.md`
