# Configuration

Last updated: 2026-10-05
Primary files: `settings_registry.py`, `services/settings_service.py`, `config.py`, `app.py`, `auth.py`, `webhook_auth.py`, `logging_setup.py`, `websocket.py`, `ssh.py`, `models/settings.py`, `deploy/gunicorn.conf.py`, `services/sync_engine/engine.py`, `services/connectors/adapters/_arr.py`

Every setting DragonCP reads, where it comes from, and what an operator sees
when it is wrong. This page is derived from the code, not from the sample env
file — the code reads considerably more than the sample ships.

## Where a setting lives

Two stores, and only two. `settings_registry.py` is the list.

| | **Environment file** (`dragoncp_env.env`) | **Application settings** (`app_settings` table) |
|---|---|---|
| Holds | What an installation is built with | What an operator changes while running it |
| Changing it | Edit on the server, restart | Settings page, effective immediately |
| At runtime | **Read-only.** The UI shows these and refuses to write them | Editable |
| Visible to background threads | Yes | Yes |

**Environment file:** the remote host and SSH key, the six media directories,
`BACKUP_PATH`, the disk-reporting paths and API, `TEST_MODE`, and every
credential, secret and security control.

The seven path settings are there for a specific reason: `get_all_allowed_paths()`
returns exactly those, and every path-traversal check validates against them.
They are the only boundary stopping a crafted webhook writing outside the media
directories, and it should not be possible to widen it from a browser. Secrets
are there for a related reason — the database is not an encrypted store, and a
key editable from a web form is editable by anyone who reaches that form, using
a session minted by the very key they would be changing.

**Application settings:** the three auto-sync toggles, the fallback wait for
series and anime batches, the three backup-retention settings, the realtime
idle timeout, and the three fast-transfer settings.

Settings that belong to one link to an outside service — Discord's
destinations, Sonarr's and Radarr's address, key and auto-scanner schedule —
are neither of these. They are connector configuration, stored in the
`connector` tables and edited on the Integrations page; the ones this page
covers are in [Sonarr and Radarr connector settings](#sonarr-and-radarr-connector-settings).

### The store that used to exist

A third store — a per-browser Flask session — was removed. `config.get()` only
consulted it when an HTTP request was in flight, so every background thread (the
transfer monitor, the auto-sync scheduler, the backup sorter) fell through to
the env file regardless. Sixteen settings appeared editable in the Settings page
and were ignored by the machinery that used them.

`DragonCPConfig.save_config` went with it — it rewrote the whole env file from
a dict, dropping every comment, and nothing called it.

`POST /api/config/reset`, `GET /api/config/env-only` and the old flat key -> value
map in `GET /api/config` were kept for the retired page and removed in 2.4.3.

### Moving a setting across

Adding a row to `settings_registry.py` is the whole change. On the next start,
any database-eligible key still sitting in the env file is copied into the
database once, so behaviour does not change on the way over. After that the
database is authoritative and the env value is only a default for a fresh
install.


## The env file

Configuration lives in `dragoncp_env.env`, which must sit in the project root
next to `app.py`. Copy `dragoncp_env_sample.env` to that name to start.

Four separate loaders read it, and they do not agree with each other:

| Loader | Files it reads | Notes |
|---|---|---|
| `DragonCPConfig` (`config.py:20-31`) | `dragoncp_env.env` only | No `.env` fallback at all. This is the loader behind every `config.get(...)` in the routes and services. |
| Early loader (`app.py:46-72`) | `dragoncp_env.env`, else `.env` | Stops at the first file that exists. Feeds Flask/Socket.IO setup. |
| Auth loader (`auth.py:22-56`) | `dragoncp_env.env`, else `.env` | Same stop-at-first behaviour. Cached for the life of the process. |
| Webhook auth loader (`webhook_auth.py:51-86`) | Both, merged, `.env` wins | Refuses to start the request if a file exists but cannot be read, rather than falling through to allow-all. |

So a value placed only in `.env` reaches login and webhook authentication but
**not** `config.get(...)` — paths and SSH credentials will read as unset. Keep
everything in `dragoncp_env.env`.

The parser is deliberately simple (`config.py:34-50`): it skips blank lines and
lines whose first character is `#`, splits on the first `=`, and strips one
surrounding layer of quotes. Two consequences worth knowing:

- **Trailing comments become part of the value.** `PORT=5000  # backend` yields
  the literal string `5000  # backend`, which then fails to parse as a port and
  falls back to 5000 with a warning in the log.
- **`export KEY=value` produces a key named `export KEY`**, which nothing reads.

At startup `app.py:79-80` copies every env-file value into the process
environment with `setdefault`, which is how keys read via `os.environ` (the
logging and TEST_MODE keys) can be set in the env file at all. A real process
environment variable always wins over the env file for those keys, because
`setdefault` will not overwrite one.

Two exceptions to that, both covered again below: `ALLOW_QUERY_TOKEN_AUTH` is
evaluated during module import, before the copy happens, and the Gunicorn keys
are read by Gunicorn before the application is imported at all. Neither can be
set from the env file.

Whenever `config.get(...)` resolves to an empty value it prints
`Configuration key 'X' not found, using default` (`config.py:62-63`). It does
this even when a default was supplied, so the line appears routinely for
optional keys and is not on its own a fault.

---

## Connection

Read from the env file and read-only at runtime (see
[Precedence](#the-two-stores-and-which-one-wins)).

| Key | What it does | Default when unset | If wrong or missing |
|---|---|---|---|
| `REMOTE_IP` | Hostname or IP of the media server (`app.py:424`, `services/transfer_service.py:238`, `:493`). | empty | Auto-connect returns "SSH credentials not configured" and the media browser stays empty. A transfer started anyway fails immediately with the same message in its progress line. |
| `REMOTE_USER` | SSH account on that server (`app.py:425`). | empty | Same as `REMOTE_IP`. |
| `REMOTE_PASSWORD` | Password used when no usable key file is found (`app.py:426`, `services/transfer_service.py:494`). | empty | Connection fails with an authentication error unless `SSH_KEY_PATH` is valid. Optional if you use a key. |
| `SSH_KEY_PATH` | Path to a private key. Relative paths are resolved against the project root; a path that does not exist is discarded and the connection falls back to the password (`services/transfer_service.py:512-523`). | empty | A wrong path is silently ignored — the log shows `SSH key file not found` and the connection either falls back to the password or fails. Note `ssh.py:155` loads it as an RSA key, so ed25519 keys do not work on the browse path. |
| `SSH_HOST_KEY_CHECKING` | Host-key policy for both browsing and rsync: `strict`, `accept-new`, or `no` (`ssh.py:47-61`). Accepted spellings are `strict`/`yes`, `accept-new`/`acceptnew`/`tofu`, and `no`/`off`/`none`/`false`/`disable`/`disabled`. | `accept-new` | An unrecognised value logs a warning and falls back to `accept-new`. Under `strict`, a host whose key was never provisioned refuses to connect with "not in known_hosts". Under `no`, every connection logs a man-in-the-middle warning. |
| `SSH_KNOWN_HOSTS_FILE` | Path to the managed known_hosts file used by both paramiko and rsync (`ssh.py:64-74`). | `dragoncp_known_hosts` in the project root | If the path is unwritable, first-connect keys are not persisted and a warning is logged. The path must not contain spaces — rsync splits the `-e` option string on spaces (`services/transfer_service.py:214-216`). |

When the server's key changes after being recorded, connections fail with a
host-key mismatch and the log names the known_hosts file to edit. See
[Media browser](../features/media-browser/README.md).

## Paths

All seven also define the filesystem security boundary: every read, write,
rename, backup and restore must resolve inside one of them
(`config.py:84-101`).

| Key | What it does | Default when unset | If wrong or missing |
|---|---|---|---|
| `MOVIE_PATH` | Movies directory on the remote server. | empty | The Movies section of the browser lists nothing. |
| `TVSHOW_PATH` | TV directory on the remote server. | empty | The TV Shows section lists nothing. |
| `ANIME_PATH` | Anime directory on the remote server. | empty | The Anime section lists nothing. |
| `MOVIE_DEST_PATH` | Local destination for movies (`services/path_service.py:145`). | empty | Transfers of that type fail the destination check. |
| `TVSHOW_DEST_PATH` | Local destination for TV. Also serves the `series` alias (`services/path_service.py:148`). | empty | As above. |
| `ANIME_DEST_PATH` | Local destination for anime. | empty | As above. |
| `BACKUP_PATH` | Root of the backup tree: every movie and episode a sync has replaced, grouped by what it is. | **None. Required.** | Unset, transfers refuse to start, resume or restart, and say so. There is deliberately no fallback anywhere — writing to a temporary directory that a restore then refuses to read is what made backups look like they worked and be unrecoverable. See [Backups](../features/backups/README.md). |
| `BACKUP_RETENTION_KEEP` | How many previous versions of each movie or episode to keep. Older ones are removed by auto-delete, which runs after a sync or an Explore download that kept something. | `2` (clamped to 1–50) | Pinned versions are never removed, and neither is anything newer than the grace period, nor a version an available Undo still needs. |
| `BACKUP_RETENTION_GRACE_HOURS` | How long a newly stored backup is protected from the rule above. | `168` (7 days) | Protects recent upgrades (for example multiple versions of a newly aired episode) from being removed before you have had time to review them. |
| `BACKUP_RETENTION_ENABLED` | Set falsey to keep every version forever. | `true` | The backup disk fills. "Run now" on the Backups page still works with the rule off. |
| `BACKUP_RETENTION_KEEP_MOVIES`, `BACKUP_RETENTION_KEEP_SHOWS`, `BACKUP_RETENTION_KEEP_ANIME` | A different "versions to keep" for one library. | `0` (uses `BACKUP_RETENTION_KEEP`) | — |
| `BACKUP_RETENTION_MAX_AGE_DAYS` | Removes any version older than this, even the last one kept of a file. | `0` (off) | Pinned versions still stay. |
| `BACKUP_RETENTION_EXTRAS_DAYS` | Removes kept artwork and info files older than this. | `0` (off) | — |
| `BACKUP_RETENTION_UNSORTED_DAYS` | Removes unidentified files older than this. | `0` (off) | — |
| `BACKUP_RETENTION_MAX_GB` | Keeps the Backups folder under this size. The oldest versions go first, never the newest one of a file. | `0` (off) | — |
| `BACKUP_RETENTION_DAILY` | Also applies the rule once a day, not only after a sync. | `false` | — |

All of these are the parts of one rule, the auto-delete rule. What it picks and
when it runs is in [Backup Engine](../features/backup-engine/README.md#the-auto-delete-rule).
It never runs in test mode.

## Authentication and web session

| Key | What it does | Default when unset | If wrong or missing |
|---|---|---|---|
| `SECRET_KEY` | Flask session signing key (`app.py:86`, `:165`). Doubles as the JWT secret when `JWT_SECRET_KEY` is absent. | none — required | The process refuses to start: `Missing SECRET_KEY. Set SECRET_KEY in dragoncp_env.env, .env, or environment.` Changing it invalidates existing browser sessions, discarding any session config overrides. |
| `JWT_SECRET_KEY` | Signing key for access and refresh tokens (`auth.py:63-72`). | falls back to `SECRET_KEY` | If neither is set, every login attempt fails with an internal error. Rotating it logs everyone out immediately. |
| `JWT_EXPIRY_HOURS` | Access-token lifetime in hours (`auth.py:79`). Refresh tokens are fixed at 7 days (`auth.py:148`). | `24` | A non-numeric value raises on the first login attempt rather than falling back. A very small value makes the UI refresh constantly. |
| `DRAGONCP_USERNAME` | The single operator account name (`auth.py:75`). | `admin` | Login is rejected for any other name. |
| `DRAGONCP_PASSWORD` | Plain-text password, compared in constant time (`auth.py:105`). | empty | With neither this nor the hash set, `POST /api/auth/login` returns 503 "Authentication not configured. Set DRAGONCP_PASSWORD in environment." |
| `DRAGONCP_PASSWORD_HASH` | Werkzeug password hash. **Takes precedence** over the plain-text key when both are set (`auth.py:98-105`). | empty | A malformed hash makes every login fail while the plain-text value is ignored. |
| `CORS_ORIGINS` | Comma-separated allowed origins for the React frontend and Socket.IO (`app.py:93-100`, `:184-192`, `:284-301`). `*` allows everything. | `*` | List every origin the app is reached on, **including its own address** — Flask serves the built React app, so same-origin is the normal case, and setting a list replaces Socket.IO's default of accepting its own origin. A missing origin does not fail like an ordinary CORS error: the Socket.IO handshake succeeds (browsers omit `Origin` on a same-origin GET) and the next request is rejected with a 400 (they send it on every POST), so the socket connects and drops in a permanent reconnect loop while ordinary API GETs keep working. A different port, hostname or scheme is a different origin. Note that with `*` no credentials header is sent. |
| `ALLOW_QUERY_TOKEN_AUTH` | Allows a Socket.IO connection to authenticate with `?token=` instead of the auth payload (`websocket.py:32-39`). | `false` | Off by default; a connection with no auth payload is rejected and logged as `missing-auth-payload`. **This key cannot be set in the env file** — `websocket.py` is imported at `app.py:22`, which runs before the env-file values are copied into the process environment at `app.py:79-80`. It must be a real environment variable. |

HTTP endpoints only accept `Authorization: Bearer <token>`; a `?token=` query
parameter is accepted solely on WebSocket upgrade requests
(`auth.py:209-226`). See [Authentication](../features/auth/README.md).

`GET /api/config` redacts any key whose name contains `SECRET`, `PASSWORD`,
`API_KEY`, `TOKEN` or `CLIENT_SECRET`, returning `<redacted>` (`app.py:120-144`).
Posting `<redacted>` back is recognised and leaves the stored value untouched
(`app.py:147-160`), so saving the Settings screen does not blank out your
password.

## Webhooks

| Key | What it does | Default when unset | If wrong or missing |
|---|---|---|---|
| `WEBHOOK_SECRET` | Shared secret for HMAC-SHA256 verification of the `X-DragonCP-Signature` header, format `sha256=<hex>` (`webhook_auth.py:188-224`). | unset | With neither this nor the IP list set, the three webhook receivers accept **anything** and log a startup warning that they are UNAUTHENTICATED. With it set and no IP list, an unsigned request gets 401 `WEBHOOK_SIGNATURE_MISSING` and a bad signature gets 401 `WEBHOOK_SIGNATURE_INVALID`. |
| `WEBHOOK_ALLOWED_IPS` | Comma-separated IPs and CIDR ranges permitted to post webhooks (`webhook_auth.py:122-152`). IPv4 and IPv6. | unset | An unparseable entry is dropped with a warning and the rest still apply. A caller outside the list gets 403 `WEBHOOK_IP_REJECTED`. Behind a reverse proxy, `request.remote_addr` is the proxy's address unless ProxyFix is applied, so legitimate callers are rejected. |
| `AUTO_SYNC_MOVIES` | Seed value only. Copied into `app_settings` at first start if no row exists, and used as the resolver's fallback until one does. | `false` | Once a row exists — which adoption creates on the first start after upgrading — this key stops having any effect. Details in [Precedence](#the-two-stores-and-which-one-wins). |

When both `WEBHOOK_SECRET` and `WEBHOOK_ALLOWED_IPS` are set, a request passes
if **either** check succeeds (`webhook_auth.py:384-411`). The config is cached
on first use; `reload_webhook_config()` exists to clear it without a restart.
See [Webhooks](../features/webhooks/README.md).

The sample env file has no `AUTO_SYNC_SERIES` or `AUTO_SYNC_ANIME` (nor
`AUTO_SYNC_MOVIES`). The series and anime toggles therefore normally resolve
from the database, defaulting to `false`; like every database key, a value
someone does put in the env file is honoured until a row exists and adopted
once at startup ([How a database setting resolves](#how-a-database-setting-resolves)).

## Automatic sync timing

How long a series or anime batch waits before it syncs is decided by the sync
engine's Ready check (`services/sync_engine/engine.py`; see
[Sync engine](../features/sync-engine/README.md)). When Sonarr can be asked, it
decides: the engine waits as long as Sonarr's own time-left estimate says, for
at most 30 minutes. One application setting covers the case where it cannot.
Movie batches never wait, so none of this applies to them.

| Key | What it does | Default when unset | If wrong or missing |
|---|---|---|---|
| `SERIES_ANIME_SYNC_WAIT_TIME` *(an application setting, not env)* | Labelled **Fallback wait (seconds)**. Used only when Sonarr cannot be asked: the Sonarr connector is off or has no address or key, its connection check fails, the series carries no TVDB id, or Sonarr stops answering partway through a wait. The batch then waits this many seconds after its first webhook, plus the same again for each later webhook, never past 15 minutes after the first, before moving on to the safety check (`_wait_seconds`, `_join`, `TIMER_CAP_SECONDS` in `services/sync_engine/engine.py`). | `60` seconds; clamped to 30-900 | Too short, and while Sonarr is unreachable a season's later episodes miss the copy and go into a follow-up batch, a second transfer. Too long only delays the sync. While Sonarr answers, the value has no effect at all. |

Worth knowing about the fallback wait:

- **The value is read when a batch opens and each time a webhook joins it.** A
  change applies to the next batch and the next join; an end time already
  worked out is not recalculated. That end time is stored on the run
  (`sync_run.timer_due_at`) and re-read at every step, so a later webhook
  really does push it back — the old in-memory scheduler read the extension
  once and could lose it.
- **The Ready check's sentence quotes the setting.** When the timer decides,
  the stage reads "*N* s after the first webhook, plus *N* s for each later
  one, never more than 15 minutes", with the configured wait as *N*, and the
  real start time (`_use_timer`).
- **An unreachable Sonarr is announced; an absent one is not.** A failed
  connection check opens an *Integration* alert that closes itself when Sonarr
  answers again; dismissed by a person, it stays closed for 24 hours even if
  Sonarr is still down (since 2026-10-05). A Sonarr connector that is off or
  unconfigured uses the timer silently.
- **The screens say it is a fallback, in their own words.** The registry's
  label and description ("Fallback wait (seconds)", "Used only when Sonarr
  cannot be asked…") are served by `GET /api/config`, but Settings → Syncing
  writes its own label and sentence
  (`frontend/src/components/settings/syncing-tab.tsx`). The field an operator
  actually edits is saved through `/api/webhook/settings`; it is labelled
  **Fallback wait** with its own sentence saying it is used only when Sonarr cannot
  be asked, and the auto-sync popover on the Webhooks page says "TV & anime
  start once Sonarr has nothing more for the season; if Sonarr cannot be asked,
  Ns after the last episode." Before, the field read *Series/Anime Wait Time
  (seconds)* and the popover "TV & anime wait Ns after the last episode", and
  neither said the value only applies when Sonarr cannot be asked. Both are
  hard-coded in the page, so a later change to the registry's wording does not
  reach them.

The rest of the Ready check is constants in `services/sync_engine/engine.py`.
**No setting changes them:**

| Constant | Value | Role |
|---|---|---|
| `SETTLE_SECONDS` | 10 seconds | Wait after a batch opens before the first question to Sonarr, so a burst of webhooks lands in one batch |
| `RECHECK_MIN_SECONDS` / `RECHECK_MAX_SECONDS` | 10 / 300 seconds | Bounds on the wait between questions, which otherwise follows Sonarr's time-left estimate |
| `RECHECK_DEFAULT_SECONDS` | 30 seconds | Wait between questions when Sonarr gives no estimate |
| `READY_CAP_SECONDS` | 30 minutes | The longest a batch waits for downloads Sonarr says are still coming |
| `TIMER_CAP_SECONDS` | 15 minutes | Ceiling on the fallback timer |

### Removed in 2.3.0

`AUTOSYNC_GATE_ENABLED`, `AUTOSYNC_GATE_POLL_SECONDS` and
`AUTOSYNC_GATE_SETTLE_SECONDS` are gone from `settings_registry.py`. There is no
switch for asking Sonarr any more — whether its API answers decides — and the
poll and settle intervals became the constants above. A row an installation
already holds for any of them stays in `app_settings`, read by nothing and not
shown on the Settings page. A `POST /api/config` naming one is refused by name
like any unknown key; the response's message still says refused keys "come from
the environment file" (`app.py`), which for a removed key is not the reason.

## Sonarr and Radarr connector settings

The auto-scanner's switch and interval are not application settings. They are
fields in each connector's configuration (the `connector` table's `config`),
because Sonarr and Radarr can want different schedules. They are edited on that
service's Integrations page and read by `services/connectors/adapters/_arr.py`.

| Field | What it does | Default when unset | If wrong or missing |
|---|---|---|---|
| `auto_scanner_enabled` (*Scheduled auto-scanner*) | Runs the scheduled auto-scanner for this service: ask what it imported since the last scan and sync anything this disk does not have yet, through the same pipeline and safety checks as a webhook. For Sonarr it also fills in seasons this disk keeps but is short of. Only takes effect while the connector itself is switched on with an address and key. | off | Off, a webhook that never arrived goes unnoticed until someone looks. The scheduler reads the switch on every tick, so turning it on or off needs no restart. |
| `auto_scanner_interval_minutes` (*Scan every (minutes)*) | Minutes between scans. After a start-up the next scan comes no sooner than 60 seconds in. | `15`; clamped to 5-360, and a value that is not a whole number reads as 15 | Each scan is a few read-only requests to the service, so a short interval costs it little. |

These fields are new in 2.3.0. A missed-import check with three fields of its
own (`sweep_enabled`, `sweep_interval_minutes`, `sweep_auto_sync`) existed
briefly on the development branch and never shipped; nothing reads those
fields, so a development database that still holds them in a connector's
`config` runs no scanner until *Scheduled auto-scanner* is switched on.
`GET /api/scheduler/jobs` reports each job's `enabled` and `interval_seconds`
from the same two readers the scheduler uses, so it always matches what runs.

## Logging

All read from the process environment, which the env file feeds via
`app.py:79-80`.

| Key | What it does | Default when unset | If wrong or missing |
|---|---|---|---|
| `LOG_LEVEL` | Threshold for the root logger, file handler and console handler (`logging_setup.py:303-304`). Also becomes Gunicorn's own `loglevel`, lowercased (`deploy/gunicorn.conf.py:19`). | `INFO` | An unrecognised name silently falls back to `INFO` (`getattr` on the logging module). `DEBUG` makes the log file grow fast and rotate often. |
| `LOG_MAX_BYTES` | Size at which the log file rotates (`logging_setup.py:306`). | `20971520` (20 MB) | A non-numeric value falls back to the default. Very small values rotate so fast the Logs screen shows almost nothing. |
| `LOG_BACKUP_COUNT` | Number of rotated files kept (`logging_setup.py:307`). | `10` | Non-numeric falls back to the default. `0` deletes history on every rotation. |
| `LOG_TO_CONSOLE` | Also write to the real stdout, in addition to the file (`logging_setup.py:326`). Accepts `1`/`true`/`yes`/`on`. | on | Turning it off leaves `journalctl` empty for the service; everything only reaches the log file. |
| `DRAGONCP_LOG_FILE` | Log file path. Relative paths resolve against the project root (`logging_setup.py:190-199`). | `logs/dragoncp_backend.log` | If the directory cannot be created the process fails at startup. Moving the file also moves what the in-app Logs screen reads (`routes/logs.py:136`, `:192`). |
| `DRAGONCP_REDIRECT_STD_STREAMS` | Route `print()` output through the logging system, inferring a level from the text (`logging_setup.py:239-245`). | on | Turning it off means most of the backend's `print`-based progress commentary disappears from the log file entirely, since much of the codebase logs by printing. |

Log records are sanitised before writing: values following a key whose name
contains `SECRET`, `PASSWORD`, `TOKEN`, `API_KEY` or `WEBHOOK` are replaced with
`<redacted>`, as are bearer tokens (`logging_setup.py:202-214`).

## Runtime and Gunicorn

| Key | What it does | Default when unset | If wrong or missing |
|---|---|---|---|
| `PORT` | The port the backend listens on. Read twice, in two different places: `deploy/gunicorn.conf.py:4` builds the bind address, and `app.py:486-498` uses it for a direct `python app.py` start. | `5000` | For the direct start, a non-numeric or out-of-range value logs a warning and falls back to 5000. **For Gunicorn it cannot be set in the env file** — Gunicorn evaluates its config file before importing the app, so the env-file copy at `app.py:79-80` has not happened yet. Set it in the systemd unit (`deploy/dragoncp-ui.service.example` does exactly this). |
| `GUNICORN_THREADS` | Threads in the single `gthread` worker (`deploy/gunicorn.conf.py:10`). | `8` | Env-file values are ignored, as above. A non-numeric value stops Gunicorn from starting. Too few threads and concurrent API calls queue behind long-running ones. |
| `GUNICORN_TIMEOUT` | Seconds before Gunicorn kills a worker it considers hung (`:12`). | `120` | Too low and the worker is killed mid-request during slow SSH listings, dropping every open realtime connection. |
| `GUNICORN_GRACEFUL_TIMEOUT` | Seconds allowed for a clean shutdown (`:13`). | `30` | Too low and a restart cuts in-flight rsync monitoring short. |
| `GUNICORN_KEEPALIVE` | Seconds an idle keep-alive connection is held (`:14`). | `5` | Very low values cause avoidable reconnects for polling clients. |

`workers` is pinned to `1` in code and must stay there: Socket.IO state, the
sync engine's worker loop and per-folder locks, and the scheduler are all
process-local. See
[Runtime and deployment](../operations/runtime-and-deployment.md).

## WebSocket and Socket.IO

| Key | What it does | Default when unset | If wrong or missing |
|---|---|---|---|
| `WEBSOCKET_TIMEOUT_MINUTES` *(an application setting, not env)* | Idle timeout, in minutes. Read from `app_settings` when a connection is established (`websocket.py`): the value is clamped to 5-60, five minutes of slack is added, and the result is capped at 65 minutes. The client-side idle timer reads the same key from `GET /api/config`. | server and client: 30 minutes, plus the server's 5-minute buffer | Set too low, the realtime connection drops while a long transfer is still running and the progress bar stops updating until you reload. It used to be read from the browser session, so the server's stale-connection reaper never saw a saved value and stayed at 35 minutes. |
| `SOCKETIO_VERBOSE_LOGGING` | Turns on Socket.IO and Engine.IO internal logging (`app.py:112-113`, `:184-192`). Also switched on implicitly by `TEST_MODE` or `FLASK_DEBUG`. | off | Leaving it on in production floods the log with per-packet lines. |

The Socket.IO ping interval (25s), ping timeout (60s) and async mode
(`threading`) are constants in `app.py:175-177`, not settings. If
`simple-websocket` is not installed the app logs a warning at startup and falls
back to polling.

## Storage monitoring

| Key | What it does | Default when unset | If wrong or missing |
|---|---|---|---|
| `DISK_PATH_1` | First local disk the storage monitor reads (`services/storage/service.py`). | `/home` | A folder that is not there is shown on the dashboard as "can't be read", and announced after 30 minutes. |
| `DISK_PATH_2` | Second local disk. | empty | Not read. |
| `DISK_PATH_3` | Third local disk. | empty | Not read. |
| `DISK_API_ENDPOINT` | The remote server's disk API: the first source for the remote disk figure, and the only source for traffic. | empty | The remote disk is read over SSH (`quota -w`) only; no traffic figure. |
| `DISK_API_TOKEN` | Sent as `Authorization: Bearer <token>` to that endpoint. | empty | Omitted entirely when unset; if the endpoint requires it the reading fails and SSH is used. |
| `DISK_API_RESTART_COMMAND` | Run on the remote server, over SSH, by Dashboard → Storage → Restart disk API. | `systemctl --user restart ultra-api` | The button reports the command's error. |

Exactly three local paths are supported — the list is hard-coded.

`BACKUP_PATH` is read as a fourth disk when it is on a different filesystem
from the three above. The alert lines, reminder times and per-disk switches are
database settings, edited in the dashboard's Storage pop-up:
`STORAGE_ALERTS_ENABLED`, `STORAGE_WARNING_PERCENT` (90),
`STORAGE_CRITICAL_PERCENT` (95), `STORAGE_REMINDER_TIMES` (`09:00,18:00`),
`STORAGE_TRAFFIC_WARNING_PERCENT` (90) and `STORAGE_MUTED_DISKS`. See
[Storage monitor](../features/storage/README.md).

## Development and test

| Key | What it does | Default when unset | If wrong or missing |
|---|---|---|---|
| `TEST_MODE` | Set to `1`, `true`, `yes` or `on` and rsync runs with `--dry-run`, rename webhooks report what they would rename without touching the file (`services/rename_service.py:342`), destination and backup directories are described rather than created, and config writes are skipped (`services/transfer_service.py:497`, `:555`, `:599`; `services/rename_service.py:342`; `config.py:124`), and the Backup Engine rehearses every keep, restore and delete (`services/backup_engine/`). Simulations are exempt from the dry-run so they still move their own fixture bytes. Also turns on verbose Socket.IO logging and permits the unsafe Werkzeug server. | off | Left on in production, every transfer reports success while **no files are actually copied**. The startup log warns `Runtime is using development/test flags`. Path-by-path guarantees are in [test-mode.md](test-mode.md). Every reader goes through `env_flags.test_mode_enabled()`; until this was unified the banner accepted `true` while every safety gate demanded exactly `'1'`, so `TEST_MODE=true` announced test mode and copied and deleted for real. |
| `FLASK_DEBUG` | Enables Flask debug mode on a direct `python app.py` start and permits the unsafe Werkzeug server (`app.py:510-512`). | off | Never appropriate in production; exposes the interactive debugger. Same startup warning as above. |

These are read by tooling around the app rather than by the backend itself:

| Key | Where | What it does |
|---|---|---|
| `DRAGONCP_FRONTEND_PORT` | `docker-compose.yml:8`, `deploy-frontend.sh:9` | Host port for the frontend container. Defaults to `5002`. |
| `DRAGONCP_BACKEND` | `frontend/vite.config.ts` | Names the dev-server proxy target: `dev` (localhost:5050) or `prod` (localhost:5000). Defaults to `dev`. `prod` proxies to the live service — writes hit real data. |
| `DRAGONCP_BACKEND_URL` | `frontend/vite.config.ts` | An explicit proxy target that overrides `DRAGONCP_BACKEND`. |
| `VITE_API_URL` | `frontend/src/lib/api.ts:7` | API base URL baked in at build time. Defaults to `/api`. |
| `VITE_WS_URL` | `frontend/src/services/socket.ts:66` | Socket.IO URL baked in at build time. Defaults to the page's own origin. |
| `DRAGONCP_PYTHON_CMD` | `start.sh:168` | The interpreter `start.sh` hands to `start.py`. |

---

## The two stores, and which one wins

Configuration lives in two places, and the registry says which one owns each
key. Nothing else in the application needs to know.

### 1. The env file, read once at startup

`DragonCPConfig` reads `dragoncp_env.env` when the process starts and never
re-reads it (`config.py:31`). Editing the file has no effect until you restart
the service. This is the authoritative source for connection details, paths and
credentials.

There is no path by which a setting changed in the UI is written back to
`dragoncp_env.env`. `save_config()` was removed along with the session store —
a route that rewrites the file the process only reads at startup can only
produce a value that disagrees with the running service.

### 2. The `app_settings` table

A two-column key-value table in `dragoncp.db` (`models/database.py`,
`models/settings.py`). Values persist across restarts and are visible to
background work, because they are read straight from SQLite with no request
context needed. That is the whole reason a setting lives here.

Eleven keys live here, all of them listed in `settings_registry.py`.

The five `DISCORD_*` keys that used to be among them are gone. They were never
really settings: a webhook URL is one *destination among several*, and this
table holds singleton values whose existence is known at import time. Discord is
a connector now — rows in `connector`, `connector_secret` and `connector_target`
— and existing installs are migrated automatically on first start. See
[the integrations page](../features/integrations/README.md).

| Key | Default when no row exists | Bounds |
|---|---|---|
| `AUTO_SYNC_MOVIES` | `false` | — |
| `AUTO_SYNC_SERIES` | `false` | — |
| `AUTO_SYNC_ANIME` | `false` | — |
| `SERIES_ANIME_SYNC_WAIT_TIME` | `60` **seconds**; the fallback wait, used only when Sonarr cannot be asked ([Automatic sync timing](#automatic-sync-timing)) | 30-900 |
| `BACKUP_RETENTION_ENABLED` | `true` | — |
| `BACKUP_RETENTION_KEEP` | `2` | 1-50 |
| `BACKUP_RETENTION_GRACE_HOURS` | `168` (7 days) | 0-720 |
| `BACKUP_RETENTION_KEEP_MOVIES`, `BACKUP_RETENTION_KEEP_SHOWS`, `BACKUP_RETENTION_KEEP_ANIME` | `0` (off) | 0-50 |
| `BACKUP_RETENTION_MAX_AGE_DAYS`, `BACKUP_RETENTION_EXTRAS_DAYS`, `BACKUP_RETENTION_UNSORTED_DAYS` | `0` (off) | 0-3650 |
| `BACKUP_RETENTION_MAX_GB` | `0` (off) | 0-1000000 |
| `BACKUP_RETENTION_DAILY` | `false` | — |
| `WEBSOCKET_TIMEOUT_MINUTES` | `30` | 5-60 |
| `SSH_AUTO_CONNECT` | `true`; Explore opens the SSH session by itself when it needs it ([Explore → The SSH session](../features/explore/README.md#the-ssh-session)) | — |
| `FAST_TRANSPORT_ENABLED` | `false` | — |
| `FAST_TRANSPORT_ACCESS_MODE` | `restricted` (the other value is `password`) | — |
| `FAST_TRANSPORT_LIFECYCLE` | `on_demand` (the other value is `always`) | — |

Bounds are enforced in the registry, so they apply wherever the key is written
rather than only in the one route that happened to check. The three fast-transfer
keys are explained in [Fast transfers](../features/fast-transfers/README.md).

The three `AUTOSYNC_GATE_*` keys that were also here before 2.3.0 are covered
under [Removed in 2.3.0](#removed-in-230). The auto-scanner's last-scan times
(`AUTO_SCANNER_LAST_SCAN_SONARR`, `AUTO_SCANNER_LAST_SCAN_RADARR`) are rows in
this table too, but they are bookkeeping written directly by
`services/auto_scanner.py`, not settings: they are not in the registry, not
counted above, and not shown or editable on the Settings page. See
[the schema reference](database-schema.md#table-app_settings).

No other setting belongs in this table. In particular, none of the connection,
path, auth, logging or runtime keys are read from it.

### How a database setting resolves

`SettingsService.get()` answers in this order:

1. **The stored row, if there is one** — including a row holding an empty
   string. An empty value is a deliberate choice (it is how a webhook URL is
   cleared), not an absence, and treating it as missing meant a cleared Discord
   webhook silently kept posting to the env file's old URL.
2. **The env file**, as the default for a fresh or upgraded installation.
3. **The registry default.**

At startup, `adopt_env_defaults()` copies env-file values for database keys
into the table once, for keys with no row at all. Without it, moving a setting
across the boundary would change behaviour on the way over: the env value would
keep working as a fallback until someone saved something, then silently stop
being the source of truth.

### Writes are all-or-nothing

`POST /api/config` validates the entire payload before writing any of it, and
writes what survives in one transaction. A request that fails validation
returns 400 and changes nothing.

Environment keys in a payload are refused **by name** and reported in the
response's `refused` list, so a client can say which fields it could not change
rather than claiming a save that half happened.

### Summary of precedence

For a key read through the settings resolver: the database row, then the env
file, then the registry default.

For a key read through `config.get(...)` directly: the env file as loaded at
startup, then the caller's default.

For keys read through `os.environ` (logging, `TEST_MODE`, `FLASK_DEBUG`,
`PORT`, `SOCKETIO_VERBOSE_LOGGING`): a real environment variable, then the env
file's copy, then the caller's default — except `ALLOW_QUERY_TOKEN_AUTH` and
the Gunicorn keys, which never see the env file at all.

See [Auto-sync](../features/auto-sync/README.md) for what the toggles actually
trigger.

---

## Not verified

- Whether `SSH_KEY_PATH` pointing at a non-RSA key produces a clear operator
  message. `ssh.py:155` calls `paramiko.RSAKey.from_private_key_file`, and the
  failure is caught by the broad handler at `ssh.py:199`, but the resulting
  message was not observed.

## Related

- [Installation](../getting-started/installation.md)
- [Runtime and deployment](../operations/runtime-and-deployment.md)
- [Troubleshooting](../operations/troubleshooting.md)
- [API reference](api.md) — `/api/config`, `/api/webhook/settings`, `/api/connectors`
- [Database schema](database-schema.md) — the `app_settings` and `connector` tables
- [Authentication](../features/auth/README.md)
- [Webhooks](../features/webhooks/README.md)
- [Auto-sync](../features/auto-sync/README.md)
- [Sync engine](../features/sync-engine/README.md) — the Ready check the fallback wait belongs to, and the auto-scanner
- [Integrations](../features/integrations/README.md) — where the Sonarr and Radarr connector settings are edited
- [Notifications](../features/notifications/README.md) — what the Discord keys do
- [System overview](../architecture/system-overview.md)
