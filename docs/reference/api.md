# DragonCP API Reference

Last updated: 2026-11-02

Purpose: human-friendly reference for every backend HTTP API endpoint implemented by the Python server.

## This File Is Authoritative

This document is the authoritative description of the API. It is written by
reading the route decorators and handler bodies in `app.py` and `routes/`, and
it is what you should trust for request shapes, response fields, status codes
and behaviour.

`openapi.yaml` in this same directory is the machine-readable companion. It
lists every endpoint with its method, path, auth requirement and a one-line
summary, so it can be imported into an API client or used to generate a
stub client. Its request and response schemas are deliberately thin - they name
the common fields and nothing more. When the two disagree, this file wins and
`openapi.yaml` is the one that needs fixing.

Both files are maintained by hand against the same source. Changing an endpoint
means changing both.

## IMPORTANT NOTE (For AI Agents)

- Use this document as a reference.
- Update this document only when backend API endpoints, request/response contracts, or API behavior changes.
- If there is no API change, do not edit this document.

Source checked while writing this file:
- `app.py`
- `routes/auth.py`
- `routes/media.py`
- `routes/transfers.py`
- `routes/webhooks.py`
- `routes/backups.py`
- `routes/debug.py`
- `routes/logs.py`
- `routes/simulation.py`
- `routes/sync_engine.py`
- `routes/media_library.py`
- `routes/renames.py`
- `services/rename_service.py`
- `services/renames/service.py`
- `services/sync_engine/engine.py`, `services/sync_engine/stages.py`
- `services/alert_service.py`
- `services/scheduler.py`

Base URL:
```text
http://<host>:5000/api
```

## Scope and Audience

DragonCP API is currently designed for trusted administrators and automation systems.

- Admin-only operations surface (no end-user API model)
- Typical operator count is small (1-3 admins)
- Public internet exposure is intended only for webhook receiver endpoints
- As of March 3, 2026, end-user workflows are out of scope

## Authentication Model

Most endpoints require a JWT access token:
```http
Authorization: Bearer <access-token>
```

For normal HTTP requests, query token auth (`?token=...`) is not supported.

A valid token is not sufficient on its own. The account behind it is read on
every request, so a protected endpoint also answers:

- `401 ACCOUNT_DISABLED` — the account has been switched off
- `401 SESSION_REVOKED` — the account was renamed or had its password changed
  since the token was issued. A disabled account answers `ACCOUNT_DISABLED`
  above, not this
- `401 UNKNOWN_ACCOUNT` — no such account
- `403 PASSWORD_CHANGE_REQUIRED` — the account still owes its first password
  change. Only `/auth/me`, `/auth/logout` and `/auth/change-password` remain
  reachable until it does.

Public endpoints (no JWT required):
- `POST /auth/login`
- `GET /auth/verify`
- `POST /auth/refresh`
- `GET /auth/status`
- `POST /webhook/movies`
- `POST /webhook/series`
- `POST /webhook/anime`

## Common Response Pattern

Most endpoints return JSON with a `status` field:
- Success example: `{"status":"success", ...}`
- Error example: `{"status":"error","message":"..."}`

Some endpoints intentionally return raw JSON objects (without `status` wrapper), especially config endpoints and raw webhook JSON endpoints.

## Times in Responses

Every date and time in a JSON response, and in every Socket.IO event, is UTC
with its zone marked: `2026-10-06T13:01:00Z` (some fields keep `+00:00`). The
database still holds zone-less values; they are given their zone on the way
out, in one place (`timeutil.normalise_payload`), so no client has to guess.
Bare dates such as an air date (`2026-10-06`) and epoch numbers are sent as
they are. Example bodies further down that show a zone-less time, such as
`"2026-03-14T12:00:00"` or `"2026-08-17 01:20:11"`, predate this and now
arrive with a `Z`. The rule, and how a time is shown, is in [time.md](time.md).

## Canonical Status Values

Sync status values:
Reported by Explore for a title or season, from a file-by-file comparison of the
remote and local libraries. `PARTIAL_SYNC` is Explore's addition; the retired
sync-status endpoints only had the other three, because they inferred state from
transfer rows and could not see part of a season.
- `SYNCED`
- `NEEDS_REPAIR` — would be `SYNCED`, but a local media file sits in a nested
  folder (`Season 04/ep.mkv/ep.mkv`) where the media server cannot see it
- `PARTIAL_SYNC`
- `OUT_OF_SYNC`
- `NO_INFO` — the comparison ran and the remote holds nothing for this title

Transfer status values:
- `pending`
- `queued`
- `running`
- `paused`
- `completed`
- `failed`
- `cancelled`

Webhook status values (combined):
- `pending`
- `READY_FOR_TRANSFER`
- `QUEUED_SLOT`
- `QUEUED_PATH`
- `syncing`
- `completed`
- `failed`
- `cancelled`

Current implementation note:
- manual-sync-required rows — series/anime, and movies since 2026-10-05 — are not yet persisted as `MANUAL_SYNC_REQUIRED`
- they currently remain `pending` with `requires_manual_sync=1` and `manual_sync_reason` populated

Sync run states and stage statuses (the sync engine, which every sync now goes
through) are listed in section 13.

---

## 1) Authentication Endpoints

### POST `/auth/login`
What it does: authenticates user credentials and returns access + refresh tokens.

Input JSON:
```json
{
  "username": "admin",
  "password": "your-password"
}
```

Output JSON (success):
```json
{
  "status": "success",
  "message": "Login successful",
  "token": "<jwt-access-token>",
  "refresh_token": "<jwt-refresh-token>",
  "expires_at": "2026-02-28T10:00:00+00:00",
  "refresh_expires_at": "2026-03-07T10:00:00+00:00",
  "user": "admin",
  "account_id": 1,
  "role": "admin",
  "must_change_password": false,
  "is_fallback_account": false
}
```

`account_id` is the stable identity, which survives a username change; it is
`null` for the environment-file fallback account. `must_change_password` means
the password was set by whoever created the account — the frontend holds the
person at a password screen until they replace it.

Error behavior:
- `400` if JSON/body/credentials are missing.
- `401` if credentials are invalid, or the account is disabled (the two are
  deliberately indistinguishable).
- `429` with `retry_after` in seconds when too many attempts have failed. The
  attempt that trips the limit gets this rather than a `401`, and a correct
  password during the cooldown still fails.
- `503` if backend auth is not configured.

### POST `/auth/logout`
What it does: logs out current authenticated user (logical/client-side logout for stateless JWT flow).

Auth: required.

Input: no body required.

Output JSON:
```json
{
  "status": "success",
  "message": "Logout successful"
}
```

### GET `/auth/verify`
What it does: checks whether the provided access token is valid.

Auth: optional token check (you can call without token).

Input:
- Token from `Authorization: Bearer <access-token>` header.
- URL query token (`?token=...`) is not accepted for normal HTTP API calls.

Output JSON:
```json
{
  "status": "success",
  "valid": true,
  "user": "admin",
  "account_id": 1,
  "role": "admin",
  "must_change_password": false,
  "is_fallback_account": false,
  "remaining_seconds": 3600
}
```

If no/invalid token, still returns `status: success` with `valid: false` and a message.
A well-formed token whose account has since been disabled, renamed, or had its
password changed also reports `valid: false`, with `code` naming the reason.

### GET `/auth/me`
What it does: reports who the caller is signed in as.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "user": "admin",
  "account_id": 1,
  "role": "admin",
  "must_change_password": false,
  "is_fallback_account": false,
  "can_change_password": true
}
```

### POST `/auth/change-password`
What it does: changes the caller's **own** password. There is no endpoint for
changing anyone else's — that is `scripts/manage_admins.py` on the server.

Auth: required.

Input JSON:
```json
{
  "current_password": "<current>",
  "new_password": "<new>"
}
```

Output JSON: the same shape as `/auth/login`. Changing a password retires every
token the account held, including the caller's, so a replacement token pair
comes back for this browser to adopt. Every other session for that account is
signed out, including its live connection.

Error behavior:
- `400` if the body is missing, the new password is under 10 characters
  (`WEAK_PASSWORD`), it matches the current one (`PASSWORD_UNCHANGED`), or the
  caller is the environment-file fallback account (`FALLBACK_ACCOUNT`, which has
  no stored password to change).
- `401` if the current password is wrong, or there is no session.

### POST `/auth/refresh`
What it does: exchanges a valid refresh token for a new access token.

Input JSON:
```json
{
  "refresh_token": "<jwt-refresh-token>"
}
```

Output JSON:
```json
{
  "status": "success",
  "message": "Token refreshed successfully",
  "token": "<new-jwt-access-token>",
  "expires_at": "2026-02-28T10:00:00+00:00",
  "user": "admin"
}
```

Error behavior:
- `400` if JSON/refresh token is missing.
- `401` if refresh token is invalid/expired.

### GET `/auth/status`
What it does: tells frontend whether auth is configured on server.

Output JSON:
```json
{
  "status": "success",
  "auth_configured": true,
  "account_count": 2,
  "using_fallback_account": false,
  "message": "Authentication is configured"
}
```

`using_fallback_account` is true while no enabled administrator exists in the
database, which is when the environment-file credentials are accepted.

---

### GET `/activity`
What it does: reads the activity trail — who did what, and when — newest first.

Auth: required.

Query parameters, all optional and combined with AND:

| Parameter | Meaning |
| --- | --- |
| `actor` | a username, or an automation name such as `auto-sync` |
| `actor_kind` | `admin`, `automated` or `system` |
| `account_id` | the stable account id, which survives a rename |
| `action` | one exact action, e.g. `backup.restore`, or several separated by commas meaning any of them — `backup.delete,backup.retention_apply`. The total and the paging describe the filtered set |
| `group` | an action family, e.g. `backup` |
| `target_type` | `transfer`, `backup_capture`, `notification`, `setting`, `account`, `connection`, `simulation`, `explore_plan` |
| `target_id` | one specific thing |
| `outcome` | `ok`, `failed` or `refused` |
| `since` / `until` | ISO timestamps |
| `search` | matches the summary, the thing acted on, or the actor |
| `limit` / `offset` | paging; limit is capped at 200 |

Output JSON:
```json
{
  "status": "success",
  "entries": [
    {
      "id": 12,
      "occurred_at": "2026-08-03 15:09:38",
      "actor_kind": "admin",
      "actor_name": "priya",
      "actor_account_id": 3,
      "action": "backup.restore",
      "target_type": "backup_capture",
      "target_id": "cap_9",
      "target_label": "Example Show S01E02",
      "summary": "Restored Example Show S01E02 from a backup",
      "detail": {"files": 1},
      "outcome": "ok",
      "request_ip": "10.0.0.4"
    }
  ],
  "total": 1,
  "limit": 50,
  "offset": 0
}
```

`actor_kind` is what separates a person from automation. `actor_name` is the
name as it read at the time — a rename does not rewrite it — while
`actor_account_id` is the stable identity that still resolves to the person.
`system` means nobody could be identified, which is a statement rather than a
blank.

### GET `/activity/for/<target_type>/<target_id>`
What it does: everything recorded against one thing, oldest first — its story.

Auth: required.

### GET `/activity/filters`
What it does: what the activity screen can filter by.

Auth: required.

Output JSON: `actors` (every actor seen in the trail, including people whose
accounts have since been disabled — which is why accounts are disabled rather
than deleted), `actions` (the closed vocabulary with human labels and their
group), and `total`.

The activity trail is read-only over HTTP. Nothing writes to it through the API
and nothing edits or removes an entry.

## 2) Configuration and SSH Endpoints

### GET `/config`
What it does: returns every setting, grouped for the Settings screen.

Each grouped setting carries `store` (`env` or `db`) and `editable`, so a client can
show the environment-file half read-only instead of offering a field that silently does
nothing. Environment secrets are omitted entirely; editable secrets come back as
`<redacted>`.

Auth: required.

Input: none.

Output, abbreviated:
```json
{
  "status": "success",
  "REMOTE_IP": "192.168.1.10",
  "BACKUP_RETENTION_KEEP": "2",
  "groups": [
    {
      "id": "backups",
      "label": "Backups",
      "settings": [
        {
          "key": "BACKUP_RETENTION_KEEP",
          "store": "db",
          "editable": true,
          "kind": "number",
          "label": "Versions to keep",
          "description": "How many previous versions of each movie or episode to keep.",
          "value": "2",
          "minimum": 1,
          "maximum": 50,
          "is_default": true
        }
      ]
    }
  ],
  "stores": {
    "env": { "label": "Environment file", "description": "..." },
    "db":  { "label": "Application settings", "description": "..." }
  }
}
```

### POST `/config`
What it does: writes the database-backed settings in the payload.

Environment-owned keys are **refused by name** rather than ignored, and listed in
`refused`. The whole payload is validated before anything is written, so a 400 means
nothing changed.

Auth: required.

Input JSON: any editable settings keys. Sending `<redacted>` for a secret means
"unchanged". Numbers outside a setting's bounds are clamped, not rejected.

Output JSON (the full `GET` payload is returned alongside, so a client can refresh
without a second request):
```json
{
  "status": "success",
  "message": "Saved 1 setting(s). 1 setting(s) come from the environment file and were not changed: REMOTE_IP",
  "saved": ["BACKUP_RETENTION_KEEP"],
  "refused": ["REMOTE_IP"]
}
```

Errors: `400` with `message` naming the invalid value. Nothing in the payload is
written.

### POST `/connect`
What it does: creates SSH connection to remote server and attaches it to active backend runtime.

Auth: required.

Input JSON:
```json
{
  "host": "192.168.1.10",
  "username": "root",
  "password": "optional",
  "key_path": "optional"
}
```

Output JSON:
```json
{
  "status": "success",
  "message": "Connected successfully"
}
```

Error examples:
- `{"status":"error","message":"Host and username are required"}`
- `{"status":"error","message":"Connection failed"}`

### POST `/disconnect`
What it does: disconnects current SSH session and clears connection state.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "message": "Disconnected"
}
```

### GET `/auto-connect`
What it does: connects now via configured env values (`REMOTE_IP`, `REMOTE_USER`,
optional password/key path) — Settings → **Connect**. Goes through the same
guard as every connect (`services/remote_session.py`): one attempt at a time,
and after a failure a person's next attempt is refused without trying until
60 s (refused login, host-key mismatch) or 10 s (anything else) have passed; the
error message says until when. `/connect` and `/disconnect` use the same guard.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "message": "Auto-connected successfully"
}
```

Error examples:
- `{"status":"error","message":"SSH credentials not configured"}`
- `{"status":"error","message":"The remote server refused the login (Login refused: Authentication failed.)."}`
- `{"status":"error","message":"The remote server refused the login (…). To keep the remote server from banning this address, the next try is allowed at 14:03:00."}`

### GET `/ssh-config`
What it does: returns SSH config values currently loaded by backend.

Auth: required.

Output JSON:
```json
{
  "host": "192.168.1.10",
  "username": "root",
  "key_path": "/path/to/key",
  "has_password": true
}
```

The stored password is never returned. It is reduced to the boolean
`has_password` so it cannot reach the browser.

---

## 3) Media Browsing and Sync Endpoints

### GET `/media-types`
What it does: returns static media types and configured source paths.

Auth: required.

Output JSON (array):
```json
[
  {"id":"movies","name":"Movies","path":"/data/movies"},
  {"id":"tvshows","name":"TV Shows","path":"/data/tvshows"},
  {"id":"anime","name":"Anime","path":"/data/anime"}
]
```

The folder, season, episode and sync-status endpoints that used to sit here
were retired when Explore replaced Browse Media. They inferred a folder's state
from whether a completed transfer row existed for it, which cannot tell "the
files match" from "we ran a transfer here once". Explore compares both
libraries file by file instead — see section 12.

### POST `/media/dry-run`
What it does: simulates an rsync for a chosen media folder (no file changes).

Auth: required.

Input JSON:
```json
{
  "media_type": "tvshows",
  "folder_name": "Example Show",
  "season_name": "Season 01"
}
```

`season_name` is optional.

Output JSON:
```json
{
  "status": "success",
  "dry_run_result": {
    "safe_to_sync": true,
    "reason": "All safety checks passed",
    "incoming_count": 3,
    "replaced_count": 1,
    "kept_count": 2,
    "deleted_count": 1,
    "server_file_count": 12,
    "local_file_count": 11,
    "incoming_files": [],
    "replaced_files": [],
    "kept_files": [],
    "deleted_files": [],
    "replace_plan": {"replaced": [{"old": "...", "by": ["..."], "sidecars": []}], "kept": []},
    "raw_output": "...",
    "rsync_exit_code": 0
  }
}
```

Since 2.4.2 a folder sync deletes nothing, and the dry run sorts the files
that are here and not on the remote server. `replaced_files` are old versions
of a file that is arriving (same episode, or a film's main file): they move to
Backups after the copy succeeds. `kept_files` are only here and are left
alone. `deleted_count` / `deleted_files` repeat the replaced list under the
names used before 2.4.2. `replace_plan` pairs each replaced file with the
files that replace it and the subtitles and `.nfo` that go with it.

`edited_files` / `edited_count` (2.4.5) are those of `incoming_files` whose
tracks were edited on the media server and which the real copy keeps: rsync
lists them because their size differs, but the copy here is the newer one.
`edited_replaced_files` / `edited_replaced_count` are the edited files a
newer remote file of the same name is written over; `edited_replaced_sure` is
`false` when rsync could not say which side is newer, and then every edited
file is in that list and none is promised as kept. `change_count` is everything rsync
would bring or create, of any kind; `0` with exit code `0` is how a sync
knows it has nothing to copy.

`safe_to_sync` is `false` only when rsync did not finish — an exit code other than
`0` or `24` (files that vanished mid-scan) — with `reason` reading
`The dry run did not finish (rsync exit N): <cause>`. `<cause>` is the first
line of rsync's error output that names one — `ssh: Could not resolve hostname
…`, `rsync: change_dir … No such file or directory` — skipping rsync's closing
`rsync error: … (code N)` line and ssh's `Warning:` host-key notices; failing
that, the first line, and `rsync gave no error output` when there is none. The
counts are whatever rsync listed before it stopped, except `local_file_count`,
which is read from this disk either way. `rsync_exit_code` is absent when
rsync never ran or ran out of time (`SSH credentials not configured`,
`Dry-run operation timed out`, `Dry-run execution error: …`). This is the same
dry run the sync engine's safety check runs.

---

## 4) Transfer Endpoints

### POST `/transfer`
What it does: syncs one folder (or one file) named by the caller. The request
goes through the sync engine as a `manual` run (section 13), like every other
sync: the folder's batch, the safety dry run, then the queue. The transfer is
only created once the safety check passes, so the answer names the run to
follow rather than a transfer.

Auth: required.

Input JSON:
```json
{
  "type": "folder",
  "media_type": "movies",
  "folder_name": "Movie Folder",
  "season_name": "optional",
  "episode_name": "required only when type=file"
}
```

Rules:
- `media_type` and `folder_name` are required.
- If `type=file`, `episode_name` is required. A `type=file` sync skips the
  safety check's dry run, since rsync deletes nothing when it is given one
  file. Known defect: the episode name is appended to the destination as well,
  so the file is copied into a new folder named after it rather than over it,
  and when the file already exists here the transfer fails ("Failed to create
  destination: …"). No screen sends `type=file`; see
  `../operations/known-issues.md`.

Output JSON:
```json
{
  "status": "success",
  "transfer_id": null,
  "run_id": "run_3f2a9c1d0b7e",
  "transfer_state": "checking",
  "message": "Sync started for Example Show — Season 01.",
  "source": "/source/path",
  "destination": "/destination/path",
  "episode_name": null
}
```

- `transfer_id` — `null`: no transfer exists yet when this returns. The run's
  `transfer_id` (`GET /sync/runs/{run_id}`) is filled in when it reaches the
  queue.
- `transfer_state` — the **run's** state, not the queue's. A new run answers
  `checking`, because a manual sync skips the ready check. Before the sync
  engine this field carried the queue's answer (`running`, `QUEUED_SLOT`,
  `QUEUED_PATH`).
- When a sync for the same folder exists and has not started copying, the
  request joins it and tells it to go now: `run_id` is that run's,
  `transfer_state` is `waiting` (or its current state if it was already past
  the ready check), and the message reads `Starting … now.` or
  `… is already on its way (…).`. When the folder is being copied right now, a
  follow-up run is opened behind the copy (`… is copying right now; this waits
  in a follow-up batch and runs straight after.`).

Error behavior:
- Missing `media_type`/`folder_name` or an unconfigured source or destination
  root answers `status: "error"` with HTTP 200.
- An invalid folder, season or episode name, a missing `episode_name` for
  `type=file`, or a destination that escapes its configured root answers `400`.
- When the engine cannot work out the folders, the answer is
  `{"status":"error","message":"Failed to start transfer: <reason>","run_id":"run_…"}`
  with HTTP 200; the run is still recorded, as `failed`.

### GET `/transfer/{transfer_id}/status`
What it does: returns one transfer object with progress/log summary.

Auth: required.

Path param:
- `transfer_id`

Output JSON:
```json
{
  "status": "success",
  "transfer": {
    "id": "transfer_1700000000",
    "status": "running",
    "progress": "45%",
    "logs": [],
    "log_count": 0,
    "start_time": "2026-02-28T10:00:00",
    "end_time": null,
    "media_type": "tvshows",
    "folder_name": "Example Show",
    "season_name": "Season 01",
    "parsed_title": "Example Show",
    "parsed_season": "Season 01",
    "operation_type": "folder",
    "source_path": "/source",
    "dest_path": "/dest"
  }
}
```

### GET `/transfer/{transfer_id}/logs`
What it does: returns full log stream for one transfer.

Auth: required.

Path param:
- `transfer_id`

Output JSON:
```json
{
  "status": "success",
  "logs": ["..."],
  "log_count": 123,
  "transfer_status": "running"
}
```

### POST `/transfer/{transfer_id}/cancel`
What it does: requests cancellation for a transfer.

Auth: required.

Path param:
- `transfer_id`

Output JSON:
```json
{"status":"success","message":"Transfer cancelled"}
```

### POST `/transfer/{transfer_id}/pause`
What it does: pauses a running transfer, keeping its partially copied files.

rsync is stopped rather than suspended: the transfer command sets
`--timeout=300`, so a frozen process would lose its connection after five
minutes. The half-copied file is kept and the next run continues it. The call
waits, up to 15 seconds, for rsync to have really gone, and the queue slot is
released at that point so queued transfers can start.

Auth: required.

Path param:
- `transfer_id`

Output JSON:
```json
{"status":"success","message":"Transfer paused"}
```
```json
{"status":"success","message":"Transfer paused. The copy is still stopping; resume once it has."}
```

Errors (HTTP 400):
- `{"status":"error","message":"Only running transfers can be paused (currently completed)"}`

### POST `/transfer/{transfer_id}/resume`
What it does: resumes a paused transfer, continuing from its partial files.

Goes back through the queue manager, so a resume respects the concurrency limit
and cannot collide with a transfer that claimed the same destination while this
one was paused. If no slot is free the transfer is queued instead of started,
and the message says so.

Auth: required.

Path param:
- `transfer_id`

Output JSON:
```json
{"status":"success","message":"Transfer resumed"}
```
```json
{"status":"success","message":"Transfer resumed and queued"}
```

Errors (HTTP 400):
- `{"status":"error","message":"Only paused transfers can be resumed (currently running)"}`
- `{"status":"error","message":"Another transfer is already syncing to this destination"}`
- `{"status":"error","message":"The copy is still stopping. Resume again in a moment; nothing is lost."}`

### POST `/transfer/{transfer_id}/restart`
What it does: retries a `failed`, `cancelled` or `completed` transfer as a new
`restart` run through the sync engine (section 13): the safety check runs
first, then the queue. The transfer keeps its id, and rsync picks up its
partial files. The safety check's dry run is skipped, with the reason on the
run, when the transfer is a simulation's, a single file, or an Explore plan's
(which copies its own file list and deletes nothing). A restore made before
2.4.6 is refused (it was a transfer then; from 2.4.6 a restore is a Backup
Engine run and has no transfer row).
When the transfer belonged to an earlier run, the webhooks linked to it move
to the new run, which names it as its parent (`parent_relation: "retry"`).

If a sync for the same folder is already open and has not started copying, the
restart joins it instead of copying twice, and that run is told to go now — a
webhook or auto-scanner run released that way counts as a manual sync from
then on.

Auth: required.

Path param:
- `transfer_id`

Output JSON:
```json
{
  "status": "success",
  "message": "Restart requested: the safety check runs first, then the queue.",
  "run_id": "run_3f2a9c1d0b7e"
}
```

Error behavior (HTTP 200, `status: "error"`):
- `Transfer not found`
- `Only a failed, cancelled or finished transfer can be restarted (this one is running).`
- `A restore is run again from the Backups page, where its preview shows what it will replace.`

The response only says the run was opened. A refusal after that — the safety
check stopping it, or the queue refusing it (for example when `BACKUP_PATH` is
not configured) — is recorded on the run and opens an alert; it is not in this
response.

### POST `/transfer/{transfer_id}/delete`
What it does: deletes transfer record from DB (cannot delete running transfer).
A `queued` or `paused` transfer is cancelled first, as
`/transfer/{transfer_id}/cancel` would, so its queue reservation is freed and
its sync run closes as `cancelled`; a `pending` one cannot be cancelled and is
deleted as it is. Files on disk are not touched.

Auth: required.

Path param:
- `transfer_id`

Output JSON:
```json
{"status":"success","message":"Transfer deleted successfully"}
```

Common error:
- `{"status":"error","message":"Cannot delete a running transfer. Please cancel it first."}`

### GET `/transfers/all`
What it does: returns one page of the transfer history, newest first, with
optional filtering and search.

Auth: required.

Query params:
- `limit` (default `50`, capped at `200`)
- `offset` (default `0`) — where the page starts
- `status` (optional exact status filter)
- `statuses` (optional comma-separated list, e.g. `completed,failed,cancelled`)
- `search` (optional) — matches `parsed_title`, `folder_name`, `season_name`,
  `dest_path`, `source_path` or `transfer_id`, case-insensitively and anywhere
  in the value

Output JSON:
```json
{
  "status": "success",
  "transfers": [],
  "total": 0,
  "count": 0,
  "limit": 50,
  "offset": 0,
  "status_counts": {},
  "unfiltered_total": 0
}
```

- `total` — records matching `status`/`statuses`/`search`, across the whole table
- `count` — records on this page
- `status_counts` — matching records per status, so filter controls can show
  their own counts without a request each. Honours `statuses` and `search`;
  ignores `status`, so the counts stay stable as filters change.
- `unfiltered_total` — records matching `statuses` alone, ignoring `status` and
  `search`, for a tab badge that should not move while someone types

Each transfer object carries the listing fields described under
`/transfers/active` below, except `rsync_process_id`, plus `end_time`.

Implementation notes:
- Filtering, searching and paging all happen in SQL. `status` previously
  filtered the page after limiting it, so asking for failed transfers returned
  none whenever the newest `limit` rows happened to be completed.
- Listings never include the `logs` array, only `log_count`. The log body is
  available from `/transfer/{transfer_id}/logs`.

### POST `/transfers/bulk-delete`
What it does: deletes several transfer records at once, either by id or by
re-running a filter on the server.

Auth: required.

Input JSON — either an explicit list:
```json
{ "ids": ["transfer_id_1", "transfer_id_2"] }
```
or every record a filter finds:
```json
{ "all_matching": true, "status": "failed", "statuses": ["completed", "failed"], "search": "example" }
```

`all_matching` re-evaluates the filter here rather than trusting a list of ids,
so "select all" means every match and not only the rows a client had loaded.
When it is set, `ids` is ignored.

Output JSON:
```json
{
  "status": "success",
  "deleted_count": 0,
  "skipped": [],
  "message": "Nothing to delete"
}
```

- `skipped` — ids of transfers left alone because they are still `running`. A
  running transfer has a live rsync process behind it, so its row is never
  deleted; it must be cancelled first.
- In both forms, every `queued` or `paused` transfer among the rows is
  cancelled before anything is deleted, as for a single delete, so its queue
  reservation is freed and its sync run closed.

Deleting `completed` records also removes the sync history that Browse Media
reads, so media those transfers copied will show as not yet synced afterwards.

### GET `/transfers/active`
What it does: returns currently active transfers plus queue state.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "transfers": [],
  "total": 0,
  "queue_status": {
    "max_concurrent": 3,
    "running_count": 0,
    "queued_count": 0,
    "available_slots": 3,
    "running_transfer_ids": [],
    "queued_transfer_ids": [],
    "active_destinations": []
  }
}
```

Each transfer object contains:

| Field | Meaning |
|---|---|
| `id`, `status`, `progress` | Transfer id, lifecycle state, latest rsync line |
| `media_type`, `folder_name`, `season_name` | What is being copied |
| `parsed_title`, `parsed_season` | Cleaned-up title/season for display |
| `operation_type`, `source_path`, `dest_path` | Folder or file, and the paths |
| `start_time`, `paused_at`, `created_at` | When it started, was paused, was queued |
| `queue_reason` | `slot` or `path` for a queued transfer, else null |
| `rsync_process_id` | PID of the running rsync, if any |
| `log_count` | Number of stored log lines (the lines themselves are not included) |
| `is_simulation` | True for rows created by the simulation tool |
| `started_by_kind`, `started_by_name`, `started_by_account_id` | Who started it, as in the activity trail: `admin`, `automated` or `system`, the name as it read then, and the account id when a signed-in person started it. Null on rows from before attribution was recorded |
| `transport` | The route rsync took to the media host: `daemon` (the fast transfer server), `ssh`, or `ssh_fallback` (failed on the fast transfer server, then ran again over SSH). Written when rsync starts; null before that, for a simulation (which never leaves this machine), and on rows from before the column existed |
| `sync_run_id` | The sync run the transfer belongs to (section 13); null on transfers from before the sync engine |
| `progress_percent`, `bytes_transferred`, `total_bytes`, `speed_bps`, `eta_seconds` | Parsed rsync progress; see `database-schema.md` |

Until 2026-10-05 neither listing returned `started_by_*`, `transport` or
`sync_run_id`, and `/transfers/all` did not return `queue_reason` either; the
Transfers page draws all of them, so every transfer there read "not recorded"
for who started it and the fast route never showed.

Implementation notes:
- `queue_status.active_destinations` currently contains the transfer IDs that own reserved destinations, not the normalized path strings themselves.
- The listing query excludes the `logs` column and counts it in SQL, and filters
  by status in SQL rather than reading the whole table. This is why `log_count`
  is present but `logs` is not.

### GET `/transfers/queue/status`
What it does: returns queue state only.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "queue": {
    "max_concurrent": 3,
    "running_count": 0,
    "queued_count": 0,
    "available_slots": 3
  }
}
```

### POST `/transfers/cleanup`
What it does: removes duplicate transfer records by destination path, keeping latest successful one.

Auth: required.

Input: none.

Output JSON:
```json
{
  "status": "success",
  "message": "Cleaned up 3 duplicate transfers",
  "cleaned_count": 3
}
```

---

## 5) Webhook Receiver Endpoints

These are the only endpoints intended to be reachable from outside the trusted
network. They do not take a JWT, but they are not unauthenticated: each is
decorated with `@require_webhook_auth` (`webhook_auth.py`), which enforces an
HMAC `X-DragonCP-Signature` when `WEBHOOK_SECRET` is set and an IP allowlist
when `WEBHOOK_ALLOWED_IPS` is set. They are open only when neither is
configured. See `../features/webhooks/README.md`.

Every stored notification is handed to the sync engine (section 13), whether
automatic sync is on or not, so it always belongs to a run and the answer
carries that run's `run_id`. With automatic sync off for the library, the run
is opened `held` and waits for someone to press Sync on a notification or Go
now on the run. A notification for a folder whose run has not started copying
joins that run; one arriving while the folder is being copied opens a
follow-up run behind the copy.

### POST `/webhook/movies`
What it does: receives Radarr movie webhook, stores notification, hands it to
the sync engine as a `radarr_webhook` run. A Radarr run skips the ready check,
so with auto-sync on it goes straight to the safety check and the queue.

Auth: webhook auth (HMAC signature and/or IP allowlist), not JWT.

Input JSON: Radarr payload (movie import/test event payload).

Special behavior:
- Detects test webhooks (`eventType=Test`, `title=Test Title`, or `testpath`) and returns test success.
- A `Rename` event (Radarr renamed a film) is acknowledged and ignored:
  `{"status":"success","event_type":"Rename","message":"Film renames are not replayed here; nothing was synced"}`.
  Before 2026-10-23 it was read as a download and synced the film again.
- Only a `Download` event (an import or an upgrade) creates the notification record and is submitted to the sync engine.
- Any other event (`Grab`, a file or title delete, `Health`, no event type, …) is written to the activity trail and starts nothing (2.4.2):
  `{"status":"success","event_type":"Grab","ignored":true,"message":"Recorded. Only imports start a sync, so nothing was synced for this Grab event."}`.

Output JSON (auto-sync off):
```json
{
  "status": "success",
  "message": "Webhook received for Example Film. Manual sync required.",
  "notification_id": "movie_42_1759655524",
  "auto_sync": false,
  "run_id": "run_3f2a9c1d0b7e"
}
```

Output JSON (auto-sync on):
```json
{
  "status": "success",
  "message": "Webhook received. Sync started for Example Film (2024).",
  "notification_id": "movie_42_1759655524",
  "auto_sync": true,
  "run_id": "run_3f2a9c1d0b7e"
}
```

With auto-sync on, `auto_sync` reports whether the engine accepted the
request. When it could not work out the folders, `status` is `warning`,
`auto_sync` is `false`, the message is
`Webhook received but auto-sync failed: <reason>`, and `run_id` names the run
recorded as `failed`.

### POST `/webhook/series`
What it does: receives Sonarr series webhook for TV shows.

Auth: webhook auth (HMAC signature and/or IP allowlist), not JWT.

Input JSON: Sonarr payload.

Special behavior:
- Handles test webhook detection.
- Only a `Download` event (an import or an upgrade) is stored and synced. Any
  other event except `Rename` and `Test` is written to the activity trail and
  answered `200` with `"ignored": true` (2.4.2); see `/webhook/movies`.
- If `eventType` is `Rename`, processes rename workflow instead of import sync flow.
  Each file is found here by its old name, or, when that name is not here, by
  its episode in the same season folder; subtitles, `.nfo` and artwork with the
  same name move with it. A file this disk never had is reported `not_here`
  rather than failed, so a run where nothing was here answers `200`, not `400`.
- For import flow, creates the series notification and submits it to the sync
  engine as a `sonarr_webhook` run. With auto-sync on, the run waits in the
  ready check — asking Sonarr whether anything for the season is still
  downloading, or on the fallback wait when Sonarr cannot answer — before the
  safety check and the queue.

Output JSON:
```json
{
  "status": "success",
  "message": "Series webhook received for Example Show Season 1. Sync started for Example Show — Season 01.",
  "notification_id": "tvshows_7_s1_ef1201",
  "auto_sync": true,
  "run_id": "run_3f2a9c1d0b7e"
}
```

The sentence after the first full stop is the engine's: `Sync started for …`
for a new run, `Added to the batch already open for …` when it joined one, or
the follow-up message when the season is being copied. With auto-sync off the
message ends `Manual sync required.` and `auto_sync` is `false`. With auto-sync
on and a request the engine refused, `status` is `warning` and `auto_sync` is
`false`. `Auto-sync scheduled.` is no longer sent.

### POST `/webhook/anime`
What it does: receives Sonarr anime webhook (same logic pattern as series endpoint but `media_type=anime`).

Auth: webhook auth (HMAC signature and/or IP allowlist), not JWT.

Input JSON: Sonarr payload.

Output JSON shape is same pattern as series endpoint, `run_id` included, with
messages starting `Anime webhook received for …`.

---

## 6) Webhook Notification Management Endpoints

### GET `/webhook/notifications`
What it does: returns one page of notifications across movies + series + anime,
newest first.

Auth: required.

Query params:
- `status` (optional exact status filter)
- `media_type` (optional) — `movies`/`movie` selects the Radarr table; anything
  else selects the Sonarr table, with `tvshows` also matching the legacy
  `series` value
- `search` (optional) — matches title, folder or season path, release title,
  requester or notification id in whichever table is being read
- `limit` (default `50`, capped at `200`)
- `offset` (default `0`)

Output JSON:
```json
{
  "status": "success",
  "notifications": [],
  "total": 0,
  "count": 0,
  "limit": 50,
  "offset": 0,
  "status_counts": {},
  "unfiltered_total": 0
}
```

- `total` — notifications matching the filter across both tables
- `count` — notifications on this page
- `status_counts` — matching notifications per status; honours `media_type` and
  `search`, ignores `status`
- `unfiltered_total` — notifications matching `media_type` alone

Each notification carries `media_type` (`movie` for Radarr rows, the stored
value for Sonarr rows) and `display_title` so a caller does not need to know
which table it came from.

Notifications are returned as whole table rows, here and in the other
endpoints that return movie, series or anime notifications, so each also
carries `sync_run_id` — the sync run it rides on now (section 13), `null` for a
notification stored before the sync engine existed — and `sync_attached_at`,
when it joined that run. They carry `requires_manual_sync` and
`manual_sync_reason` too (movie rows since 2026-10-05); the web app shows a
`pending` notification with the flag raised as Manual, and links a
notification's detail to its sync (`/transfers?sync=<sync_run_id>`) when it
has one. Rename
notifications live in a separate table and do not have these columns.

Implementation notes:
- Ordering, paging and counting run across both tables in one query. The
  endpoint used to read each table with the same `limit`, merge in Python and
  re-slice, which could return no more rows than `limit` however far a caller
  paged, and reported `total` as the length of the page it had just built.

### POST `/webhook/notifications/bulk-delete`
What it does: deletes several notifications at once, either by id or by
re-running a filter on the server.

Auth: required.

Input JSON — either an explicit list:
```json
{ "ids": ["notification_id_1", "notification_id_2"] }
```
or every notification a filter finds:
```json
{ "all_matching": true, "status": "failed", "media_type": "tvshows", "search": "example" }
```

Ids are unique across both tables, so a delete by id finds the owning table
without the caller tracking which source a row came from. When `all_matching`
is set, `ids` is ignored.

Output JSON:
```json
{
  "status": "success",
  "deleted_count": 0,
  "message": "Deleted 0 notifications"
}
```

Deleting a notification does not touch media already copied, nor the transfers
that copied it. Deleting a `pending` notification means it can no longer be
synced from the UI.

### GET `/webhook/series/notifications`
What it does: returns only TV series notifications.

Auth: required.

Query params: `status`, `limit`.

Output JSON: `{"status":"success","notifications":[...],"total":N}`

### GET `/webhook/anime/notifications`
What it does: returns only anime notifications.

Auth: required.

Query params: `status`, `limit`.

Output JSON: `{"status":"success","notifications":[...],"total":N}`

### GET `/webhook/notifications/{notification_id}`
What it does: returns one notification by ID (checks movies first, then series/anime).

Auth: required.

Path param:
- `notification_id`

Output JSON:
```json
{
  "status": "success",
  "notification": {}
}
```

Error behavior:
- `404` if not found.

### GET `/webhook/notifications/{notification_id}/json`
What it does: returns raw stored webhook JSON payload for given notification.

Auth: required.

Path param:
- `notification_id`

Output:
- Raw JSON document with `application/json` content type.
- Not wrapped with `status`.

Error behavior:
- `404` if notification or raw data not available.

### POST `/webhook/notifications/{notification_id}/sync`
What it does: syncs a notification by hand, as a `manual` run in the sync
engine (section 13). The ready check is skipped; the safety check and the queue
still apply.

Auth: required.

Path param:
- `notification_id`

Output JSON:
```json
{
  "status": "success",
  "message": "Sync started for Example Film (2024).",
  "run_ids": ["run_3f2a9c1d0b7e"]
}
```

Behaviour:
- The id is looked up in both notification tables, so this endpoint and its
  series and anime twins below accept any notification id. The path no longer
  decides which table is read.
- If the notification's folder has a run that has not started copying, the
  notification joins it, and a run still held or waiting in the ready check is
  told to go now (`Starting … now.`). If another run is copying the folder, a
  follow-up run is opened behind it.
- A notification already `completed` is skipped (`<id>: already synced`), and
  so is one riding on a run that is copying right now (`S01E01: being copied
  right now`): moving it would leave that copy unable to mark it synced.
- `failed` and `cancelled` notifications can be synced again.

Error behavior:
- `400` with `message` when nothing could be synced: the notification does not
  exist (`1 webhook(s) no longer exist`), it was skipped for one of the reasons
  above, or its folders could not be worked out. No `run_ids` in that case.

### POST `/webhook/series/notifications/{notification_id}/sync`
What it does: syncs a series notification by hand.

Auth: required.

Path param:
- `notification_id`

Output JSON: same shape and behaviour as the movie sync endpoint, including
`run_ids`.

### POST `/webhook/anime/notifications/{notification_id}/sync`
What it does: syncs an anime notification by hand.

Auth: required.

Path param:
- `notification_id`

Output JSON: same shape and behaviour as the movie sync endpoint, including
`run_ids`.

### POST `/webhook/series/notifications/sync-batch`
What it does: syncs a whole group of notifications as **one sync run per
folder** — for series and anime, one per season — which is what "Sync all" on
a group calls. Each run is a `manual` run in the sync engine (section 13).

Auth: required.

A series transfer is scoped to the season *folder*, so one run brings the whole
season down. Posting each notification separately produced one transfer per
episode against a single destination — the queue serialised them on the path
conflict and all but the first moved zero bytes.

The grouping is re-derived on the server: each notification's destination
folder is worked out from the notification itself, and notifications with the
same destination form one run. Ids are looked up in both notification tables.
The client does not get to name the folder: the server settles it, including
the folder this disk already keeps the title in. Notifications already `completed` are skipped, and so is any
notification riding on a run that is copying right now; the message names
each one skipped and why. The same joining rules as the single sync endpoint
apply to each folder.

Input JSON — notification ids, as strings:
```json
{"notification_ids": ["tvshows_7_s1_ef1201", "tvshows_7_s1_ef1202", "tvshows_7_s1_ef1203"]}
```

Output JSON:
```json
{
  "status": "success",
  "message": "Sync started for Example Show — Season 01.",
  "transfer_ids": [],
  "run_ids": ["run_3f2a9c1d0b7e"]
}
```

- `run_ids` — one per folder the group covered. Follow them with
  `GET /sync/runs/{run_id}`.
- `transfer_ids` — always an empty list now: each run creates its transfer
  once its safety check passes, after this call has returned.
- `message` joins the outcome for each folder, then the ids skipped and why,
  then `N webhook(s) no longer exist` for ids not found, separated by `; `.

Error behavior:
- `400` when `notification_ids` is missing, empty or not a list
  (`notification_ids must be a non-empty list`), or holds anything other than
  non-empty strings (`notification_ids must be strings`).
- `400` with `status: "error"` when nothing in the group could be synced;
  `message` says why and `run_ids` is still present.
- `500` on an unexpected error.

### POST `/webhook/notifications/{notification_id}/complete`
What it does: manually marks movie notification as completed.

Auth: required.

Path param:
- `notification_id`

Output JSON:
```json
{"status":"success","message":"Movie notification marked as complete successfully"}
```

Error behavior:
- `404` if notification not found.

### POST `/webhook/series/notifications/{notification_id}/complete`
What it does: manually marks series notification as completed.

Auth: required.

Path param:
- `notification_id`

Output JSON: success/error message pattern.

### POST `/webhook/anime/notifications/{notification_id}/complete`
What it does: manually marks anime notification as completed.

Auth: required.

Path param:
- `notification_id`

Output JSON: success/error message pattern.

### POST `/webhook/notifications/{notification_id}/delete`
What it does: deletes movie notification record.

Auth: required.

Path param:
- `notification_id`

Output JSON:
```json
{"status":"success","message":"Notification deleted successfully"}
```

### POST `/webhook/series/notifications/{notification_id}/delete`
What it does: deletes series notification record.

Auth: required.

Path param:
- `notification_id`

Output JSON: success/error message pattern.

### POST `/webhook/anime/notifications/{notification_id}/delete`
What it does: deletes anime notification record.

Auth: required.

Path param:
- `notification_id`

Output JSON: success/error message pattern.

### POST `/webhook/notifications/{notification_id}/dry-run`
What it does: dry-run rsync preview for a movie notification's source/destination.

Auth: required.

Path param:
- `notification_id`

Output JSON:
```json
{
  "status": "success",
  "dry_run_result": {
    "safe_to_sync": true,
    "incoming_count": 0,
    "deleted_count": 0,
    "total_size": "0 B",
    "deletions": [],
    "warnings": []
  }
}
```

### POST `/webhook/series/notifications/{notification_id}/dry-run`
What it does: dry-run rsync preview for a series notification.

Auth: required.

Path param:
- `notification_id`

Output JSON: same `dry_run_result` shape as movie dry-run.

### POST `/webhook/anime/notifications/{notification_id}/dry-run`
What it does: dry-run rsync preview for anime notification.

Auth: required.

Path param:
- `notification_id`

Output JSON: same as series dry-run endpoint.

### GET `/webhook/rename/notifications`
What it does: returns rename-event notifications.

Auth: required.

Query params:
- `status` (optional)
- `media_type` (`tvshows | anime`, optional)
- `limit` (default `50`)

Output JSON:
```json
{"status":"success","notifications":[...],"total":N}
```

Each row carries every `rename_webhook` column, including `trigger_kind`
(`webhook`, `manual` or `scheduled`; NULL on older rows, meaning the webhook),
`triggered_by`, `undone_at` and `sonarr_message`. See
`database-schema.md` for the per-file fields in `renamed_files`.

### GET `/webhook/rename/notifications/{notification_id}`
What it does: returns one rename notification by ID.

Auth: required.

Path param:
- `notification_id`

Output JSON:
```json
{
  "status": "success",
  "notification": {}
}
```

### GET `/webhook/rename/notifications/{notification_id}/json`
What it does: returns raw rename webhook JSON.

Auth: required.

Path param:
- `notification_id`

Output:
- Raw JSON response (`application/json`, no status wrapper).

### POST `/webhook/rename/notifications/{notification_id}/delete`
What it does: deletes rename notification record.

Auth: required.

Path param:
- `notification_id`

Output JSON:
```json
{"status":"success","message":"Rename notification deleted successfully"}
```

### POST `/webhook/rename/notifications/{notification_id}/verify`
What it does: checks whether the files from one rename run are on disk under
their new names right now.

This is a read-only check. It renames nothing, and the result is returned to the
caller only - it is not written back to the rename history row. Running it twice
is free.

Auth: required.

Path param:
- `notification_id`

Input: no body required.

The file list comes from the stored per-file rename results. If those are empty,
the stored raw webhook payload is re-parsed instead, so a run whose results never
persisted can still be checked.

Output JSON:
```json
{
  "status": "success",
  "result": {
    "notification_id": "rename_123_1700000000000",
    "series_title": "Example Show",
    "media_type": "tvshows",
    "status": "partial",
    "total_files": 3,
    "verified_count": 2,
    "failed_count": 1,
    "verified_at": "2026-07-27T10:00:00",
    "files": [
      {
        "previous_name": "old.mkv",
        "expected_name": "new.mkv",
        "local_previous_path": "/media/tv/Example Show/Season 01/old.mkv",
        "local_expected_path": "/media/tv/Example Show/Season 01/new.mkv",
        "actual_name": "new.mkv",
        "actual_path": "/media/tv/Example Show/Season 01/new.mkv",
        "status": "verified",
        "message": "Expected renamed file exists locally"
      }
    ],
    "message": "Verified 2/3 renamed file(s) for Example Show (1 missing)"
  }
}
```

`result.status` is `verified` when every file passed, `failed` when none did, and
`partial` in between. Each entry in `files` is `verified` or `failed`, with one of
these messages:
- `Expected renamed file exists locally` - the file is where it should be
- `File still exists at the previous path` - still under its old name; `actual_path` points at it, so the season needs re-syncing
- `Expected renamed file was not found locally` - neither name is present, usually because the season was never synced to this machine
- `Path traversal rejected: ...` - the path in the payload failed the safety check and was not looked at

Status codes:
- `200` whenever the check ran, **including** when `result.status` is `partial`
  or `failed`. The HTTP code reports whether the check ran, not whether it
  passed. Callers must read `result.status`, not the status code, to know the
  outcome.
- `400` only when there is nothing to verify: the notification exists but has no
  file records and no usable stored payload. Body is
  `{"status":"error","result":{...,"status":"failed","message":"No renamed files are available for verification"}}`.
- `404` when the notification does not exist.
- `500` when the rename service is not wired up, or on an unexpected error.

Files recorded as `not_here` (Sonarr renamed them, this disk never had them)
are left out of the check.

See `../features/renames/README.md` for what the three failure shapes mean in
practice and how the Renames tab presents them.

### POST `/webhook/rename/notifications/{notification_id}/undo`
What it does: puts back the old names of the files one rename run renamed here,
with the subtitles, `.nfo` and artwork that moved with them. Works for runs
started in Explore and for Sonarr's webhook runs. Sonarr's own copies keep their
new names. Under `TEST_MODE` it rehearses: the same checks, and nothing moves.

Auth: required. Served by `routes/renames.py`.

Input: no body.

Output JSON:
```json
{
  "status": "success",
  "notification_id": "rename_manual_1792763743000",
  "restored_count": 3,
  "failed": [],
  "dry_run": false,
  "message": "Put back 3 name(s). Sonarr’s copy keeps its new name."
}
```

A file is put back only when it is still under its new name and nothing has
taken the old one; otherwise it is listed in `failed` with the reason. Sets the
row's `undone_at`.

Errors: `404` the run is not in the history; `409` it was already undone, or a
transfer is writing into the series; `400` nothing in the run changed a file.

---

## 7) Webhook Settings and Connector Endpoints

### GET `/webhook/settings`
What it does: returns webhook auto-sync settings.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "settings": {
    "auto_sync_movies": false,
    "auto_sync_series": false,
    "auto_sync_anime": false,
    "series_anime_sync_wait_time": 60
  }
}
```

### POST `/webhook/settings`
What it does: updates webhook auto-sync settings in app settings storage.

Auth: required.

Input JSON (any subset):
```json
{
  "auto_sync_movies": true,
  "auto_sync_series": false,
  "auto_sync_anime": false,
  "series_anime_sync_wait_time": 120
}
```

Notes:
- `series_anime_sync_wait_time` is clamped to minimum `30`, maximum `900`.
- `series_anime_sync_wait_time` is the sync engine's fallback timer, in
  seconds: it decides when a season's run starts only when Sonarr cannot be
  asked (not connected, not answering, or no TVDB id). When Sonarr answers, its
  own estimate of the time left decides instead. See `timer_due_at` in
  section 13.
- The `auto_sync_*` switches decide whether a webhook's run starts by itself or
  is opened `held` for a person (section 5).

Output JSON:
```json
{"status":"success","message":"Settings updated successfully"}
```

## Connectors

Discord used to be configured through `/discord/settings` and `/discord/test`,
which read and wrote five `DISCORD_*` settings keys. Those endpoints are gone.
Discord is one connector among several now, with named destinations and a
choice of destination per notification.

**No response from any endpoint below ever contains a credential.** Secrets are
stored in `connector_secret`, which has no read path to a response body. What a
client gets instead is `secrets_set` — whether a value exists — which is all a
form needs to show "configured" beside a field it must never be shown. A secret
sent back as the string `<redacted>` on save means "unchanged".

### GET `/connectors`
Every connector this build knows about, configured or not. Driven by the
adapter registry rather than by database rows, so a fresh install still lists
all of them.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "connectors": [
    {
      "id": "discord",
      "display_name": "Discord",
      "description": "Post announcements to Discord channels through webhooks.",
      "capabilities": ["notify"],
      "config_fields": [
        {"name": "app_url", "label": "App URL", "kind": "url",
         "secret": false, "required": false, "placeholder": "http://localhost:5000",
         "description": "Where a message links back to."}
      ],
      "settings_label": "Appearance",
      "settings_description": "How a message looks when it arrives in Discord.",
      "supports_check": false,
      "enabled": true,
      "configured": true,
      "config": {"app_url": "http://localhost:5000"},
      "secrets_set": {},
      "last_check_at": null,
      "last_check_ok": null,
      "last_check_message": null,
      "exists": true,
      "target_noun": "webhook",
      "targets": [
        {"target_id": "tgt_abc123", "connector_id": "discord", "label": "Default",
         "is_default": true, "enabled": true, "last_send_at": null,
         "last_send_ok": null, "last_send_error": null}
      ]
    }
  ]
}
```

Notes:
- `configured` for a notifying connector means "has a default destination", not
  "has credentials" — Discord needs no connector-level credential because a
  webhook URL carries its own.
- `exists` is false until the connector has been saved at least once.
- `settings_label` and `settings_description` name the settings form. Most
  connectors are reached with an address and a key, so theirs say "Connection";
  Discord's holds only presentation and says "Appearance". The client renders
  what it is given rather than assuming.
- `supports_check` is false when there is nothing to reach at connector level.
- A field's `kind` is `text`, `password`, `url`, `boolean`, `number` or
  `choice`. A `choice` also carries `choices` (`[{"value", "label"}]`, in
  order) and `default`, what an unset value means — Sonarr's and Radarr's
  `auto_scanner_mode` is `alert` (Alert only) or `sync`, default `alert`.
  Every field carries both keys; they are empty for the other kinds.

### GET `/connectors/<connector_id>`
One connector, plus its stored routes. `404` for an id no adapter claims.

### POST `/connectors/<connector_id>`
Saves settings. Fields declared `secret` go to `connector_secret`; everything
else goes in the config blob.

Auth: required.

Input JSON (any subset):
```json
{"enabled": true, "config": {"base_url": "http://localhost:8989", "api_key": "..."}}
```

Notes:
- Omitting `enabled` leaves it alone; omitting a config key leaves that key alone.
- A secret sent as `<redacted>` is not written. A secret sent as `""` is deleted.
- A key the connector does not declare is a `400`, naming the key.
- A `choice` field set to anything but one of its values (or `""`) is a `400`
  listing the allowed values; nothing is saved.
- Changing the address or a key clears `last_check_*`: that result described the
  old connection.

### POST `/connectors/<connector_id>/check`
Reaches the service now and reports what happened.

`400` when the connector declares `supports_check: false` — Discord has no
endpoint to reach at this level, and answering `ok` would put a green
"last checked" badge on something nothing checked. Test a webhook instead.

Input JSON (optional): the settings form's values, in the same shape as a save.
They are tested in place of the saved ones and saved nowhere. A secret sent as
`<redacted>` means the saved one, so the stored key never has to reach the
browser. Without a body, the saved settings are tested.
```json
{"config": {"base_url": "http://localhost:8989", "api_key": "<redacted>"}}
```

Output JSON:
```json
{"status": "success", "result": {"ok": true, "message": "Connected to Sonarr 4.0.0", "detail": {}, "unsaved": false}}
```

Notes:
- `unsaved` is true when the address or a key tested differs from what is
  saved. Other fields, such as the auto-scanner switch, do not count.
- Only a test of the saved connection is stored on the connector row as
  `last_check_*`, because that badge describes what is saved.
- The activity log records the result's own message, for example
  `Sonarr test failed: Not configured yet`, marked `(unsaved settings)` when it
  tested the form.
- A key the connector does not declare is a `400`, naming the key.

### POST `/connectors/<connector_id>/targets`
Adds a destination. Only for connectors that can notify — `400` otherwise.

Input JSON:
```json
{"label": "alerts", "credential": "https://discord.com/api/webhooks/...", "make_default": false}
```

Notes:
- `label` is unique per connector and is what the routing table offers by name.
- The credential is validated by the adapter first. Discord requires `https`,
  a host in the Discord set, and `/api/webhooks/` in the path — the server posts
  to whatever is stored, so this is where it is decided where it may be pointed.
- The first destination of a connector always becomes the default.

### PATCH `/connectors/<connector_id>/targets/<target_id>`
Renames, replaces the credential, takes one in or out of service, or makes it
the default. Setting a new default clears the old one in the same transaction.

`mention_ids` (a list of this connector's mention ids; `[]` for nobody) sets
who every message sent here pings, unless a notification's route chooses
others. `400` for an id not in the mention list, or a connector that cannot
ping (`supports_mentions: false`).

### DELETE `/connectors/<connector_id>/targets/<target_id>`
Removes a destination and its credential. If it was the default, the oldest
remaining destination is promoted. Routes pointing at it are cleared to `null`
rather than deleted, so those notifications fall back to the default instead of
going silent.

### POST `/connectors/<connector_id>/targets/<target_id>/test`
Sends a real message to one destination, now, ignoring routing entirely — the
question being asked is "does this webhook work", not "where would a sync
notification go". It pings whoever the webhook pings by default, and the
`message` says so ("…, pinging Admins").

Error behavior: `400` with the service's own explanation, redacted.

### GET `/connectors/events`
The notification catalogue and where each announcement currently goes.

Output JSON:
```json
{
  "status": "success",
  "events": [
    {
      "key": "transfer.failed",
      "label": "Sync failed",
      "description": "A transfer stopped without finishing, with the errors rsync reported.",
      "default_severity": "failure",
      "default_ping": "attention",
      "routes": {
        "discord": {"target_id": "tgt_abc123", "enabled": true, "using_default": false,
                    "ping_when": null, "mention_ids": null}
      }
    }
  ],
  "connectors": [{"id": "discord", "display_name": "Discord", "targets": [], "mentions": []}]
}
```

`default_ping` is when the notification pings until someone chooses otherwise:
`never`, `attention` (only a warning or a failure) or `always`. Reports of
something done (Sync finished, Rename finished, Old backups deleted, Synced
without a stuck download) default to `never`; the rest to `attention`. In a
route, `ping_when: null` means that default and `mention_ids: null` means
whoever the webhook pings; `[]` is nobody.

Every event appears whether or not it has been routed: a notification nobody
can see is a notification nobody can turn off. `using_default` true means no
destination was chosen, which is not a gap — it is the rule that keeps a
notification added in a later version from shipping silent.

### PUT `/connectors/routes`
Saves the routing table.

Input JSON:
```json
{"routes": [
  {"event_key": "transfer.failed", "connector_id": "discord",
   "target_id": "tgt_abc123", "enabled": true},
  {"event_key": "transfer.completed", "connector_id": "discord",
   "target_id": null, "enabled": true}
]}
```

Notes:
- `target_id: null` means "use the connector's default", the same as no row.
- Optional per row: `ping_when` (`never` | `attention` | `always`, or `null`
  for the notification's default) and `mention_ids` (a list, `[]` for nobody,
  or `null` for whoever the webhook pings).
- An unknown event key, an unknown connector, a destination belonging to a
  different connector, an unknown ping rule or a mention not in the list is a
  `400` and nothing is saved for that row.

### POST `/connectors/<connector_id>/mentions`
Adds someone a message can ping, under a name. Only for a connector with
`supports_mentions` (Discord) — `400` otherwise.

Input JSON:
```json
{"label": "Admins", "kind": "role", "value": "112233445566778899"}
```

Notes:
- `kind` is one of the connector's `mention_kinds`: for Discord `role`,
  `user`, `here` or `everyone`. A role or a user needs its Discord ID (digits
  only); `here` and `everyone` need none, and a value sent with them is dropped.
- `label` is unique per connector, case-insensitively.
- Output: `mention_id` and the whole `mentions` list.

### PATCH `/connectors/<connector_id>/mentions/<mention_id>`
Changes the name, kind or ID. Every webhook and route that pings it follows,
because they hold the id, not the Discord ID.

### DELETE `/connectors/<connector_id>/mentions/<mention_id>`
Removes it, and takes it out of every webhook's and route's list. A route that
pinged only this one is left pinging nobody — it does not fall back to its
webhook's pings, because someone chose who that route pings.

### POST `/connectors/<connector_id>/mentions/<mention_id>/test`
Sends a test message to one webhook (`{"target_id": "tgt_abc123"}`; without one,
the default webhook) that pings only this mention, to prove the ping arrives.
`400` with the service's explanation when the message is refused.

How a ping is sent (Discord): the mentions go in the message text above the
card, because Discord never pings from inside one, and `allowed_mentions` is
always sent, naming exactly who may be pinged. Nothing else in a message — a
title that happens to contain `@everyone` — can ping anyone.

### GET `/connectors/<connector_id>/deliveries`
The last hundred announcements this connector handled, newest first. This is
the whole answer to "why didn't I get told about that", which before this
existed required reading the server console.

Output JSON:
```json
{
  "status": "success",
  "deliveries": [
    {"id": 12, "connector_id": "discord", "target_label": "alerts",
     "event_key": "transfer.failed", "title": "Example Show", "ok": true,
     "skipped_reason": null, "status_code": 204, "error": null,
     "duration_ms": 143, "created_at": "2026-08-17 01:20:11"}
  ]
}
```

A row with `ok: false` and a `skipped_reason` was held back deliberately —
the notification is switched off, the destination is out of service, or no
default is set. A row with `ok: false` and an `error` was attempted and failed.

## Jellyfin

What Jellyfin is playing, and DragonCP's own record of every play
(`routes/jellyfin.py`). Read only towards Jellyfin. The connector's `views`
(`["now_playing", "plays"]`) tell the Integrations page to show these tabs
instead of Library, Queue and History.

### GET `/jellyfin/now-playing`
Every stream playing right now, converted ones first. Each call asks Jellyfin
(two calls under two seconds apart share one answer), and when **Record plays**
is on, the answer is also folded into the play record.

Auth: required.

Output JSON:
```json
{
  "success": true,
  "ok": true,
  "state": "ok",
  "recording": true,
  "signed_in": 3,
  "message": "",
  "checked_at": "2026-11-02T10:15:00+00:00",
  "streams": [
    {
      "session_id": "0f1e…",
      "user": {"id": "a1b2…", "name": "alex"},
      "client": "Jellyfin Web", "app_version": "10.11.11",
      "device": {"id": "d1", "name": "Living room TV"},
      "address": "192.168.1.20", "network": "local",
      "item": {"id": "aaaa…", "type": "Episode", "title": "Pilot",
               "series": "Example Show", "series_id": "cccc…",
               "season": 1, "episode": 1, "year": 2021, "runtime_seconds": 1440,
               "path": "/data/tvshows/…", "provider_ids": {"Tvdb": "900001"},
               "poster_id": "cccc…", "poster": "/api/jellyfin/image/cccc…?s=…"},
      "position_seconds": 600, "paused": false,
      "play_method": "Transcode",
      "transcode": {"video": true, "audio": false,
                    "reasons": ["SubtitleCodecNotSupported"],
                    "container": "ts", "video_codec": "h264", "audio_codec": "aac",
                    "width": 1920, "height": 1080, "bitrate": 8000000,
                    "framerate": null, "audio_channels": null,
                    "hardware": "nvenc", "progress": null, "method": "Transcode"},
      "source": {"container": "mkv",
                 "video": {"codec": "hevc", "width": 1920, "height": 1080,
                           "bit_depth": 10, "range": "SDR", "…": "…"},
                 "audio": {"codec": "aac", "channels": 2, "language": "jpn", "…": "…"},
                 "subtitle": {"codec": "ass", "language": "eng", "external": false, "…": "…"}}
    }
  ]
}
```

Notes:
- `state` is `ok`, `off` (Jellyfin switched off or not set up) or
  `unreachable` (with `message` saying why). `ok` is true only for `ok`.
- `play_method` is Jellyfin's: `DirectPlay`, `DirectStream` or `Transcode`.
  `transcode` is null for a direct play. `transcode.video`/`audio` say what is
  being converted; null when Jellyfin did not say.
- `network` is `local` for private, loopback, link-local and tailnet
  (100.64.0.0/10) addresses, `remote` otherwise, empty when unknown.
- `poster` is a signed address on this app (see the image endpoint below).

### GET `/jellyfin/library-scan`
Each of DragonCP's library folders and the Jellyfin library that is scanned
when files arrive in it (2.4.5). Reads Jellyfin's library list; starts nothing.

Auth: required.

Response:
```json
{
  "success": true,
  "connected": true,
  "on": true,
  "test_mode": false,
  "message": "",
  "folders": [
    {"folder": "movies", "library": "Movies", "why_not": ""},
    {"folder": "tv_shows", "library": "Shows", "why_not": ""},
    {"folder": "cartoons", "library": null,
     "why_not": "no Jellyfin library has a folder named like \"cartoons\""}
  ]
}
```

- `connected` is false with Jellyfin switched off or not set up; `on` is the
  "Scan the library when files arrive" switch.
- `folder` is the last name of the library folder on this disk. `library` is
  Jellyfin's name for the library, or null with the reason in `why_not`.
- `message` says why there are no folders: Jellyfin off, or not answering.
- 503 when the app has no refresher.

### GET `/jellyfin/plays`
Recorded plays, newest first. Reads DragonCP's own table, so it answers with
Jellyfin switched off or down.

Auth: required.

Query: `limit` (1–200, default 50), `offset`, `user` (exact name), `converted`
(`1`: converted plays only, `0`: the others), `q` (title, series, device or
app; up to 100 characters).

Output JSON:
```json
{
  "success": true,
  "recording": true,
  "total": 1,
  "users": ["alex", "sam"],
  "plays": [
    {"id": 7, "source": "live", "user": "alex", "client": "Jellyfin Web",
     "app_version": "10.11.11", "device": "Living room TV",
     "address": "192.168.1.20", "network": "local",
     "item": {"id": "aaaa…", "type": "Episode", "title": "Pilot",
              "series": "Example Show", "series_id": "cccc…", "season": 1,
              "episode": 1, "year": 2021, "runtime_seconds": 1440,
              "poster": "/api/jellyfin/image/cccc…?s=…"},
     "started_at": "2026-11-02T10:05:00+00:00",
     "last_seen_at": "2026-11-02T10:29:00+00:00",
     "ended_at": "2026-11-02T10:29:00+00:00",
     "watched_seconds": 1380, "reached_seconds": 1440, "finished": true,
     "play_method": "Transcode", "video_converted": true, "audio_converted": false,
     "reasons": ["SubtitleCodecNotSupported"],
     "transcode": {"…": "the latest conversion details, as on now-playing"},
     "source_media": {"…": "the file's tracks, as on now-playing"}}
  ]
}
```

Notes:
- `ended_at` is null while the play is still going.
- `play_method` is the heaviest seen during the play; `reasons` every reason
  seen, not only the first.
- `finished` is true once the play reached 90% of the runtime.
- `users` is everyone with a recorded play, most recent first, for the filter.

### GET `/jellyfin/image/<item_id>?s=<signature>&w=<width>`
One item's poster, fetched from Jellyfin and scaled there (`w` 60–600, default
240). Cached by the browser for a day.

Auth: **none** — an `<img>` cannot send the sign-in token. The `s` signature
(an HMAC of the item id with the app's secret key) is the guard: only item ids
this app put in a signed-in response are served. Anything else is `404`: a bad
signature, an id that is not 32 hex digits, Jellyfin off, or no image.

---

## Seerr

Seerr's admin side: requests, where approved ones have got to, and issues
(`routes/seerr.py`, `services/seerr/`). The connector's `views`
(`["requests", "issues"]`) give it its own tabs. Every answer names people by
an id and a display name only; Seerr's e-mail addresses and tokens never
leave the server.

Reads: auth required. Changes (`POST`): auth required, and on a test instance
(TEST_MODE on) refused with `403` until the connector's **Allow changes from
this instance** is on. Every change, failure and refusal is in the activity
log (`seerr.request_approve`, `seerr.request_decline`, `seerr.request_retry`,
`seerr.issue_comment`, `seerr.issue_resolve`, `seerr.issue_reopen`).

A refusal answers `{"success": false, "error": "…", "message": "…"}` with
`400` (bad input), `403` (changes off here), `409` (Seerr off, or the request
is no longer waiting) or `502` (Seerr said no or did not answer).

### GET `/seerr/summary`
Counts for the tabs and the sidebar, whether this instance may change things,
and the webhook's state. Counts are kept for a minute.

```json
{
  "success": true,
  "state": "ok",
  "message": "",
  "requests": {"pending": 2, "processing": 4, "approved": 4, "declined": 0,
               "completed": 184, "available": 0, "total": 190, "movie": 70, "tv": 120},
  "issues": {"open": 3, "closed": 29, "total": 32, "video": 1, "audio": 0,
             "subtitles": 2, "others": 0},
  "can_change": false,
  "why_not": "This is a test instance, so changes in Seerr are off. …",
  "test_mode": true,
  "polling": false,
  "webhook": {"password_set": true, "last_at": "2026-11-02T10:15:00Z",
              "last_type": "MEDIA_PENDING", "path": "/api/webhook/seerr"}
}
```

`state` is `ok`, `off` (switched off or not set up) or `unreachable` (with
`message`); `requests` and `issues` are null unless `ok`.

### GET `/seerr/requests`
Query: `view` (`waiting` default, `progress`, `failed`, `done`, `all`),
`type` (`all`, `movie`, `tv`), `sort` (`added` default, `modified`), `user`
(a Seerr user id), `take` (1–100, default 20), `skip`.

```json
{
  "success": true, "state": "ok", "message": "", "total": 1,
  "can_change": true, "why_not": "",
  "requests": [{
    "id": 5, "status": "approved", "type": "tv", "is4k": false,
    "title": {"tmdb_id": 900001, "tvdb_id": 800001, "type": "tv",
              "name": "Example Show", "year": 2024,
              "poster": "https://image.tmdb.org/t/p/w185/…"},
    "jellyfin_id": null,
    "seasons": [{"number": 1, "state": "available", "episodes_total": 8,
                 "episodes_here": 8, "downloading": false, "syncing": false},
                {"number": 2, "state": "processing", "episodes_total": 10,
                 "episodes_here": null, "downloading": false, "syncing": true}],
    "requested_by": {"id": 2, "name": "alex"},
    "requested_at": "2026-10-24T09:00:00Z",
    "decided_by": {"id": 1, "name": "owner"},
    "updated_at": "2026-10-25T09:00:00Z",
    "profile": "HD-1080p",
    "stage": {"key": "syncing", "label": "Syncing here", "tone": "brand",
              "detail": "45% · 4 minutes left", "percent": 45},
    "steps": [{"key": "approved", "state": "done"}, {"key": "download", "state": "done"},
              {"key": "sync", "state": "active"}, {"key": "jellyfin", "state": "active"}],
    "download": null,
    "sync": {"state": "syncing", "percent": 45, "eta_seconds": 240, "seasons": [2],
             "at": "2026-11-02T09:00:00Z"},
    "actions": [],
    "requested_ago_seconds": 777600
  }]
}
```

Notes:
- `stage.key`: `waiting`, `declined`, `failed`, `removed`, `in_jellyfin`,
  `held`, `syncing`, `downloading`, `arrived`, `sync_failed`, `partly`,
  `synced`, `searching` (with `stuck` true after 3 days). `tone` is one of
  `ok`, `warn`, `crit`, `brand`, `info`, `muted`.
- `steps[].state`: `done`, `active`, `waiting`, `problem`, `todo`.
- `download` (from Seerr's copy of the Sonarr/Radarr queue): `state`
  (`downloading`, `importing`, `paused`, `queued`, `warning`), `percent`,
  `eta_seconds`, `downloads`, `episodes`, `seasons`.
- `download` and `sync` count only the requested seasons of a series (plus
  anything that names no season).
- `sync` (from DragonCP's arrivals and transfers since the request): `state`
  (`held` with `reason`, `syncing`, `arrived`, `failed`, `synced`) and
  `seasons`, the seasons in that state. A failure stays until the same season,
  or the whole series, syncs later.
- `episodes_here` is Jellyfin's count of episodes with files, when Jellyfin is
  connected and the series is not finished; null otherwise.
- `actions`: `["approve", "decline"]` while waiting, `["retry"]` when failed.

### GET `/seerr/requests/<id>`
One request, in the same shape, as `{"success": true, "request": {…}}`.

### GET `/seerr/requests/<id>/options`
What can be changed before approving. Makes Seerr ask that Sonarr or Radarr
(on the remote server) live; the page only asks when "Change, then approve"
opens. Query: `server` (another server's id, to list its choices).

```json
{
  "success": true, "service": "sonarr",
  "servers": [{"id": 0, "name": "Sonarr", "is_default": true}],
  "server_id": 0,
  "profiles": [{"id": 4, "name": "HD-1080p"}, {"id": 6, "name": "Ultra-HD"}],
  "root_folders": [{"path": "/data/media/tv", "free_bytes": 2400000000000}],
  "current": {"profile_id": 4, "root_folder": "/data/media/tv"},
  "seasons": [{"number": 1, "episodes": 8, "requested": true, "available": false}]
}
```

### POST `/seerr/requests/<id>/approve` · `/decline` · `/retry`
Approve or decline a waiting request; retry a failed one. The request is read
again first: if it is no longer waiting (or failed, for retry), `409` with
"This request is already approved in Seerr now."

Input (approve only, optional):
```json
{"changes": {"server_id": 0, "profile_id": 6, "root_folder": "/data/media/tv", "seasons": [1, 2]}}
```
Seerr's edit replaces every field, so the server sends the request's current
values for anything not changed; nothing is sent when nothing changed. Output:
`{"success": true}`.

### GET `/seerr/issues`
Query: `view` (`open` default, `resolved`, `all`), `sort` (`added`,
`modified`), `user` (reporter's Seerr id), `take`, `skip`.

```json
{
  "success": true, "state": "ok", "message": "", "total": 1,
  "can_change": true, "why_not": "",
  "issues": [{
    "id": 11, "type": "subtitles", "status": "open",
    "title": {"tmdb_id": 900001, "tvdb_id": 800001, "type": "tv",
              "name": "Example Show", "year": 2024, "poster": ""},
    "jellyfin_id": "cccc…", "season": 1, "episode": 2,
    "reported_by": {"id": 3, "name": "sam"},
    "reported_at": "2026-11-02T08:00:00Z", "updated_at": "2026-11-02T09:00:00Z",
    "modified_by": null,
    "message": "The subtitles are out of sync.",
    "replies": 1,
    "comments": [{"id": 1, "by": {"id": 3, "name": "sam"},
                  "message": "The subtitles are out of sync.", "at": "2026-11-02T08:00:00Z"},
                 {"id": 2, "by": {"id": 1, "name": "owner"},
                  "message": "Looking into it.", "at": "2026-11-02T09:00:00Z"}]
  }]
}
```

`type`: `video`, `audio`, `subtitles`, `other`. `season`/`episode` are null
for the whole title (Seerr's 0).

### GET `/seerr/issues/<id>`
One issue: `{"success": true, "issue": {…}, "can_change": true, "why_not": ""}`.

### POST `/seerr/issues/<id>/comment`
Input: `{"message": "Swapped the file, try again.", "resolve": false}`. Up to
2000 characters, not empty. With `resolve` true the issue is resolved after
the reply. The reply shows in Seerr under the API key's account (Seerr's
owner).

### POST `/seerr/issues/<id>/resolve` · `/reopen`
Output: `{"success": true}`.

### GET `/seerr/users`
`{"success": true, "users": [{"id": 2, "name": "alex"}]}`, for the filters.

### POST `/webhook/seerr`
Seerr's webhook (Settings → Notifications → Webhook).

Auth: **no sign-in**. Seerr sends the connector's **Webhook password** in
`Authorization` (exactly, or as `Bearer …`). `403` while Seerr is off in
DragonCP or no password is set; `401` for a wrong password. The body is only
read for `notification_type`, to say which tab changed; nothing in it is
stored or trusted. A valid call drops every kept Seerr answer and emits the
socket event `seerr_changed` (`{"kind": "request" | "issue" | "test"}`).

---

## Prowlarr

Search every indexer and see which are healthy (`routes/prowlarr.py`,
`services/prowlarr/`). The connector's `views` (`["search", "indexers"]`)
give it its own tabs. Behaviour: [Prowlarr](../features/prowlarr/README.md).

Every endpoint needs a sign-in. No answer carries Prowlarr's API key, a
download or magnet address, or a release's guid; a release is named by its
search id and its number in that search. Sending a release (`grab`) is
refused with `403` on a test instance until **Allow sending releases from
this instance** is on, and every send, failure and refusal is in the activity
log as `prowlarr.grab`.

A refusal answers `{"success": false, "error": "…", "message": "…"}` with
`400` (bad input), `403` (sending off here), `404` (no such release), `410`
(the search expired: search again), `502` (Prowlarr said no or did not
answer) or `503` (Prowlarr off or not set up).

### GET `/prowlarr/overview`
Indexers, health warnings and download clients, kept for 30 seconds
(`?fresh=1` asks Prowlarr now).

```json
{
  "success": true,
  "state": "ok",
  "version": "1.30.2",
  "indexers": [{
    "id": 1, "name": "Alpha", "definition": "alpha", "protocol": "torrent",
    "privacy": "private", "enabled": true, "priority": 25,
    "state": "ok | failing | paused | off",
    "paused_until": null, "failing_since": null, "last_failure": null,
    "site": "https://alpha.example/",
    "categories": [{"id": 2000, "name": "Movies"}],
    "category_tree": [{"id": 2000, "name": "Movies", "subs": [2040]}],
    "search_types": ["search", "tvsearch", "movie"],
    "stats": {"queries": 812, "grabs": 40, "failed_queries": 9,
              "failed_grabs": 0, "avg_ms": 640, "failure_rate": 0.011}
  }],
  "health": [{"source": "IndexerStatusCheck", "level": "warning",
              "message": "…", "wiki_url": "https://…"}],
  "download_clients": [{"id": 1, "name": "Client", "protocol": "torrent",
                        "enabled": true, "priority": 1, "kind": "qBittorrent"}],
  "stats_days": 30, "stats_available": true, "read_at": "2026-11-06T09:00:00Z",
  "can_grab": true, "why_not": ""
}
```

`state` is `off` (with `message`) when Prowlarr is off or not set up in
DragonCP, `error` when it did not answer.

### POST `/prowlarr/indexers/<id>/test`
Prowlarr's own test of one indexer. `{"success": true, "message": "…",
"duration_ms": 900}`, or a refusal with Prowlarr's reason.

### POST `/prowlarr/search`
Body:

```json
{"query": "Example Show", "type": "search | tvsearch | movie | music | book",
 "scope": "all | torrent | usenet | picked", "indexer_ids": [1, 4],
 "categories": [5000], "season": "1", "episode": "2",
 "imdb_id": "tt0000000", "tvdb_id": "123", "tmdb_id": "456", "fresh": false}
```

`indexer_ids` only with `scope: picked`. Season and episode only with
`tvsearch`; ids only with `tvsearch` or `movie`. Answers
`{"success": true, "search_id": "…", "reused": false}`. `reused` is true when
the same search was started in the last 5 minutes and `fresh` was not set.

### GET `/prowlarr/search/<search_id>?cursor=<n>`
What the search has found since `cursor` (0 for everything):

```json
{"success": true, "search": {
  "id": "…", "query": "…", "type": "tvsearch", "categories": [5000],
  "running": true, "started": "…Z", "finished": null,
  "indexers": [{"id": 1, "name": "Alpha", "protocol": "torrent",
                "state": "waiting | done | failed | skipped",
                "count": 30, "ms": 1040, "error": null}],
  "total": 62, "cursor": 62,
  "releases": [{"id": 0, "title": "…", "size": 1500000000,
                "published": "…Z", "grabs": 100, "files": 1,
                "seeders": 41, "leechers": 2, "protocol": "torrent",
                "indexer_id": 1, "indexer": "Alpha", "categories": ["TV/HD"],
                "category_ids": [5040], "flags": ["freeleech"],
                "info_url": "https://…", "info_hash": "…",
                "imdb_id": null, "tmdb_id": null, "tvdb_id": null,
                "can_download": true, "can_magnet": true, "grabbed": false}],
  "grabbed": [3]
}}
```

Pass the answer's `cursor` back next time. `410` once the search is
forgotten (25 minutes, or a restart).

### POST `/prowlarr/search/<search_id>/releases/<n>/grab`
Body `{"download_client_id": 1}` (optional; Prowlarr's default otherwise).
`{"success": true, "message": "Sent to Client"}`.

### GET `/prowlarr/search/<search_id>/releases/<n>/route`
Where the release lands and whether Sonarr or Radarr imports it from there.
Reads only, from Prowlarr, Sonarr and Radarr. Before a send:

```json
{"success": true,
 "connected": ["sonarr", "radarr"], "family": "sonarr",
 "clients": [{"id": 1, "name": "qBittorrent", "category": "tv-sonarr",
              "how": "mapped | default | none",
              "watchers": [{"app": "sonarr", "label": "Sonarr", "client": "qBit",
                            "imports": true, "everything": false}]}],
 "readings": [{"app": "sonarr", "label": "Sonarr",
               "state": "matched | unmatched | unreadable | error",
               "title": "Example Show", "year": 2020, "season": 1,
               "episodes": [2], "absolute": [], "full_season": false,
               "anime": false, "other_title": false, "found": 1, "have": 0}],
 "sent": null, "tracking": []}
```

`clients` are Prowlarr's enabled clients for the release's kind, best
priority first. `family` is the app the release's category belongs to (TV:
Sonarr, Movies: Radarr). After a send, `sent` is `{"client_id", "at"}` and
`tracking` has one row per watching app:
`{"app", "label", "state": "imported | queued | not_seen | error", "verdict",
"why", "known", "stuck", "progress", "message"}`. Each name is read once per
app for 10 minutes; tracking is reused for 10 seconds.

### GET `/prowlarr/search/<search_id>/releases/<n>/magnet`
`{"success": true, "magnet": "magnet:?…"}`. `400` for usenet, or when the
indexer gives a .torrent file rather than a magnet link.

### GET `/prowlarr/search/<search_id>/releases/<n>/file`
The .torrent or .nzb as an attachment (`Cache-Control: no-store`). When
Prowlarr answers with a magnet link instead, `{"success": true, "magnet": …}`.

---

## Media tools

Which media tools each machine has, and one file's basic information
(`routes/media_tools.py`, `services/media_tools/`). Behaviour:
[Media tools](../features/media-tools/README.md).

Every endpoint needs a sign-in. Everything is read only, on both machines. A
refusal answers `{"success": false, "error": "…", "message": "…"}` with `400`
(bad input, or a tool that is not a reader), `403` (a path outside the library
folder), `404` (unknown machine or library, or no such file), `409` (no folder
set for the library, the tool is not installed, or the remote server cannot be
reached: the message says which), `429` (another file is being read on that
machine) or `502` (the remote server did not answer).

### GET `/media-tools`
The last check on each machine. Runs nothing.

```json
{
  "success": true,
  "local": {
    "side": "local", "label": "Media server",
    "state": "not_checked | ready | limited | not_ready | unavailable",
    "summary": "MKVToolNix 98.0 reads your media here; not installed or not working: ffprobe, ffmpeg.",
    "checked_at": "2026-11-14T15:00:05+00:00", "checking": false,
    "tools": [{
      "name": "mkvmerge", "family": "MKVToolNix", "role": "read | write | helper",
      "purpose": "…", "required": true, "install": "sudo apt install mkvtoolnix",
      "found": true, "path": "/usr/bin/mkvmerge", "version": "98.0",
      "version_text": "mkvmerge v98.0 (…) 64-bit",
      "state": "ok | missing | broken", "error": null, "note": null
    }],
    "helpers": [{"name": "nice", "…": "same shape as a tool"}],
    "samples": [{
      "library": "tvshows", "label": "TV Shows",
      "file": "Example Show (2024)/Season 01/Example Show - S01E01 - Pilot.mkv",
      "size": 1798560092, "problem": null,
      "writable": true, "links": 1,
      "reads": [{"tool": "mkvmerge", "tool_version": "98.0", "ok": true,
                 "seconds": 0.114, "error": null, "info": {"…": "as in probe"}}]
    }]
  },
  "remote": {"…": "same shape, plus", "session": {"connected": false, "configured": true}}
}
```

`writable` and `links` are on media-server samples only. `links` above 1 means
the file has another hard link on the disk. Backups makes none (2.4.6).

### POST `/media-tools/check`
`{"side": "local" | "remote", "auto": false}`. Finds the tools and reads one
file per library with every reader found. Answers `{"success": true,
"result": <one side, as above>}`.

- `auto: true` is the page asking by itself. On the remote server it uses the
  browse session only when that session is already open. Otherwise the answer
  is `state: "not_checked"`, and nothing is attempted.
- Without `auto`, the remote check opens the browse session under its usual
  rules. When that is not possible, `state` is `unavailable` and `summary` is
  the session's reason.
- A remote check within 30 s of the last one returns the last result with
  `"throttled": true` and `"next_check_at"`.

### POST `/media-tools/probe`
`{"side": "local" | "remote", "library": "movies | tvshows | anime", "path":
"<relative to the library folder>", "tool": "mkvmerge | ffprobe | mediainfo"
(optional), "raw": false}`. The reader is picked by extension unless named.
With `raw: true` the tool's own JSON comes back too, as `raw`. When no check
has run since DragonCP started, the first probe on a server only looks up the
tools (one command), not the sample reads. Explore's **What's inside** window
calls this once per server for each file it opens.

```json
{
  "success": true, "side": "remote", "library": "tvshows",
  "path": "Example Show/Season 01/Example Show - S01E01.mkv", "size": 2276033364,
  "tool": "mkvmerge", "tool_version": "100.0", "ok": true, "seconds": 0.104,
  "error": null,
  "info": {
    "container": "Matroska", "title": null, "duration_seconds": 2201.074,
    "tracks": [{"index": 1, "type": "audio", "codec": "E-AC-3", "format": "DD+",
                "language": "eng", "language_ietf": "en", "name": null,
                "default": true, "forced": false, "hearing_impaired": null,
                "visual_impaired": null, "commentary": null, "original": true,
                "channels": 6, "width": null, "height": null, "frame_rate": null,
                "hdr": null, "bitrate": 640000}],
    "counts": {"video": 1, "audio": 1, "subtitles": 4},
    "attachments": 0, "fonts": 0, "chapters": 5, "errors": [], "warnings": []
  }
}
```

`type` is `video | audio | subtitles | other`. A value the tool does not report
is `null`. MediaInfo, for one, does not count attachments or fonts and has no
hearing-impaired flag. `format` is the name a person knows (`HEVC`, `H.264`,
`DD+`, `TrueHD Atmos`, `SRT`, `ASS`, `PGS`); `codec` is the tool's own.
`hdr` (video only) is `HDR10`, `HDR10+`, `HLG`, `Dolby Vision` or `null`;
mkvmerge reads only the colour information, so a Dolby Vision file with an
HDR10 base says `HDR10` there. `bitrate` is bits a second; `language_ietf`
comes from mkvmerge only (`es-419`, `pt-BR`). `ok: false` with
`error` means the tool ran but its answer could not be used. The status is
still `200`.

### Track edits

Tidy track names and remove subtitle tracks in the media server's library
(Explore → Edit tracks). The only media tools endpoints that write. How each
choice works: [Media tools → Edit tracks](../features/media-tools/README.md#edit-tracks).
Errors: `{"success": false, "error", "message"}` with `400` (a bad request),
`404` (unknown library or job), `409` (a sync is copying into the title,
another edit is running, a file changed since the preview, nothing to undo).

#### POST `/media-tools/edits/preview`

What an edit would do. Reads every file (`mkvmerge -J`), writes nothing.

```json
{
  "library": "tvshows",
  "paths": ["Example Show (2024)/Season 01/Example Show (2024) - S01E01 - Pilot.mkv"],
  "recipe": {
    "names": {"video": "clear", "audio": "clean", "subtitles": "rewrite"},
    "title": "clean",
    "channels": false,
    "words": ["GROUP"],
    "replace": [{"find": "subs", "replace": "", "regex": false}],
    "remove": ["French|full", "English|sdh"]
  },
  "overrides": {"Example Show (2024)/Season 01/…S01E01 - Pilot.mkv": {"<track uid>": {"name": "English", "remove": false}}}
}
```

- `paths`: relative to the library folder, up to 300, all in one series or
  film folder.
- `names`: per track type `keep`, `clean`, `rewrite` (audio and subtitles
  only) or `clear`. `title`: `keep` or `clear`. `replace`: up to 5 rules.
- `remove`: subtitle groups, `<Language>|<kind>` with kind `full`, `forced`,
  `signs`, `sdh` or `commentary`, as `subtitle_groups` lists them.
- `overrides`: per file, per track key (its UID): a name (`null` clears it)
  and/or `remove`.

Answer (`200`):

```json
{
  "success": true,
  "library": "tvshows", "library_label": "TV Shows", "folder": "Example Show (2024)",
  "files": [{
    "path": "…", "name": "…", "size": 1200000000, "mtime": 1763190000, "links": 1,
    "blocked": null, "action": "propedit", "why": null,
    "title": {"old": "Example.Show.S01E01-GROUP", "new": null, "changed": true},
    "tracks": [{"key": "4516974618681031320", "id": 2, "uid": 4516974618681031320,
                "type": "subtitles", "format": "SRT", "language": "eng", "language_ietf": "en",
                "language_name": "English", "channels": null, "default": true, "forced": false,
                "hearing_impaired": false, "old_name": "[GROUP] English", "new_name": "English",
                "changed": true, "remove": false, "group": "English|full", "overridden": false}],
    "renames": 1, "removals": 0, "duration_seconds": 1420.5
  }],
  "subtitle_groups": [{"key": "French|full", "language": "French", "kind": "full",
                       "kind_label": "Full", "files": 24, "tracks": 24, "default_tracks": 0,
                       "checked": true}],
  "suggestions": [{"word": "GROUP", "files": 24, "ticked": true, "source": "release group"}],
  "totals": {"files": 24, "blocked": 0, "changed_files": 24, "renames": 72, "title_changes": 24,
             "removals": 24, "propedit_files": 0, "remux_files": 24,
             "remux_bytes": 26100000000, "remux_seconds": 174},
  "free_bytes": 812000000000,
  "blocker": null,
  "test_mode": false,
  "tools": {"mkvmerge": "98.0", "mkvpropedit": "98.0"}
}
```

`action` is `none`, `propedit` (in place) or `remux` (a new file; `why`
`remove` or `linked`). `blocked` says why a file cannot be edited. `blocker`
says why Apply cannot run at all. `source` is `release group`, `credit`
(in brackets or after `@`), `saved`, `track names` or `yours`.

#### POST `/media-tools/edits`

The preview's body plus `stamps`, each file's `{"size", "mtime"}` from the
preview. Answers `202` with the job at once; the files are edited in the
background. Ticked words are saved; offered ones left unticked are forgotten.

#### GET `/media-tools/edits/<job_id>`

```json
{
  "success": true,
  "job": {
    "id": "a1b2c3d4e5f6", "library": "tvshows", "folder": "Example Show (2024)",
    "kind": "apply", "undo_of": null, "dry_run": false, "status": "running",
    "started_at": "2026-11-15T10:07:58+00:00", "finished_at": null, "actor": "admin",
    "total": 24, "done": 5, "failed": 0, "skipped": 0,
    "current": {"path": "…S01E06….mkv", "progress": 42},
    "summary": null, "undone_by": null, "can_undo": false,
    "recipe": {"names": {"video": "clear", "audio": "clean", "subtitles": "clean"},
               "title": "clean", "channels": false, "words": ["GROUP"],
               "replace": [], "remove": ["French|full"]},
    "files": [{"path": "…", "name": "…", "action": "remux", "status": "done",
               "message": "Rename 3 tracks, remove 1 subtitle track (rewritten; the original is kept in Backups)."}]
  }
}
```

`status`: `running`, `done`, `partial` (some failed or skipped) or `failed`.
A file's `status`: `waiting`, `running`, `done`, `failed`, `skipped` (changed
since the preview or the edit) or `rehearsed` (test mode). `recipe` (2.4.5) is
what an apply chose, in the shape the preview takes, so the same edit can be
made again; `null` for an undo. A file's `path` and `name` in an undo are
where the file is now, which differs from the edit's when it was renamed since.

#### POST `/media-tools/edits/<job_id>/undo`

Starts a job (`kind: "undo"`, `202`) that puts back what `job_id` changed:
old names with `mkvpropedit`, a rewritten file from its copy in Backups.

#### GET `/media-tools/edits?library=<id>&folder=<title folder>`

The title's last 5 jobs, newest first, each shaped as above.

---

## Media index: titles

Every show and film on the media server, with its TMDB id
(`routes/media_titles.py`, `services/media_titles.py`, table `media_title`).
Behaviour: [Media index](../features/media-index/README.md#titles-and-scan-folders).

Every endpoint needs a sign-in. Reading never walks the disk or asks TMDB. A
refusal answers `{"success": false, "error": "…", "message": "…"}` with `400`
(bad input), `404` (no such title, or TMDB has no such entry), `409` (no TMDB
key is set, or another title already has that TMDB id), `502` (TMDB did not
answer) or `503` (the service is not set up).

A title, wherever one appears:
```json
{"id": 12, "source": "local", "media_type": "movies",
 "folder": "Example Film (2024)", "title": "Example Film", "year": 2024,
 "in_service": false,
 "tmdb": {"kind": "movie", "id": 11, "name": "Example Film", "year": 2024,
          "matched_by": "auto", "matched_at": "2026-11-27T09:00:00", "picked_by": null,
          "poster": "/abc123.jpg"},
 "tmdb_none": false, "searched_at": null}
```
`source` is `sonarr`, `radarr` or `local`; `tmdb` is null without an id;
`matched_by` is `radarr`, `sonarr`, `auto` or `admin`; `tmdb_none` means a
person said it is not on TMDB. `tmdb.poster` is TMDB's poster path, null
when TMDB has none or it has not been looked up yet; the picture is
`https://image.tmdb.org/t/p/<width><path>` (the page uses `w92` and `w154`).

### GET `/media-titles`
Counts and the scan's state. The counts cover titles with a folder on the
media server only (`presence` `local`); titles only in Sonarr's or Radarr's
list are left out, as they are from the list below.
```json
{"success": true,
 "summary": {"total": 435, "by_source": {"local": 185, "radarr": 107, "sonarr": 143},
             "by_type": {"movies": 260, "tvshows": 95, "anime": 80},
             "tmdb": {"matched": 250, "by": {"radarr": 107, "sonarr": 143},
                      "needs_pick": 0, "waiting": 185, "none": 0, "split": 1}},
 "splits": [{"tmdb": {"kind": "tv", "id": 4242, "name": "Example Show", "year": 2020,
                      "poster": "/abc123.jpg"},
             "titles": [{"id": 40, "folder": "Example Show (2020)", "media_type": "tvshows",
                         "source": "local"},
                        {"id": 7, "folder": "Example Show", "media_type": "tvshows",
                         "source": "sonarr"}]}],
 "scan": {"running": false, "phase": "done", "started_at": "…", "finished_at": "…",
          "started_by": "admin", "done": 185, "total": 185,
          "result": {"catalogues": {"sonarr": 143, "radarr": 107},
                     "folders": {"ok": true, "folders": 414, "added": 0, "learned": 16,
                                 "typed": 0, "forgotten": 0},
                     "tmdb": {"total": 185, "matched": 150, "needs_pick": 35, "failed": 0},
                     "posters": {"total": 250, "found": 248, "none": 2, "failed": 0}},
          "error": null},
 "tmdb_key": true}
```
`needs_pick`: looked up, no single clear match. `waiting`: not looked up yet.
`split`: titles with no TMDB id because another folder here holds their show.
`splits` names them: per TMDB entry, the title holding it first, then the
folders that were refused it or lost it (one show in two folders, or a wrong
match on one of them). `result.tmdb.split` counts the scan's lookups that
found such a show; they are asked again each scan, never searched by name.
`scan.phase` is `catalogues`, `folders`, `tmdb`, `posters`, `posters-again`
(the second round over missed posters), `done` or `failed`; `result.tmdb` is
`{"skipped": "No TMDB key is set"}` without a key, and has `stopped` when
TMDB rejected the key, asked us to slow down, or did not answer 3 searches
in a row. `result.posters` counts the last pass (posters of matched titles
with a folder here that had none recorded): `found`, `none` (TMDB has no
poster), `again` (how many went to the second round, when any did), `failed`
(still not answered after it; the next scan asks again); `stopped` is `TMDB
rejected the key`, `TMDB asked us to slow down` or `TMDB did not answer` (3
reads in a row). It is absent when the TMDB pass stopped or had no key.

### POST `/media-titles/scan`
Starts the scan in the background: Sonarr's and Radarr's title lists, the
library folders, TMDB, then posters. `202` with `{"success": true, "started": true,
"scan": {…}}`; `started` is false while one is already running.

### GET `/media-titles/list?q=&library=&state=&sort=name&limit=50&offset=0`
One page of titles with a folder on the media server (`presence` `local`)
for the Media index list, sorted by folder name unless `sort` says otherwise, each with how many files
the master media table holds for it here. Titles only in Sonarr's or
Radarr's list are not listed; the Library tab shows them.
```json
{"success": true,
 "titles": [{"id": 40, "source": "local", "media_type": "tvshows",
             "folder": "Example Show (2020)", "title": "Example Show", "year": 2020,
             "in_service": false, "tmdb": {"kind": "tv", "id": 4242, "name": "Example Show",
             "year": 2020, "matched_by": "auto", "matched_at": "…", "picked_by": null,
             "poster": "/abc123.jpg"},
             "tmdb_none": false, "searched_at": null,
             "files": {"count": 24, "bytes": 36000000000}}],
 "total": 1, "limit": 50, "offset": 0,
 "counts": {"all": 414, "matched": 380, "pick": 12, "waiting": 20, "none": 2}}
```
`q` matches the folder, the title or the TMDB name (`%` and `_` are plain
characters), or a TMDB id when it is a number. `library` is `movies`,
`tvshows` or `anime`. `state` is `matched` (a TMDB id), `pick` (looked up, no
single clear match), `waiting` (not looked up yet), `none` (a person said
not on TMDB) or `split` (both folders of a show in two folders, the matched
one included); anything else, or none, is every title. Each title also has
`split_with`: the other folders of its show (`[{"id", "folder"}]`, empty for
most). `counts` follow `q` and `library` but not `state`. `sort` is `name`
(the default), `size` or `files` (biggest first) or `year` (newest first,
titles without a year last); the folder name breaks ties. Anything else is a
`400`. `limit` is 1 to 200.

### GET `/media-titles/unmatched`
`{"success": true, "titles": [title, …]}`: titles with a folder here and no
TMDB id that nobody has ruled out, by library and folder name.

### GET `/media-titles/<id>/tmdb-search?q=<name>&year=<year>`
What TMDB has for one title (`/search/movie` for a film, `/search/tv`
otherwise). Without `q`, the folder's name and year; with no result for that
year, the same name without it.
```json
{"success": true, "title": {…}, "query": "Remake", "kind": "movie",
 "results": [{"tmdb_id": 21, "name": "Remake", "original_name": "Remake",
              "year": 2020, "first_air_date": "2020-03-01", "overview": "…",
              "poster_path": "/x.jpg", "held_by": null}]}
```
`held_by` is `{"id", "folder", "source"}` when another folder here already has
that entry: picking it takes it away from that folder.

### PUT `/media-titles/<id>/tmdb`
Body `{"tmdb_id": 21}`: a person's pick. Checked with TMDB first; nothing
automatic replaces it. Answers `{"success": true, "title": {…}, "took_from":
null}`; `took_from` is `{"id", "folder"}` when another folder here held the
entry and lost it to this pick (both then show under `split`). `409` when
another folder holds it by a pick of its own; the error names that folder.

### DELETE `/media-titles/<id>/tmdb`
`?none=1`: not on TMDB; the scan stops asking. Without it: forget the id or
the "not on TMDB", so the next scan looks again. Answers the title.

## Media index: files

The master media table: every video file on the media server and its history
(`routes/media_files.py`, `services/media_files/`, tables `media_file`,
`media_file_event`, `media_file_metadata`). Behaviour:
[Media index](../features/media-index/README.md#files-index-files-and-check-files).

Every endpoint needs a sign-in. Reading never walks the disk. The index reads
only the media server's own disks. A refusal answers
`{"success": false, "error": "…", "message": "…"}` with `404` (no such file),
`500` or `503` (the service is not set up).

### GET `/media-files`
Counts, the index's state and which libraries have had their first fill.
```json
{"success": true,
 "summary": {"files": 4950, "bytes": 7800000000000, "edited": 12, "removed": 3,
             "full_hashed": 0, "no_title": 0, "events": 4990,
             "last_event_at": "2026-11-27T10:00:00",
             "libraries": {"movies": {"files": 234, "bytes": 1027000000000, "edited": 0,
                                      "removed": 0, "full_hashed": 0, "no_title": 0}}},
 "index": {"running": false, "phase": "done", "started_at": "…", "finished_at": "…",
           "started_by": "admin", "listed": 4950, "done": 4950, "total": 4950,
           "paused": null,
           "result": {"libraries": {
             "movies": {"found": 234, "already": 0, "added": 234, "unreadable": 0,
                        "complete": true},
             "tvshows": {"checked": 1688, "new": 1, "missing": 0, "changed": 0, "moved": 0,
                         "examples": {"new": ["Example Show (2020)/Season 01/…"],
                                      "missing": [], "changed": [], "moved": []}}}},
           "error": null},
 "filled": {"movies": "2026-11-27T10:00:00"},
 "last_run": {"finished_at": "…", "ok": true, "result": {…}},
 "libraries": ["movies", "tvshows", "anime"],
 "test_mode": false}
```
`summary` counts files not removed, except `removed`. `index` is this
process's run (`phase`: `listing`, `reading`, `done` or `failed`; `paused`
says why it waits, e.g. a sync is copying); `last_run` is the last one kept in
`scheduled_job`, so it survives a restart. A library outcome is a first fill
(`found` / `added`), a check (`checked` / `new` / `missing` / `changed` /
`moved`, with up to 50 `examples` of each and `tokens`, one per kind: a
fingerprint of that kind's whole list, which `POST /media-files/fix` takes
back) or `{"skipped": "…"}`. While
`POST /media-files/fix` runs, `index.fix` is its job and `phase` goes
`listing` then `fixing` (`done` of `total` recorded); its `result` then also
has `fixed`: `{"library", "finding", "expect", "found", "done", "skipped",
"refused"}`. `refused` is null, or why nothing was recorded (the list was no
longer the one the check showed, or the library read as empty); `skipped`
counts files no longer as the check saw them.
`libraries` lists the library folders that are set and readable.
`test_mode` is true when no change to a file is being recorded (the index
and its check still run).

### POST `/media-files/index`
Starts the index in the background: libraries not filled yet get their first
fill (a `stat` and a 2 MiB read per file); filled ones get a check (`stat`
only, nothing changed). `202` with `{"success": true, "started": true,
"index": {…}}`; `started` is false while one is already running.

### POST `/media-files/fix`
Records one kind of check finding in one library, in the background. Body
`{"library": "anime", "finding": "moved", "expect": 24, "token": "9f2c…"}`:
`finding` is `moved`, `new`, `missing` or `changed`; `expect` is how many the
check listed; `token` is `tokens[finding]` from that check. The token covers
every path in the list (where each moved file went, and the size and time of
each file on disk), so one file swapped for another since the check is
caught even when the count is the same. The job lists every library again,
records nothing if that kind's count is no longer `expect` or its token no
longer `token`, then records each file after one more look at
the disk, and ends with a fresh check of every filled library (its `result`
replaces the last run's). Each recorded file gets a `fixed` history line by
the signed-in admin, with `detail.finding`: `moved` keeps the row and its
history under the new path (and the title of the new folder), `new` adds a
row read like Index files reads it (`arrived_via` `check`; a removed row at
that path comes back), `missing` marks the row removed, `changed` stores the
new size, time and fingerprint. Only the table changes, never a file, so it
also runs in test mode. `202` with `{"success": true, "started": true,
"index": {…}}`; `started` is false while the index or another fix runs.
`400` for an unknown `finding`, a library folder not set, a library Index
files has not filled, `expect` below 1, or no `token` (a check saved before
tokens existed: run Check files again). Stopped by
`DELETE /media-files/index`.

### DELETE `/media-files/index`
Stops the index. Files already read stay in the table; a library stopped part
way is filled again (only the files still missing) next time.
`{"success": true, "stopping": true}`; `stopping` is false when none runs.

### GET `/media-files/list?q=&library=&state=&title=&limit=50&offset=0`
One page of files for the Media index list, sorted by library and path, each
with its newest history line.
```json
{"success": true,
 "files": [{"id": 812, "media_type": "tvshows",
            "rel_path": "Example Show (2020)/Season 01/Example Show - S01E03.mkv",
            "media_title_id": 40, "season": 1, "episode": 3, "episode_last": null,
            "size": 1500000000, "state": "arrived", "quality": null,
            "arrived_at": null, "arrived_via": "index", "last_synced_at": null,
            "first_seen_at": "…", "updated_at": "…", "title_folder": "Example Show (2020)",
            "title_poster": "/abc123.jpg", "last_kind": "indexed", "last_at": "…",
            "last_summary": "Found here when the library was first indexed",
            "last_actor": "admin", "event_count": 1}],
 "total": 1, "limit": 50, "offset": 0,
 "counts": {"all": 4953, "here": 4950, "changed": 14, "edited": 12, "removed": 3,
            "tba": 229}}
```
`q` matches part of the path inside the library (`%` and `_` are plain
characters). `library` is `movies`, `tvshows` or `anime`; `title` a
`media_title` id. `state` is `here` (not removed), `changed` (here, with a
history line other than the first fill's `indexed`), `edited`, `removed` or
`tba` (here, and still named TBA where its episode title goes); anything
else, or none, is every file. `counts` follow `q`, `library` and
`title` but not `state`. `limit` is 1 to 200.

### GET `/media-files/by-path?library=&path=&limit=100`
One file's history, found by where the file is (2.4.5; Explore's **History**
tab). `library` is `movies`, `tvshows` or `anime`; `path` is the file's path
inside that library. Answers `{"success": true, "file": {…}, "events": [...]}`
in the shapes below, without `title`. A path with nothing recorded is still a
success: `"file": null, "events": []`. `400` for an unknown library, an empty
path, or a path with `..` in it.

### GET `/media-files/replaced-edits?transfer=<transfer id>`
The edited files one sync replaced, each with the edit it lost (2.4.5; the
*Edited file replaced* alert's **Re-apply** link). Read from the file history.
```json
{"success": true,
 "files": [{"media_type": "tvshows",
            "rel_path": "Example Show (2020)/Season 01/Example Show - S01E03 [Bluray-1080p].mkv",
            "name": "Example Show - S01E03 [Bluray-1080p].mkv",
            "old_name": "Example Show - S01E03 [WEBDL-1080p].mkv",
            "title_folder": "Example Show (2020)",
            "folder": "Example Show (2020)/Season 01",
            "in_backups": true,
            "edited_at": "2026-11-15T10:00:00+00:00", "edited_by": "admin",
            "edit_summary": "Names tidied, 2 subtitle tracks removed",
            "edit_job_id": "3f9c2a71b0de"}]}
```
An empty list when that sync replaced no edited file. `400` without `transfer`.

### GET `/media-files/<id>?limit=100`
One file's row, the title it belongs to (`null` when none), and its history,
newest first.
```json
{"success": true,
 "file": {"id": 812, "media_type": "tvshows",
          "rel_path": "Example Show (2020)/Season 01/Example Show - S01E03.mkv",
          "media_title_id": 40, "slot_key": "shows|example_show_2020|S01E03",
          "season": 1, "episode": 3, "size": 1500000000, "mtime": 1764230000,
          "quick_hash": "…", "segment_uid": "…", "state": "edited", "…": "…"},
 "title": {"id": 40, "folder": "Example Show (2020)", "title": "Example Show",
           "year": 2020, "source": "local", "tmdb_id": 4242, "tmdb_kind": "tv",
           "media_type": "tvshows", "poster": "/abc123.jpg"},
 "events": [{"id": 9001, "kind": "edited", "at": "…", "actor_kind": "admin",
             "actor_name": "admin", "summary": "Tidied 2 track names.",
             "path_before": "…", "path_after": "…", "size_before": 1500000000,
             "size_after": 1499000000, "edit_job_id": "a1b2c3d4e5f6",
             "detail": {"before": {"state": "arrived"}}}]}
```
`title.tmdb_kind` (`movie` or `tv`, `null` without a TMDB id) builds the
title's TMDB link. The row's columns and the event kinds:
[database schema](database-schema.md#master-media-table-in-full).

---

## 8) Backup Endpoints

Backups are organised by **slot** (one movie, or one episode) with a version
history inside each. A **capture** is one kept version. See
`../features/backups/README.md` for the folder and the index.

Reading goes to the index. Everything that changes a file, in Backups or in a
library, goes through the Backup Engine and leaves a **run** behind. See
`../features/backup-engine/README.md` for the flow.

In test mode every changing call below only rehearses: it answers
`"rehearsed": true` (and the run's `state` is `rehearsed`) and moves or
deletes nothing.

### GET `/backups/overview`
What it does: totals, how full the Backups disk is, the auto-delete rule,
where the space goes, and per-library counts.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "configured": true,
  "totals": {"capture_count": 0, "total_size": 0, "file_count": 0,
             "pinned_count": 0, "unsorted_count": 0, "slot_count": 0},
  "disk": {"total": 0, "used": 0, "free": 0, "percent_used": 0},
  "retention": {"enabled": true, "keep": 2, "grace_hours": 168, "...": "the full rule, see GET /backups/retention"},
  "breakdown": {
    "by_library": [{"library": "shows", "versions": 0, "size": 0, "titles": 0}],
    "by_reason": [{"reason": "sync_replace", "versions": 0, "size": 0}],
    "by_kind": [{"kind": "slot", "versions": 0, "size": 0, "pinned": 0}],
    "largest_titles": [{"library": "shows", "title": "Example Show (2024)", "versions": 0, "size": 0}]
  },
  "reasons": {"sync_replace": "Replaced by a sync", "restore_swap": "Swapped out by a restore"},
  "libraries": []
}
```

`configured` is false when `BACKUP_PATH` is unset, in which case transfers
refuse to start, because there is nowhere safe to keep a replaced file.
`reasons` maps every reason a version can carry to its label.
`largest_titles` is the ten titles holding the most space.

### GET `/backups/titles`
What it does: titles holding kept versions.

Auth: required. Query params: `library` (`movies|shows|anime`, optional),
`pinned` (`1` lists only the titles that hold a pinned version).

### GET `/backups/seasons`
What it does: seasons within one title.

Auth: required. Query params: `library`, `title` (both required; `400` without).

### GET `/backups/slots`
What it does: one row per movie or episode with kept versions, with the
version count and total size.

Auth: required.

Query params: `library`, `title`, `season`, `search`, `limit` (max `1000`),
`offset`, `sort` (`recent`, the default, or `size`, biggest first, which is the
order you want when the question is what to delete to get space back),
`pinned` (`1` lists only the movies and episodes that hold a pinned version;
`total` then counts those).

Output JSON:
```json
{
  "status": "success",
  "slots": [{"slot_key": "shows|example_show|S01E01", "library": "shows",
             "title": "Example Show (2024)", "season_number": 1,
             "episode_number": 1, "version_count": 2, "total_size": 0,
             "latest_captured_at": "2026-07-30T14:22:05.311Z",
             "has_pinned": 0, "display": "Example Show (2024) — S01E01"}],
  "total": 1, "limit": 200, "offset": 0
}
```

### GET `/backups/slot`
What it does: one slot's versions, newest first, plus the file the library
holds for it right now (`current`: `path`, `name`, `size`, `mtime`,
`directory`, `library_path`; `null` when the slot is empty).

Each version carries its `files`, `slot_keys`, `display`, `reason`,
`reason_label` (the reason in words), `origin` and `origin_label` (which kind
of engine run made it), `run_id`, `pinned`, and `swap` (only on a version a
restore swapped out).

Auth: required. Query params: `slot_key` (required; `400` without, `404` when
the slot has no versions).

### GET `/backups/captures/{capture_id}`
What it does: one version with its files and the slots it belongs to (more than
one for a file holding two episodes). `404` when unknown.

Each file carries `relative_path`, `file_size`, `modified_time`, `is_media`,
and what the engine knows about it: `library_path` (its exact path inside the
library), `role`, `season_number`, `episode_number`.

`runs` lists every engine run that touched the version, newest first:
`run_id`, `kind`, `kind_label`, `state`, `state_label`, `label`, `message`,
`files`, `actions`, `created_at`, `finished_at`.

Auth: required.

### GET `/backups/unsorted`
What it does: files kept but not identified. They cannot be restored, because
there is nowhere to put them back, but they are listed so they can be taken
out by hand.

Auth: required.

### POST `/backups/captures/{capture_id}/compare`
What it does: reads one kept file and the library file a restore would swap
it with, side by side, with the media tools on the media server: container,
length and every video, audio and subtitle track. Reads only; nothing moves
and no run is opened.

The library file is found the way a restore finds it: the same path, then the
same name, otherwise the episode's video or a movie folder's only video.
Another video that merely sorts first (a trailer beside a movie) is never it.

Body: `{ "file": "<path inside the version>" }`, optional. Without it the
version's video is read. The path must be one of the version's own files.

Answer: `capture_id`, `file`, `kept` (the reading of the kept file),
`current_file` and `current` (the reading of the library's file; both null
when nothing is in the library in its place), and `note`. A reading has the
same shape as `POST /media-tools/probe`: `tool`, `ok`, `error`, `size`, `info`.

`note` is null, or a sentence when the folder holds several videos and none
has this file's name: there is no single file to compare with, `current` is
null, and a restore would place the kept file beside them.

Errors: 404 the version or the file is not in Backups; 409 no reader is
installed; 429 another file is being read.

Auth: required.

### GET `/backups/for-media`
What it does: every kept version of one title, or one season of it, grouped
the way Explore lists it. A title whose folder was renamed is still found,
through the title table.

Auth: required.

Query params: `media_type` (`movies|tvshows|anime`) or `library`
(`movies|shows|anime`), `folder` (the title's folder name), `season`
(optional). `400` without a library and a folder.

Output JSON:
```json
{
  "status": "success",
  "library": "shows", "folder": "Example Show (2024)", "season": 1,
  "media_title_id": 12,
  "episodes": {
    "S01E01": {"key": "S01E01", "versions": 2, "size": 0,
               "newest": "2026-07-30T14:22:05.311Z", "season": 1, "episode": 1,
               "slot_key": "shows|example_show|S01E01"}
  },
  "versions": [{"capture_id": "...", "where": "S01E01", "wheres": ["S01E01"],
                "display": "...",
                "reason": "sync_replace", "reason_label": "Replaced by a sync",
                "slot_keys": ["..."], "files": [], "pinned": 0, "total_size": 0}],
  "total": 2, "total_size": 0
}
```

`episodes` is keyed `S01E02`, `movie` for a film, or `extras` for artwork and
info files, so a list of episodes can show a count without loading every
version. `versions` is the full list, newest first. `wheres` names every group
a version belongs to: both episodes of a double episode, where `where` is only
the first.

### POST `/backups/restore/plan`
What it does: previews a restore of one or more versions. Reads only. The same
plan backs the preview and the run, so what is approved is what happens.

Auth: required.

Input JSON: `capture_ids` (list, 1 to 200). With exactly one id, `files`
(optional list of paths inside the version) narrows it; omit it to mean every
file. An **empty `files` list is rejected** with `400`.

Output JSON:
```json
{
  "status": "success",
  "plan": {
    "capture_id": "20260730T142205.311Z__t1a2b3",
    "slot_display": "Example Show (2024) — S01E01",
    "library": "shows",
    "target_dir": "/library/tv/Example Show (2024)/Season 01",
    "operations": [{"capture_id": "...", "relative_path": "...mkv",
                    "target": "/library/...mkv",
                    "library_path": "Example Show (2024)/Season 01/...mkv",
                    "replaces": "/library/...New.mkv", "replaces_size": 0,
                    "file_size": 0, "is_media": true, "role": "video",
                    "display": "..."}],
    "versions": [{"capture_id": "...", "display": "...", "operations": [],
                  "displaced": [], "warnings": [], "blocked": null}],
    "displaced": [],
    "warnings": [], "blocked": null, "total_size": 0, "replaces_count": 1,
    "instant": true, "method": "rename"
  }
}
```

`replaces` is `null` when the slot is empty: the restore adds the file and
replaces nothing. `displaced` lists the library files that will be swapped out
and kept as a new version. `blocked` is set, with the reason, when the restore
cannot run at all (for example two versions of the same episode were chosen).
`instant` is true when every move is a rename on one disk; `method` is
`rename` or `copy`. The top-level `capture_id`, `slot_display`, `library` and
`target_dir` repeat the first version's.

### POST `/backups/restore`
What it does: restores one or more versions, as one Backup Engine run. Each
kept version and the file the library holds now **swap places**: the library
file becomes a new version (reason `restore_swap`), and the chosen version's
files move back to the path each had. The restored version leaves Backups.

A restore of several versions is all or nothing. If one move fails, what
already moved is put back and the run ends `failed`.

A restore is not a transfer: it takes no transfer slot and is not listed in
Transfers.

Auth: required. Input: as `/backups/restore/plan`, plus optional
`ignore_playback` (only the JSON value `true` counts).

Output JSON: the plan's fields, plus:
- `run_id`: the engine run. Read it at `/backups/runs/{run_id}`.
- `state`: `completed`, `partial`, `running` or `rehearsed`.
- `running: true` when the two folders are on different disks: the copy
  carries on in the background and the run reports the result.
- `swapped_into`: the ids of the new versions holding what was swapped out.
- `undo`: whether it can be undone (`available`, and `reason` when not).
- `rehearsed: true` in test mode: nothing was moved.

Refuses with `400` (`status: "error"`, `message`, `plan`, `run_id`) when the
plan is blocked, when a target is outside the library folders, when a sync is
writing to the folder, or when a file it would replace is being watched in
Jellyfin. In that last case `plan.playback` is `"watched"` and `plan.watching`
lists the streams (`path`, `title`, `user`, `device`, `paused`). Nothing was
moved. Sending the same request with `"ignore_playback": true` restores
anyway.

### POST `/backups/captures/{capture_id}/plan`
What it does: `/backups/restore/plan` for one version.

Auth: required. Input JSON: `files` (optional; an empty list is rejected).

### POST `/backups/captures/{capture_id}/restore`
What it does: `/backups/restore` for one version.

Auth: required. Input JSON: `files` (optional), `ignore_playback` (optional).

### POST `/backups/runs/{run_id}/undo`
What it does: undoes a restore. Every file goes back to where it was before
it: the restored version returns to Backups, and what was swapped out returns
to the library. It is a run of its own (kind `undo`).

Offered only while the library still holds exactly what the restore put there
and the swapped-out version is still in Backups. Otherwise it answers `400`
with the reason as `message`.

Auth: required. Input JSON: `ignore_playback` (optional).

Output JSON: `status`, `message`, `run_id` (the undo run), `restore_run`,
`state`.

### GET `/backups/engine`
What it does: the flow the engine runs, as data: `stages` (the seven, in
order), `kinds` (each kind of run, with how each stage applies to it),
`stage_statuses`, `states`, `reasons`, and `events` (every record name, with
its stage and what it means).

Auth: required.

### GET `/backups/engine/coverage`
What it does: what has really run on this machine, counted from the records.
`events` lists every record name with how often it was written and how each
time ended, including the names never written. `runs` counts runs per kind.

Auth: required.

### GET `/backups/runs`
What it does: the engine's runs, newest first.

Auth: required.

Query params: `limit` (default `50`, max `200`), `offset`, `kind` and `state`
(each one value or several separated by commas), `search`, `library`,
`title`, `season`.

Output JSON:
```json
{
  "status": "success",
  "runs": [{"run_id": "...", "kind": "restore", "kind_label": "Restore",
            "state": "completed", "state_label": "Done", "live": false,
            "label": "Example Show (2024) — S01E01", "library": "shows",
            "title": "Example Show (2024)", "season_number": 1,
            "expected_files": 2, "actual_files": 2, "failed_files": 0,
            "skipped_files": 0, "bytes_moved": 0, "rehearsal": 0,
            "requested_by_name": "admin", "created_at": "...", "finished_at": "...",
            "stages": {"receive": "passed", "identify": "passed"},
            "undo": {"available": true, "reason": null}}],
  "total": 1, "limit": 50, "offset": 0
}
```

`undo` and `restored` are present on `restore` runs only. `restored` lists what
the restore put back, for matching a run to a file in Explore:
`[{"capture_id": "...", "slot_keys": ["..."], "wheres": ["S01E01"]}]`.

### GET `/backups/runs/{run_id}`
What it does: one run in full. As a row of `/backups/runs`, with `stages` as
a list of the seven (each with `status`, `summary`, `detail`, `started_at`,
`finished_at`, and `mode` and `note` saying how the stage applies to this
kind), `events` (the records: `event`, `stage`, `outcome`, `reason`, `level`,
`message`, `data`, `created_at`) and `items` (one line per file: `action`,
`state`, `reason`, `library`, `library_path`, `title`, `season_number`,
`episode_number`, `role`, `size`, `from_path`, `to_path`, `capture_id`,
`method`). `404` when unknown.

Auth: required.

### POST `/backups/captures/{capture_id}/pin`
What it does: pins or unpins a version. A pinned version is never removed by
auto-delete. The pin is written to the index and to the version's manifest.

Auth: required. Input JSON: `pinned` (bool, default `true`). `404` when unknown.

### POST `/backups/captures/{capture_id}/delete`
What it does: removes a version's files and its index entry, always together.
The library is not touched. Naming one version is choosing it, pinned or not.

There is no record-only option. The index comes from the Backups tree, so
removing a row alone frees no space and the entry returns at the next rebuild.

Auth: required. Input JSON: `seen_link` (required): the restore-link state
the screen showed for this version, for example `"replaces"`.

Output JSON: `status`, `message`, `run_id`. In test mode: `rehearsed: true`
and nothing is deleted.

`400` without `seen_link`, and `400` with the reason when the version was
left alone: its restore link is different now, its library cannot be read
right now, a restore or an undo is using it, or its folder cannot be read.
`404` when unknown.

### POST `/backups/delete/preview`
What it does: previews a delete: the versions it would remove and the space it
would free. Reads only.

Auth: required.

Input JSON:
- `capture_ids` (required): the versions, as a list of ids
- `include_pinned`: default false

A delete names its versions. There is no request for "every version of this
movie or episode"; to clear down to the newest N, use
`/backups/keep-newest/preview`. `400` for a body that is not a JSON object,
or without a non-empty `capture_ids` list.

Output JSON:
```json
{
  "status": "success",
  "captures": [{"capture_id": "...", "display": "...", "captured_at": "...",
                "total_size": 0, "file_count": 1, "pinned": false,
                "capture_path": "shows/<title>/<slot>/<capture id>",
                "capture_dir": "/backups/shows/<title>/<slot>/<capture id>",
                "files": [{"name": "...", "relative_path": "...",
                           "original_path": "/library/...",
                           "backup_path": "...", "file_size": 0,
                           "is_media": true}]}],
  "count": 1, "total_size": 0, "skipped_pinned": 0, "detailed": 1
}
```

`files` is filled for the first `detailed` versions only: the dialog lists a
hundred and sums up the rest. The counts and `total_size` always cover
everything.

### POST `/backups/delete`
What it does: removes several versions at once, as one engine run.

Auth: required. Input: as `/delete/preview`, plus `seen_links` (required):
an object of version id to the restore-link state the screen showed for it
(`{"<capture id>": "same_as_library"}`). It must name **every** id in
`capture_ids`; a request that leaves one out, or sends anything but an object
of strings, is refused with `400` and nothing is deleted. A version whose
state is different now is not deleted and is listed in `held_back`.

Pinned versions are held back unless `include_pinned` is set, and the number
held back is reported. Deleting removes the files and the index entry
together, tidies the folders it emptied, and never touches the library.
**This has no undo**: the files are the last copy of that version.

Output JSON:
```json
{
  "status": "success",
  "message": "Deleted 3 version(s), reclaiming 12.40 GB",
  "run_id": "...",
  "deleted": ["..."], "deleted_count": 3,
  "reclaimed": 0, "skipped_pinned": 0, "errors": [],
  "held_back": [{"capture_id": "...", "display": "...", "reason": "..."}]
}
```

`held_back` lists versions that were left alone, each with the reason: a
restore or an undo was using it, it was pinned after it was chosen, its
restore link changed since the screen showed it (`seen_links`), its library
cannot be read right now, or its folder cannot be read right now.

In test mode the answer carries `"rehearsed": true` and the message says
nothing was deleted.

### POST `/backups/unsorted/delete`
What it does: deletes everything that could not be identified, as one engine
run. Pinned ones are held back.

Auth: required. Input JSON: `confirm` must be `true`; `400` without it.
Output: as `/backups/delete`.

### POST `/backups/keep-newest/preview`
What it does: lists what "keep the newest N" would delete out of the ticked
versions. Reads only.

It is the auto-delete count, run by hand over a selection:

- only versions in `capture_ids` can be listed, but every version counts. A
  newer version that was not ticked still fills one of the N places;
- versions are counted per movie and per episode, like for like (a subtitle,
  an info file or a trailer is not a newer copy of a video);
- a pinned version and one an Undo still needs stay;
- a file holding several episodes is listed only when each of them has N
  newer copies;
- a movie or episode with a version that cannot be read loses nothing;
- the grace period and the other parts of the saved rule do not apply.

Auth: required. Input JSON: `capture_ids` (list, required), `keep` (whole
number, 1 to 50).

Output JSON:
```json
{
  "status": "success", "keep": 1, "selected": 3,
  "candidates": [{"capture_id": "...", "slot_key": "shows|example_show|S01E01",
                  "display": "Example Show (2024) - S01E01",
                  "captured_at": "2026-01-01T00:00:00.000Z", "total_size": 1000,
                  "kind": "slot", "capture_path": "...",
                  "rule": "keep", "why": "..."}],
  "candidate_count": 1, "candidate_size": 1000, "staying": 2,
  "test_mode": false
}
```

`400` for a body that is not a JSON object, for a missing or empty
`capture_ids`, and for a `keep` that is not a whole number from 1 to 50.

### POST `/backups/keep-newest/apply`
What it does: deletes what the preview listed, as one engine run.

Auth: required. Input JSON: as the preview, plus `approved` (required): the
ids the preview showed. A version is removed only when it is in `approved`,
in `capture_ids`, and still chosen at that moment; each is counted again on
disk as its turn comes.

Output JSON: as `/backups/retention/apply` (`ran`, `run_id`, `deleted`,
`deleted_count`, `reclaimed`, `held_back`, `not_previewed`, `errors`).
`not_previewed` lists versions that would go now and were not in `approved`;
they are left alone. When nothing was removed the message says why. In test
mode nothing is deleted.

`400` as the preview, and without an `approved` list.

### POST `/backups/rebuild`
What it does: writes the index again by reading the Backups tree, as one
engine run. Moves no file and deletes no media. Running it twice leaves the
same index. Each version's facts come from its manifest; for a version with no
manifest, the pin, the reason and the transfer behind it are carried over from
the index as it was.

Auth: required. Input JSON (optional): `{"accept_empty": true}`.

Output JSON:
```json
{
  "status": "success", "message": "Indexed 12 version(s), 15 file(s)",
  "run_id": "...",
  "indexed": 12, "files": 15, "total_size": 0, "unsorted": 0,
  "removed": 0, "errors": []
}
```

When the Backups folder holds none of its own folders while versions are
listed, it looks like a disk that is not mounted. Nothing is changed and the
answer is:

```json
{"status": "needs_confirm", "listed": 454, "run_id": "...",
 "message": "The Backups folder holds none of its folders, but 454 kept version(s) are listed. ..."}
```

Sending `accept_empty: true` empties the index to match the folder. The
screen asks the admin before it sends that.

### GET `/backups/index`
What it does: every kept version with its files, where each file belongs in
the library, and the version's restore link. This is the structured view of
the backup index, the same way the Explore pages are the view of the media
index.

Auth: required.

Query, filters (all optional, combined):
- `library`, `reason`, `kind`, `search`, `media_title_id`
- `state` (a restore-link state), `group` (`ok`, `review`, `reclaim`, `unknown`)
- `pinned` (`1` lists only pinned versions)
- `title` (the title's folder name), `season` (a number)
- `episode`: `S01E02`, `movie` or `extras`. A file holding several episodes
  matches each of them
- `same_as` (a version id): every version of that version's movie or episode.
  Never paged

Query, order and paging:
- `sort`: `recent` (default) or `size`. Applied over everything that matches,
  before paging. `400` for another value
- `titles_limit` (max 500), `titles_offset`: page by **whole titles**. A
  title's versions are never split across two pages. The answer then carries
  `titles_total`, `titles_offset` and `titles_shown`
- without `titles_limit`: `limit` (default 500, max 2,000) and `offset` count
  versions

`total` is the number of versions that match, whatever the page.
`counts.pinned` says how many versions are pinned and their size.
`counts.by_season` counts what the other filters leave, per season number
(`{"1": {"versions": 3, "size": 3000}}`), for the season filter.

Output JSON (one version shown):
```json
{
  "status": "success", "total": 1, "test_mode": false,
  "versions": [{
    "capture_id": "20260101T000000000Z__ab12cd", "kind": "slot",
    "display": "Example Show (2024) - S01E01",
    "library": "shows", "title": "Example Show (2024)",
    "title_folder": "Example Show (2024)", "media_title_id": 12,
    "season_number": 1, "episode_number": 1,
    "captured_at": "2026-01-01T00:00:00.000Z",
    "reason": "sync_replace", "reason_label": "Replaced by a sync",
    "origin": "sync", "run_id": "...", "pinned": false,
    "total_size": 1000, "file_count": 1,
    "capture_path": "shows/Example Show (2024)/Season 01/S01E01/20260101T000000000Z__ab12cd",
    "checked_at": "2026-01-02T00:00:00.000Z",
    "link": {
      "state": "replaces", "label": "...", "explain": "...",
      "group": "ok", "restorable": true, "flags": [{"id": "path_guessed", "label": "..."}],
      "title_folder": "Example Show (2024)",
      "target": "Example Show (2024)/Season 01/Example Show (2024) - S01E01 - old.mkv",
      "current": {"name": "Example Show (2024) - S01E01 - new.mkv", "size": 1200,
                  "library_path": "Example Show (2024)/Season 01/Example Show (2024) - S01E01 - new.mkv"}
    },
    "files": [{
      "name": "Example Show (2024) - S01E01 - old.mkv", "size": 1000,
      "is_media": true, "role": "video",
      "library_path": "Example Show (2024)/Season 01/Example Show (2024) - S01E01 - old.mkv",
      "path_source": "recorded", "season_number": 1, "episode_number": 1,
      "media_file_id": 345, "fingerprinted": true
    }]
  }],
  "counts": {"by_state": {"replaces": {"versions": 1, "size": 1000}},
             "by_group": {"ok": {"versions": 1, "size": 1000}},
             "by_flag": {}, "by_library": {"shows": {"versions": 1, "size": 1000}}},
  "states": {"states": [], "flags": [], "leftovers": []},
  "check": {"checked_at": "2026-01-02T00:00:00.000Z", "ok": true, "in_step": true,
            "summary": "...", "run_id": null, "not_listed": [], "test_mode": false}
}
```

`counts` covers every version, whatever the filters, so the filter chips can
show their numbers. `states` lists every link state, flag and leftover kind
in words. `link.target` is where the main file would go back to;
`link.current` is the file the library holds for it now.

`link.state` is one of `replaces`, `slot_empty`, `title_files`,
`same_as_library`, `title_gone`, `unidentified`, `library_offline`; what each
means is in
[Backup Engine: Restore links](../features/backup-engine/README.md#restore-links).
The link is worked out from the library as it is now, never stored.
`GET /backups/captures/<id>` and `GET /backups/overview` carry the same link
(one version) and the same counts (`links`).

### GET `/backups/review`
What it does: lists what needs an admin's look. Reads only.

Auth: required.

Output JSON:
```json
{
  "status": "success", "test_mode": false,
  "groups": [{"id": "same_as_library", "label": "...", "explain": "...",
              "group": "reclaim", "size": 1000, "versions": []}],
  "leftovers": [{"path": ".staging/abc", "kind": "empty_tray", "label": "...",
                 "size": 0, "files": 0, "is_folder": true,
                 "modified_at": "2026-01-01T00:00:00.000Z",
                 "removable": true, "why_not": null}],
  "totals": {"versions": 1, "size": 1000, "leftovers": 1, "leftover_size": 0,
             "removable_leftovers": 1},
  "check": {}
}
```

A version in `groups` is removed with the ordinary delete
(`POST /backups/delete`). A leftover with `removable: false` says why in
`why_not`.

### POST `/backups/check`
What it does: compares the Backups folder with the index now, as one engine
run. Adds what is not listed, drops what is really gone, reads changed folders
again, fills in links. Moves and deletes no file. In test mode it writes no
manifest.

Auth: required.

Output JSON:
```json
{
  "status": "success", "message": "The list matches the Backups folder: 12 versions.",
  "ok": true, "changed": false, "versions": 12,
  "added": [], "dropped": [], "reread": [], "not_listed": [],
  "links": {"titles": 0, "paths": 0, "media_files": 0, "fingerprints": 0},
  "manifests": 0, "in_step": true, "checked_at": "2026-01-02T00:00:00.000Z",
  "took_ms": 70, "test_mode": false, "run_id": "..."
}
```

`409` with `ok: false` when the Backups folder is missing or looks offline;
the index is left as it is.

### POST `/backups/leftovers/delete`
What it does: removes chosen leftovers, as one engine run. Each path is read
again on disk first. A path that is no longer a leftover, that was written to
in the last 15 minutes, that is a kept version, or that lies outside the
Backups folder is refused. Test mode removes nothing.

Auth: required. Input JSON: `paths` (as `/backups/review` listed them),
`confirm: true`. `400` without either.

Output JSON:
```json
{
  "status": "success", "message": "Removed 2 leftover(s), freeing 0.1 MB.",
  "removed": [".staging/abc"], "refused": [{"path": "...", "why": "..."}],
  "errors": [], "reclaimed": 100000, "rehearsed": false, "run_id": "..."
}
```

### GET `/backups/retention`
What it does: the auto-delete rule and Backups disk usage.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "retention": {
    "enabled": true, "keep": 2, "grace_hours": 168,
    "keep_movies": 0, "keep_shows": 0, "keep_anime": 0,
    "max_age_days": 0, "extras_days": 0, "unidentified_days": 0, "max_gb": 0,
    "daily": false,
    "editable": true,
    "in_words": ["Keeps the 2 newest old versions of each movie and episode. ..."]
  },
  "disk": {"total": 0, "used": 0, "free": 0, "percent_used": 0}
}
```

A part of the rule set to `0` is off. `in_words` is the rule explained in
sentences, one per part, with an example. `editable` is false when there is no
database store, in which case the rule can only be changed in the env file.

### POST `/backups/retention`
What it does: **saves** the rule.

Auth: required. Input JSON, all optional, only what is sent is written:
`enabled`, `daily` (booleans), `keep` (1 to 50), `grace_hours`, `keep_movies`,
`keep_shows`, `keep_anime`, `max_age_days`, `extras_days`,
`unidentified_days`, `max_gb` (whole numbers). `400` for a value that is not a
number. Output: `retention`, as above.

Written to the `app_settings` table, not the env file, so it survives a
restart and the background work that applies it can read it.
`BACKUP_RETENTION_*` in the env file is the default when nothing has been
saved.

### GET `/backups/retention/queue`
What it does: what the saved rule removes on its next run, and what it would
remove within `days` if nothing in Backups changed until then. Reads only.

This is the rule's own answer: the same choice a run makes, taken now and
again `days` from now. Pins, an Undo still on offer, what each folder holds
on disk, like for like, every episode of a double episode and the size limit
are all in it. It answers for the rule as saved even when the rule is
switched off.

Auth: required. Query: `days` (0 to 90, default 7). `400` when it is not a
whole number.

Output JSON:
```json
{
  "status": "success", "days": 7, "rule": {"keep": 2, "grace_hours": 168},
  "items": [{"version": {"capture_id": "...", "display": "...", "total_size": 1000},
             "rule": "keep", "why": "...",
             "due_now": false, "eligible_at": "2026-01-05T00:00:00.000Z"}],
  "due_now_count": 0, "soon_count": 1, "total_size": 1000, "test_mode": false
}
```

`version` has the shape of a version in `GET /backups/index`. Items due now
come first, then by `eligible_at`.

### POST `/backups/retention/preview`
What it does: which versions the rule would remove now. Reads only.

Auth: required. Input JSON: any of the rule's numbers (not the two switches).
What is sent is tried in place of the saved value; nothing is saved.

Output JSON: `rule`, `keep`, `grace_hours`, `applied: false`, `candidates`
(each with `capture_id`, `display`, `captured_at`, `total_size`, `kind`,
`capture_path`, and `rule` and `why`: which part of the rule picks it),
`candidate_count`, `candidate_size`, `by_rule` (count and size per part of the
rule), and `test_mode`.

### POST `/backups/retention/apply`
What it does: runs the rule now, by hand, as one engine run. It runs even when
the rule is switched off.

Auth: required. Input: as `/preview`, plus `approved` (required): the ids
of the versions the preview listed. Only those are removed, and only the ones
the rule still picks. `400` without an `approved` list.

Output JSON: `ran`, `why` (when it did not run), `run_id`, `deleted`,
`deleted_items`, `deleted_count`, `reclaimed`, `held_back`, `not_previewed`,
`errors`, `rule`. `not_previewed` lists versions the rule picks now that were
not in `approved`; they are left alone and the message says how many, so the
admin can preview again. When nothing was removed the message says why. In
test mode it never runs.

---

## 9) Debug and Diagnostics Endpoints

### GET `/debug`
What it does: returns wide diagnostic snapshot (config, SSH status, websocket info, rsync checks, active transfers).

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "debug_info": {
    "timestamp": "2026-02-28T10:00:00",
    "working_directory": "/app",
    "ssh_connected": true,
    "websocket_info": {},
    "configuration": {},
    "active_transfers": 0
  }
}
```

### GET `/debug/transfers`
What it does: returns DB-focused transfer debug info.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "debug_info": {
    "database_path": "/path/db.sqlite",
    "total_transfers_in_db": 10,
    "active_transfers_in_db": 1,
    "recent_transfers": []
  }
}
```

### GET `/runtime/status`
What it does: returns lightweight runtime connectivity state for the frontend shell.

Auth: required.

`version` is what the running server is, read from the repository's `VERSION`
file. The navbar shows this rather than the number compiled into the bundle, so
a cached frontend cannot keep reporting a release that is no longer running. See
[versioning.md](versioning.md).

Output JSON:
```json
{
  "status": "success",
  "runtime_status": {
    "backend_reachable": true,
    "version": "2.2.0",
    "ssh_connected": false,
    "websocket": {
      "active_connections": 1,
      "cleanup_thread_running": true,
      "runtime": {}
    },
    "timestamp": "2026-03-14T12:00:00"
  }
}
```

### GET `/time-rule`
What it does: returns how every time is shown: the display zone and the
patterns. The React app formats with it and carries no copy of its own.

Auth: none. The rule is not a secret, and the page needs it before sign-in.

The page DragonCP serves already carries this rule inline, so a production
load never calls this. A page served by something else (the Vite dev server,
the Docker frontend image) asks once before its first render. See
[time.md](time.md).

Output JSON:
```json
{
  "status": "success",
  "time_rule": {
    "zone": "Asia/Kolkata",
    "zone_label": "IST",
    "patterns": {
      "clock": "h:mm A",
      "clock_seconds": "h:mm:ss A",
      "day": "D MMM YYYY",
      "day_short": "D MMM",
      "date_time": "D MMM YYYY, h:mm A",
      "date_time_short": "D MMM, h:mm A"
    },
    "months": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    "server_offset_minutes": 330
  }
}
```

### GET `/websocket/status`
What it does: reports the live (WebSocket) connections, one row each, most
recently used first, and how the Socket.IO server is running. Read every 5
seconds by the header's live pill and the Settings Logs tab.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "websocket_status": {
    "active_connections": 1,
    "default_timeout_minutes": 35,
    "max_timeout_minutes": 65,
    "configured_timeout_minutes": 30,
    "cleanup_thread_running": true,
    "connection_details": [
      {
        "session_id": "Y6wfVLG7...",
        "username": "admin",
        "connected_seconds": 125,
        "idle_seconds": 4,
        "timeout_seconds": 2100,
        "idle_limit_seconds": 1800,
        "transport": "websocket",
        "connected_minutes_ago": 2,
        "last_activity_minutes_ago": 0,
        "timeout_minutes": 35
      }
    ],
    "runtime": {
      "async_mode": "threading",
      "ping_interval_seconds": 25,
      "ping_timeout_seconds": 60,
      "verbose_logging": false,
      "websocket_transport_ready": true
    },
    "timestamp": "2026-10-21T23:29:42"
  }
}
```

- `transport` is what the connection uses now. Browsers open on polling and
  upgrade, so the server asks the transport layer rather than repeating the
  transport the connection opened with.
- `timeout_seconds` is the server's backstop; `idle_limit_seconds` is when the
  browser closes its own connection (the configured time, five minutes sooner).
- `configured_timeout_minutes` is what a connection opened from now gets.
- The `*_minutes*` fields are kept for older readers.

### GET `/local-files`
What it does: lists local files in a directory path.

Auth: required.

Query param:
- `path` (default `/`)

Output JSON:
```json
{"status":"success","files":["file1.mkv","file2.srt"]}
```

### GET `/storage`
What it does: every disk's last stored reading, the remote server's traffic,
the disk API's state and the alert lines. Reads the database only; it never
asks a disk or the remote server. Implementation: `routes/storage.py`. Replaces
`/disk-usage/local` and `/disk-usage/remote` (removed in 2.4.0).

Auth: required.

Output JSON (sizes in bytes):
```json
{
  "success": true,
  "checked_at": "2026-12-08T03:30:05+00:00",
  "next_check_at": "2026-12-08T03:45:00+00:00",
  "checking": false,
  "alerts_enabled": true,
  "warning_percent": 90,
  "critical_percent": 95,
  "traffic_warning_percent": 90,
  "reminder_times": ["09:00", "18:00"],
  "time_zone": "IST",
  "disks": [
    {
      "key": "remote",
      "label": "Remote server",
      "kind": "remote",
      "state": "live",
      "band": "critical",
      "muted": false,
      "percent": 95.5,
      "used_bytes": 1910186803200,
      "free_bytes": 90194313216,
      "total_bytes": 2000381116416,
      "source": "disk_api",
      "read_at": "2026-12-08T03:30:05+00:00",
      "age_seconds": 120,
      "change_24h_bytes": 12884901888,
      "full_in_days": 6.5,
      "error": "",
      "history": [{"at": "2026-12-01T04:00:00+00:00", "percent": 91.2}]
    }
  ],
  "traffic": {"used_percent": 9.0, "next_reset": "2026-12-19T00:00:00",
              "warning_percent": 90, "age_seconds": 120},
  "disk_api": {"configured": true, "down_since": null,
               "answered_at": "2026-12-08T03:30:05+00:00", "error": "",
               "can_restart": true}
}
```

- `kind`: `local` or `remote`. `key`: `local:1`..`local:3`, `local:backup`, `remote`.
- `state`: `live` (read in the last 45 minutes), `stale` (last good figure,
  older or the newest attempt failed), `unreadable` (no good reading in 24
  hours), `pending` (not read yet).
- `source`: `local`, `disk_api` or `ssh`.
- `band`: `ok`, `warning` or `critical`.
- `total_bytes` is used plus free.
- `history`: the last 7 days, one point per two hours.
- `remote_breakdown` (2.4.1): where the remote server's used space is, from
  the last measurement, or null when there is none. `measured_at`,
  `age_seconds`, `used_bytes`, `measured_bytes`, `buckets[]` (`key`, `label`,
  `bytes`, `hint`; keys `library`, `seeding`, `leftover`, `private`,
  `downloads`, `other`), `removable` (`count`, `bytes`), `clients_connected`,
  `clients_live`. Read from the database like the rest. See
  `../features/storage/leftover-downloads.md`.

### POST `/storage/check`
What it does: reads every disk now. Returns at once; the result arrives in
`GET /storage` a few seconds later (and the `storage_changed` socket event
says when).

Auth: required.

Errors: `429` when a check ran less than a minute ago or one is running.

### POST `/storage/disk-api/restart`
What it does: runs `DISK_API_RESTART_COMMAND` on the remote server over the
shared SSH session, then reads the disks again 20 seconds later. Recorded in
Activity.

Auth: required.

Errors: `409` with the reason when no disk API is configured, the SSH session
cannot be opened, or the command fails.

### GET `/remote-space`
What it does: every season and film Sonarr or Radarr has files for on the
remote server, each with what DragonCP suggests. Asks Sonarr and Radarr only;
nothing goes over SSH. The answer is kept for two minutes. Implementation:
`routes/remote_space.py`. Behaviour: `../features/storage/remote-space.md`.

Auth: required.

Query params:
- `refresh=1` asks Sonarr and Radarr again now.

Response fields:
- `items[]`: `key` (`sonarr:<tvdb id>:<season>` or `radarr:<tmdb id>`),
  `source`, `service`, `library`, `title`, `year`, `what`, `season_number`,
  `files`, `bytes`, `seeding_bytes` (null until the remote server has been
  read), `frees_bytes`, `state` (`clear`, `airing`, `notlocal`, `busy`), `why`,
  `warnings[]`, `tba` (episodes of it on the media server still named TBA,
  from the file records), `poster`, `service_url`, `monitored`
- `counts` per state; `clear` totals; `services` (did each answer)
- `stops[]`: why deletes are off for a service (recycle bin on, settings
  unreadable)
- `seeding_read_at`, `seeding_age_seconds`
- `rehearsal`: true in test mode
- `max_items`: the most one run takes
- `running_job`: the id of a run in progress, or null (a Library delete or a
  Leftover downloads removal: there is one run at a time for both)

### POST `/remote-space/seeding`
What it does: one walk of the remote library folders over the shared SSH
session, storing how much of each season a download still holds (files with
more than one hard link).

Auth: required.

Errors: `429` within a minute of the last read; `409` when the remote folders
are not set or the remote server cannot be reached or read.

### POST `/remote-space/review`
What it does: reads the given items again from Sonarr or Radarr, compares each
with the media server file by file, and reads the exact remote files for what
is still seeding. Deletes nothing.

Auth: required.

Body: `{"items": ["sonarr:123:2", "radarr:456"]}` (at most 60).

Response fields: `kind` (`library`), `items[]` (as above, plus `label`,
`stop`, `gone`, `does`, `seen`, `downloads[]`), `totals` (`count`, `bytes`,
`frees_bytes`, `seeding_bytes`, `seeding_known`), `seeding_unread`,
`needs_title`, `rehearsal`, `downloads`.

Since 2.4.1 each item's `downloads[]` lists the downloads that hold its files:
`key`, `kind` (`torrent`, `usenet`, `folder`), `client_name`, `name`, `action`
(`remove` or `keep`), `why`, `bytes` (what removing it adds to what is freed),
`held_bytes`, `private`. The review's own `downloads` is `known` (false when
no client is connected or the remote server has not been measured), `why`,
`count` and `bytes` for the ones that could be removed, each counted once.

Since 2.4.4 a torrent in `downloads[]` also has `tracker` (its site),
`tracker_name`, `privacy_by`, `ratio`, `uploaded_bytes`, `seeding_seconds`,
`seeding`, `up_speed`, `shared_with`, `shared_keys[]` (the other torrents on
the very same files), `linked_keys[]` (the downloads with hard links to the
same library files, in folders of their own, that could be removed too) and
`linked_kept` (how many such downloads are kept whatever is picked). Its
`bytes` are freed only when it and every download in both lists are removed;
a file several of them hold is counted on one of them, and on none when one
of them is kept. A
usenet job offered from the season's own history has `only_history` (true
when nothing of it is on the disk and only its line in SABnzbd's history
would go).

`seen` is a short text that stands for what this review showed for the item:
its warnings and its exact files. The delete call sends it back, so a delete
can only start for what was reviewed. It is empty for an item the review left
alone.

Errors: `400` when the body is not a JSON object, `items` is not a list of
keys, nothing is picked, there are more than 60, or a key is malformed.

An item's `state` can also be `titles` here: Sonarr has real titles for
episodes still named TBA. Its `titles` is null unless a name on either server
says TBA; otherwise `named`, `ready`, `waiting`, `renames[]` (`old_name`,
`new_name`, the first 30), `hold` and `text`.

### POST `/remote-space/rename`
What it does: gives one season's episodes still named TBA the titles Sonarr
has: the files on the media server and Sonarr's own copies. The rename Browse
media runs, for the names the review showed; recorded under Webhooks → Renames
with Undo. Deletes nothing. In test mode it is a rehearsal.

Auth: required.

Body: `{"item": "sonarr:123:2"}`.

Response fields: `renamed`, `failed`, `rehearsal`, `message`.

Errors: `400` for a film, an unknown key, or a body that is not a JSON object
with a text `item`; `409` when a delete run is in
progress, the season is busy, a transfer is writing into the series, or
nothing has a title waiting any more.

### POST `/remote-space/delete`
What it does: starts a delete run in the background and returns it. In test
mode the run is a rehearsal and changes nothing.

Auth: required, and the signed-in admin's password again in the body.

Body: `{"items": [...], "seen": {"<key>": "<seen>"}, "typed": {"<key>":
"<title>"}, "downloads": {"<key>": ["<download key>"]}, "password": "..."}`.
`seen` carries, for every item, the `seen` text its review returned. `typed`
carries the title for every item that is not clear to delete.

`downloads` is optional (2.4.1). It names, per item, the downloads to remove
once that item's delete is confirmed. Only a download the run itself finds
holding the item, and would remove, is taken; anything else sent is kept and
says so. Left out, no download is touched.

The items are read again before the run starts. The call is refused when an
item has no `seen`, when its files are not the ones the review listed, or when
it has a warning the review did not show. A typed title therefore only
confirms the warnings that were on screen.

Errors, each with a `code` where one is listed:
- `400` when the body is not a JSON object or `items` is not a list of keys
- `400 PASSWORD_NEEDED` when the password is missing, empty or not text
- `403 INVALID_CREDENTIALS` (403, not 401, so the browser keeps the session)
- `429 TOO_MANY_ATTEMPTS` (the login lock-out; a correct password clears the
  count, as on the login page)
- `409 REVIEW_CHANGED` when an item is not as it was reviewed. Nothing is
  deleted; review again
- `400 TITLE_NEEDED` when a title was not typed
- `409` when a run is already going, or nothing given can be deleted now

### GET `/remote-space/jobs/latest`, GET `/remote-space/jobs/{job_id}`
What it does: a run and its items. Each item has `status` (`waiting`,
`running`, `deleted`, `rehearsed`, `skipped`, `failed`), `step` (0 to 4 while
running) and `message`. The run has `kind` (`library`, or `downloads` for a
Leftover downloads removal), `status` (`running`, `done`, `interrupted`),
`freed_bytes`, `remote_percent` and `message`.

In a Library run that removes downloads, each item's `downloads[]` rows gain
`status` (`waiting`, `pending`, `removed`, `kept`, `failed`, `rehearsed`) and
`freed_bytes`. A download on several seasons has `freed_bytes` on one of its
rows only. A `removed` row also has `files_gone`: false when the torrent was
taken off qBittorrent and its files were kept for another torrent. A
`downloads` run has three steps (0 to 2).

A deleted item has `freed_bytes` and `freed_known`. `freed_known` is false
when it was deleted while the remote server could not be read: its size is
then unknown and it adds nothing to the run's `freed_bytes`.

Auth: required. `404` for an unknown id.

The same run is pushed on the `remote_space_job` socket event after each step.

### GET `/downloads`
What it does: every download qBittorrent and SABnzbd hold on the remote
server, and every folder in their download folders that neither lists, each
with what DragonCP makes of it. Asks the two clients, Sonarr and Radarr;
nothing goes over SSH. The answer is kept for two minutes. Added in 2.4.1.
Implementation: `routes/downloads.py`. Behaviour:
`../features/storage/leftover-downloads.md`.

Auth: required.

Query params:
- `refresh=1` asks the clients again now.

Response fields:
- `items[]`: `key` (`qbittorrent:<hash>`, `sabnzbd:<job id>` or
  `folder:<id>`), `kind` (`torrent`, `usenet`, `folder`), `client`,
  `client_name`, `name`, `path`, `category`, `files`, `bytes`, `frees_bytes`
  (files with no other name), `linked_bytes` (bytes the library also names),
  `other_bytes`, `used_by[]` (`library`, `title`, `season`; the first three),
  `used_by_count`, `state` (`leftover`, `stuck`, `library`, `private`,
  `unchecked`, `busy`, `unread`), `why`, `can_pick`, `old` (can be picked and
  is 90 or more days old), `private` (null when not known yet),
  `client_state`, `phase`, `progress`, `ratio`, `seeding_seconds`, `tracker`
  (its site, never its address), `added_at`, `completed_at`, `age_days`,
  `shared_with` (how many other torrents seed the same files; the space is
  counted on one of them), and since 2.4.4 `tracker_name` and
  `tracker_privacy` (what Prowlarr calls that site; empty when it does not
  list it), `privacy_by` (`qbittorrent`, `prowlarr`, `both` or empty: who
  says it is private or public), `uploaded_bytes`, `up_speed`, `seeding`
  (`active`, `idle`, `stopped` or null), `linked_with` (how many other
  downloads hold hard links to its files, in folders of their own)
- `counts` and `bytes` per state; `removable` and `old` (`count`, `bytes`;
  `old.days` is 90)
- `clients`: per client `connected`, `live`, `message`, `version`
- `health[]`: what is wrong with a client right now (`client`, `name`, `kind`,
  `title`, `text`, `since`)
- `measured_at`, `measure_age_seconds`, `measuring`, `measure_error`
- `skipped_folders[]`: client folders not measured as downloads, with why
- `rehearsal`, `max_items` (100), `running_job`, `built_at`
- `tracker_names`: `count` (tracker sites Prowlarr named) and `at` (when it
  was last read); `count` is 0 when Prowlarr is not connected

Only `leftover` and `stuck` have `can_pick`. A private torrent never does,
and neither does one on a tracker Prowlarr lists as private (`privacy_by` is
`prowlarr`).

### GET `/downloads/details`
What it does: one download from the list, with what is only worth asking for
one at a time. For a torrent it asks qBittorrent about that torrent alone
(two calls). Reads only. Added in 2.4.4. Behaviour:
`../features/storage/download-clients.md`.

Auth: required.

Query params:
- `key`: the download's `key` from `GET /downloads`.

Response fields: everything an item of `GET /downloads` has, plus
- `shared[]`: every other torrent on the same files (`key`, `kind`, `name`,
  `client_name`, `tracker`, `tracker_name`, `private`, `privacy_by`, `state`,
  `why`, `can_pick`, `bytes`, `seeding`, `up_speed`, `ratio`,
  `uploaded_bytes`, `seeding_seconds`, and `how: "same"`)
- `linked[]`: downloads in a folder of their own that hold hard links to its
  files, in the same shape, with `how: "links"`
- `live`: as qBittorrent answered this moment (`client_state`, `seeding`,
  `up_speed`, `uploaded_bytes`, `ratio`, `seeding_seconds`, `seeds`, `peers`,
  `active_at`; `seeds` and `peers` are -1 when it does not say). Null for a
  usenet job or a folder, and when qBittorrent did not answer
- `trackers`: `state` (`working`, `unregistered`, `down`, `waiting`, `none`),
  `words`, `count`, `working`, `failing`, `trackers[]` (at most eight:
  `host`, `name`, `listed`, `state`, `message`) and `special[]` (DHT, PeX and
  LSD: `name`, `state`, `message`). `listed` is what Prowlarr lists that
  tracker as (`private`, `semiprivate`, `public` or empty). Hosts only, never
  an address. Null
  under the same conditions as `live`

Errors: `400` when no `key` is given, `404` when the download is no longer
on the list.

### POST `/downloads/measure`
What it does: asks for a measurement of the remote library and download
folders now: one command over the shared SSH session. It runs in the
background; the call answers at once with `started` and `message`. The
scheduler does the same every 6 hours while a client is connected.

Auth: required.

Errors: `429` within 10 minutes of the last measurement; `409` when one is
already running.

A measurement that fails (no folder set, a connected client did not answer,
the remote server could not be reached or read to the end) keeps the last good
one and shows its reason as `measure_error` on `GET /downloads`.

### POST `/downloads/review`
What it does: reads the given downloads again from the clients and their
files again on the remote server. Removes nothing.

Auth: required.

Body: `{"items": ["qbittorrent:<hash>", "folder:<id>"]}` (at most 100).

Response fields: `kind` (`downloads`), `items[]` (`key`, `kind`, `title`,
`label`, `what`, `client`, `path`, `files`, `bytes`, `frees_bytes`, `state`,
`why`, `warnings[]`, `stop`, `gone`, `does`, `seen`, and since 2.4.4
`shared[]`: every other torrent on the same files, shaped as in
`GET /downloads/details`, with `in_review`), `totals` (`count`, `bytes`,
`frees_bytes`, and since 2.4.4 `stays_bytes`: what of them is still on the
disk afterwards, with the files of a cross-seed group counted once),
`rehearsal`.

An item with `stop` or `gone` is left alone and is not part of a run. `seen`
works as in the Remote space review.

Errors: `400` when the body is not a JSON object, `items` is not a list of
keys, nothing is picked, or there are more than 100.

### POST `/downloads/remove`
What it does: starts a removal run in the background and returns it as `job`.
Follow it with `GET /remote-space/jobs/{job_id}` or the `remote_space_job`
socket event. In test mode the run is a rehearsal and changes nothing.

Auth: required, and the signed-in admin's password again in the body.

Body: `{"items": [...], "seen": {"<key>": "<seen>"}, "password": "..."}`.

Errors: the password errors of `POST /remote-space/delete`
(`400 PASSWORD_NEEDED`, `403 INVALID_CREDENTIALS`, `429 TOO_MANY_ATTEMPTS`);
`409 REVIEW_CHANGED` when a download is not as it was reviewed; `409` when a
cleanup run is already going or nothing given can be removed now.

---


### GET `/sabnzbd/live`
What it does: what SABnzbd is doing now. Asks SABnzbd for its queue and the
newest history rows; the answer is kept 3 seconds. Added in 2.4.4.
Implementation: `routes/sabnzbd.py`. Behaviour:
`../features/storage/download-clients.md`.

Auth: required.

Response fields: `state` (`ok`; `off` when SABnzbd is not connected in
DragonCP; `down` when it did not answer, with `message`), `version`, `status`
(SABnzbd's word), `paused`, `resumes_in_seconds`, `speed_bytes`,
`total_bytes`, `left_bytes`, `time_left_seconds`, `speed_limit_bytes`,
`free_bytes`, `waiting`, `warnings`, `jobs[]` (`id`, `name`, `status`, `phase`
(`downloading`, `paused`, `waiting`), `percent`, `total_bytes`, `left_bytes`,
`time_left_seconds`, `category`, `priority`, `unpacking`), `working[]`
(history rows still being checked or unpacked, shaped as below), `at`.

### GET `/sabnzbd/history`
What it does: one page of SABnzbd's history, newest first.

Auth: required.

Query params: `start` (0), `limit` (50, at most 100), `search`, `failed=1`.

Response fields: `state`, `message`, `rows[]` (`id`, `key` (the
`sabnzbd:<job id>` key of `GET /downloads`), `name`, `status`, `phase`
(`done`, `failed`, `working`), `category`, `bytes`, `added_at`,
`completed_at`, `took_seconds`, `fail_message`, `doing`, `can_retry`),
`start`, `limit`, `total`, `sizes` (`day`, `week`, `month`, `total`, as
SABnzbd writes them), `rehearsal`.

### GET `/sabnzbd/problems`
What it does: the job folders SABnzbd lists as orphaned, and its warnings.
Kept 20 seconds; `fresh=1` asks again now.

Auth: required.

Response fields: `state`, `message`, `orphans[]` (`name`, `key`: the
`folder:<id>` key of `GET /downloads`, or `''`), `orphans_error`,
`warnings[]` (`kind` (`warning`, `error`, `info`), `text`, `at`; newest
first, at most 100), `warnings_total`, `warnings_error`, `rehearsal`.

### POST `/sabnzbd/history/{job_id}/retry`
What it does: asks SABnzbd to try a failed job again.

Auth: required. `409` when the job is not failed, cannot be retried or is no
longer listed; `502` when SABnzbd did not do it.

Response fields: `message`; `rehearsal: true` on a test instance, where
nothing is sent. The four calls below answer the same way.

### POST `/sabnzbd/history/{job_id}/forget`
What it does: takes one job off SABnzbd's history. Never deletes a file.

Auth: required. `409` when SABnzbd is still working on it, when Sonarr or
Radarr is still downloading or importing it, or when either did not answer.

### POST `/sabnzbd/orphans/retry`
What it does: puts one orphaned job folder back in SABnzbd's queue.

Auth: required.

Body: `{"name": "<folder name>"}`. `409` when SABnzbd does not list it as
orphaned now.

### POST `/sabnzbd/orphans/delete`
What it does: has SABnzbd delete orphaned job folders, one call each. Needs
the signed-in admin's password again.

Auth: required.

Body: `{"names": ["<folder name>"], "password": "..."}` (at most 50). A name
SABnzbd does not list as orphaned now is left out; `409` when none is.

Response fields: `message`, `deleted[]`, `failed[]` (`name`, `why`).

Errors: `400` (`PASSWORD_NEEDED`), `403` (`INVALID_CREDENTIALS`), `429`
(`TOO_MANY_ATTEMPTS`), as on `POST /downloads/remove`.

### POST `/sabnzbd/warnings/clear`
What it does: clears SABnzbd's list of warnings.

Auth: required.

### GET `/qbittorrent/torrents`
What it does: every torrent qBittorrent has, with what DragonCP knows of
each. Asks qBittorrent only; one read is kept 5 seconds and answers every
open page. Sent gzip-compressed when the browser accepts it and the answer is
over 20 KB. Added in 2.4.4. Behaviour:
`../features/storage/download-clients.md`.

Auth: required.

Query params:
- `fresh`: `1` asks qBittorrent now.

Response fields: `state` (`ok`, `off`: not connected, `down`: did not answer)
and `message`; then, when `ok`:
- `torrents[]`, newest first: `hash`, `name`, `category`, `private`
  (true, false, or null for not known), `privacy_by` (empty, `qbittorrent`,
  `prowlarr`, `both`), `tracker` (its site, never its address),
  `tracker_name`, `client_state`, `status` (`seeding`, `downloading`,
  `stopped`, `checking`, `problem`, `other`), `status_words`, `forced`,
  `progress` (0 to 1), `size_bytes`, `left_bytes`, `down_speed`, `up_speed`,
  `eta_seconds`, `ratio`, `uploaded_bytes`, `seeding`, `seeding_seconds`,
  `seeds`, `peers` (-1 when not said), `added_at`, `active_at`,
  `same_count` (other torrents in the same folder), `links_count` (others on
  hard links to its files), `verdict` (its state on Leftover downloads, or
  empty), `used_by_library`, `lock` (why it cannot be deleted here: empty,
  `private`, `unknown`, `unjudged`, `busy`), `files_stay` (why a delete
  would leave its files: empty, `shared`, `missing`, `library`)
- `totals`: `count`, `private`, `public`, `unknown`, `cross`, `bytes`,
  `down_speed`, `up_speed`, `uploading`
- `categories[]` (`name`, `count`), `tracker_names` (sites Prowlarr names),
  `judged_at`, `measured_at`, `rehearsal`

### GET `/qbittorrent/torrents/{hash}`
What it does: one torrent. Everything its row in the list has, plus `key`,
`tags[]`, `completed_at`, `trackers_count`, `verdict_why`, `delete_refused`
and `files_stay_why` (in words), `same_files[]` and `hard_links[]` (hashes),
`save_path`, `siblings[]` (the other torrents on its files: `hash`, `name`,
`category`, `private`, `privacy_by`, `tracker`, `tracker_name`, `status`,
`status_words`, `ratio`, `uploaded_bytes`, `up_speed`, `size_bytes`, and
`how`: `same` folder or hard `links`), `trackers` (as on
`GET /downloads/details`, with up to 150 in `trackers[]`; null when
qBittorrent did not list them) and `rehearsal`.

Auth: required.

Errors: `400` when `hash` is not a torrent hash, `404` when qBittorrent no
longer lists it, `409` when qBittorrent is not connected, `502` when it did
not answer.

### POST `/qbittorrent/torrents/{hash}/{action}`
What it does: `stop`, `start`, `force-start` or `reannounce` one torrent. No
file is touched. `start` takes a force off first. In test mode nothing is
sent and the answer has `rehearsal: true`.

Auth: required.

Response fields: `message`, and `rehearsal` on a test instance.

Errors: `400` bad hash, `404` unknown action or a torrent qBittorrent no
longer lists, `409` not connected, `502` when qBittorrent refused it.

### POST `/qbittorrent/torrents/{hash}/delete`
What it does: removes one public torrent from qBittorrent, with its files
when `with_files` is true, no other torrent seeds them and DragonCP can tell
which files are its own. Needs the signed-in admin's password again. A
private torrent, one of unknown type, one with any tracker Prowlarr lists as
private, and one Sonarr or Radarr is still on (or could not be asked about)
are refused.

Auth: required.

Body: `{"with_files": true|false, "password": "..."}`. `with_files` defaults
to false.

Response fields: `message`, `files_gone`, and `rehearsal` on a test instance.

Errors: `400` (`PASSWORD_NEEDED`, a bad body or hash), `403`
(`INVALID_CREDENTIALS`), `429` (`TOO_MANY_ATTEMPTS`), `404` when it is no
longer listed, `409` when it may not be removed, when its files are inside
the library folder and `with_files` is true, or while a remote cleanup runs,
`502` when qBittorrent did not remove it or it could not be confirmed.

## File manager

Rename, move, copy, merge, make and delete inside the three library folders on
the media server (2.4.3). The browser reaches these from Explore's Local view.
Implementation: `routes/local_files.py`, `services/local_files/`. Behaviour:
`../features/storage/file-manager.md`.

Every call here reads or changes the media server's own disks. None of them
asks the remote server anything.

A place is always a library (`movies`, `tvshows`, `anime`) and a path inside
it with `/` between folder names; `""` is the library folder. An absolute
path is never sent or returned. A path with an empty, `.` or `..` part is a
`400`, and so is one that goes through a link.

### GET `/file-manager`
What it does: what is in one folder. Reads that folder and nothing below it.

Auth: required.

Query params:
- `library`: `movies`, `tvshows` or `anime`. Left out, the answer is only
  `libraries`, `rehearsal` and `job`.
- `path`: the folder inside the library. Left out: the library folder.

Response: `rehearsal` (test mode), `libraries[]` (`id`, `label`,
`configured`, `available`, `free_bytes`, `total_bytes`), `library`, `path`,
`crumbs[]` (`name`, `path`), `busy` (a sync is using the title this folder is
in), `job` (the newest run, or null) and `entries[]`, folders first:

| Field | Meaning |
| --- | --- |
| `name`, `path` | The name, and the path inside the library |
| `kind` | `folder`, `file` or `link` |
| `size` | Bytes, for a file. Null for a folder |
| `items` | How many things are directly inside a folder |
| `modified` | When it last changed |
| `video` | A video file |
| `episodes` | On a video in `tvshows` or `anime`: every episode the file holds, as `["S01E01", "S01E02"]`. Read by the app's one reader of episode numbers, so a range counts for each episode in it. `[]` when the name holds none. The Local view matches kept versions to a file by these, and does not read the name itself |
| `leftover` | A temporary copy a move to another disk left behind |
| `busy` | At the top of a library: a sync is using this title |

Errors: `404` for an unknown library or a folder that is gone (`code: GONE`),
`409` when the library has no folder set or it cannot be read, `400` for a bad
path.

### GET `/file-manager/facts`
What it does: what the Local view shows beside each title of one library.
Whether the remote server has a title is read from Explore's saved comparison;
this call never logs in to the remote server. Nested files and TBA episodes
are counted from the disk as it is now (one walk of the library folder).

Auth: required.

Query params:
- `library`: `movies`, `tvshows` or `anime`.

Response:

| Field | Meaning |
| --- | --- |
| `library` | The library asked for |
| `read_at` | When the disk was read |
| `remote.known` | A saved comparison exists and its read of the remote server worked |
| `remote.fresh` | It is under a day old. Only then is "not on the remote server" trusted |
| `remote.when` | How long ago it was saved, in words |
| `titles{}` | One entry per title folder (links left out), by folder name |
| `titles{}.remote` | `true`, `false`, or `null` for not known |
| `titles{}.nested`, `.seasons{}` | Video files in a nested folder: the total, and per season folder |
| `titles{}.tba`, `.tba_seasons{}` | Episodes still named TBA: the total, and per season folder |

Errors: `404` for an unknown library, `409` when the library has no folder set
or it cannot be read.

### POST `/file-manager/review`
What it does: works out what an action would do, step by step. Changes
nothing.

Auth: required.

Body, by `action`:

| `action` | Body |
| --- | --- |
| `rename` | `library`, `item` (path), `new_name` |
| `mkdir` | `library`, `path` (the folder to make it in), `new_name` |
| `move` | `library`, `items[]` (paths), `to_library`, `to_path` (the folder to move into) |
| `copy` | `library`, `items[]` (paths), `to_library`, `to_path` (the folder the copies go into). The originals stay |
| `merge` | `library`, `items[]` (folders), `to_library`, `to_path` (the folder to merge into) |
| `delete` | `library`, `items[]` (paths), `for_good` (only the JSON value `true` counts). Left out, the files are kept in Backups |

At most 500 `items`.

Response: `plan` with `action`, `library`, `rehearsal`, `title`, `stop` (why
none of it can run, or `""`), `warnings[]` (`kind`, `level`, `title`,
`text`), `totals` (`ready`, `blocked`, `files`, `bytes`), `confirm` (`typed`:
the text to type for a delete for good, else null; `password`: true for any
delete), `seen`, and `steps[]`. A delete's plan also has `for_good` and
`backups` (`ready`, `why`, `keep`: how many versions of one episode or film
Backups keeps, 0 for no limit).

Steps:

| Field | Meaning |
| --- | --- |
| `key`, `label`, `kind` | The step's id, the name shown, `folder` / `file` / `link` |
| `mode` | `rename` (a rename or a move), `duplicate` (a copy), `merge`, `create`, `backup` (a delete kept in Backups), `delete` (removed for good; also an empty folder or a half-made copy in a delete that is kept) |
| `from`, `to` | Each `{library, path, text}`; `text` reads "TV Shows / Example Show / Season 01" |
| `files`, `bytes` | What the step covers. For a merge: what would move |
| `state`, `why` | `ready`, or `blocked` with the reason |
| `notes[]` | Sentences about the step |
| `across` | True when a move, or a delete kept in Backups, goes to another disk: copied, checked, then the original removed |
| `kept` | Mode `backup`: `restorable` (files the Backups page can put back), `aside` (files kept in the Backups folder only), `links` (removed, not kept). On a finished run's step: `restorable` and `aside` as they were filed |
| `companions[]` | Rename of a video: `{from, to}` for each file renamed with it |
| `stay_count`, `stays[]`, `removes_folder` | Merge: files whose name is taken in the target (`{path, same_size}`, the first 40), and whether the folder is empty afterwards |

A warning's `level` is `warn` (it costs something later: a second copy, a
file that cannot be put back) or `note` (it only informs). `title` is its
headline and `text` the sentences under it.

| `level` | Kinds |
| --- | --- |
| `warn` | `delete_for_good`, `backups_aside`, `sync_brings_back`, `sync_copies_again`, `library_changed`, `title_unknown`, `remote_name` |
| `note` | `to_backups`, `backups_keep`, `across_disks`, `copy_takes_space`, `merge_stays`, `title_followed`, `season_renamed`, `old_name_kept` |

What a warning says about the remote server is read from Explore's saved
comparison of the library. The review never opens an SSH session.

Errors: `400` for a body that is not a JSON object, an unknown action, a bad
path or a name that cannot be used; `404` for an unknown library; `409` when
the disk cannot be read.

### POST `/file-manager/run`
What it does: starts the reviewed run in the background and returns it. In
test mode the run is a rehearsal and changes nothing.

Auth: required. For `delete`, kept in Backups or for good, the signed-in
admin's password again in the body.

Body: the same body as the review (with `for_good` exactly as reviewed), plus
`seen` (the plan's `seen`), for a delete `password`, and for a delete for good
`typed` (the plan's `confirm.typed`, as typed).

A delete kept in Backups goes through the Backup Engine: one run of kind
`file_delete` for the whole job, which moves each file into Backups as a
version that knows the path it had (reason `file_manager_delete`). No older
backup is removed to make room. If a file cannot be kept it stays where it
was, the files already kept stay kept, and the step is marked failed with
both counts and the reason.

The plan is built again from the disk before anything runs. The call is
refused when it is not the plan the review returned, so a run never does
anything that was not on the screen.

Errors, each with a `code` where one is listed:
- `400 PASSWORD_NEEDED`, `403 INVALID_CREDENTIALS`, `429 TOO_MANY_ATTEMPTS`:
  the password errors of `POST /remote-space/delete`, for a delete only
- `409 REVIEW_CHANGED` when the plan is not the one reviewed. Nothing is
  changed; review again
- `400 CONFIRM_NEEDED` when the text for a delete for good was not typed
- `409` when a run is already going, or no step can run now

### GET `/file-manager/jobs/latest`, GET `/file-manager/jobs/{job_id}`
What it does: a run and its steps. The run has `action`, `status`
(`running`, `done`, `interrupted`), `rehearsal`, `title`, `message`,
`actor_name`, `created_at`, `finished_at` and `progress` (`copy_bytes`,
`copied_bytes` while files are copied to another disk). Each step is the
review's step plus `status` (`waiting`, `running`, `done`, `skipped`,
`failed`) and `message`.

The `local_files_job` socket event carries the same run each time a step
changes.

Errors: `404` for a run that does not exist.

### POST `/file-manager/jobs/{job_id}/stop`
What it does: asks a running run to stop. The file being copied to another
disk is abandoned (its half-made copy is cleared, the original stays) and the
steps not yet reached are skipped. What is already done stays done.

Auth: required.

### GET `/file-manager/picture`
What it does: sends one picture from a library folder, as the file itself,
for the Local view's preview. The only file manager answer that is not JSON.
Behaviour: `../features/storage/file-manager.md` (Preview a picture).

Auth: required.

Query: `library` (`movies`, `tvshows` or `anime`) and `path` (the picture,
inside the library).

Response: the file's bytes. `Content-Type` is `image/jpeg`, `image/png`,
`image/webp` or `image/gif`, read from the file's first bytes and never from
its name. Sent with `X-Content-Type-Options: nosniff`, a sandboxing
`Content-Security-Policy` and `Cache-Control: private, no-store`.

Refusals are the usual JSON: `400` for a path that cannot be read or goes
through a link, `404` (`GONE`) when the file is not there, `409` when it
cannot be opened (a link in the last place is one), `413` (`TOO_BIG`) over
64 MiB, `415` (`NOT_A_PICTURE`) for any other ending or for a file whose
inside is not a picture.

### GET `/file-manager/upload/types`
What it does: lists the kinds of file that may be uploaded and their endings.
Behaviour: `../features/storage/uploads.md`.

Auth: required.

Response:
```json
{
  "success": true,
  "kinds": [{"id": "subtitle", "label": "Subtitles", "endings": [".ass", ".srt"]}],
  "head_bytes": 8192,
  "max_files": 100,
  "stream_schemes": ["http", "https", "rtsp", "rtmp", "rtmps"],
  "rehearsal": false
}
```

`kinds[].id` is one of `video`, `subtitle`, `audio`, `image`, `info`,
`stream`. `head_bytes` is how much of each file's start the review wants.

### POST `/file-manager/upload/review`
What it does: checks each chosen file by name, size and first bytes. Sends
nothing to the disk and changes nothing.

Auth: required.

Body:
```json
{
  "library": "tvshows",
  "path": "Example Show/Season 01",
  "files": [
    {"key": "f1", "name": "Example Show - S01E01 - Pilot.en.srt", "size": 41230,
     "head": "<the first head_bytes of the file, base64>"}
  ]
}
```

`key` is the caller's own handle and comes back unchanged. At most
`max_files` files.

Response: `{"success": true, "review": {...}}` where `review` holds
`rehearsal`, `library`, `path`, `where` (the folder as a person reads it),
`stop` (why nothing can be uploaded there right now, or `""`), `free_bytes`,
`totals` (`ready`, `blocked`, `bytes`) and `files`. Each file has `key`,
`name`, `kind`, `kind_label`, `size`, `state` (`ready` or `blocked`), `why`
and `notes`.

`stop` is set for the library folder itself, a folder that is gone, a title a
sync is using, and while a file manager run is going.

Errors: `400` for no files, too many files, or a path that cannot be used;
`404` for an unknown library; `413` for a body over the ordinary size limit.

### PUT `/file-manager/upload`
What it does: takes one file into one folder. The request body is the file
itself, nothing else, and is read as it arrives. This is the one request not
held to the 16 MiB body limit.

Auth: required.

Query params: `library`, `path` (the folder), `name` (the name to save
under).

Headers: `Content-Length` is required. `Content-Type` is not read;
`application/octet-stream` is the honest one.

The file is checked again from the bytes that arrive, written under a hidden
temporary name and given its real name only when all of it is there. In test
mode it is read to the end and not saved.

Response:
```json
{
  "success": true,
  "file": {
    "name": "Example Show - S01E01 - Pilot.en.srt",
    "path": "Example Show/Season 01/Example Show - S01E01 - Pilot.en.srt",
    "size": 41230,
    "kind": "subtitle",
    "kind_label": "Subtitles",
    "where": "TV Shows / Example Show / Season 01",
    "rehearsal": false,
    "message": "Saved in TV Shows / Example Show / Season 01.",
    "jellyfin": "Jellyfin will be asked to scan \"Shows\" in a moment."
  }
}
```

`jellyfin` (2.4.5) is what Jellyfin was told about the file, or why it could
not be told; empty when Jellyfin or its "Scan the library when files arrive"
switch is off. In test mode it says what would be asked.

Errors, each with a sentence in `error` and nothing kept:

| Status | `code` | When |
| --- | --- | --- |
| `400` | `CUT_OFF` | The connection ended, or sent nothing for two minutes, before the whole file arrived |
| `400` | | A path or name that cannot be used |
| `409` | `NAME_TAKEN` | The name, or a leftover of it, is already in the folder |
| `409` | `UPLOAD_BUSY` | Another upload is in progress |
| `409` | | The library folder itself, a title a sync is using, a file manager run in progress, or not enough room |
| `411` | | No `Content-Length` |
| `413` | | Too big for its kind |
| `415` | `NOT_ALLOWED` | A kind that is not uploaded, or a file whose inside does not match its ending |

## 10) Server Log Endpoints

Implementation: `routes/logs.py`. The backend log file location, rotation size
and retention are set by the logging configuration; see
`../operations/runtime-and-deployment.md`.

### GET `/logs`
What it does: returns recent backend log records, filtered by severity.

Auth: required.

Query params:
- `level` (default `ERROR`; one of `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`, `ALL`). Matching is not uniformly "that level and above": `ALL` returns everything, `ERROR` returns `ERROR` and `CRITICAL`, `WARNING` returns `WARNING`, `ERROR` and `CRITICAL`, and `DEBUG`, `INFO` and `CRITICAL` match that level **exactly**. So `level=INFO` hides errors. An unrecognised value is silently coerced to `ERROR` rather than rejected (`routes/logs.py:_normalize_level`, `_level_matches`).
- `limit` (default `200`, maximum `1000`)
- `search` (optional case-insensitive substring match)

The file is scanned backwards from the end, bounded between 1,000 and 20,000
lines, so a very large log does not have to be read in full.

Output JSON:
```json
{
  "status": "success",
  "log_file": "logs/dragoncp_backend.log",
  "level": "ERROR",
  "limit": 200,
  "line_count": 2,
  "size_bytes": 20971520,
  "last_modified": "2026-07-28T10:15:48",
  "lines": [
    { "level": "ERROR", "text": "2026-07-28 10:15:48 | ERROR | ... | message" }
  ]
}
```

`lines` holds objects, not strings, and is ordered oldest-first.

### GET `/logs/download`
What it does: downloads the whole backend log file.

Auth: required.

Output: the live log file as a `text/plain` attachment. Rotated files
(`.log.1` and older) are not served by any endpoint.

Errors:
- `404` `{"status":"error","message":"Log file is not available."}` when the file does not exist.

---

## 11) Simulation Endpoints

Runs the real transfer pipeline against throwaway files generated on the server,
so queueing, webhook status handling and the UI can be observed without touching
media or the remote server. Simulated rows are flagged `is_simulation` and are
removed by cleanup.

These replaced the former `POST /test/simulate` endpoints, which faked progress
rather than running anything and bypassed authentication when `TEST_MODE=1`.
These require auth and are safe to run in production.

Implementation: `services/simulation_service.py`, `routes/simulation.py`.

### GET `/simulation/status`
What it does: returns the scenarios on offer and what is currently on the board.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "scenarios": [
    {
      "key": "queue_overflow",
      "name": "Fill the queue",
      "description": "Starts more copies than there are slots...",
      "transfers": 5,
      "size_mb": 24,
      "bwlimit_kbps": 2000,
      "same_destination": false,
      "with_webhooks": true,
      "fail": false
    }
  ],
  "total": 0,
  "by_status": {},
  "finished": true,
  "disk_bytes": 0,
  "real_transfers_running": 0,
  "max_concurrent": 3
}
```

Scenario keys: `queue_overflow`, `path_conflict`, `slow_copy`, `failure`,
`season_batch`.

### POST `/simulation/start`
What it does: generates fixture files and starts the scenario's transfers
through the sync engine, as `simulation` runs (section 13). A simulation run
skips the batch, ready and safety stages and is not announced; the queue and
rsync are real.

Auth: required.

Input JSON:
```json
{"scenario": "queue_overflow", "confirm_busy": false}
```

Output JSON:
```json
{
  "status": "success",
  "message": "Fill the queue started with 5 transfers",
  "run_id": "sim_1785202435_caa5dd",
  "transfer_ids": ["simulation_sim_1785202435_caa5dd_0"]
}
```

Errors:
- `409` when real transfers are running and `confirm_busy` was not set. The body
  carries `code: "real_transfers_running"` and a `running` array naming them, so
  the caller can confirm before taking a queue slot:
  ```json
  {
    "status": "error",
    "code": "real_transfers_running",
    "message": "2 real transfer(s) are running. A simulation takes a queue slot and may delay them.",
    "running": [{"id": "webhook_123", "title": "Some Show", "status": "running"}]
  }
  ```
- `400` for an unknown scenario, a simulation already on the board, a scenario
  above the size ceiling, or too little free disk.

### POST `/simulation/stop`
What it does: cancels simulated transfers still moving, leaving the rows so the
result can be read.

Auth: required.

Output JSON:
```json
{"status":"success","message":"Stopped 3 simulation transfer(s)","stopped":3}
```

### POST `/simulation/cleanup`
What it does: removes every simulation row and the files it generated.

Deletes only rows carrying `is_simulation` and only files under the simulation
directory, and the sync runs flagged as simulations. Real transfers,
notifications, runs and media are untouched.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "message": "Cleared 5 transfer(s) and 5 notification(s)",
  "transfers_removed": 5,
  "notifications_removed": 5,
  "files_removed": true
}
```

---

## 12) Explore Endpoints

Explore compares the remote library against the local one and turns the
difference into a plan you approve before anything is written. It replaces the
browsing half of section 3 in the UI; those endpoints still exist and are still
served, but nothing in the React app calls them any more.

Two rules apply across this whole section:

- **The client never describes work.** It asks for a plan, the server computes
  and stores it, and every later call quotes the plan's id. A plan is single-use
  and expires 15 minutes after it is made.
- **Real status codes.** 400 bad input, 401 no session, 404 unknown
  library/series/season, 409 no remote browse session or an expired/used plan,
  422 needs an explicit override, 429 rate limited, 502 the remote listing
  failed. The `plan`, `dry-run`, `series` and `season` endpoints and
  `tree?refresh=1` share a per-user allowance of **12 calls per minute**,
  because each walks the remote library.

### GET `/explore/libraries`
What it does: the three libraries with both configured paths, whether each is
usable, and when it was last compared.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "libraries": [
    {
      "id": "tvshows",
      "label": "TV Shows",
      "remote_path": "/home/user/media/TV Shows",
      "local_path": "/mnt/media/tv_shows",
      "configured": true,
      "local_exists": true,
      "checked_at": "2026-07-31T09:12:04.113402"
    }
  ]
}
```

### GET `/explore/tree/{media_type}`
What it does: every series in one library with its rolled-up status, plus each
series' seasons so several can stay expanded at once.

Query: `check=auto` (opening the page) brings it up to date — the remote is
walked unless a walk from the last 2 minutes still answers (no import webhook
for that library since); `check=refresh` (Re-check, rate limited; `refresh=1`
is the older spelling) walks unless one finished under 10 s ago. Neither
parameter: the saved snapshot, `stale: true`, no remote access (or `auto` when
nothing is saved yet). Any other `check` is `400`.

When the remote cannot be read (no session and Auto-connect off, the reconnect
waiting out its spacing, the walk failing) and a snapshot exists, the answer is
`200` with the snapshot, `stale: true` and `remote_error` saying why; with no
snapshot it is the `409`/`502`, whose body carries `session`.

Extra fields: `walked` (this request read the remote), `remote_error`,
`session` (as `GET /explore/session`).

Auth: required.

Output JSON (abridged):
```json
{
  "status": "success",
  "media_type": "tvshows",
  "checked_at": "2026-07-31T09:12:04.113402",
  "stale": false,
  "series": [
    {
      "name": "Example Series (2019)",
      "status": "PARTIAL_SYNC",
      "season_count": 5,
      "exists_locally": true,
      "remote_bytes": 214748364800,
      "misplaced_count": 0,
      "counts": {"in_sync": 40, "nested": 0, "missing": 2, "upgraded": 1,
                 "local_only": 0, "nested_files": 0,
                 "remote_total": 43, "incoming_bytes": 6442450944,
                 "local_only_bytes": 0},
      "seasons": [ ... ]
    }
  ]
}
```

`status` is one of `SYNCED`, `NEEDS_REPAIR`, `PARTIAL_SYNC`, `OUT_OF_SYNC`,
`NO_INFO`. `counts.nested` counts episodes labelled `NESTED`;
`counts.nested_files` (and `misplaced_count`) every local media file in a nested
folder, whatever its label. A result saved before 2.3.2 has neither count.

### GET `/explore/session`
What it does: how the SSH session to the remote server stands.

Auth: required.

```json
{"status": "success", "session": {
  "connected": false, "auto_connect": true, "host": "remote.example",
  "last_error": "timed out", "last_error_kind": "network", "paused": false,
  "retry_at": "2026-10-20T12:01:30+00:00", "manual_retry_at": "2026-10-20T12:01:10+00:00"}}
```

`last_error_kind` is `auth` (refused login), `host_key` or `network`. `paused`:
after `auth` or `host_key`, nothing reconnects by itself until a person connects.
`retry_at`: the next automatic attempt; `manual_retry_at`: when Connect may be
pressed again.

### POST `/explore/connect`
What it does: connect now, from the Explore page, with the saved login. Spaced
like every other attempt.

Auth: required.

`200` `{"status":"success","ok":true,"message":"Connected","session":{…}}`;
`409` `{"status":"error","ok":false,"message":"… the next try is allowed at 14:03:00.","session":{…}}`.

### GET `/explore/series/{media_type}/{folder}`
What it does: one series with its seasons, from the library's last walk while it
is under two minutes old (see `/explore/tree`), else a new one.

Auth: required. Not rate limited since 2.3.2.

Not called by the React app — the tree already carries seasons — but it is the
middle step of the resource hierarchy and is covered by tests.

### GET `/explore/season/{media_type}/{folder}/{season}`
What it does: one season's episodes, each labelled, from the library's last walk
on the same two-minute rule; this disk is read fresh. The season carries
`checked_at`, when the remote was read.

Auth: required. Not rate limited since 2.3.2.

Output JSON (abridged):
```json
{
  "status": "success",
  "season": {
    "series": "Example Series (2019)",
    "season": 5,
    "name": "Season 05",
    "status": "PARTIAL_SYNC",
    "misplaced": [],
    "episodes": [
      {
        "label": "MISSING",
        "code": "S05E06",
        "season": 5,
        "episode": 6,
        "renamed": false,
        "remote_name": "Example Series - S05E06 - ... .mkv",
        "remote_size": 2051014656,
        "local_name": null,
        "local_size": null,
        "local_nested": false
      }
    ]
  }
}
```

`label` is one of `IN_SYNC`, `NESTED`, `MISSING`, `UPGRADED`, `LOCAL_ONLY`.
`NESTED` is the same file as the remote's, in a nested folder: never In sync,
never downloaded again; Repair moves it. `local_nested` says the local copy is
nested whatever the label — an upgrade or a local-only file can be stranded too.

For `movies` the season layer is a single pseudo-season named `Files`.

### GET `/explore/history/{media_type}/{folder}`
What it does: past Explore runs for this series, newest first, each with the
per-file records of what it did.

Query: `season=<season folder>` narrows to one season.

Auth: required.

### GET `/explore/repair/{media_type}/{folder}`
What it does: says what repairing the misplaced files in this scope would do.
Moves nothing. Local only — it works with the browse session down, because a
repair never asks the remote anything.

Query: `season=<season folder>` narrows to one season.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "plan": {
    "media_type": "tvshows",
    "scope": "Example Series (2019) — Season 05",
    "actions": [
      {
        "relative_path": "Example Series (2019)/Season 05/Example - S05E05.mkv/Example - S05E05.mkv",
        "destination": "Example Series (2019)/Season 05/Example - S05E05.mkv",
        "name": "Example - S05E05.mkv",
        "season_folder": "Season 05",
        "size": 2165283996,
        "wrapper": "Example Series (2019)/Season 05/Example - S05E05.mkv"
      }
    ],
    "blocked": [],
    "action_count": 1,
    "blocked_count": 0,
    "total_size": 2165283996,
    "blocker": null
  }
}
```

Each action carries a `rival` when another copy of the same episode or film is
already in place, and `needs_decision` is then true. The rival is found by
identity — the `SxxEyy` code, or for a film any media file in the movie folder —
not by filename, because a competing copy is almost never named the same.
`action_count` counts only the files that can simply be moved; `contested_count`
counts the ones needing a choice, and `reclaimable` is what deleting all of those
stranded copies would free.

`blocked` holds files the repair will not touch, each with a `reason` written for
a person: two stranded copies wanting the same destination, a wrapper folder
holding anything else, or a file sitting *above* its season folder and so
carrying nothing that says which season it belongs to. `blocker` is set when the
repair cannot run at all right now — an active transfer against the same title.

### POST `/explore/repair/{media_type}/{folder}`
What it does: moves the misplaced files back into place and removes the folders
they were buried in. Nothing is renamed and nothing is overwritten.

Auth: required.

Input JSON:
```json
{
  "season": "Season 05",
  "decisions": {
    "<stranded relative_path>": {
      "choice": "keep_existing",
      "rival": "<the rival relative_path the preview showed>"
    }
  }
}
```

Both optional. `season` narrows the scope. `decisions` answers the contested
files: `keep_existing` deletes the stranded copy and leaves the one in place,
`replace` does the opposite. A contested file with no decision is left alone and
reported in `failed` — the run never guesses which copy to keep.

`rival` must be the copy the preview displayed. The plan is rebuilt from disk
here, so if a different copy has appeared since, the decision no longer describes
what was agreed to and that file is refused rather than acted on.

The plan is rebuilt server-side from the disk as it is now, so the body cannot
name a file to move; a decision only selects between two files the server itself
found. Whichever copy loses is moved into Backups by the Backup Engine (one
run of kind `repair` for the whole repair), so both answers are reversible by
an ordinary restore. If a copy cannot be kept, nothing is deleted, and a copy
already kept is put back when the step after it fails.

Output JSON:
```json
{
  "status": "success",
  "scope": "Example Series (2019) — Season 05",
  "moved": [{"relative_path": "...", "destination": "...", "size": 2165283996}],
  "deleted": [{"relative_path": "...", "kept_instead": "...", "size": 734003200}],
  "replaced": [{"relative_path": "...", "replaced_by": "...", "size": 524288000}],
  "failed": [],
  "blocked": [],
  "moved_count": 1,
  "deleted_count": 1,
  "replaced_count": 1,
  "failed_count": 0,
  "directories_removed": 1,
  "moved_size": 2165283996,
  "freed_size": 734003200
}
```

Errors: `409` if a transfer is active against this title or the check could not
be made; `400` if nothing in scope can be repaired automatically.

### Renames (since 2026-10-23)

Episodes still named TBA get their real titles, here and in Sonarr's copy.
Served by `routes/renames.py`; behaviour in `../features/renames/README.md`.
Like Repair these are local: nothing reads the remote server, so they work with
the browse session down. They do read Sonarr — never on a page view: a preview
or a rename reads one series (its series list entry, episodes, files and
rename preview), a title check reads one episode list per series with a TBA
file. Requests to Sonarr are spaced half a second apart.

The comparison answers carry the counts these endpoints act on:
`placeholders` on every series and season of `GET /explore/tree/{media_type}`,
and `local_placeholder` on every episode of the season endpoint — media files
here still named TBA, read from names already listed.

Status codes as above, plus: `404` for the movies library (renames are for TV
shows and anime) or a folder not on this disk; `409` when a transfer is writing
into the series, when no TMDB key is set (TMDB endpoints), or when the names
changed since the preview.

### GET `/explore/rename/{media_type}/{folder}`
What it does: what renaming the TBA episodes here would do. Changes nothing.

Query: `season=<season folder>` narrows to one season.

Auth: required.

Output JSON (abridged):
```json
{
  "status": "success",
  "plan": {
    "media_type": "tvshows",
    "folder": "Example Show (2024)",
    "season": null,
    "scope": "Example Show (2024)",
    "items": [
      {
        "path": "Season 01/Example Show (2024) - S01E05 - TBA [WEBDL-1080p][GRP].mkv",
        "season_folder": "Season 01",
        "season": 1,
        "code": "S01E05",
        "old_name": "Example Show (2024) - S01E05 - TBA [WEBDL-1080p][GRP].mkv",
        "new_name": "Example Show (2024) - S01E05 - The Real Title [WEBDL-1080p][GRP].mkv",
        "title": "The Real Title",
        "source": "sonarr",
        "state": "ready",
        "reason": "",
        "sidecars": [{"old": "… - TBA [WEBDL-1080p][GRP].nfo", "new": "… - The Real Title [WEBDL-1080p][GRP].nfo"}],
        "sonarr_file_id": 501,
        "sonarr_rename": true,
        "retitle": false,
        "size": 1073741824
      }
    ],
    "counts": {"ready": 1, "waiting": 0, "skipped": 0, "sonarr_files": 1, "sidecars": 1, "from_tmdb": 0},
    "sonarr": {"state": "found", "series_id": 7, "title": "Example Show", "message": "In Sonarr as Example Show"},
    "tmdb": {"state": "off", "tmdb_id": null, "name": "", "link_source": null},
    "blocker": null,
    "test_mode": false
  }
}
```

- `state`: `ready` (has a new name), `waiting` (no title anywhere yet;
  `reason` says why — "Sonarr still says TBA", "Not in Sonarr. Find it on TMDB
  to get titles", "Sonarr only has “Episode 5” so far", an air date that does
  not match) or `skipped` (cannot be renamed safely: a name already taken, a
  double episode, a name off the naming format).
- `source`: `sonarr` or `tmdb`. `sonarr_rename` is true when Sonarr holds the
  file and will be asked to rename its copy to the same name.
- `retitle`: the file was named from TMDB earlier and Sonarr now has its own
  title.
- `sonarr.state`: `found`, `missing` (not in Sonarr), `unavailable` (did not
  answer) or `off`. `tmdb.state`: `linked`, `unlinked`, `unavailable` or `off`
  (no key).
- `blocker`: why a rename cannot run now (a transfer into the series), or null.

### POST `/explore/rename/{media_type}/{folder}`
What it does: renames what the preview showed, here and — for files Sonarr
holds — asks Sonarr to rename its copy (`RenameFiles`, the only write besides
`RefreshSeries` that DragonCP ever sends Sonarr). Records the run in the rename
history with `trigger_kind` `manual`. Under `TEST_MODE` it rehearses: the same
plan and report, nothing renamed, Sonarr not asked.

Auth: required.

Input JSON:
```json
{
  "season": "Season 01",
  "picks": [
    {"path": "Season 01/Example Show (2024) - S01E05 - TBA [WEBDL-1080p][GRP].mkv",
     "new_name": "Example Show (2024) - S01E05 - The Real Title [WEBDL-1080p][GRP].mkv"}
  ]
}
```

Both optional. Without `picks` every ready file in scope is renamed. The plan is
rebuilt from the disk and Sonarr here; a pick is applied only when the rebuilt
plan proposes exactly that new name for that file, so the body can never name a
file or a name the server did not propose itself.

Output JSON (abridged):
```json
{
  "status": "success",
  "run_status": "completed",
  "notification_id": "rename_manual_1792763743000",
  "series_title": "Example Show",
  "folder": "Example Show (2024)",
  "media_type": "tvshows",
  "total_files": 1,
  "success_count": 1,
  "failed_count": 0,
  "renamed_files": [],
  "sidecar_count": 1,
  "sonarr": {"asked": true, "ok": true, "files": 1, "command_id": 99,
             "message": "Sonarr is renaming its 1 copy/copies"},
  "dry_run": false,
  "trigger_kind": "manual",
  "message": "Renamed 1 file(s) in Example Show"
}
```

`status` is `success`, as on every endpoint; how the run went is `run_status`
(`completed`, `partial` or `failed`). Errors: `409` a transfer is writing into the series, or the
names changed since the preview; `400` nothing here can be renamed right now.

### POST `/explore/titles/refresh/{media_type}/{folder}`
What it does: asks Sonarr to fetch fresh titles for the series
(`RefreshSeries`), then checks the titles again in the background once Sonarr
says it is done (or after two minutes), and sends `titles_checked`. For a
series Sonarr does not have, or with Sonarr off, it checks TMDB again at once.

Auth: required.

Output JSON:
```json
{"status": "success", "asked_sonarr": true,
 "message": "Sonarr is fetching fresh titles. This checks again when it is done."}
```
When Sonarr was not asked, `asked_sonarr` is false and `summary` carries the
fresh check of the folder.

### GET `/explore/titles/{media_type}`
What it does: the last title check of every series in one library, and how
many episodes of each are still named TBA by the file records, for Explore's
tags and strip. Asks nothing and reads no folder.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "media_type": "tvshows",
  "titles": {
    "Example Show (2024)": {
      "state": "ready", "ready": 12, "waiting": 3, "skipped": 0, "placeholders": 15,
      "checked_at": "2026-10-23T09:00:00", "message": "In Sonarr as Example Show",
      "seasons": {"Season 01": {"ready": 12, "waiting": 3, "skipped": 0}},
      "tmdb": {"state": "off"}, "sonarr": {"state": "found", "series_id": 7}
    }
  },
  "named": {
    "Example Show (2024)": {"count": 15, "seasons": {"Season 01": 15}}
  }
}
```
`state` is `ready`, `waiting`, `not_in_sonarr`, `unknown` or `clear` (checked,
nothing named TBA on disk).

`named` is read from `media_file.placeholder`: episodes sitting straight
inside a season folder whose name still has TBA, per series folder and season
folder. A series with none has no entry. It is `null` while Index files has
not filled that library, and the caller then counts from Explore's last walk.
It follows every change DragonCP makes to a file; one renamed outside
DragonCP is counted until Check files records it.

### GET `/explore/titles/{media_type}/{folder}`
What it does: what the last check proposed for each file of one series, keyed
by the file's current name. Asks nothing.

Query: `season=<season folder>` narrows to one season.

Output JSON:
```json
{"status": "success", "files": {
  "Example Show (2024) - S01E05 - TBA [WEBDL-1080p][GRP].mkv": {
    "code": "S01E05", "season_folder": "Season 01",
    "old_name": "Example Show (2024) - S01E05 - TBA [WEBDL-1080p][GRP].mkv",
    "new_name": "Example Show (2024) - S01E05 - The Real Title [WEBDL-1080p][GRP].mkv",
    "state": "ready", "reason": "", "source": "sonarr", "retitle": false}}}
```
A check reads Sonarr's episode list only, so a name here can differ from the
preview's when Sonarr's own rename would change more than the title (a tag it
added to its naming since); the preview and the rename use Sonarr's name.

### POST `/explore/titles/check`
What it does: runs the title check. With `folder`, checks that one series now
and answers with its summary. Without, checks the TV and anime libraries in the
background (answers `202`) and sends `titles_checked` when done. A check someone
starts never alerts; the scheduled one (off by default; *Scheduled title check*
and *Check every (hours)* under Renames on Sonarr's Connection tab) opens a
*Titles ready* alert and sends one Discord message when it finds titles it has
not announced before.

Input JSON: `{"media_type": "tvshows", "folder": "Example Show (2024)"}` — both
optional.

Output JSON: `{"status":"success","summary":{"folder":"…","state":"ready","ready":12,"waiting":3,…}}`
or `{"status":"success","started":true,"after":4}` (`202`). `after` is
`checks_finished` from `GET /explore/title-jobs` when it started: the check is
done once that count is higher and nothing is checking.

### GET `/explore/title-jobs`
What it does: the title check and *Apply all ready*, running or done. The page polls
it every 3 seconds after starting either one, so the result still lands while
live updates are off (they close after a while idle). Asks nothing.

Output JSON:
```json
{"status": "success", "jobs": {"checking": false, "checks_finished": 5,
  "rename_all": {"tvshows": {"running": false, "run_id": "tvshows-1761500000000",
    "done": 2, "total": 2, "finished": { …same as rename_library_finished… }}}}}
```

### GET `/explore/rename-all/{media_type}`
What it does: what *Apply all ready* would rename across one library, from the
last title check. Asks nothing.

Output JSON:
```json
{"status": "success", "plan": {"media_type": "tvshows",
  "series": [{"folder": "Example Show (2024)", "checked_at": "…", "items": [ … ]}],
  "files": 12, "running": false, "test_mode": false}}
```

### POST `/explore/rename-all/{media_type}`
What it does: renames every ready episode in the chosen series, one series at a
time, in the background (answers `202`). Each series is its own run in the
rename history, built fresh from the disk and Sonarr exactly as a single rename
is. Sends `rename_progress` after each series and `rename_library_finished` at
the end; one Discord message covers the whole run.

Input JSON: `{"folders": ["Example Show (2024)", "Another Show (2020)"]}`.

Output JSON: `{"status":"success","started":true,"total":2,"run_id":"tvshows-1761500000000"}`.
`rename_library_finished` and `GET /explore/title-jobs` carry the same `run_id`.
`409` when one is already running for the library; `400` without a folder.

### GET `/explore/tmdb/search/{media_type}/{folder}`
What it does: TMDB shows matching the folder's name and year, best first, for
linking a series Sonarr does not have. `q=` searches for something else.

Output JSON:
```json
{"status": "success", "query": "Another Show",
 "results": [{"tmdb_id": 3003, "name": "Another Show", "year": 2020,
              "first_air_date": "2020-02-01", "overview": "…", "poster_path": "/x.jpg"}],
 "linked": null}
```
`409` without a TMDB key; `502` when TMDB did not answer.

### POST `/explore/tmdb/link/{media_type}/{folder}`
What it does: links the series folder to a TMDB show, then checks its titles
again. Input `{"tmdb_id": 3003}`. Output `{"status":"success","linked":{…},"summary":{…}}`.

### DELETE `/explore/tmdb/link/{media_type}/{folder}`
What it does: removes the link and checks again. Output
`{"status":"success","removed":true,"summary":{…}}`.

Socket events: `titles_checked` (a check finished), `rename_completed` (a
rename run finished — the same event Sonarr's webhook runs send),
`rename_progress` and `rename_library_finished` (*Apply all ready*).

### POST `/explore/plan`
What it does: evaluates an operation against a fresh comparison, stores it, and
returns the plan with its verdict and safety checks. Nothing is written.

Auth: required. Rate limited.

Input JSON:
```json
{
  "media_type": "tvshows",
  "operation": "sync_season",
  "folder": "Example Series (2019)",
  "season": "Season 05",
  "seasons": ["Season 04", "Season 05"],
  "codes": ["S05E06"]
}
```

| Field | Applies to | Notes |
|---|---|---|
| `operation` | all | `sync_series`, `sync_seasons`, `sync_season`, `download`, `replace` |
| `season` | `sync_season`, `download`, `replace` | Season folder name; ignored for movies |
| `seasons` | `sync_seasons` | Season folder names; one plan covers them all |
| `codes` | `download`, `replace` | Episode codes such as `S05E06` |

No operation removes a file the remote does not hold. `include_removals`, which
asked for that until 2.4.0, is ignored.

Output JSON (abridged):
```json
{
  "status": "success",
  "plan": {
    "plan_id": "plan_9f2c1ab34de5f678",
    "operation": "sync_season",
    "verdict": "This season sync downloads 2, replaces 1. 3 files kept only here are left as they are.",
    "safe": true,
    "is_destructive": true,
    "is_empty": false,
    "nested_files": 0,
    "kept_here": 3,
    "requires_override": false,
    "counts": {"fetch": 2, "supersede": 1,
               "incoming_bytes": 6442450944, "backup_bytes": 2147483648},
    "checks": [{"id": "free_space", "label": "The destination has room",
                "passed": true, "detail": "6.0 GB incoming, 900.1 GB free"}],
    "warnings": [],
    "groups": [{"season_label": "Season 05", "fetch": 2, "supersede": 1,
                "actions": [ ... ]}]
  }
}
```

`nested_files`: local media files in the plan's scope sitting in a nested
folder — for a download, only the episodes asked for. A plan never moves them
(Repair does); an empty plan with some says so in its `verdict`.

`kept_here`: local media files in a sync's scope that the remote does not hold.
A plan never lists, moves or counts them; the `verdict` says how many. Always 0
for `download` and `replace`. An action is `fetch` or `supersede`; `checks` holds
`free_space` and, when an episode matches more than one local file,
`duplicate_identity`.

### POST `/explore/dry-run`
What it does: runs the plan's own rsync command with `--dry-run` and reports
what rsync says. Changes nothing, and **leaves the plan runnable** — rehearsing
an operation must not be what stops you performing it.

Auth: required. Rate limited.

Input JSON: `{"plan_id": "plan_9f2c1ab34de5f678"}`

Output JSON (abridged):
```json
{
  "status": "success",
  "plan_id": "plan_9f2c1ab34de5f678",
  "report": {
    "ok": true,
    "ran": true,
    "exit_code": 0,
    "verdict": "rsync agrees: 2 file(s) would be downloaded, 1 would be replaced, with the current copy backed up first.",
    "summary": {"new": 2, "replaced": 1, "unchanged": 0, "directories": 0,
                "deleted": 0, "backed_up": 1,
                "incoming_bytes": 6442450944, "backup_bytes": 2147483648,
                "media_new": 2, "media_replaced": 1},
    "files": [{"change": "new", "rel": "Season 05/...mkv", "size": 3221225472,
               "itemize": ">f+++++++++", "is_media": true}],
    "backups": [ ... ],
    "warnings": [],
    "raw_tail": "Number of files: 3\n..."
  }
}
```

`ran` is `false` when the plan only removes files: there is nothing to transfer,
so rsync is never invoked and the local changes are reported from the plan.
`change` is one of `new`, `replaced`, `unchanged`, `deleted`, `directory`; an
`itemize` of `after-backup` marks a file rsync could not see as changing because
the plan moves its local copy aside first.

### POST `/explore/transfer`
What it does: executes a stored plan. Moves what the plan supersedes or removes
into that run's backup directory, then hands the file list to the normal
transfer pipeline — each season as an `explore` run in the sync engine
(section 13), handed to the queue before this call returns. Consumes the plan.

Auth: required.

Input JSON:
```json
{"plan_id": "plan_9f2c1ab34de5f678", "override": false, "confirm_text": ""}
```

A plan that failed its safety checks needs `override: true` **and**
`confirm_text` equal to the season label, or the series name when there is none;
anything else returns 422.

Output JSON:
```json
{
  "status": "success",
  "message": "Started 3 transfers — one per season (Season 01, Season 02, Season 03)",
  "runs": [
    {"season_label": "Season 01", "transfer_id": "explore_4b91cd77a0e2", "state": "running"},
    {"season_label": "Season 02", "transfer_id": "explore_9f21ab0c73de", "state": "running"},
    {"season_label": "Season 03", "transfer_id": "explore_2c04e8b1a9f7", "state": "QUEUED_SLOT"}
  ],
  "transfer_ids": ["explore_4b91cd77a0e2", "explore_9f21ab0c73de", "explore_2c04e8b1a9f7"],
  "transfer_id": null,
  "operation": "sync_series",
  "series": "Example Series (2019)"
}
```

**One transfer per season.** A transfer is scoped to a season folder everywhere
in this application, so a plan spanning seasons produces one ordinary transfer
for each. They land on distinct destinations and run in parallel up to the
queue's slot cap.

`transfer_id` is a convenience for the common single-season case and is `null`
whenever there is not exactly one. A plan with nothing to download starts
nothing and answers 400: there is no removal-only run since 2.4.0.

---

## 13) Sync Engine, Notifications and Scheduler Endpoints

Every sync passes the same nine stages — `receive`, `identify`, `batch`,
`ready`, `safety`, `queue`, `transfer`, `finish`, `tell` — whatever started it:
a Sonarr or Radarr webhook, the auto-scanner, a press of Sync, an Explore plan,
a restart or a simulation. (A restore is not a sync from 2.4.6: it is a Backup
Engine run, section 8. The `restore` kind below only describes restores made
before that.) Each pass is a **run**, kept in the
`sync_run` table and named by a `run_id` such as `run_3f2a9c1d0b7e`. A run is
what the webhook receivers and the manual sync endpoints answer with, because
its transfer is only created when the run reaches the queue. How each stage
behaves, and why a kind of sync skips one, is in
`../features/sync-engine/README.md`.

Implementation: `routes/sync_engine.py`, `services/sync_engine/`,
`services/alert_service.py`, `services/scheduler.py`.

Every endpoint in this section requires auth, and answers `503` with
`{"status":"error","message":"The sync engine is not running"}` when the part
it reads is not wired up. The alert and scheduler endpoints use that same
message.

The vocabulary, as `/sync/catalogue` serves it:

| Term | Values |
|---|---|
| Stage ids, in order | `receive`, `identify`, `batch`, `ready`, `safety`, `queue`, `transfer`, `finish`, `tell` |
| Stage status | `pending`, `running`, `waiting`, `passed`, `skipped`, `failed`, `refused` |
| Run state, open — not copying yet; a new request for the same folder joins it | `held` (automatic sync is off: waiting for a person), `waiting` (the ready check), `checking` (the safety dry run), `queued` |
| Run state, active — copying; a new webhook or manual request for the folder opens a follow-up run behind it | `transferring`, `paused`, `finishing` |
| Run state, finished | `completed`, `failed`, `cancelled`, `refused` (the safety check stopped it for a person), `interrupted` (a restart stopped it; an alert asks a person what to do) |
| Kind | `sonarr_webhook`, `radarr_webhook`, `auto_scanner`, `manual`, `explore`, `restart`, `restore`, `simulation` |

`explore`, `restore` and `simulation` runs never take in other requests
(`mergeable: false` in the catalogue).

Live updates go out over Socket.IO: `sync_run_updated` carries a run's list row
whenever the run changes, `sync_run_event` carries `{run_id, event}` for each
new log line, and `alerts_changed` carries the `/alerts/summary` figures.

### GET `/sync/catalogue`
What it does: describes the pipeline the engine runs — the stages, every kind
of sync and how it runs each stage, with the sentence shown for a stage it runs
differently or skips. A client draws the pipeline from this rather than keeping
its own copy.

Auth: required.

Output JSON (abridged):
```json
{
  "status": "success",
  "stages": [
    {"id": "receive", "label": "Receive", "tagline": "Who or what asked",
     "description": "Records the request and who or what made it — a webhook, the auto-scanner or a person — before anything else happens."}
  ],
  "kinds": [
    {
      "id": "radarr_webhook",
      "label": "Radarr webhook",
      "description": "One webhook per imported or upgraded movie. Never waits.",
      "mergeable": true,
      "stages": {
        "receive": {"mode": "run", "note": ""},
        "ready": {"mode": "skip", "note": "A Radarr webhook means one finished movie, so there is nothing to wait for — whether Radarr’s API is up or not."}
      }
    }
  ],
  "stage_statuses": ["pending", "running", "waiting", "passed", "skipped", "failed", "refused"],
  "states": {
    "open": ["held", "waiting", "checking", "queued"],
    "active": ["transferring", "paused", "finishing"],
    "terminal": ["completed", "failed", "cancelled", "refused", "interrupted"],
    "labels": {"held": "Waiting for a person", "completed": "Synced"}
  },
  "state_groups": {
    "open": ["held", "waiting", "checking", "queued"],
    "active": ["transferring", "paused", "finishing"],
    "live": ["held", "waiting", "checking", "queued", "transferring", "paused", "finishing"],
    "finished": ["completed", "failed", "cancelled", "refused", "interrupted"]
  },
  "alert_actions": {"sync_now": "Sync now", "dismiss": "Dismiss"},
  "alert_kinds": {"sync_refused": "Safety check", "transfer_failed": "Failed"}
}
```

- Each kind lists all nine stages. `mode` is `run` (the standard stage),
  `diff` (runs differently; `note` says how) or `skip` (`note` says why).
- The catalogue describes kinds, so it cannot show three skips the engine
  decides per run, each with its own sentence on the run's `safety` stage: a
  restart of a simulated transfer (which also skips `tell`), a single-file
  sync, and a restart of an Explore plan's transfer. `GET /sync/runs/{run_id}`
  shows what a given run actually did.
- `states.labels` holds a label for every state; `state_groups` are the names
  `/sync/runs?state=` accepts.
- `alert_actions` and `alert_kinds` map every alert action and kind to its
  label (see `/alerts` below).

### GET `/sync/runs`
What it does: one page of runs, newest first, each with its stage strip.

Auth: required.

Query parameters, all optional and combined with AND:

| Parameter | Meaning |
|---|---|
| `state` | one state, several separated by commas, or one group: `open`, `active`, `live` (open and active), `finished`, `all` (the default). A group name inside a comma list is read as a state and matches nothing |
| `kind` | one kind, or several separated by commas |
| `search` (or `q`) | matches title, folder, season, destination path, run id or transfer id, case-insensitively and anywhere in the value |
| `simulations` | `0`, `false` or `no` leaves simulation runs out; absent or anything else includes them |
| `copied` | `0` (or `false`, `no`): only runs whose Transfer stage never started — waiting to start, or ended before copying, which the Transfers page lists beside its transfers. `1` (or `true`, `yes`): only runs whose copy started. Absent: both. Decided from the Transfer stage, not `transfer_id`, which a retry inherits from the copy it retries |
| `limit` / `offset` | paging; `limit` defaults to `50` and is clamped to 1–200 |

Output JSON:
```json
{
  "status": "success",
  "limit": 50,
  "offset": 0,
  "total": 1,
  "state_counts": {"waiting": 1, "completed": 12},
  "runs": [
    {
      "run_id": "run_3f2a9c1d0b7e",
      "kind": "sonarr_webhook",
      "kind_label": "Sonarr webhook",
      "label": "Example Show — Season 01",
      "title": "Example Show",
      "season_name": "Season 01",
      "media_type": "tvshows",
      "source": "sonarr",
      "state": "waiting",
      "state_label": "Waiting for the download",
      "current_stage": "ready",
      "current_summary": "Sonarr is reachable (…). Waiting until 09:12:14 so the rest of the burst can join, then asking.",
      "outcome": null,
      "outcome_message": null,
      "transfer_id": null,
      "parent_run_id": null,
      "parent_relation": null,
      "is_simulation": false,
      "requested_by": {"kind": "automated", "name": "webhook-series", "label": "AUTO / webhook-series"},
      "stages": [
        {"id": "receive", "status": "passed"},
        {"id": "identify", "status": "passed"},
        {"id": "batch", "status": "passed"},
        {"id": "ready", "status": "waiting"},
        {"id": "safety", "status": "pending"},
        {"id": "queue", "status": "pending"},
        {"id": "transfer", "status": "pending"},
        {"id": "finish", "status": "pending"},
        {"id": "tell", "status": "pending"}
      ],
      "webhook_count": 1,
      "playback_wait": false,
      "next_check_at": "2026-10-05T09:12:14.113402+00:00",
      "created_at": "2026-10-05T09:12:04.113402+00:00",
      "updated_at": "2026-10-05T09:12:04.198733+00:00",
      "started_at": null,
      "finished_at": null
    }
  ]
}
```

- `total` — runs matching every filter.
- `state_counts` — runs per state across the whole table. It honours
  `simulations` only, so it does not move with `state`, `kind` or `search`.
- `label` — the title, with ` — <season>` when there is one.
- `current_summary` — the sentence the stage named in `current_stage` last
  wrote: what a run still moving is doing now, and for a finished run whatever
  its last stage said (`SyncRunStore.current_summaries`, read for the whole
  page at once). `null` when that stage has written nothing. Every place a run
  appears as a list row carries it — this list, the run itself and its
  `related` runs, `/sync/lookup` and the `sync_run_updated` socket event. Added
  2026-10-05.
- `source` — `sonarr` or `radarr` when a service is behind the request; often
  `null` otherwise.
- `transfer_id` — `null` until the run reaches the queue, where its transfer is
  created.
- `outcome` — set when the run ends: `completed`, `failed`, `cancelled`,
  `refused` or `interrupted`, with `outcome_message` saying why.
- `parent_relation` — `follow_up` (opened behind a copy of the same folder that
  was already running) or `retry` (a restart of an earlier run's transfer).
- `requested_by.kind` — `admin`, `automated` or `system`, as in the activity
  trail.
- `next_check_at` — when the ready check next looks again (asks Sonarr, or the
  fallback wait runs out); `null` outside the ready check.
- Timestamps are UTC ISO 8601.

### GET `/sync/runs/{run_id}`
What it does: one run in full — every stage with its sentence, detail and its
own log lines, the webhooks riding on it, its transfer, related runs, its
alerts, and what can be done to it now.

Auth: required.

Path param:
- `run_id`

The run carries every field of a `/sync/runs` row — `webhook_count` here
counts the `webhooks` below — plus the fields shown here.

Output JSON (abridged — list-row fields left out, one of the nine stages shown):
```json
{
  "status": "success",
  "run": {
    "run_id": "run_3f2a9c1d0b7e",
    "state": "waiting",
    "source_path": "/remote/tv/Example Show (2020)/Season 01",
    "dest_path": "/media/tv/Example Show (2020)/Season 01",
    "operation_type": "folder",
    "ready_mode": "ask",
    "checks_made": 0,
    "timer_due_at": "2026-10-05T09:13:04.113402+00:00",
    "ready_deadline_at": "2026-10-05T09:42:04.113402+00:00",
    "force_safety": false,
    "stage_detail": [
      {
        "id": "batch",
        "label": "Batch",
        "tagline": "Group requests for one folder",
        "description": "Looks for a batch already open for the same folder. ...",
        "mode": "run",
        "policy_note": "",
        "status": "passed",
        "summary": "Opened a new batch for Example Show — Season 01 with 1 webhook.",
        "detail": null,
        "started_at": "2026-10-05T09:12:04.143636+00:00",
        "finished_at": "2026-10-05T09:12:04.143636+00:00",
        "events": [
          {"id": 3, "run_id": "run_3f2a9c1d0b7e", "stage": "batch", "level": "success",
           "message": "Opened a new batch for Example Show — Season 01 with 1 webhook.",
           "data": null, "created_at": "2026-10-05T09:12:04.151967+00:00"}
        ]
      }
    ],
    "webhooks": [
      {"notification_id": "tvshows_7_s1_ef1201", "table": "sonarr_webhook",
       "label": "S01E01", "status": "pending", "season_number": 1,
       "title": "Example Show", "created_at": "2026-10-05 09:12:03",
       "sync_attached_at": "2026-10-05T09:12:04.160012+00:00", "transfer_id": null,
       "requires_manual_sync": 0, "manual_sync_reason": null}
    ],
    "transfer": null,
    "related": [],
    "alerts": [],
    "actions": ["go_now", "cancel"]
  }
}
```

- `stage_detail` — always nine entries, in stage order. `mode` and
  `policy_note` say how this run's kind treats the stage; `summary` is the
  stage's current sentence, `detail` its structured facts (the dry-run counts
  under `safety`, for example), and `events` its own log lines.
- `webhooks` — oldest first. Series rows carry an episode `label` such as
  `S01E01` or `S01E05–E06`; movie rows carry `year` and a `Title (year)`
  label. Both carry `requires_manual_sync` and `manual_sync_reason`
  (`SyncRunStore.webhooks`).
- `transfer` — `null` until the run has a transfer; then `transfer_id`,
  `status`, `progress`, `transport`, `progress_percent`, `bytes_transferred`,
  `total_bytes`, `speed_bps`, `eta_seconds`, `start_time`, `end_time`,
  `log_count` and `queue_reason`. The rsync lines are at
  `/transfer/{transfer_id}/logs`.
- `related` — list rows with a `relation`: the run this one follows or retries
  (`follow_up_of`, `retry_of`) and the runs that follow or retry it
  (`follow_up`, `retry`).
- `alerts` — up to 20 alerts raised about this run, in any state, newest first,
  in the `/alerts` shape.
- `ready_mode` — `ask` (asking Sonarr), `timer` (the fallback wait, used when
  Sonarr is not connected, does not answer, or the series has no TVDB id),
  `playback` (2.4.5: past the ready check, waiting at the Safety stage for
  someone to stop watching a file this sync replaces; that stage's `detail`
  then has `watching`, one `{path, title, user, device, paused}` per stream), or
  `null` before the ready check has decided. `checks_made` counts the
  questions put to Sonarr.
- `timer_due_at` — when the fallback wait runs out: the configured wait
  (`series_anime_sync_wait_time` in `/webhook/settings`, 30–900 seconds) after
  the first webhook, extended by the same again for each later one, never past
  15 minutes from the first.
- `ready_deadline_at` — the longest the ready check waits: 30 minutes after the
  run opened.
- `force_safety` — true once an admin chose to go ahead despite the safety
  check.
- `actions` — what can be done now:

| Action | Offered when | How |
|---|---|---|
| `go_now` | `held` or `waiting`, or `queued` with `playback_wait` (2.4.5: its copy is held back while a file it replaces is being watched) | `POST /sync/runs/{run_id}/go-now` |
| `cancel` | any open or active state | `POST /sync/runs/{run_id}/cancel` |
| `sync_anyway` | `refused` | `POST /sync/runs/{run_id}/sync-anyway` |
| `restart` | `failed` or `cancelled`, with a transfer | `POST /transfer/{transfer_id}/restart` — there is no run endpoint for it |

Error behavior:
- `404` `{"status":"error","message":"No such sync run"}`.

### GET `/sync/runs/{run_id}/events`
What it does: a run's log lines after a given one — what a live view polls for
between socket events.

Auth: required.

Query params:
- `after` (default `0`) — an event `id`; only later lines are returned
- `stage` (optional) — only that stage's lines

Output JSON:
```json
{
  "status": "success",
  "events": [
    {"id": 3, "run_id": "run_3f2a9c1d0b7e", "stage": "batch", "level": "success",
     "message": "Opened a new batch for Example Show — Season 01 with 1 webhook.",
     "data": null, "created_at": "2026-10-05T09:12:04.151967+00:00"}
  ]
}
```

Oldest first. `level` is `info`, `success`, `warning` or `error`. A run keeps
at most 2,000 lines; past that the oldest are dropped.

Error behavior:
- `404` for an unknown run.

### GET `/sync/lookup`
What it does: the run behind a transfer or a webhook, so any screen can link to
it.

Auth: required.

Query params (one of):
- `transfer_id` — the newest run that owns the transfer; failing that, the run
  named on the transfer row
- `notification_id` — the run the notification rides on now. A notification can
  move to a later run: a follow-up batch, or a restart.

When both are given, `transfer_id` is used.

Output JSON:
```json
{
  "status": "success",
  "run_id": "run_3f2a9c1d0b7e",
  "run": {"run_id": "run_3f2a9c1d0b7e", "state": "waiting", "stages": [ ... ]}
}
```

`run` is a `/sync/runs` row, except that `webhook_count` is `null` here.

Error behavior:
- `400` `Give a transfer_id or a notification_id` when neither is given.
- `404` `No sync run found` when nothing links to a run — for example a
  transfer or notification from before the sync engine existed.

### POST `/sync/runs/{run_id}/go-now`, `/cancel`, `/sync-anyway`
What they do: act on a run that has not finished. Each call is recorded in the
activity trail — `sync.go_now`, `sync.cancel`, `sync.sync_anyway` — refusals
included, against target type `sync_run`.

Auth: required.

Input: no body.

All three answer in one shape:
```json
{
  "status": "success",
  "ok": true,
  "run_id": "run_3f2a9c1d0b7e",
  "action": "promoted",
  "state": "waiting",
  "message": "Starting Example Show now.",
  "transfer_id": null,
  "queue_state": null
}
```

`200` with `status: "success"` when `ok` is true; otherwise `409` with
`status: "error"`, `action: "failed"` and `message` saying why. `404`
`{"status":"error","message":"No such sync run"}` for an unknown run.

**go-now** — a run that is `held` (automatic sync is off) or `waiting` in the
ready check goes now: the ready check passes at once and the run moves on to the
safety check. `action` is `promoted`. For a run already past the ready check
(checking, queued, copying, paused, finishing) it changes nothing and answers
`200`, with a message saying the sync is already on its way and naming its
state (`Example Show is already on its way (copying).`). `409` when the run
already ended (`This sync already ended.`). A `sonarr_webhook`,
`radarr_webhook` or `auto_scanner` run released this way counts as a manual
sync from then on: its result is announced as "Manual Sync", and a
safety-check refusal of it is not announced on Discord.

**cancel** — ends the run. A run in the queue, copying or paused has its
transfer cancelled; a run still held, in the ready check or in the safety check
is closed as `cancelled`, with its webhooks — and so is a queued run whose
transfer row has gone (deleted from the transfer list), which there is no
transfer to cancel for. `action` is `cancelled`. `409` when the run already
ended (`This sync already ended.`) or its transfer could not be cancelled.

**sync-anyway** — goes ahead with a run the safety check stopped (`refused`).
The safety stage is marked passed with a warning naming who overrode it, and
the run is handed to the queue inside this request, so `transfer_id` is filled
in and `state` is the run's state after the hand-off. `action` is `promoted`.
`409` when the run is not `refused`
(`Only a sync the safety check stopped can be overridden.`), when another sync
for the same folder is already on its way, or when the queue refused the
transfer — then `state` is `failed` and `message` says why.

### GET `/alerts`
What it does: the Notifications page — alerts, newest first. An alert is
something that needs a person; it stays open until an admin acts on it.

Auth: required.

Query params:
- `state` — `open` (default), `done`, `wrong`, `dismissed`, several of them
  separated by commas, or `all`. The Closed tab asks for
  `done,wrong,dismissed`. Spaces around a state are ignored; a name that is not
  a state matches nothing, so `all` inside a comma list does not mean all.
  Several states are accepted since 2026-10-05
- `kind` — one kind, or several separated by commas (table below)
- `limit` / `offset` — paging; `limit` defaults to `50` and is clamped to 1–200

Output JSON:
```json
{
  "status": "success",
  "limit": 50,
  "offset": 0,
  "total": 1,
  "open": 1,
  "by_severity": {"warning": 1},
  "alerts": [
    {
      "id": 1,
      "alert_id": "alert_7c1e04b9a2d3",
      "kind": "sync_refused",
      "kind_label": "Safety check",
      "severity": "warning",
      "title": "Sync stopped by the safety check: Example Show — Season 01",
      "message": "Would delete 40 files here. Nothing was written. Media server: 2 files · this disk: 0 · would delete 40 · would add 2.",
      "state": "open",
      "dedupe_key": "refused:run_3f2a9c1d0b7e",
      "run_id": "run_3f2a9c1d0b7e",
      "transfer_id": null,
      "unit_key": "/media/tv/Example Show (2020)/Season 01",
      "link": "/transfers?sync=run_3f2a9c1d0b7e",
      "actions": ["sync_anyway", "dismiss"],
      "action_buttons": [
        {"id": "sync_anyway", "label": "Sync anyway"},
        {"id": "dismiss", "label": "Dismiss"}
      ],
      "data": {"reason": "Would delete 40 files here", "counts": "...",
               "explore": {"media_type": "tvshows", "folder": "Example Show (2020)", "season": "Season 01"}},
      "occurrences": 1,
      "created_at": "2026-10-05T09:12:14.364264+00:00",
      "updated_at": "2026-10-05T09:12:14.364264+00:00",
      "resolved_at": null,
      "resolved_action": null,
      "resolved_by_kind": null,
      "resolved_by_name": null,
      "resolved_by_account_id": null
    }
  ]
}
```

- `total` — alerts in the requested `state` (or states) and, when given, `kind`.
- `open`, `by_severity` — the `/alerts/summary` figures, always for open
  alerts.
- `severity` — `warning`, or `failure` for a failed transfer.
- `dedupe_key` — one open alert per subject. The same thing happening again
  while the alert is open bumps `occurrences` and updates `message` instead of
  opening a second alert. For `scanner_gap`, `integration_down` and
  `job_failing`, which watch a condition, an alert with the same key that a
  person closed with `dismiss` or `mark_wrong` in the last 24 hours keeps a new
  one from opening, or being announced; after that, a condition still there
  opens one again. `missed_sync` keys on `missed:<unit_key>` and has its own
  rule: see its row below.
- `unit_key` — the destination folder the alert is about, when it is about one.
- `link` — where the web app shows the subject: `/transfers?sync=<run_id>` (the
  sync panel on Transfers) for a run, `/integrations/<source>` for an
  integration; `null` when there is neither. Alerts opened before 2026-10-06
  carry `/pipeline/<run_id>`, which the web app redirects to the same place.
- `actions` — what this alert offers; `action_buttons` adds each button's
  label.
- `resolved_*` — who closed it, when and how. `resolved_action` is `auto` when
  the alert closed itself.

| `kind` | `kind_label` | Opens when | `actions` |
|---|---|---|---|
| `restart_unfinished` | After a restart | webhooks were waiting to sync when DragonCP stopped | `sync_now`, `mark_done`, `mark_wrong`, `dismiss` |
| `transfer_unknown` | Result unknown | DragonCP restarted during a copy and could not read how it ended | `retry`, `mark_done`, `dismiss` |
| `stuck_download` | Stuck download | a season synced without a download stuck in Sonarr | `dismiss` |
| `ready_timeout` | Waited 30 minutes | a season synced after 30 minutes with Sonarr still downloading | `dismiss` |
| `sync_refused` | Safety check | the safety dry run stopped a sync | `sync_anyway`, `dismiss` |
| `transfer_failed` | Failed | a transfer failed, or the queue refused it. For a restore the title reads `Restore failed: …` and the message ends `Run it again from the Backups page.` | `retry`, `mark_done`, `dismiss`; for a restore, `dismiss` only |
| `scanner_gap` | Auto-scanner | the auto-scanner tried a gap twice and will not retry it by itself | `sync_now`, `dismiss` |
| `missed_sync` | Missed auto-sync | the auto-scanner, set to Alert only, found an import nothing has synced. `data.explore` (`media_type`, `series`, `season`) is where the web app's **Open in Explore** goes. Found again, it is not bumped unless a newer import arrived; dismissed, it stays closed until one does; closes itself (`auto`) once the folder is synced | `dismiss` |
| `integration_down` | Integration | Sonarr did not answer the ready check; closes itself (`auto`) when it answers again | `dismiss` |
| `job_failing` | Scheduler | a background job failed three times in a row; closes itself (`auto`) on its next success | `run_now`, `dismiss` |

### GET `/alerts/summary`
What it does: how many alerts are open — the dot on the header bell and the
count beside Notifications in the sidebar.

Auth: required.

Output JSON:
```json
{"status": "success", "open": 2, "by_severity": {"warning": 1, "failure": 1}}
```

### POST `/alerts/{alert_id}/action`
What it does: does what the alert's button says, then closes the alert. If the
action itself fails, the alert stays open.

Auth: required.

Path param:
- `alert_id`

Input JSON:
```json
{"action": "sync_anyway"}
```

| `action` | What it does | Alert becomes |
|---|---|---|
| `sync_now` | Syncs the webhooks the alert names, as the notification sync endpoints do; for an auto-scanner gap, submits a `manual` run for the folder it names | `done` |
| `retry` | Restarts the alert's transfer, as `POST /transfer/{transfer_id}/restart` does | `done` |
| `sync_anyway` | Overrides the safety check on the alert's run, as `POST /sync/runs/{run_id}/sync-anyway` does | `done` |
| `run_now` | Runs the alert's scheduler job, as `POST /scheduler/jobs/{name}/run` does | `done` |
| `mark_done` | On `transfer_failed`, `transfer_unknown` and `restart_unfinished` alerts it records the work as finished: the webhooks the alert lists are marked `completed`, and when the alert names a run, that run is closed as `completed` and its webhooks are marked `completed`. The transfer itself keeps its own status — a `failed` transfer stays `failed` in the history, and the run's Finish stage says so. On other kinds it only closes the alert | `done` |
| `mark_wrong` | Closes the alert only | `wrong` |
| `dismiss` | Closes the alert only. Accepted on every open alert, whether offered or not | `dismissed` |

Output JSON:
```json
{
  "status": "success",
  "message": "Going ahead despite the safety check.",
  "alert": {
    "alert_id": "alert_7c1e04b9a2d3",
    "state": "done",
    "resolved_action": "sync_anyway",
    "resolved_at": "2026-10-05T09:20:41.563086+00:00",
    "resolved_by_kind": "admin",
    "resolved_by_name": "admin",
    "resolved_by_account_id": 1
  }
}
```

`alert` is the whole alert in the `/alerts` shape, after the change. Each
successful action is recorded in the activity trail as `alert.resolve`.

Error behavior:
- `400` `Unknown action '<action>'` when `action` is missing or not one of the
  seven above.
- `404` `No such alert`.
- `409` when the alert is already closed (`This alert is already closed`), the
  action is not one it offers, or the action itself failed. The body carries
  `message` and the alert as it stands.

### GET `/scheduler/jobs`
What it does: every background job on the scheduler's clock, with its switch,
interval, last run and next run. This release registers two:
`sonarr_auto_scanner` and `radarr_auto_scanner`.

Auth: required.

Output JSON:
```json
{
  "status": "success",
  "jobs": [
    {
      "name": "sonarr_auto_scanner",
      "label": "Sonarr auto-scanner",
      "description": "Asks Sonarr what it imported and syncs anything this disk does not have yet.",
      "enabled": true,
      "interval_seconds": 3600.0,
      "running": false,
      "last_run_at": "2026-10-05T08:00:04.113402+00:00",
      "last_finished_at": "2026-10-05T08:00:09.551210+00:00",
      "last_ok": true,
      "last_result": {"ok": true, "summary": "Checked 42 Sonarr title(s): everything it imported is here."},
      "consecutive_failures": 0,
      "next_run_at": "2026-10-05T09:00:04.113402+00:00"
    }
  ]
}
```

- `enabled` and `interval_seconds` are read from the job's own settings on every
  call — for the auto-scanners, the switch and interval on the Sonarr and Radarr
  integrations. `interval_seconds` is `null` when the job is off, and so is
  `next_run_at`; `next_run_at` is also `null` until the scheduler's first tick
  after start-up.
- `last_result` — what the last run returned, minus any stack trace; `summary`
  is the sentence to show. `{}` until the job has run. An auto-scanner run also
  reports `found`, `started`, `already_on_its_way`, `held_back`,
  `needs_a_person`, `failed`, `since` and its `decisions`.
- `last_run_at`, `last_finished_at`, `last_ok`, `last_result` and
  `consecutive_failures` are kept in the `scheduled_job` table and survive a
  restart. Three failures in a row open a `job_failing` alert.

### POST `/scheduler/jobs/{name}/run`
What it does: runs a job now, whatever its schedule — a job whose switch is off
runs once. Returns as soon as the run has started; the job runs in the
background.

Auth: required.

Path param:
- `name` — a job name from `/scheduler/jobs`

Output JSON:
```json
{"status": "success", "message": "Started.", "job": {"name": "sonarr_auto_scanner", "running": true}}
```

`job` is the job in the `/scheduler/jobs` shape. The call is recorded in the
activity trail as `scheduler.run_now`.

Error behavior:
- `404` `{"status":"error","message":"No such job"}`.
- `409` `That job is already running.`, with `job` — a job never overlaps
  itself.

---

## 14) Media Library Endpoints

The Library, Queue and History tabs of the Sonarr and Radarr integrations.
`{source}` is `sonarr` or `radarr`; anything else is a `404`. Every endpoint
answers `503` when the title index is not available.

Responses here use `success` (`true`/`false`) and `error` rather than the
`status` envelope. Sonarr and Radarr are only ever read: the connector adapters
refuse any verb but GET and HEAD.

Implementation: `routes/media_library.py`, `services/media_index.py`,
`services/library_compare.py`, `services/local_library.py`,
`services/auto_scanner.py` (`sync_one`).

### GET `/library/{source}`
What it does: one row per title the service holds, with what this disk holds
beside it and a verdict, worked out from one catalogue read, the service's
imports of the last 14 days and the disk — never a call per title. A title
opened with the endpoint below in the last ten minutes carries that exact answer
instead. The rules are in
[integrations](../features/integrations/README.md#the-library-tab-in-sync-or-not).

Auth: required.

Query: `refresh=1` (or `true`, `yes`) pulls the service's whole catalogue into
the index first.

Output JSON: `source`, `live` (false when the service could not be read and the
index answered instead), `history_checked` (false when the import history could
not be read, so only the counts were compared), `total`, `counts` (titles per
`sync_state`) and `items`, plus `success: true`, `read_only: true` and
`test_mode`.

Each item keeps the fields the auto-scanner reads (`present_locally`,
`service_has_files`, `seasons[]` with `season_number`, `episode_file_count`,
`files_here`, `counts_towards_state`; `service_item_id`, `service_path`,
`local_folder`, `media_type`, `external_id`, `title`) and adds:

- `sync_state` — `out_of_sync`, `needs_repair` (nothing else wrong, but a
  media file sits in a nested folder), `in_sync`, `kept_here` (in sync, with
  more kept here than the service still holds), `never` (nothing here), `no_files` (the
  service holds no files), `orphan` (the service no longer lists it) or
  `unknown`. Until 2026-10-06 the words were `synced`, `partial`, `never`,
  `no_files`, `orphan` and `unknown`.
- `state_reason` — one sentence; `state_exact` — whether it came from a
  file-by-file comparison.
- `attention` — why it is out of sync, each `{kind, season_number, count, …}`:
  `new_import` and `new_file` (with `episodes` and `imported_at`), `short` and
  `season_not_here` (with `theirs` and `ours`), `missing`, `different`, and
  `nested` (with `episodes` and `paths`: files a folder too deep, after any
  other reason).
- `kept_here_count`, `last_import_at`, `service_files_counted` and
  `episodes_here` (the counts line; Specials left out), and for a film
  `service_file_size`, `local_file_size` and `quality`.
- per season, `episodes_here` (distinct episodes read from the file names) and
  `folder_here`.

### GET `/library/{source}/{external_id}`
What it does: one title compared episode by episode — the panel a Library card,
a History row or a Queue row opens. Read-only towards the service: the series,
its episodes and its files (or the film), and a fresh read of the one folder
here.

Auth: required. `external_id` is the TVDB id (Sonarr) or TMDB id (Radarr).

Output JSON:
```json
{
  "success": true, "source": "sonarr", "external_id": "900001",
  "live": true, "found": true, "read_only": true,
  "title": {"title": "Example Show", "year": 2021, "poster": "https://…",
            "status": "continuing", "network": "Example Network", "monitored": true,
            "local_folder": "Example Show (2021)", "media_type": "tvshows", "…": "…"},
  "state": "out_of_sync",
  "summary": "1 episode on Sonarr is not here yet: S01E08 “Episode Eight”.",
  "counts": {"missing_here": 1, "different": 0, "in_sync": 0, "only_here": 7, "not_downloaded": 0},
  "seasons": [{
    "season_number": 1, "specials": false, "counts_towards_state": true,
    "folder_here": "Season 01", "service_folder": "Season 01", "explore_season": "Season 01",
    "counts": {"missing_here": 1, "only_here": 7, "…": 0},
    "state": "out_of_sync", "service_file_count": 1, "files_here": 7, "episodes_here": 7,
    "local_only_files": 7, "last_synced_at": "2026-10-01T10:00:00+00:00",
    "unidentified_here": [],
    "episodes": [{
      "code": "S01E08", "season_number": 1, "episode_number": 8, "title": "Episode Eight",
      "air_date": "2026-10-04", "monitored": true, "state": "missing_here",
      "service_file": {"name": "Example Show (2021) - S01E08 - Episode Eight [WEBDL-1080p].mkv",
                       "size": 1503238553, "quality": "WEBDL-1080p",
                       "custom_formats": ["WEB Tier 01"], "custom_format_score": 1700, "…": "…"},
      "local_file": null, "local_duplicates": 0
    }]
  }],
  "movie": null,
  "attention": [{"kind": "missing", "season_number": 1, "count": 1, "episodes": ["S01E08"]}],
  "kept_here_count": 7,
  "last_synced_at": "2026-10-01T10:00:00+00:00",
  "actions": {
    "sync": {"offered": false, "seasons": [],
             "reason": "Season 1 also holds 7 files kept only here. Syncing the whole season folder would remove them, so the safety check would stop it. Fetch only what is missing in Explore."},
    "explore": {"media_type": "tvshows", "series": "Example Show (2021)", "season": "Season 01"}
  },
  "computed_at": "2026-10-06T12:00:00+00:00"
}
```

- Episode `state` is `in_sync` (same file, by size), `different` (both have
  it, sizes differ), `missing_here` (needs syncing), `nested` (here only in a
  folder below the season folder; `local_file.nested` is true and
  `local_file.relative_path` says where), `only_here` (normal after the media
  server's cleanup) or `not_downloaded`. `state` for the title uses the
  list's words; it is `out_of_sync` exactly when an episode outside Specials
  is `missing_here` or `different`, else `needs_repair` when a media file is
  nested. Each season carries `nested_here` (paths), the title `nested_files`.
- A film has `seasons: []` and `movie: {state, service_file, local_file,
  other_files_here}`.
- `actions.sync.offered` is true only where the title's Sync
  (`POST /library/{source}/sync`) would copy season folders holding nothing kept
  only here; otherwise `reason` says why not. `actions.explore` names the
  Explore library, folder and season (`/media/<media_type>?series=…&season=…`)
  where only the missing files can be fetched, and `nested_season`, the first
  season holding a nested file — where "Repair in Explore" opens.

### GET `/library/{source}/{external_id}/history`
What it does: one title's history, newest first: the service's own events for
it beside DragonCP's syncs of its folder here. The History tab of the series
pop-up reads it. Read-only on both sides: one call to the service
(`/api/v3/history/series` or `/api/v3/history/movie`), plus Sonarr's episode
list when its history names episodes by id only.

Auth: required. `external_id` is the TVDB id (Sonarr) or TMDB id (Radarr): `400`
when it is not a number, `404` when nothing knows it.

Output JSON:
```json
{
  "success": true, "source": "sonarr", "external_id": "900001",
  "live": true, "read_only": true, "total": 3,
  "entries": [
    {"at": "2026-10-05T01:23:00+00:00", "side": "dragoncp", "kind": "sync",
     "title": "Sync of Season 01 was stopped by the safety check",
     "detail": "Sonarr webhook · Would delete 7 media files but only receive 1",
     "status": "not_done", "episodes": [], "run_id": "run_3f2a9c1d0b7e",
     "state": "refused", "season": "Season 01"},
    {"at": "2026-10-04T06:53:00+00:00", "side": "service", "kind": "imported",
     "title": "Sonarr imported S01E08", "detail": "Episode Eight · WEBDL-1080p · 1.6 GB",
     "status": "info", "episodes": ["S01E08"], "quality": "WEBDL-1080p",
     "custom_formats": ["WEB Tier 01"], "service_id": 1},
    {"at": "2026-10-02T04:39:00+00:00", "side": "service", "kind": "deleted",
     "title": "Sonarr deleted its files for S01E01 to S01E07", "detail": "Deleted by hand",
     "status": "info", "episodes": ["S01E01", "…", "S01E07"]}
  ]
}
```

- `status` is `done`, `not_done` (stopped by the safety check, cancelled, cut
  off by a restart), `failed`, `in_progress` or `info`. An import's status is
  left `info`: whether its episode is here now is the episode comparison's to
  say, and the pop-up marks it from `GET /library/{source}/{external_id}`.
- DragonCP's side is every sync run whose destination is the title's folder or
  inside it (rehearsals left out), and the transfers from before the sync
  engine that no run covers ("Before sync records").
- A burst of the same deletion or rename within ten minutes is one entry
  naming every episode.
- With the service down, `live` is false and only DragonCP's side is listed.
- At most 150 entries; `total` counts them all.

Error behavior:
- `400` when `external_id` is not a number.
- `404` `{"success": false, "error": "Sonarr does not list this title"}` when
  neither the service nor the index knows it.
- `200` with `live: false` and `message` when the service is not connected or
  does not answer.

### GET `/library/{source}/history`
What it does: a page of the service's own history, each row with its title and
episode folded in by the service (`includeSeries`/`includeEpisode`, or
`includeMovie`), and titles the index knows matched in.

Auth: required.

Query params: `page` (default `1`), `page_size` (default `50`, clamped to
1–200), `event` (`imported`, `grabbed`, `deleted`, `failed`, `renamed`,
`ignored`, or `all`; the service filters, so `total` is the filtered count).
`400` when `page` or `page_size` is not a number or `event` is not one of those.

Output JSON: `source`, `live`, `records`, `page`, `page_size`, `total`, `event`,
plus `success` and `read_only`. Each record carries `event_type` (the
service's own name), `event` and `event_label`, `date`, `source_title` (the
release), `quality`, `custom_formats` (names) and `custom_format_score`,
`title` and `year`, `season_number`, `episode_number`, `episode_code`
(`S01E08`), `episode_label` (`1x08`), `episode_title`, `download_client`,
`indexer`, `release_group`, `size`, `reason` (why it was deleted, why it
failed, what it was renamed from), `external_id` (set even for a title the
index does not know) and `known_here`. When the service is not connected or
does not answer, `live` is false, `records` is empty and `message` says which.

### GET `/library/{source}/queue`
What it does: what is waiting on the service, and why each row is waiting. Rows
that need attention come first. The service folds each row's title and episode
in; the Ready check's own queue read is unchanged.

Auth: required.

Output JSON: `source`, `live`, `rows`, `counts` (rows per `verdict`), `total`,
`needing_attention` and `holding_a_sync`, plus `success` and `read_only`. Each
row carries `verdict`, `why`, `holds_sync` and `needs_attention` beside the
service's own progress, size and download-client fields, and `title`, `year`,
`episode_code`, `episode_title`, `quality`, `custom_formats`, `seconds_left`,
`external_id`, and its state in plain words: `status_label` (Downloading,
Waiting to import, Importing, Imported, Stuck, Failed, Stale, Paused, Queued,
Delayed, Unrecognised), `status_detail` (the reason, often the service's own
sentence), `status_text` ("Stuck: …") and `tone` (`brand`, `warn`, `crit`,
`ok`, `muted`). When the service is not connected or does not answer, `live` is
false, `rows` is empty and `message` says which.

### POST `/library/{source}/sync`
What it does: syncs what this disk is missing of one title, because someone
pressed Sync on it. What to fetch is worked out on the server from the service
as it is now: for Sonarr, every season that counts towards the title's state
and holds fewer files here than in Sonarr; for Radarr, the movie when it is not
here. Each becomes a `manual` run in the sync engine (section 13), so the
safety check and the queue apply as for any other sync.

Auth: required.

Input JSON — the title's TVDB id for Sonarr, TMDB id for Radarr:
```json
{"external_id": "900001"}
```

Output JSON:
```json
{
  "success": true,
  "transfers_started": 1,
  "error": "",
  "runs": [
    {"ok": true, "run_id": "run_3f2a9c1d0b7e", "action": "opened", "state": "checking",
     "message": "Sync started for Example Show — Season 02.", "transfer_id": null,
     "queue_state": null}
  ]
}
```

- `runs` — one entry per season (or the movie), in the shape the run actions
  answer with. Before the sync engine this response carried a `decision` object
  instead.
- `transfers_started` — despite its name, the number of runs the engine
  accepted. No transfer exists yet when this returns; each run creates its own
  once its safety check passes.

Error behavior:
- `400` `external_id is required`.
- `409` with `success: false` and `error` when there is nothing to start: the
  service did not answer, the title is not recorded, the service holds no files
  for it yet, or everything it holds is already here. When every run was
  refused, `error` joins their messages and `runs` is present too.
- `500` on an unexpected error; `503` when syncing from the library view is not
  available.

### POST `/library/{source}/refresh`
What it does: pulls the service's catalogue into the index. A POST because it
writes — to this side's database only.

Auth: required.

Output JSON:
```json
{"success": true, "source": "sonarr", "titles_seen": 128, "read_only": true}
```

Error behavior:
- `502` when the service does not answer.

---

## Full Endpoint Coverage Checklist

This document covers these `/api/*` routes from the backend Python route decorators:
- 7 auth endpoints
- 3 activity endpoints
- 8 config/SSH endpoints
- 1 display rule endpoint (`/time-rule`, in `app.py`, no auth)
- 2 media endpoints (`/media-types` and `/media/dry-run`; the rest were retired
  with Browse Media)
- 13 transfer endpoints (including `pause`, `resume` and `bulk-delete`)
- 30 webhook-related endpoints (receivers, management, rename including Undo,
  settings)
- 15 connector endpoints (listing, settings, destinations, mentions, routing,
  delivery history)
- 28 backup endpoints
- 7 debug endpoints
- 4 simulation endpoints
- 2 server log endpoints
- 24 explore endpoints: 13 in `routes/explore.py` (including `repair`), and the
  11 rename, title-check and TMDB endpoints in `routes/renames.py`
- 13 sync engine, alert and scheduler endpoints
- 7 media library endpoints
- 6 media index (title) endpoints
- 11 file manager endpoints (`/file-manager/*`, 2.4.3), 3 of them for uploads
  and 1 for showing a picture

Total covered: 163 method+path API endpoints (recounted 2026-10-23), plus the
media tools and media index sections added since.

Not covered here: the 8 `/remote-transfer/*` endpoints in
`routes/remote_daemon.py`, which `../features/fast-transfers/README.md` lists.
With them the backend serves 171.

Counts verified against the `@*_bp.route`/`@app.route` decorators in `routes/`
and `app.py`, counting one per method+path. `GET /` and
`GET /<path:frontend_path>` are excluded: they serve the React application
shell and are not API routes.
