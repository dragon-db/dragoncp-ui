# Known Issues

Defects found by reading the code while writing this documentation. This page
exists so the findings are not lost and can be triaged. Most are still open;
where one has since been fixed it is marked as such and kept, because knowing a
behaviour used to exist is what explains an old install that still looks wrong.

Each entry names the file and line so it can be checked. Entries marked
**verified** were re-checked by hand against the source; the rest come from the
documentation review and should be confirmed before acting on them.

---

## Data safety

### ~~Backups written to `/tmp` can never be restored~~ — **fixed**

`BACKUP_PATH` had two different defaults: writing fell back to `/tmp/backup`
while restore refused anything but a configured path. With it unset, every sync
silently backed up replaced files where the OS may clear them, and the restore
path would not touch them. Backups appeared to work and were unrecoverable.

Writing now refuses exactly where restore refuses — there is no fallback
anywhere. A transfer with no `BACKUP_PATH` fails to start, resume or restart,
and says which setting is missing. `services/backups/layout.py` is the single
place the base is resolved, and it raises rather than inventing a path.
`tests/test_backups.py::BackupPathFailsClosedTests` fails the build if a
fallback reappears.

### ~~`migrate_v1_to_v2.py` will erase a v2 database~~ — **removed**

The v1 to v2 migration script dropped tables that v2 also uses and did not
check that the database was v1. It, its schema check
(`verify_v2_schema.py`) and its test were deleted in 2.4.3: the only
installation has been v2 since 2.0.0 and no other one exists.

### ~~`TEST_MODE=true` runs real transfers~~ — **fixed**

Two readings of one variable: the startup banner and the runtime profile
accepted `1`, `true`, `yes` and `on`, while every gate that puts rsync into
`--dry-run`, skips a delete or skips a directory creation compared against the
exact string `'1'`. `TEST_MODE=true` therefore produced an installation that
announced itself as test mode, logged itself as test mode, and copied and
deleted files for real — including during a backup restore.

Nothing had changed the dry-run behaviour; the strict gates date from the v1.8.1
modular refactor (Oct 2025) and the permissive banner was added a year later
with the v2.1.0 runtime-profile logging, which is when the two diverged.

Both now read `env_flags.test_mode_enabled()`. The permissive reading won
deliberately: of the two possible mistakes, only reading a truthy value as *off*
loses data. `tests/test_test_mode_and_compaction.py` fails the build if any
module compares `TEST_MODE` against a literal again.

### ~~Rename webhooks ignored test mode entirely~~ — **fixed**

Found while auditing every path that writes to a media library. `RenameService`
had no notion of test mode at all: a Sonarr rename webhook arriving at a test
installation called `os.rename()` on real files while the banner said test mode.
Unlike the `TEST_MODE=true` defect above this was not a spelling problem — the
gate was simply never written, so even `TEST_MODE=1` renamed real media.

Renames are now gated like every other write, reporting what they would rename
so the webhook flow can still be exercised end to end.
`tests/test_rename_service.py` covers both directions: the file must survive
with test mode on, and must actually move with it off.

### ~~Explore's Repair ignored test mode~~ — **fixed** 2026-10-06

Found while re-auditing every path that writes to a media library after the
sync engine. Explore's **Repair** — which lifts episodes the old single-file
download stranded back into their season folder, and deletes or replaces a
competing copy when a person chooses — moved, renamed and removed real files
with test mode on; `services/explore/repair.py` never read the flag. It is on
`main` too (since 2026-08-16). Repair now rehearses in test mode: the same checks
and the same report, `dry_run: true` in the answer, the Explore toast says
"Test mode — nothing was moved", and no file is kept, moved or removed
(`tests/test_explore_repair.py`:
`test_test_mode_rehearses_the_repair_and_moves_nothing`,
`test_test_mode_keeps_both_copies_when_one_would_be_deleted`).

### ~~An instance not using the fast route stopped the shared transfer server~~ — **fixed** 2026-10-06

After every dry run and every finished transfer, an instance stopped the
transfer server on the media host if it was set to run on demand — whether or
not that instance used the fast route at all. The development checkout on this
machine shares the media host with production, so every dry run on it (and
since the sync engine every sync runs one) connected to the media host and
stopped the server production may be copying through. Both instances have the
fast route off today, so nothing was cut off. Now an instance with the fast
route switched off never stops it (`RemoteDaemonService.release`;
`tests/test_remote_daemon.py::test_an_instance_not_using_the_fast_route_never_stops_it`).
The install button's own clean-up is unchanged. Which of two instances owns the
server when both use it is still open — see
[fast transfers deployment](fast-transfers-deployment.md).

### Every path that can write to a media library

Audited 2026-07-29 while fixing the two defects above. The result is a contract
rather than a defect, so it lives in
[../reference/test-mode.md](../reference/test-mode.md) — a table of every path
that can write to, rename or delete a media file and what test mode does to
each, plus why simulations are safe despite being exempt from the dry run.

### ~~A copy whose result a restart lost was recorded as completed~~ — **fixed** 2026-10-05

When DragonCP restarted during a copy and reattached to the rsync process, it
could not read rsync's exit status once the copy ended, and recorded the
transfer as `completed` anyway — "Transfer finished after restart (exit status
unavailable)", or "Transfer process ended before restart monitoring attached".
That was a success nobody saw.

`services/transfer_service.py` now records it as `failed`, with a sentence
starting "Result unknown:" (`UNKNOWN_RESULT_MESSAGE`), and the sync engine turns
that into a *Result unknown* alert asking a person to check the folder, instead
of announcing "Sync failed". A transfer from before 2.3.0 still in flight across
the upgrade has no run, so it is announced as "Sync failed" with that sentence.
History rows carrying either of the old sentences were never confirmed.

The start-up case was missed by that fix, and was fixed the same day. A
transfer still marked `running` whose rsync was already gone when DragonCP
started again — which is what a restart that stops rsync along with DragonCP
leaves — was recorded as "Transfer process was interrupted"
(`TransferService.resume_active_transfers`), as on `main`. The engine read that
as an ordinary failure: "Sync failed" on Discord and a *Failed* alert, for a
result nobody saw. It is now recorded with the same "Result unknown: …"
sentence, and gets the *Result unknown* alert.

## Backup Engine (2.4.6)

### Production cannot go back to 2.4.5 once 2.4.6 has started

The first start of 2.4.6 writes an info file into every version folder and
reads each one into the new index. 2.4.5 does not know these files or the new
columns. Both instances move forward together; there is no way back and none is
kept.

### A Backups folder emptied on purpose blocks new copies — by design

When the Backups folder exists but holds none of its usual folders while the
index still lists versions, DragonCP reads it as a disk that is not mounted. It
refuses to start copies that would need to keep a file and it drops nothing from
the index. If the folder really was emptied by hand, press "Rebuild index" on
the Backups page and confirm "Empty the list"; that is the only action that
accepts an empty folder, and it asks first.

### A file name numbered like "S01E01 - 12 Examples" is read as two episodes — open

The shared episode reader takes a bare number after " - " as a second episode
when it is higher and close. A handful of library files with an episode title
that starts with a number are read as a range. The Backup Engine has its own
stricter reading for kept versions; the Sync Engine's reader is unchanged and
waits for an operator decision (Nexus `DCP-69`).

### "Sync again" on a refused Explore sync forgets its replacements — open

An Explore sync whose start was refused keeps no list of the old files it meant
to replace. Pressing "Sync again" copies the new files and leaves the old ones
beside them. Start the plan again from Explore instead.

### Smaller open points

- A kept file whose name is not valid UTF-8 is restored under a name with a
  replacement character.
- Compare on a file that holds two episodes compares against the first match.
- A version folder added by hand with no info file is listed with the reason
  "replaced by a sync", the default.
- After a failed same-name Replace, a retry may keep one extra version of the
  same file. Nothing is lost; the extra one falls to the keep rule.

## Syncing

Three entries here are open: the first two, and "A completion watcher can
still start queued work before recovery", which follows the fix it qualifies.
The rest were fixed on 2026-10-05, by the sync engine or by the review that
followed it — see [the sync engine](../features/sync-engine/README.md).
Entries marked *branch only* only ever existed on the unreleased
`global-connectors` branch; they are kept because a development instance may
have run them.

### A single-file transfer lands in a folder named after the file — **verified** 2026-10-05

`POST /api/transfer` with `type=file` and an `episode_name` appends the episode
name to the destination as well as the source (`routes/transfers.py`,
`api_transfer`). `TransferService.start_rsync_process` then creates that
destination as a directory (`os.makedirs(dest_path, exist_ok=True)`) and hands rsync
`f"{dest_path}/"` — "into this folder". So
`Season 01/Example Show - S01E01.mkv` is not copied over the episode file: it
is copied into a new folder of that name,
`Season 01/Example Show - S01E01.mkv/Example Show - S01E01.mkv`. Where the
episode file already exists on this disk, the folder cannot be created and the
transfer fails at once with "Failed to create destination: [Errno 17] File
exists: …". Test mode skips the directory creation and runs rsync with
`--dry-run`, so nothing is written there either way.

The same code is on `main` (`git show main:routes/transfers.py`). It is
API-only: no screen in the React app sends `type=file` — `useStartTransfer` in
`frontend/src/hooks/useTransfers.ts` is the only client of `POST /api/transfer`,
and nothing calls it. Since 2026-10-05 a single-file sync skips the safety
check's dry run (rsync deletes nothing when it is given one file), so nothing
before the copy notices either. This is the path the retired Browse Media
screen's single-episode download took, and the files it stranded one level too
deep are what Explore's repair finds and moves back
([Explore](../features/explore/README.md), "Repairing misplaced files";
`services/explore/repair.py`).

### ~~Two retries of one transfer could both reach the queue~~ — **fixed** 2026-10-05, branch only

A restart opens a new sync run that carries the transfer's id from the start,
but the transfer row stays `failed` until that run reaches its Queue stage —
after its safety check's dry run. A second **Retry** in that window passed
`SyncEngine.restart_transfer`'s status check, found the first retry as the
newest run owning the transfer, did not join it, and opened a second restart
run; both then called `TransferCoordinator.requeue_transfer`, which could start
a second rsync for the same transfer into the same folder.

Now a retry while a sync for the folder is waiting joins that sync instead of
opening another, a retry while the folder is being copied is refused ("This
folder is being copied right now"), and `requeue_transfer` refuses a transfer
that is already queued, starting, running or paused
(`tests/test_sync_engine.py`: `test_retry_pressed_twice_starts_one_copy`,
`test_retry_while_the_folder_is_copying_is_refused`). The sync page also opens
the new retry after Retry, so it no longer invites the second press.

### ~~A dry run that fails to run passes the safety check~~ — **fixed** 2026-10-05

`TransferService.perform_dry_run_rsync` ignored rsync's exit status and its
error output. When rsync could not reach the media server, or the source folder
was not there, it printed nothing the parser counts: every count was zero and
the verdict was "All safety checks passed". The run's Safety stage then read
"Safe to sync: 0 file(s) to copy, 0 to delete; the media server holds 0, this
disk N". Only missing SSH credentials, a timeout (5 minutes) or an exception
counted as unsafe. The method predates the sync engine, but since 2.3.0 every
manual sync, Radarr webhook, auto-scanner find and restart relies on it, not
only Sonarr batches.

rsync's own verdict now comes first. An exit code other than 0, or 24 (files
vanished mid-scan, as when Sonarr moves an import — still a complete answer),
makes the dry run unsafe with the reason "The dry run did not finish (rsync exit
N): <cause>", and the result carries `rsync_exit_code`. The cause is the first
error line that names one — "ssh: Could not resolve hostname …" — not rsync's
closing `rsync error: … (code N)` summary or an ssh `Warning:` host-key notice;
the first version of the fix quoted the last line, which is usually that
summary. The Safety stage stops the sync for a person, with **Sync anyway** as
the way past it. The on-demand dry runs (`POST /api/media/dry-run` and the
webhook dry-run endpoints) call the same method and report the same.
`tests/test_dry_run_visibility.py::DryRunThatDidNotFinishTests` covers an
unreachable server, a missing folder, exit 24 still counting as an answer, and
the reason naming the cause rather than the exit code.

### ~~A restarted simulation, a single file and an Explore retry were judged by a folder dry run~~ — **fixed** 2026-10-05, branch only

A restart is its own kind of sync whatever it retries, and that kind always ran
the safety check. A restarted simulation therefore ran a dry run against the
media server for sandbox paths that exist only on this machine — and was then
announced on Discord, with a *Failed* alert on failure, like real work. A
restarted Explore transfer was judged by a dry run of the whole season folder,
with files only this disk has counted as deletions, although the retry copies
the plan's own file list and deletes nothing. A manual single-file sync ran the
folder dry run against a file.

The Safety stage now skips the dry run, and says why, for any run carrying the
simulation flag, for a single-file sync, and for a restart of a transfer that
carries an Explore file list (`SyncEngine._safety_step`). Tell skips any run
carrying the simulation flag, and no alert opens for one (`SyncEngine._tell`).
`tests/test_sync_engine.py`: `test_a_restarted_simulation_skips_the_dry_run`,
`test_a_single_file_needs_no_dry_run`,
`test_a_retried_explore_plan_is_not_judged_by_a_folder_dry_run`,
`test_a_restarted_simulation_is_not_announced`.

### ~~Batches waiting to sync were lost on a restart~~ — **fixed** 2026-10-05

The old scheduler (`services/auto_sync_scheduler.py`, removed) held each
series/anime batch in memory, with a thread sleeping until its deadline. A
restart during the wait dropped it: the webhooks stayed `pending`, their
`auto_sync_scheduled_at` slipped into the past, and nothing rescheduled them
(issue #47). Batches are now sync runs in the database. One that was waiting is
marked interrupted at start-up and raised as an *After a restart* alert —
nothing restarts by itself. Webhooks the old scheduler had taken and a restart
dropped, up to 7 days back, are found once at start-up and raised the same way,
one alert per folder (`services/sync_engine/recovery.py`).

### ~~A later webhook no longer pushed the batch back~~ — **fixed** 2026-10-05, branch only

The fallback wait is meant to grow by the wait again for every later webhook.
On the `global-connectors` branch the scheduler read its deadline once
(`_sleep_until(job.scheduled_time)`), so later webhooks joined the batch without
extending it; `main` was unaffected. The deadline is now stored on the batch and
re-read at every step (`SyncEngine._join`;
`tests/test_sync_engine.py::ReadyCheckTests::test_every_webhook_pushes_the_timer_back`).

### ~~The gate's poll and settle settings were never read~~ — **fixed** 2026-10-05, branch only

The scheduler was handed a settings object with no `get_int`, the error was
swallowed, and every sync used 30 and 10 seconds whatever was saved; the tests'
fake settings hid it. The settings are gone — see
[Settings](../features/settings/README.md): the pause before the first question
is a fixed 10 seconds, and the next question follows Sonarr's own estimate.

### ~~The missed-import sweep bypassed every safety net~~ — **fixed** 2026-10-05, branch only

`services/autosync_sweep.py` (removed) started transfers directly — no batch, no
dry run, no check for a sync already on its way — and compared the library
against the disk only; the import history it fetched was unused. Its
replacement, the scheduled auto-scanner, reads the import history first and
hands every find to the sync pipeline like a webhook (`services/auto_scanner.py`;
see [Integrations](../features/integrations/README.md)).

### ~~A manual sync raced the waiting batch~~ — **fixed** 2026-10-05

Pressing Sync on a webhook started a transfer of its own while the automatic
batch for the same season kept waiting, and the batch, when its turn came,
could mark the webhooks failed while the manual copy ran. A press of Sync now
joins the waiting batch and tells it to go now (`SyncEngine.sync_notifications`).

### ~~Restarting a transfer skipped the queue and was never announced~~ — **fixed** 2026-10-05

`TransferCoordinator.restart_transfer()` started rsync directly: no folder
check, no slot limit and no completion watcher, so nothing announced the result.
A restart is now a sync run of its own — safety check, then the queue, then the
usual finish and announcement (`SyncEngine.restart_transfer`,
`TransferCoordinator.requeue_transfer`).

### ~~A copy the queue started at start-up was called interrupted~~ — **fixed** 2026-10-05, branch only

The queue rebuilt its state and started queued work while the coordinator was
being built (`force_unregister_stale_transfers()` promoting), before the sync
engine's start-up recovery ran. Promotion starts each transfer on a thread of
its own, which marks the row `pending` and moves the sync to copying before
rsync runs. When recovery caught one in between — a copying sync whose transfer
was still `pending` — it took it for a copy the restart had cut off: the sync
was marked interrupted, its webhooks flagged for a manual sync, and a false
"Some syncs might have been skipped" alert opened and was announced on Discord.

The rebuild now starts nothing (`force_unregister_stale_transfers(promote=False)`
in the coordinator's constructor). The engine's recovery runs, then
`QueueManager.promote_waiting()` starts whatever has a free slot and a free
folder (`TransferCoordinator.start_background`). Recovery also puts a `pending`
transfer back in the queue whatever state its sync is in, and returns a copying
sync whose transfer had not started to the queue rather than calling it
interrupted (`services/sync_engine/recovery.py`, `_back_in_queue`).
`tests/test_sync_engine.py`:
`RecoveryTests::test_a_copy_starting_again_after_a_restart_is_not_called_interrupted`,
and `QueueOverlapTests::test_after_a_restart_a_series_and_its_season_do_not_block_each_other`
for the rebuild starting nothing until `promote_waiting()`. The completion
watchers were a second path that promoted early; see the next entry.

### ~~A completion watcher could start queued work before recovery~~ — **fixed** 2026-10-05, branch only

`start_background()` started a completion watcher for every transfer
`resume_active_transfers()` found `running`, and only then the sync engine. A
watcher whose rsync was gone at start-up found its transfer already ended and
released its queue slot, which promotes queued work — so a queued transfer
could start before recovery had looked, and recovery could then take that copy
for one a restart cut off. The engine now starts first: recovery runs, then the
watchers, then `queue_manager.promote_waiting()` (`TransferCoordinator.start_background`).
Not covered by a test; the order is three lines in that method.

### ~~A whole-series copy and a copy of one of its seasons could run at once~~ — **fixed** 2026-10-05

The queue compared destinations for equality only, so a copy of a whole series
and a copy of one of its season folders were both admitted, writing into the
same folder. A folder inside or around a busy destination now counts as busy;
two different seasons of one show may still copy side by side
(`QueueManager._overlaps`; `tests/test_sync_engine.py::QueueOverlapTests`).

### ~~After a restart, a queued series and a queued season of it blocked each other~~ — **fixed** 2026-10-05, branch only

A side effect of the rule above. Start-up rebuilt one queue reservation for
every queued transfer whose *exact* folder was not already reserved, so a
queued whole-series copy and a queued copy of one of its seasons both got one.
At promotion each found the other's reservation in its way, and neither started
— other transfers finishing did not help — until one was cancelled.

Start-up now reserves oldest first, one owner per set of colliding folders: a
queued transfer whose folder is the same as, inside or around one already
reserved gets no reservation and waits as a folder wait, which is what the queue
holds while it runs (`QueueManager._restore_queued_reservations_internal`;
`tests/test_sync_engine.py::QueueOverlapTests::test_after_a_restart_a_series_and_its_season_do_not_block_each_other`).

### ~~Deleting a waiting transfer left its folder reserved and its sync stuck~~ — **fixed** 2026-10-05

The delete endpoints removed a transfer's row without telling the queue. A
queued transfer's folder reservation stayed until the next restart, so later
transfers for that folder could wait behind one that no longer existed — on
`main` too. Since 2.3.0 it also stranded the transfer's sync: the run stayed "In
the queue", later webhooks and presses of Sync for the folder joined it and
never started, and cancelling the run failed because its transfer was gone. A
deleted paused transfer left its run showing Paused for good.

Single delete, bulk delete by ids and bulk delete by filter now cancel a queued
or paused transfer through the coordinator before deleting its row, which frees
the reservation, lets the queue promote what was waiting, and closes the sync as
cancelled (`_cancel_before_delete` in `routes/transfers.py`, with
`Transfer.waiting_ids_among` and `waiting_ids_matching`). A `pending` row — the
moment between admission and rsync starting — cannot be cancelled and is
deleted as before. Two safety nets in the engine cover a queued run whose
transfer row has gone anyway: the next request for that folder closes it as
cancelled ("Its transfer was deleted from the transfer list before it started.")
and opens a new batch, and cancelling the run closes it directly
(`tests/test_sync_engine.py`:
`test_a_deleted_queued_transfer_does_not_strand_the_folder`,
`test_cancelling_a_run_whose_transfer_was_deleted_closes_it`).

### ~~A batch a person released was announced as an automatic sync~~ — **fixed** 2026-10-05, branch only

Pressing Sync on a webhook whose batch was still held or waiting told that
batch to go now, and the batch kept its kind. With automatic sync off — where
every webhook opens a batch held for a person — every sync an admin started was
therefore announced as "Automated Sync", and a safety-check refusal of it was
announced on Discord (`autosync.blocked`) as an automatic one.

A Sonarr, Radarr or auto-scanner batch that a person released — Sync or Go now
while it was held or waiting, or a restart that joined it — now counts as
started by a person (`go_now` on the run; `_started_by_a_person` in
`services/sync_engine/engine.py`). Its result is announced as "Manual Sync",
and a refusal opens its alert without the Discord message
(`test_a_held_batch_a_person_released_is_a_manual_sync`).

### ~~A failed restore could be retried as a sync~~ — **fixed** 2026-10-05

**Retry** on a failed restore's row in Transfers (the restart endpoint), and
since 2.3.0 **Retry** on its *Failed* alert, sent the restore's transfer row
through the generic restart — since 2.3.0 a dry run against the media server,
then rsync — with a source path in the backup area. The alert's **Mark as
done** rewrote the transfer as completed.

`SyncEngine.restart_transfer` now refuses a restore: "A restore is run again
from the Backups page, where its preview shows what it will replace." The
Transfers page shows that sentence; until later the same day it showed only
"Could not restart the transfer". A failed restore's alert is titled "Restore
failed: …", ends "Run it again from the Backups page.", and offers only
**Dismiss** (`AlertService.transfer_failed`;
`test_a_restore_is_not_restarted_from_the_transfer_list`).

### ~~Movie webhooks named the wrong queue wait and carried no needs-a-person flag~~ — **fixed** 2026-10-05, branch only

Since 2.3.0 the engine writes every webhook on a sync the same way, movies
included, with two gaps. Re-filing a slot wait as a folder wait moved series
rows only, so a movie waiting for its folder kept saying `QUEUED_SLOT`. And
`radarr_webhook` had no manual-sync columns, so a movie the safety check
stopped, or a restart interrupted, went back to `pending` with nothing to say
it needed a person.

The engine now moves movie and series webhooks alike when a wait is re-filed
(`SyncEngine.on_transfer_waiting`), and `radarr_webhook` has
`requires_manual_sync` and `manual_sync_reason`, set and cleared as on
`sonarr_webhook` (`tests/test_sync_engine.py`:
`test_a_movie_waiting_for_its_folder_says_so`,
`test_a_refused_movie_carries_the_needs_a_person_flag`), and the Webhooks
page's **Manual** filter reads both tables (`NotificationCatalog._tables_for`
in `models/webhook.py`; `tests/test_listing_pagination.py`:
`test_the_manual_filter_finds_movies_too`).

### ~~A dismissed alert came back on every scan~~ — **fixed** 2026-10-05, branch only

Alerts were deduplicated only while open. An *Auto-scanner*, *Scheduler* or
*Integration* alert dismissed while its cause remained therefore opened again —
and was announced on Discord again — at the next check: every 15 minutes at the
scanner's default interval.

Dismissed or marked wrong, one of those three now stays closed for 24 hours
(`QUIET_AFTER_DISMISS` and `raise_alert(quiet_after_dismiss=True)` in
`services/alert_service.py`; `AlertStore.closed_by_a_person_since`). After that,
if the cause is still there, it opens and is announced again. Alerts about one
event — after a restart, result unknown, stuck download, waited 30 minutes,
safety check, failed — are not affected
(`tests/test_scheduler.py::SchedulerTests::test_a_dismissed_failing_job_stays_quiet_for_a_day`).

### ~~Explore copies over the fast route copied nothing after the remote server's upgrade~~ — **fixed** 2026-10-14

From 2026-08-20 the remote server's rsync carried the CVE-2026-29518 hardening,
which fails every file of a `--files-from` pull from a folder inside a library
on a no-chroot server ("file has vanished", exit 24). Explore is the only user of
`--files-from`; its dry run passed and its copy failed. The fast route was then
removed and switched off on 2026-08-22, and every transfer ran over SSH at about
a third of the speed. Explore now reads its list from the library root on the
fast route, and any copy that fails on the fast route runs again over SSH once —
see [fast transfers §12](../features/fast-transfers/README.md#12-what-broke-in-august-2026)
(`tests/test_fast_route_fallback.py`,
`tests/test_transfer_routing.py::ExploreAgainstARealServerTests`).

## Configuration that silently does nothing

**Three of the entries that were here are fixed.** `AUTO_SYNC_SERIES` and
`AUTO_SYNC_ANIME` being read by nothing, `WEBSOCKET_TIMEOUT_MINUTES` in the env
file never reaching the server, and Settings-screen overrides being invisible
to background work were all the same defect: a per-browser session store that
`config.get()` consulted only inside a request. It is gone. Every setting now
comes from the environment file (read-only at runtime) or from `app_settings`
(editable, and read by background work), and `settings_registry.py` says which.
Env values for database-backed keys are adopted into the table once at startup,
so an existing installation keeps the behaviour it had. See
[../reference/configuration.md](../reference/configuration.md#the-two-stores-and-which-one-wins).

What remains:

- **`ALLOW_QUERY_TOKEN_AUTH`, `PORT` and the four `GUNICORN_*` keys cannot be
  set in `dragoncp_env.env`.** They are evaluated before the env file is copied
  into `os.environ` — `websocket.py:39` at import time, and
  `deploy/gunicorn.conf.py` before gunicorn imports the app. They only work as
  real process environment variables.
- **Four env-file loaders with different rules.** `config.py` reads
  `dragoncp_env.env` only; `app.py` and `auth.py` stop at the first of the two
  files that exists; `webhook_auth.py` merges both with `.env` winning. A value
  placed only in `.env` reaches login and webhook auth but not `config.get()`.
- **The env parser keeps trailing comments as part of the value**
  (`config.py:43-44`), and `export KEY=value` produces a key literally named
  `export KEY`.
- **`ed25519` SSH keys cannot work on the browse path.** `ssh.py:155` uses
  `paramiko.RSAKey.from_private_key_file`.
- **`DragonCPConfig.save_config()` has no callers** (`config.py:119`).
- ~~**A connector saved by a pre-release build can scan with its switch shown
  off.**~~ Fixed 2026-10-05, branch only. When the Sonarr or Radarr **Scheduled
  auto-scanner** switch had never been saved, `ArrConnector.auto_scanner_enabled`
  fell back to the old sweep's two switches, while the Connection tab showed
  only the stored value of the new one: off. The sweep's fields never shipped
  in a release, so nothing reads them now: the scanner runs only when its own
  switch is on, at its own interval (default 15 minutes). A development
  database that still holds the old fields runs no scanner until the switch is
  turned on.
- ~~**The one-year immutable policy on hashed assets does nothing.**~~ Fixed.
  `frontend_serving.py` set `public`, `max_age` and `immutable` on `/assets/*`
  but never cleared the `no-cache` that Flask's `send_from_directory` applies by
  default, so the response carried
  `Cache-Control: no-cache, public, max-age=31536000, immutable`. `no-cache`
  won, and the browser revalidated every asset on every page load instead of
  serving it from cache — invisible on a LAN, a round trip per asset per load
  over the tunnel. It now clears `no_cache` first and the header reads
  `public, max-age=31536000, immutable`.

  Safe because asset filenames are content-hashed and the shell that points at
  them is still served `no-cache`, so a new build is picked up on the next load.
  `tests/test_frontend_serving.py` asserts both halves — no `no-cache` on
  `/assets/*`, `no-cache` retained on the shell — and the assets half fails
  against the old code.

---

## Logging and observability

- **Only the first secret on a line is redacted.**
  `logging_setup._sanitize_message` breaks out of its marker loop after the
  first match, so a line carrying two secrets leaks the second.
- **A refused safety check rarely reaches the `ERROR` filter** — **verified**
  2026-10-05. Before 2.3.0 the cause was `services/sync_logger.log_validation`,
  which marked failures with ❌ but logged them at INFO; nothing calls it any
  more. The verdict now lives on the sync run's Safety stage. Since 2.4.2 the
  check no longer refuses on the counts (more deletions than arrivals, fewer
  files on the remote server): the copy deletes nothing, so the only refusal
  left is a dry run that did not finish. That one does reach the filter: it
  prints `❌ Dry-run did not finish: exit N: …`, which the ❌ puts at ERROR,
  beside the INFO `Alert opened: sync_refused — …` from `dragoncp.alerts`.
- **A sync's stage-by-stage record is not in the log file.** What the sync
  engine decided at each stage — Sonarr's answers, the fallback timer, the
  safety counts, every skip — is stored with the run in the database
  (`sync_run_event`), and the engine logs only its start-up, its recovery
  summary and its own failures. That record is read on the sync's own page under
  Pipeline (since 2026-10-05) or through `/api/sync/runs/<run_id>`, not with
  `grep`. See [Logging](logging.md).
- **Severity is inferred from message text, not the stream.** A line reading
  `Transfer ... finished with status: failed` is recorded as ERROR purely
  because it contains "failed"; Socket.IO's routine stderr chatter lands at INFO.
- **The `/api/logs` backward scan is capped at 20,000 lines**, and every HTTP
  request is itself logged at INFO (twice, counting werkzeug). An idle instance
  burns that window quickly, so anything older is only reachable by downloading
  the file or reading it on the host.
- **Rotated logs are not downloadable.** `/api/logs/download` serves only the
  live file.
- **`config.py:65` warns about settings that are working correctly** —
  **verified**. Every database-backed key with no environment-file value logs
  `⚠️ Configuration key 'X' not found, using default: ''` on each read. The
  empty string is that call's default, not the effective value: the registry
  default and the consuming code both supply a real one. `BACKUP_RETENTION_*`
  is the misleading case — the warning reads as though pruning is off, while
  `RetentionPolicy.enabled` in `services/backups/retention.py` treats an empty
  value as **enabled**.
  `SSH_HOST_KEY_CHECKING`, `SSH_KEY_PATH`, `SSH_KNOWN_HOSTS_FILE`, `TEST_MODE`,
  `SERIES_ANIME_SYNC_WAIT_TIME` and `WEBSOCKET_TIMEOUT_MINUTES` do the same. The
  warnings should either report the resolved value or drop to debug.
- ~~**The React frontend has no log viewer.**~~ Fixed during the legacy UI
  retirement. Settings → Diagnostics now calls both authenticated log endpoints.

---

## Realtime

- ~~**Backup restore does not reserve its destination.**~~ Fixed. From 2.4.6 a
  restore is a Backup Engine run: it keeps syncs out of the folder while it
  works and frees it on every way out. When a sync is writing to the folder it
  says so and changes nothing.

- ~~**`transfer_failed` has a listener and no emitter.**~~ Fixed by deleting the
  helper. Failures arrive as `transfer_complete` carrying `status: "failed"`,
  which the pages already listen for; a subscriber for an event nobody sends
  read like coverage that did not exist.
- **`rename_completed` is skipped when persistence fails.**
  `services/rename_service.py` returns early if `rename_model.update()` fails,
  so the files are renamed on disk and the UI never hears about it.
- **Every event but one is broadcast to every client.** `transfer_logs` is
  room-scoped (`services/transfer_service.py:164`); no other emit passes `room`,
  `to` or `namespace` — the sync engine's `sync_run_updated`, `sync_run_event`
  and `alerts_changed` included.
- **Emits are swallowed.** `services/backups/service.py` wraps them in a helper that swallows and logs; the old code used bare
  `try/except: pass`, and `routes/webhooks.py` routes them through
  `emit_socketio_event()`, which does the same. The sync engine and the alert
  service swallow theirs silently.
- ~~**`TransferUpdate` overstates its payload.**~~ Fixed. Only `transfer_id` is
  required now; the rest are optional, because `transfer_queued` sends just an
  id and a message. The consumers were already defensive, so nothing behaved
  differently — the type was the only thing lying.

---

## UI

- ~~**The pipeline view and the Notifications tab are not built.**~~ Fixed
  2026-10-05, branch only. The sync engine and its alerts had an API
  (`/api/sync/…`, `/api/alerts`, `/api/scheduler/jobs`) and no screen. Now:
  - The **Notifications** page lists open and closed alerts with their actions
    — Sync now, Retry, Sync anyway (with a confirm), Run now, Mark as done, Mark
    as wrong, Dismiss — and the header bell and a sidebar count say when one is
    open. Discord's "Open DragonCP → Notifications to act on it." now points
    somewhere.
  - A sync the safety check stopped can be pushed through on screen: **Sync
    anyway** on its alert, or in its sync panel on Transfers.
  - A refusal is visible: the sync is listed on Transfers → History under
    **Stopped before copying**, its alert on Notifications, and its webhooks
    read **Manual** on the Webhooks page instead of Pending.
  - The fallback wait's meaning is on screen: Settings → Syncing labels it
    **Fallback wait** with a sentence saying it applies only when
    Sonarr cannot be asked, and the auto-sync popover says "TV & anime start
    once Sonarr has nothing more for the season; if Sonarr cannot be asked, Ns
    after the last episode."
  - Discord's routing tab is called **Routing**, and the scheduled
    auto-scanner has a status card on the Sonarr and Radarr Connection tabs.
  - A restart from Transfers says what the server said — "Restart requested:
    the safety check runs first, then the queue." or its refusal — rather than
    "Transfer restarted".
- ~~**A press of Sync answered "Sync started" before the safety check ran.**~~
  Fixed 2026-10-05. Sync on the Webhooks page now shows the server's own
  sentence (and its refusal as an error), and a Library-tab Sync says the syncs
  are on their way, safety check first. A refusal by the dry run that follows
  is on Notifications and Pipeline, and the webhooks read Manual.
- ~~**Retry on a sync's own page did not refresh that page.**~~ Fixed
  2026-10-05. Retry now refreshes the sync queries and opens the new retry's
  own page, so the finished sync is no longer left on screen offering Retry.
- ~~**A sync's page read "No such sync" for any failed request.**~~ Fixed
  2026-10-05. Only a 404 says "No such sync"; any other failure says "Could not
  load this sync" with the server's reason and a Try again button.
- ~~**The Transfers page never knew who started a transfer, or its route.**~~
  Fixed 2026-10-05. `/api/transfers/all` and `/api/transfers/active` left out
  `started_by_kind`, `started_by_name`, `started_by_account_id`, `transport` and
  `sync_run_id` (and `/transfers/all` `queue_reason` too), though the page draws
  them: every transfer read "Started by: not recorded", the row's "by …" fact
  was missing, and neither the **Fast** badge nor the *Route* fact ever showed.
  The same was true on `main`. Both listings return the fields now
  (`routes/transfers.py`), and a transfer's detail links to its sync.
- **No dashboard panel renders an error.** Failed requests fall back to empty
  states, so a dead backend looks identical to an idle system. The backend
  already returns per-disk `error` strings that the UI discards.
- **Remote storage figures are inflated ~7.4%.** `routes/debug.py:395-414`
  multiplies the remote API's values by 1.073741824 and labels the result "GB",
  assuming the source reports GiB. The percentage is unaffected; the absolute
  numbers will not match what the server reports.
- **Local disks are numbered by availability, not by config key.** If
  `DISK_PATH_1` is unreachable, `DISK_PATH_2` is displayed as "Local Disk 1".
- ~~**Webhook counts saturate.**~~ Fixed. `/webhook/notifications` now counts
  matches across both tables rather than returning the length of the page it
  built, so the dashboard ticker and rail badge report the real figure instead
  of capping at their own page sizes.
- ~~**The Manual status filter always returns nothing.**~~ Fixed. It queried
  `MANUAL_SYNC_REQUIRED` as a status, which nothing writes;
  `mark_for_manual_sync` leaves the status as `pending` and raises the
  `requires_manual_sync` flag. The filter now matches that flag *and* a pending
  status, because nothing ever lowers the flag - production has two completed
  arrivals still carrying it, which a flag-only match would have listed as
  outstanding work. Nine arrivals on production are genuinely awaiting manual
  sync and were unfindable.
- **`requires_manual_sync` is rarely cleared.** Since 2.3.0 the sync engine
  raises it — when the safety check stops a sync (manual ones included), when a
  restart interrupts a waiting batch, and for webhooks the old scheduler
  dropped; on movie webhooks too since 2026-10-05 — and only two things lower it: **Sync anyway**, and **Mark as done**
  on an *After a restart* alert. A later successful sync still leaves it
  raised, so any query using the flag alone will keep reporting arrivals that
  were long since dealt with. (`TransferCoordinator.mark_for_manual_sync`, which
  used to raise it, has no callers.)
- **`PARTIAL_SYNC` is rendered but never returned** by any backend code.
- **Undefined CSS variables.** `webhook-bits.tsx:29` builds the poster fallback
  from `var(--surface-3)` and `var(--surface-2)`; neither is defined anywhere in
  `frontend/src`, so the tile renders transparent.
- **Fixed: Settings "Save All" was three sequential calls in one `try`.** There
  is no Save All any more; since 2026-10-21 every control saves itself and says
  what it saved.
- **Disconnect on Settings → Remote server is global.** It closes the
  process-wide SSH session, affecting every operator; with Auto-connect on,
  Explore opens it again the next time it needs it.

---

## Scripts and tests

- ~~**`compact_transfer_logs.py` has a lost-update window.**~~ Fixed. Each row is
  now rewritten only if its log is still exactly what was read; a row that moved
  is skipped and named so it can be re-run. The script is safe to run against a
  live database.
- ~~**`--backup` is ignored unless `--apply` is also passed.**~~ Fixed: it now
  says so rather than passing silently. A report writes nothing, so there is
  genuinely nothing to back up.
- **`pytest` is not in `requirements.txt`**, so a virtualenv built by
  `start.py` cannot run the test suite.
- **`tests/` has no `__init__.py`**, so `python -m unittest discover` fails;
  only pytest works.
- ~~**`start.py`'s frontend build step does nothing.**~~ Fixed during the React
  cutover. It now reuses a current build or runs `npm ci` and `npm run build`.
- **The queue's own test file is untracked.** `test/test_queue_behaviors.py`
  (singular `test/`) is a hand-rolled script outside git, so the most
  concurrency-sensitive subsystem has little tracked coverage. The exception,
  since 2.3.0, is the rule for which destinations collide:
  `tests/test_sync_engine.py` (`QueueOverlapTests`) drives the real
  `QueueManager`, and since 2026-10-05 also its start-up rebuild of queued
  reservations, with the promotion that follows it. Promotion when a running
  transfer finishes, and the slot cap, are still exercised only by the
  untracked script.
- **Three kinds of sync run have no tests** — **verified** 2026-10-05. Nothing
  in `tests/` exercises a `simulation` run or its deletion at cleanup. (A
  restore is no longer a sync run from 2.4.6; its tests are in
  `tests/test_backup_engine.py`.) Explore's removals-only record
  (`SyncEngine.record_finished_run`) had no caller left since 2.4.0, when
  Explore stopped removing files, and was deleted in 2.4.2. The backup and Explore suites run without
  the sync engine and take each service's no-engine path; the simulation suite's
  coordinator is a mock, engine included.

---

## Related

- [Sync engine](../features/sync-engine/README.md)
- [Configuration](../reference/configuration.md)
- [Logging](logging.md)
- [Realtime contract](../reference/realtime.md)
- [Maintenance scripts](maintenance-scripts.md)
- [Testing](../getting-started/testing.md)
