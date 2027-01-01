# Testing: test mode, the simulation and the test suite

## What it is for

Three ways to try a change. **Test mode** (`TEST_MODE`) lets the beta take real
webhooks and rehearse real work without changing media. **The simulation** makes
real copies of made-up files. **The test suite** checks the rules in the area
pages.

## How it flows

- The beta reads production's real library folders, the same Backups folder and
  the same remote server. Only `TEST_MODE` and the database differ. That is on
  purpose: a rehearsal of the real library finds real problems. It also means a
  missing test-mode check changes the real library.
- A sync in test mode runs the same stages as a real one. Its rsync gets `--dry-run`, and the result
  says "Test mode: nothing was transferred".
- A simulation (Transfers, Simulate) sends generated files through the sync
  engine, queue and rsync inside `.simulations`, at a speed limit. It skips the
  Batch, Ready, Safety and Tell stages, so it does not test SSH, the network, the
  fast route or the safety check. Its copies take real queue slots.

## Rules that must hold

1. Every path that changes a library, Backups, the remote server or an outside
   service checks test mode, or is listed here as real. Add a new one to this
   table in the same change. (no test finds a missing one)

   **Media and Backups**

| Writer | Where | In test mode | Test |
|---|---|---|---|
| Sync, retry, resume | `services/transfer_service.py`: `start_rsync_process` | Dry run; no folder made | `SyncPathsInTestMode` (not resume) |
| Explore copy | same file: `_start_explore_rsync` | Dry run | `test_an_explore_plan_runs_dry` |
| Rename webhook | `services/rename_service.py` | Not renamed; Discord is told | `test_test_mode_does_not_touch_the_file` |
| Episode titles, and Undo | `services/renames/service.py`: `_rename_one`, `undo` | Rehearsed | `test_test_mode_rehearses_and_changes_nothing` (not Undo) |
| Explore Repair | `services/explore/repair.py`: `apply_repair` | Rehearsed | `test_test_mode_rehearses_the_repair_and_moves_nothing` |
| Edit tracks, Undo, work folder clean-up | `services/media_tools/track_edits.py`: `_edit_one`, `_undo_one`, `purge_work_dir` | Rehearsed; no clean-up | `test_test_mode_rehearses` (not Undo), `test_the_work_folder_is_left_alone_in_test_mode` |
| File manager: move, copy, merge, rename, new folder, delete | `services/local_files/service.py`: `_run_step` | Rehearsed | `test_test_mode_runs_every_check_and_touches_nothing` (delete only) |
| Upload | `services/local_files/uploads.py` | Whole file read, then thrown away | `test_test_mode_reads_the_file_and_saves_nothing` |
| Keep, restore, undo, delete, remove leftovers | `services/backup_engine/intake.py`, `services/backup_engine/swap.py`, `services/backup_engine/housekeeping.py`, `services/backup_engine/index.py` | Rehearsed | `test_test_mode_only_rehearses`, `test_a_rehearsed_restore_moves_nothing`, `test_a_rehearsed_undo_moves_nothing`, `test_test_mode_only_rehearses_a_delete` |
| Back up now | `services/backup_engine/manual.py` | Rehearsed: checks and space, no copy | `test_nothing_is_copied_and_the_other_ones_work_is_left_alone` |
| Auto-delete (its clock, "Run now" and Keep newest), old half-copied pieces, and picking up unfinished work after a restart | `services/backup_engine/housekeeping.py`, `services/backup_engine/intake.py`; `services/backups/service.py`: `sweep_stale_fragments` | Never runs. The first and the last say so; the sweep of pieces is silent | `test_it_never_runs_in_test_mode`, `test_pickup_never_runs_in_test_mode` |
| Deleting transfer history, one row or all | `services/transfer_coordinator.py`: `pieces_go_with_their_rows` | The rows go; their half-copied pieces stay | `test_nothing_goes_in_test_mode` |
| Lists of files for an Explore plan | `services/explore/service.py`, `services/explore/executor.py`: `plans_dir` | **Real**, in this instance's own temporary folder | no direct test |
| Pin, index check, Rebuild index | `services/backup_engine/housekeeping.py`: `set_pinned`, `rebuild_index`; `services/backup_engine/index.py`: `check` | Only this instance's index is written | `test_test_mode_pins_in_the_index_only` (pin only) |
| Simulation | `services/simulation_service.py` | **Real**, only inside `.simulations` | `test_a_simulation_is_the_one_real_copy_and_stays_in_its_sandbox` |

   **Remote server and other services**

| Writer | Where | In test mode | Test |
|---|---|---|---|
| Remote space: unmonitor, delete, rename first | `services/remote_space/service.py`: `_run_item`; `services/connectors/adapters/_arr.py`: `write` | Rehearsed; the adapter refuses too | `test_nothing_is_sent_in_test_mode` |
| Asking Sonarr to rename or refresh | `services/connectors/adapters/_arr.py`: `command` | Refused | `test_test_mode_never_sends_a_command` |
| Leftover downloads: remove from a client, delete a folder over SSH | `services/downloads/service.py`: `_run_item`, `remove_holder` | Rehearsed | `test_test_mode_checks_everything_and_changes_nothing` |
| qBittorrent and SABnzbd pages | `services/downloads/qbittorrent_page.py`, `services/downloads/sabnzbd_page.py` | Rehearsed; the adapters refuse too | `test_no_change_is_sent_in_test_mode` |
| Seerr: approve, decline, retry, edit, comment, resolve, reopen | `services/seerr/service.py`: `can_change` | Refused, or **real** if "Allow changes from this instance" is on | `test_a_test_instance_refuses_changes_and_asks_seerr_nothing` |
| Prowlarr: Test button | `services/prowlarr/service.py` | **Real** | no direct test |
| Discord: Test button | `routes/connectors.py` | **Real**: it ignores the routing and can ping people | no direct test |
| qBittorrent sign-in, also for a read or Test | `services/connectors/adapters/qbittorrent.py` | **Real** | no direct test |
| Prowlarr: send to a download client | `services/prowlarr/service.py`: `can_grab` | Refused, or **real** if "Allow sending releases from this instance" is on | `test_a_test_instance_refuses_to_send_and_asks_nothing` |
| Jellyfin library scan | `services/jellyfin/refresh.py`: `LibraryRefresher` | Not asked | `test_test_mode_says_what_it_would_do_and_asks_nothing` |
| Transfer server: install, uninstall, stop, restart, new password | `routes/remote_daemon.py`: `NOT_IN_TEST_MODE` | Refused: production copies through the same server | `test_the_test_instance_leaves_the_shared_server_alone` |
| Transfer server: start, and the stop after a rehearsed copy | `services/remote_daemon/service.py` | **Real** | `IdleGraceTests` |
| Restart of the disk API over SSH | `services/storage/service.py`: `restart_disk_api` | Refused | `test_the_test_instance_does_not_restart_the_disk_api` |
| Discord | `services/notification_service.py` and others | **Real**. Only storage and download messages say they come from the test instance | no direct test |

   Also real: the instance's own database (settings, transfers, webhooks,
   activity) and logs. The media history of a rehearsed sync is not written
   (`test_a_rehearsed_sync_records_nothing`).
2. Read the flag only with `test_mode_enabled` in `env_flags.py`. It takes 1,
   true, yes and on. (`test_no_module_compares_test_mode_against_a_literal_again`)
3. A simulation reads, writes and deletes only inside its own folder.
   (`SimulationSafetyTests`) Its leftovers are cleared at start-up before the sync
   engine looks (`purge_leftovers`), or a restart would raise alerts about them.
4. Never `import app` to check something. It opens this folder's real database,
   migrates it and starts the engine and scheduler. Use
   `python -m py_compile <file>`. (no direct test)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| The flag accepts loose spellings | Read as on by mistake costs a dry run; read as off by mistake makes real copies. Two readers once disagreed, and the beta copied for real under a test banner (fixed 2026-07-29) | Each module reading it for itself |
| A simulation runs the real pipeline on fake files | The first tool wrote invented progress and tested nothing | A mock; letting it announce on Discord |
| Seerr and Prowlarr have their own switch | The two instances share one Seerr and one Prowlarr, and there is no dry run to ask for | |
| Agents rebuild and restart the beta without asking (operator, 2026-11-14) | It is the test server | |

## Traps

- Test a setting with the real `SettingsService` on a temporary database. Twice a
  made-up settings object answered a method the real one did not have: the tests
  passed and the setting never worked. Several test files still have such an object.
- On the beta the auto-scanner reports imports as missed that production has synced:
  it knows only the copies in its own database.
- **Test mode does not go easy on the remote server.** The safety check, browsing
  and size readings use SSH for real. With the fast route on, a rehearsal starts
  the shared transfer server, and stops it two minutes after its own last use
  (`IDLE_GRACE_SECONDS`), unless somebody else is connected or it is set to start
  with the remote server. With the fast route off, this instance never stops it
  (`test_an_instance_not_using_the_fast_route_never_stops_it`).
- A rehearsal ends before a real run does: it says what it would keep and scan, but no
  file moves and Jellyfin is not asked to scan. Try those on a throwaway
  copy: the code tree without its secrets and databases, a new env file with
  `TEST_MODE=0`, **scratch library and Backups folders**, bound to 127.0.0.1.
  Starting from another folder is not enough: the app finds its database and env
  file beside its own code.
- Check what an instance is before you press anything: `/api/runtime/status` says
  `test_mode`. The sign-in works the same with it on.
- `DatabaseManager` joins its path onto the repository. Tests must pass an
  absolute temporary path.
- `npm test` finds every `*.test.ts` under `frontend/src/`. No test draws a component.
- `npm run build` writes the new `frontend/dist/` before it checks types, so a
  failed build can still leave a new screen in place.
- `npm run dev:prod` and `npm run serve:prod` talk to live production.
- Use built files on a phone. The Vite dev page reloads at every return to the tab
  (DCP-38).
- There is no CI. `scripts/check.py` runs when somebody runs it, and in a new
  environment it needs `requirements-dev.txt`; `deploy.sh` runs
  the Python tests alone, with the `pytest` in production's own environment.
- `test/` (no s) is a local script outside git, not part of the suite.

## Where to start

| To change | Read |
|---|---|
| The flag | `env_flags.py`: `test_mode_enabled` |
| A simulation | `services/simulation_service.py`: `SCENARIOS`, `_assert_inside_root`, `purge_leftovers` |
| A test that needs the sync engine | `tests/test_sync_engine.py`: `EngineTestCase` |
| A test with the real coordinator | `tests/test_test_mode_sync_paths.py`: `RealCoordinatorTestCase` |
| A test of a route | `tests/test_sabnzbd_page.py`: `RouteTests` |

**Running the checks.** `venv/bin/python scripts/check.py` runs all of it at once:
the Python tests in up to 7 parts side by side, the front-end tests, the types, the
linter, and `ruff` for unused imports and variables. `tests/test_unused_code.py` fails
for a function, class, constant or export that nothing names. It cannot see one that
shares its name with a live one or stands in a string. A helper only tests use goes in
its list `FOR_TESTS`. It shows only what failed. About 3,000 tests
took 71 seconds (2026-12-27); one after the other they take about 3.5 minutes in memory
and 14 on disk. An error may be swallowed only with a comment that says why
(`test_every_swallowed_error_says_why`). Name test
files to run only those, and run your area's own files first.

Slowest and most fragile: `tests/test_pause_resume.py` (real rsync and waits),
`tests/test_remote_daemon.py`, `tests/test_playback_launch.py` and
`tests/test_sync_no_mirror.py` wait on real time, so expect them to fail first on
a loaded machine (not measured). Real rsync, always on this machine, also runs in
`tests/test_edited_ledger.py` and `tests/test_transfer_routing.py`. Tests skip
when rsync or MKVToolNix is missing, so read the skip count.

Screens: run the checks, then `npm run build` in `frontend/`, and look at the page on
the beta. Without a beta, say that nobody looked.

## Proof

`tests/test_test_mode_sync_paths.py`, `tests/test_test_mode_and_compaction.py`,
`tests/test_simulation_service.py`, `tests/test_docs.py`, and the tests named in
the table.
