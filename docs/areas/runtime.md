# Runtime: what to know before changing it

## What it is for

How DragonCP is put together, started, kept running, logged and stopped. One
process serves the web page, the API and live updates, and does all background
work, so that syncs go on with nobody watching. What each piece of work does is on
its own area page. How to deploy and roll back is in `docs/operations/`.

## How it flows

**Starting.** systemd starts Gunicorn with `deploy/gunicorn.conf.py`: one worker, 8
threads. The worker loads `app.py`, and loading that file is the start. In this order:

1. The env file is copied into the environment, then logging starts. Without
   `SECRET_KEY` it stops here.
2. `DatabaseManager` creates missing tables and columns.
3. `TransferCoordinator` builds the queue, both engines, the alerts and the
   scheduler. Copies whose rsync is gone are marked failed, and copies that survived
   are watched again (`resume_active_transfers`). No new copy starts.
4. Accounts, the activity trail, settings and live updates are connected.
5. The other services are built. Each closes what a restart cut short and registers
   its scheduled job. In the middle of them `configure_connectors` makes messages
   possible: a service built before it cannot send one yet, and `notify` says nothing.
6. `start_background` comes after all of that: the sync engine's recovery, the
   Backup Engine, what the watchers found meanwhile, `promote_waiting`, and the
   scheduler last. The Backup Engine locks the folders of an interrupted restore or
   Undo before the queue moves, then finishes them on its own thread.

**Work on a clock.** One scheduler looks every 5 seconds (`TICK_SECONDS`) which job
is due. Its state is in `scheduled_job`.

| Job | Every | Runs when |
|---|---|---|
| `sonarr_auto_scanner`, and one for Radarr | 5 to 360 minutes, default 15 | Switched on, per service |
| `backup_index_check` | 6 hours | Always |
| `backup_pickup` | 6 hours | Always. In test mode it does nothing |
| `backup_auto_delete` | 24 hours | `BACKUP_RETENTION_DAILY` and the rule itself are on |
| `title_check` | The hours set in the Sonarr connector | The hours are not 0 |
| `jellyfin_plays` | 10 seconds while something plays, else 30 | Record plays is on. Slower while Jellyfin does not answer |
| `seerr_updates` | 5 minutes | Seerr and its checks are on. Slower while Seerr does not answer |
| `storage_check` | 15 minutes | Always |
| `downloads_check` | 15 minutes | Always. It measures remote folders every 6 hours at most |

The scanner and Backups jobs are registered in `services/transfer_coordinator.py`,
the rest in `app.py`. The sync engine's loop, the message sender, the live-update sweep and the
transfer watchers are threads of their own.

**Serving the page.** `serve_frontend` sends the built page from `frontend/dist` on
the same address as `/api` and `/socket.io`.

**Stopping.** The app has no shutdown step of its own. What was going on is put
right by the recovery at the next start.

## Rules that must hold

1. One Gunicorn worker with threads (gthread), started by systemd with
   `deploy/gunicorn.conf.py`. `deploy/dragoncp-ui.service.example` is the model for
   the service. `python app.py` is the development server;
   its `allow_unsafe_werkzeug` never runs in production. Folder locks, copy slots,
   the engine loop, the scheduler, lockouts, the hold after a refused login and live
   connections are in the memory of one process. A second worker would run every scan twice and open two batches
   for one folder. (no direct test)
2. Never `import app` to look at something: it opens the real database and starts
   syncing. A test builds the parts it needs. (no direct test)
3. `start_background` runs once, after `configure_connectors`, with the sync
   engine's recovery first. A watcher that finds an ended copy frees a slot and
   starts the next one, and recovery would call that one interrupted.
   (`test_a_copy_starting_again_after_a_restart_is_not_called_interrupted`)
4. A job never overlaps itself, one broken job does not stop the others, and three
   failures in a row open an alert. (`SchedulerTests`)
5. A job's interval is asked again at each look, so switching it on or off needs no
   restart. (`test_switching_on_needs_no_restart`)
6. Tables are created and changed only in `models/database.py`, and each step can
   run again. All of it runs at every start, and whenever a script opens the
   database. An error there stops the app from starting. (`MigrationTests`,
   `test_a_database_from_before_the_column_gets_it`)
7. An unknown address under `/api` or `/socket.io` is a 404, never the page. A
   missing build is a 503 that says so. (`FrontendServingTests`)
8. Files in `/assets` are kept by the browser for a year, because their names change
   with their content. The page itself is asked for each time.
   (`test_built_assets_are_not_revalidated_on_every_load`,
   `test_the_shell_is_still_revalidated_so_new_builds_are_picked_up`)
9. The version is written in the `VERSION` file. `package.json` and its lock file
   carry a copy that must match. (`VersionIsSingleSourced`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| One process does everything | One to three admins. Nothing has to be shared between processes | More workers |
| Flask serves the React page on the API's own address (2026-08-06) | No second port, no cross-address settings, one restart | The old server-made pages, and a separate web server container |
| The page is built when deploying; the service only checks that it is there | A restart must not need npm or the network. With automatic restart, a crash loop would become a build loop | Building when the service starts |
| No migration scripts and no version number in the database (operator, 2026-12-18, DCP-52) | Two databases exist, and both are brought up to date by a start. Once both have moved, the old step can go | The v1 script |
| One scheduler for everything on a clock (2026-10-02) | Each job gets the no-overlap, the saved result and the alert without asking | A timer thread per feature |
| Live updates start with plain requests and move up to WebSocket, anew each time | A route that breaks WebSockets must not be tried first again and again | Remembering the last upgrade |
| Everything printed goes to the log, its level guessed from the words | Much of the code prints instead of logging | |
| What a sync decided is kept in the database, not the log (2.3.0) | The log is cut by size, and could not be tied to one sync | |

## Traps

- **A restart kills running copies.** systemd stops every process the service
  started, rsync included (read from the live service, 2026-12-27). Such a copy is
  marked failed: with exit code 20, or "Result unknown" when the app was gone
  before it could see the end. A retry goes on from the half-copied file. Restart
  when nothing is copying; `deploy.sh` does not look. More on the
  [transfers](transfers.md) page.
- **Known gap** (DCP-77): `deploy.sh` builds into the folder being served,
  before the tests. While it builds the page can be missing, and if the tests fail
  the new page stays live on the old server code. A type error does the same:
  `vite build` runs before the type check, because it writes the route list the
  check needs.
- A live connection over WebSocket holds one of the server's 8 threads until it
  closes; one that polls holds a thread per open request. Keep one per browser tab.
  That is why it opens only with a token (`require_token_to_open`).
- Libraries have fixed versions, so a hole found later stays until somebody looks. At
  each release run `npm audit` in `frontend/`, and look up every line of
  `venv/bin/python -m pip freeze` at osv.dev. Changing one needs all tests, a remote
  login and live updates on the beta.
- This project's `websocket.py` hides a library of the same name. Run a script that
  imports the Socket.IO library from another folder.
- `_sanitize_message` hides the value after a name with "password", "secret",
  "token" or "api key" in it. A value without quotes is hidden to the end of the
  line, so do not write "token: the reason".
- Gunicorn's 120-second timeout does not end a slow request with this kind of
  worker, but a proxy in front of the app may give up sooner. Give work that can take a
  minute a thread and let the page ask for the result.
- The level of a printed line is a guess: "0 failed" is stored as an ERROR.
  Structured logging is planned (DCP-68).
- The log screen reads at most the last 20,000 lines of the current file
  (`MAX_SCAN_LINES`). Older files (`LOG_BACKUP_COUNT`, 10 of `LOG_MAX_BYTES`, 20 MB)
  are only on the server. "INFO" there means only INFO; use "ALL" for a timeline.
  To follow one sync, start from its run (`api_sync_lookup` finds it by transfer or
  webhook), not the log.
- After a restart a job runs early only if it is already due. A changed interval
  counts from the next run.
- An older version started on a newer database makes the tables again that were
  removed since (DCP-57), and may misread the rest. Some versions cannot go back at
  all; see the [Backup Engine](backup-engine.md). Copy the database before a deploy
  that changes it.
- SQLite does not enforce links between tables here. Deleting a row leaves what
  points at it.
- Memory use includes the file cache of copies, so a peak of several GB is probably
  not a leak. DCP-55 is still measuring.

## Where to start

| To change | Read |
|---|---|
| The order of the start | `app.py`; `services/transfer_coordinator.py`: `start_background` |
| What happens to copies at a restart | `services/transfer_service.py`: `resume_active_transfers`; `services/sync_engine/recovery.py`: `recover_after_restart` |
| A scheduled job | `services/scheduler.py`: `Job`, `tick`, `run_now` |
| A table or column | `models/database.py`: `init_database`, `_ensure_column`; then run `scripts/build_docs.py` |
| Logging, levels, hiding secrets | `logging_setup.py`: `configure_logging`, `_sanitize_message`, `_infer_log_level` |
| The log screen | `routes/logs.py`: `api_logs` |
| Serving the page | `frontend_serving.py`: `serve_frontend` |
| Threads, timeouts, the service | `deploy/gunicorn.conf.py`, `deploy/dragoncp-ui.service.example` |
| A development start | `start.py` |
| What the app says about itself: live connections, server mode | `routes/debug.py`: `api_runtime_status`, `api_websocket_status` |
| Shrinking old transfer logs by hand | `scripts/compact_transfer_logs.py` |

## Proof

`tests/test_scheduler.py`, `tests/test_frontend_serving.py`, `tests/test_version.py`,
`tests/test_websocket_diagnostics.py`, `MigrationTests` in
`tests/test_media_titles.py`, and the recovery tests in `tests/test_sync_engine.py`.
Logging and the order of the start have no direct test.
