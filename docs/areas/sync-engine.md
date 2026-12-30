# Sync Engine: what to know before changing it

## What it is for

Every copy from the remote server goes through this one pipeline, whatever asked
for it: a Sonarr or Radarr webhook, the auto-scanner, a press of Sync, an Explore
plan, a retry or a simulation. The admin can read back what each step decided and
why. It does not copy files itself, does not decide whose turn it is
([queue](queue.md)), and does not move old versions
([Backup Engine](backup-engine.md)).

## How it flows

Everything enters through `SyncEngine.submit` and becomes a run in the database
(`models/sync_run.py`). Retry on a transfer has its own door, `restart_transfer`: it
joins the folder's open run, or opens a new one for the same transfer.
`KINDS` in `services/sync_engine/stages.py` says which stages a kind runs, changes
or skips.

1. **Receive, Identify.** What is wanted, from which folder, into which folder.
2. **Batch.** Join the open run for that folder, or open one.
3. **Ready check** (Sonarr only). Wait until the season has nothing more
   downloading. The engine owns the timing; the connector decides which
   downloads count.
4. **Safety check.** rsync's dry run lists what would come, and
   `replacements.plan` decides which old files that replaces. Jellyfin is asked
   who is watching those. With surely nothing to copy (`_nothing_to_copy`) it ends. It stops for a person
   ("Manual") only when the dry run did not finish: no answer, an rsync error, a
   timeout. After a refused login it waits instead
   ([remote connection](remote-connection.md)).
5. **Queue, Transfer.** `TransferCoordinator` and the queue start rsync and call
   the engine back as the copy starts, waits, pauses and ends.
6. **Finish, Tell.** The Backup Engine settles the old files first. Then the
   arrivals are marked, Discord and Notifications are told, and Jellyfin is asked
   to scan (`tests/test_transfer_completion_order.py`).

## Rules that must hold

1. A sync adds files and replaces old versions. It removes nothing else. The
   real copy never carries `--delete`; only the dry run does, to list what is
   only here. (`test_the_real_copy_never_deletes`,
   `test_files_the_remote_server_cleaned_up_are_kept`)
2. For a folder copy the engine decides which old file a new one replaces. For an
   Explore list the approved plan decides. A file of the same name rsync swaps
   itself. The engine moves no file: the Backup Engine does, after the copy.
   (`CoordinatorStepTests`)
3. When it cannot prove an old file was replaced, it keeps the old file. Two
   files for one episode is the safe failure; none is not. (`PlanTests`)
   An old file is replaced only by files in its own folder that cover every episode
   it holds. Extras and files without an episode code replace nothing. For a film
   only the main video at the top of the folder counts. A subtitle or `.nfo` stays
   while a video of its name stays or arrives.
   (`test_one_half_arriving_does_not_replace_a_double_episode`)
4. One open batch per destination folder. A webhook during the copy goes to one
   follow-up batch, never a third. A find of the auto-scanner for that folder starts
   nothing, a retry is refused until the copy ends, and Sync on an arrival already
   being copied does nothing. (`BatchTests`)
5. A copy of named files (one file, or an Explore list) stands alone. It never
   joins a batch and no webhook joins it, or it would grow into a whole-folder
   copy nobody approved. Its retry and its **Sync now** repeat exactly the same
   list, and refuse when the list is gone. (`ExactCopyTests`)
6. A dry run that did not finish never reads as "nothing to change". Files vanishing meanwhile (exit 24) is good enough to check a
   folder, not to skip the copy. Explore accepts only a clean exit.
   (`test_a_dry_run_that_cannot_finish_is_unsafe_and_plans_nothing`)
7. Only a person may go ahead after a stopped safety check. (`SafetyTests`)
8. After a restart, a sync that was waiting or being checked becomes an alert and
   does not start by itself. One held for a person stays held. One that waited for a
   login tries it again, and one in the queue carries on. A retry closes if its
   record is deleted meanwhile. (`RecoveryTests`, `RestartTests`, `DeletedRetryTests`)
9. A cancel wins over a late answer from Sonarr or the dry run.
   (`LateAnswerTests`)
10. One thread works on a run at a time, so a burst of webhooks never multiplies
    questions to Sonarr. (`test_joining_asks_sonarr_nothing_extra`)
11. A skipped stage says why.
    (`test_every_skipped_stage_says_why`)
12. A copy proves nothing about an arrival that came after it listed the folder. One
    that joined after rsync started moves to a follow-up batch. One that joined
    during the dry run forces a real copy.
    (`test_a_webhook_that_joined_after_the_copy_began_is_carried_forward`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| Never mirror the remote folder (operator, 2026-12-16, 2.4.2) | The remote server is emptied to make room. When one episode was cleaned and one added, the counts balanced and the cleaned one was quietly moved to Backups here | `rsync --delete`, and stopping a sync because the remote server holds fewer files: that refused ordinary syncs |
| Ask Sonarr when a season is ready; wait 30 minutes at most (operator, 2026-10-02) | One copy per season instead of one per episode, without waiting for ever | A fixed timer. It remains only for when Sonarr cannot be asked (`SERIES_ANIME_SYNC_WAIT_TIME`) |
| Downloads stuck in Sonarr do not hold the season | They may never finish | |
| Radarr never waits | One webhook is one finished film | |
| The ready check asks Sonarr alone (2.4.5) | The full connector check also tested TMDB, cost 1 to 8 seconds, and reported a slow TMDB as "Sonarr is down" | `check()`, which is for the Test button |
| Batches live in the database (2.3.0) | A restart lost those kept in memory | The in-memory scheduler |
| A webhook copies into the folder this disk already keeps the title in, found by id first (operator, 2026-12-16) | The remote server may spell a title differently, and one show ended up in two folders | Matching by name alone. Two candidates means no guess |
| A sync with nothing to copy ends at the safety check (2.4.5) | It took a slot and scanned the folder twice to copy nothing | |
| An upgrade waits while someone watches the file, paused included; no answer from Jellyfin three times lets it go; at the last look before a start, one is enough (2.4.5) | Replacing a playing file breaks playback. A Jellyfin that is down plays nothing | |
| The auto-scanner is off, and alerts only when switched on, by default (2.3.2) | It should not copy things nobody asked for | Fetching the whole backlog |
| A batch a person released is a manual sync from then on (2026-10-05) | That person is looking, so a refusal sends no message | Keeping the automatic label |
| The safety check lists every file, unchanged ones too (`-avv`) | The list tells the engine which videos the remote server has, and so which old file is replaced. 1 and 23 files both took 10 to 11 seconds (2026-10-17) | A separate `find` over SSH: one more connection, no time saved (GitHub #29) |
| Restores left this engine (2.4.6) | They copy nothing from the remote server | The `restore` kind, kept for old history |

## Traps

- A number after " - " in a file name is part of the title, not a second
  episode: `S01E01 - 12 Examples` is episode 1. Read names only with
  `parse_episode_keys`, as everything else does.
- The dry run compares sizes only. It cannot tell an edited local file that will
  be kept from one a newer remote file will overwrite, so a second dry run with
  `--update` sorts them. Never report "kept" unless rsync said so.
- Skipping the copy is allowed only when everything is certain. If you add a
  condition to `_nothing_to_copy`, make doubt mean "copy".
- After a dry run that failed there is no plan. **Sync anyway** then moves no old
  version with another file name, and both files stay.
- A retry inherits the plan of the try before it. Without that, an episode whose
  new file arrived before the failure would keep both files for good.
- An old version somebody was still watching when the copy ended is left in place
  and named in `left_watched` on the run. A follow-up sync finishes it. The note
  must be cleared once the file is gone (`_forget_left_watched`), or a version an
  admin restores later is moved away again.
- The fallback timer lives on the run (`timer_due_at`) and is read again at each
  step. Kept in a sleeping thread, it once ignored every later webhook.
- When a viewer stops, the dry run runs again before the copy: the folder may have
  changed during the film.
- **Mark as done** closes the sync and its arrivals. The transfer stays `failed` in
  the history on purpose: that copy did fail.
- The sentence under each stage is stored. New wording shows only on later syncs.
- A new kind of sync needs five edits: `KINDS` in `services/sync_engine/stages.py`,
  and `_TRANSFER_PREFIX`, `_SYNC_SOURCE`, `_AUTOMATIC_KINDS` and `_receive_note` in
  `services/sync_engine/engine.py`.
- A destination outside the library folders is refused; with none set, all are.
- State changes happen under the folder's lock (`unit_lock`). Questions to
  Sonarr and rsync happen outside it, so check the state again with `_still`
  before writing their answer.
- `requires_manual_sync` is a flag beside the status `pending`, not a status. A
  webhook with it reads "Manual" on screen. A stopped safety check and a restart
  both set it.
- **Known gap** (DCP-76): a later sync that brings the same episode does not
  clear that flag, so an arrival can read "Manual" with its file already here.
- `sync_again` copies the options of the first run by name. An option that is left
  out is lost without a word: the list of old files to replace once was, and both
  versions stayed. (`test_sync_again_still_replaces_the_old_files`)

## Where to start

| To change | Read |
|---|---|
| Which stages a kind runs, and every skip reason | `services/sync_engine/stages.py`, `KINDS` |
| Joining, follow-ups | `services/sync_engine/engine.py`: `submit`, `_batch`, `_join` |
| Waiting for downloads: the timing | `services/sync_engine/engine.py`: `_ready_first_look`, `_ready_ask`, `_use_timer` |
| Waiting for downloads: which ones count | `services/connectors/adapters/_arr.py`: `InFlight`, `classify_row` |
| The dry run, stopping, nothing to copy | `services/sync_engine/engine.py`: `_safety_step`, `_nothing_to_copy`, `_refuse` |
| Which old file is replaced | `services/sync_engine/replacements.py`: `plan`, `inherit` |
| Waiting for a viewer | `services/sync_engine/engine.py`: `_hold_for_playback`, `hold_at_launch` |
| Waiting for a login | `services/sync_engine/engine.py`: `_hold_for_login` |
| Folders | `services/sync_engine/units.py`: `settle_destination` |
| Closing, messages | `services/sync_engine/engine.py`: `_finish`, `_tell` |
| Restart | `services/sync_engine/recovery.py`: `recover_after_restart` |
| The auto-scanner | See [integrations](integrations.md) |

## Proof

`tests/test_sync_engine.py`, `tests/test_sync_no_mirror.py`,
`tests/test_playback_guard.py`, `tests/test_playback_launch.py`,
`tests/test_auto_scanner.py`, `tests/test_scheduler.py`,
`tests/test_edited_ledger.py`, `tests/test_transfer_completion_order.py`.
