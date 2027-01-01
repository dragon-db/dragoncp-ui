# Transfers: what to know before changing it

## What it is for

This is the copy itself: rsync brings files from the remote server to the media
server, and the admin sees its progress and can pause, resume, cancel or retry
it. It does not decide what to copy or when it is safe
([sync engine](sync-engine.md)), whose turn it is ([queue](queue.md)), which
route it takes ([fast route](fast-route.md)), or where old files go
([Backup Engine](backup-engine.md)).

## How it flows

One transfer is one row in `transfers`, and often several runs of rsync: a pause
and a resume, a failure and a retry. Each run has its own `CopyAttempt` in
memory, and may start several rsyncs in turn: a pass for half-copied files, the
rest, and a fall back to SSH.

1. `TransferCoordinator` gets the transfer's tray from the Backup Engine
   (`<BACKUP_PATH>/.staging/<transfer id>`), tells the sync engine the copy is
   starting, and calls `start_rsync_process`.
2. `TransferService` waits for the earlier run to be gone, makes the destination
   folder, lines up half-copied files, picks the route, starts rsync and writes
   its process id on the row.
3. A thread reads rsync's output. Progress goes to every browser at once and to
   the database at most once a second (`PROGRESS_WRITE_INTERVAL`). Log lines go
   only to a browser that opened that transfer.
4. When rsync has exited, the run's outcome is decided under `_process_lock` and
   `done` is set.
5. The coordinator's watcher wakes on `done` and works in this order: the Backup
   Engine settles the tray, file history is written, the slot and folder are
   freed, the run is marked `settled`, the sync engine is told, the fast route is
   released.

A paused copy offers Resume; a failed or cancelled one offers Retry, a completed one
Run again (`routes/transfers.py`: `api_restart_transfer`). A retry goes through the
sync engine again: it joins a batch open for that folder, or opens a new sync that
reuses the row and the tray. A copy of named files never joins a batch. A resume is not a new sync. Both go through the queue
again, and both first finish the half-copied files.

After a restart the sync engine looks first, then the Backup Engine, then the
watchers start, and the queue moves last (`start_background`).

## Rules that must hold

1. Never two rsyncs for one transfer. A start, resume or retry waits for the
   earlier run and is refused if it is still stopping.
   (`test_a_new_copy_is_not_started_while_the_old_one_is_still_stopping`,
   `test_a_resume_is_refused_while_the_old_copy_is_still_stopping`,
   `test_a_retry_is_refused_while_a_cancelled_copy_is_still_stopping`)
2. A run writes only its own result. One that was asked to stop, or is no longer
   the newest, changes nothing on the row.
   (`TheOldRunCannotTouchTheNewOneTests`)
3. A run is not over while its rsync lives. An rsync whose process id could not
   be written on the row is stopped: no pause or restart could find it.
   (`ACopyIsNotLetGoWhileItRunsTests`)
4. A half-copied file is never installed on the strength of its size. The first
   command of a resume names only those files, rebuilds each and checks the whole
   file; the ordinary command runs only after that succeeded.
   (`AHalfCopiedFileIsNeverTheFinishedOneTests`,
   `TheRestRunsOnlyAfterAGoodFirstPassTests`)
5. A second pass never writes over an original already in the tray. `guard_tray`
   runs right before every start of a real copy. (`SecondPassTests`)
6. Old files are settled and history written before the folder is freed, or the
   next copy's files would be read as this one's. The folder is freed even if that
   work fails. A pause frees the folder and settles nothing; cancelling the paused
   copy settles it. (`CompletionOrderTests`,
   `test_a_paused_copys_files_go_back_before_the_folder_is_given_on`)
7. A real copy never carries `--delete`. (`test_the_real_copy_never_deletes`)
8. No Backups folder, no copy: with `BACKUP_PATH` empty it is refused.
   (`BackupPathFailsClosedTests`, `test_no_backup_folder_fails_the_sync`)
9. A result nobody saw is not a success. After a restart DragonCP can see that
   rsync ended, not how: the row becomes failed with "Result unknown" and an
   alert asks a person.
   (`test_a_copy_that_survived_a_restart_is_not_completed_on_one_exit`)
10. An outcome is given to the sync the run was started for, by name. A cancel
    reporting late must not close the retry pressed after it.
    (`test_an_outcome_is_applied_to_the_sync_it_belongs_to`)
11. Test mode adds `--dry-run`, makes no folder, and the row says nothing was
    copied. Simulations are the exception: they copy real bytes inside their own
    sandbox. (`SyncPathsInTestMode`, `test_a_rehearsed_transfer_says_so_in_its_own_row`)
12. Deleting a transfer removes only its row. A running one is refused; a queued or
    paused one is cancelled first so its folder and its sync are let go.
    (`test_bulk_delete_refuses_a_running_transfer`; no direct test for the cancel)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| Each run owns its state (2.4.5) | In November 2026 a paused run ended late, marked the resumed film copy failed, gave its slot away and stopped the transfer server under it (GitHub #70) | State kept per transfer id |
| Pause stops rsync | A frozen rsync loses its connection after `--timeout=300` | Suspending the process |
| Resume is two commands, or one when a single named file is copied or nothing half-copied can be used (2.4.5) | rsync drops a partial file when `--whole-file` is set, and without it fails on a partial folder outside the library (exit 23, rsync 3.2.7) | Trusting `--partial-dir`. Giving the piece to the ordinary `--size-only` command: a remote file that had changed but was as long as the piece was installed as finished. Checking afterwards: a crash skips the check |
| The watcher waits for the run to end (2.4.5) | It read the row every 5 seconds, which slowed every sync, and freed the folder under a copy still stopping | Polling the status |
| `settled` is set before the sync engine is told | A retry waits for `settled` while it holds the engine's folder lock, and telling the engine needs that lock. The other order hung until the retry gave up | |
| A retry is a new sync, with safety check and queue (2.3.0) | It started rsync directly: no folder lock, no slot, no message at the end. A simulation, a single file and an Explore plan skip the dry run and say why | |
| Folder copies use `--size-only` and `--update`; Explore copies use neither | Explore's list was approved file by file. Those flags would silently skip an approved upgrade of the same size, or one older than the file here | One command for both |
| Logs stay in the row: progress lines collapse to the newest, 5,000 lines at most (`LOG_MAX_LINES`), the oldest go first so the errors at the end stay | Nine of ten stored lines were old progress | A log file per transfer and a table of running copies. All they would still add is a log that carries on after a restart |
| Unset `BACKUP_PATH` refuses | Old files went to a temporary folder and could never be restored | A `/tmp` fallback |
| Transfer history is never deleted automatically | Reason not recorded | |

## Traps

- After an update of rsync on the media server, run `tests/test_pause_resume.py` and
  watch one pause and resume. Resume depends on `--partial-dir` with a full path,
  which one rsync security update broke.
- Half-copied pieces live in the tray, in `.rsync-partial` and then `.resume`.
  They stay after a failure or cancel, go when the copy completes, and are swept
  after 7 days (`KEEP_DAYS`), never in test mode. rsync keeps only the file name,
  so `adopt_partials` reads the folder from the run's log. Do not clear the log on
  a retry.
- Deleting a transfer's row deletes its pieces too (`pieces_go_with_their_rows`).
  It must happen then: the sweep leaves a tray without a row alone, because it may
  be the other instance's.
- rsync's percent is its own figure. `total_bytes` is an estimate from it until
  the final `--stats` block.
- A copy can fetch the same data twice: a pass breaks off, and the next one uses what came
  or starts again. rsync does not say which. So `copy.ended` adds up only the passes that
  ended well (`good_pass_bytes`), keeps the others apart (`failed_pass_bytes`), and gives
  `bytes` only when it is exact. One found running after a restart has none of them
  (`test_what_a_broken_pass_brought_is_kept_apart`).
- rsync's sums are rounded: with `--human-readable` 1,234,567 bytes read "1.23M". So
  `good_pass_bytes` is right to three digits, and a normal copy has no `bytes`
  (`test_a_rounded_sum_is_not_exact`).
- A progress line may replace only a progress line that was really written.
  Judged by what is on screen instead, it wipes a file name from the log
  (`test_real_log_lines_are_never_replaced_by_a_progress_line`).
- The slash at the end of the source means "the contents of this folder". A copy
  of one named file must not have it.
- `pending` is the moment between admission and rsync, up to some seconds when the
  fast route has to be started. Cancel refuses then, and says to try again.
- There is no event for a failure: it arrives as `transfer_complete` with status
  `failed`. Several transfer endpoints also answer HTTP 200 with an error inside.
- The two list endpoints pick their fields by hand. A new column shows nowhere
  until it is named in both.
- Stopping the service normally stops rsync too (systemd's default,
  which the service file does not change; read from the file, not tested). A copy found still running after a
  restart is the rare case, and its figures stay frozen.
- After a reboot another program can have the process id in the row. So it counts
  only if that program is rsync and names this transfer's tray
  (`_is_process_running`); anything else is neither watched nor stopped.
- Pause and resume passed twice as a practice copy on the beta, and has not been
  seen on a real production copy (DCP-67, 2026-12-26).

## Where to start

| To change | Read |
|---|---|
| The rsync commands | `services/transfer_service.py`: `start_rsync_process`, `build_explore_rsync_command`, `perform_dry_run_rsync` |
| Reading output, progress, how a run ends | `services/transfer_service.py`: `_watch_run`, `_stop_and_reap`, `parse_rsync_progress` |
| Pause, cancel | `services/transfer_service.py`: `pause_transfer`, `cancel_transfer`; `services/transfer_coordinator.py`: the same names |
| Resume, half-copied files, the tray guard | `services/transfer_resume.py`: `adopt_partials`, `resume_command`, `check_verified`, `guard_tray`, `sweep_stale` |
| What happens when a copy ends | `services/transfer_coordinator.py`: `_finalize_when_ended`, `_record_what_changed` |
| A failed start | `services/transfer_coordinator.py`: `_start_failed`, `_after_failed_start` |
| After a restart | `services/transfer_service.py`: `resume_active_transfers`, `_watch_reattached` |
| Lists, search, delete, stored logs | `models/transfer.py`: `get_all`, `delete_matching`, `add_log`; `routes/transfers.py` |

## Proof

`tests/test_pause_resume.py`, `tests/test_transfer_completion_order.py`,
`tests/test_transfer_logging.py`, `tests/test_transfer_listing.py`,
`tests/test_listing_pagination.py`, `tests/test_test_mode_sync_paths.py`,
`tests/test_queued_start_failures.py`, `tests/test_dry_run_visibility.py`, and
`SecondPassTests` in `tests/test_sync_no_mirror.py`.
