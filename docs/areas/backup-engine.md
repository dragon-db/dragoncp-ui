# Backup Engine: what to know before changing it

## What it is for

It keeps old versions of library files, puts one back, and removes kept versions
when they are no longer wanted. The admin's daily use: an upgrade lands, they
compare it with the kept version, restore the old one if they prefer it, and can
undo that. It does not cover deleting for good in Explore, or anything on the
remote server.

## How it flows

- **Around a copy.** The sync engine (for a folder) or Explore (its approved
  list) says which old files the copy replaces. rsync itself moves a file of the
  same name into the transfer's tray, a folder in Backups. When the copy has
  completed, failed or been cancelled, the coordinator calls `settle_transfer`
  before the folder is given on. It checks what really arrived, then moves the old
  files, files the tray, or puts files back. A pause settles nothing.
- **On its own.** Edit tracks, a repair and a delete that keeps a copy call
  `replace_file` or `displace`.
- **Restore and Undo.** `plan_restore` shows the swap, `restore` does it: the library
  file goes to Backups and the kept one takes its place. Undo swaps them back.
- **Removing.** Auto-delete (after a sync or an Explore download that kept
  something, daily when switched on, or by "Run now"), a delete by hand, or "Keep
  newest" over ticked versions.

Each opens a run with seven stages (`services/backup_engine/stages.py`), except a
copy that replaced nothing. Restore and Undo hold the library folder themselves; a
copy has its own hold. `replace_file`, `displace` and `keeping` lock nothing: the
caller holds the folder first, as Edit tracks, the file manager and Explore's Repair
do. Deleting a kept version holds no folder.

Three scheduled jobs belong here: the index check and the pickup of unfinished work
every 6 hours, and the daily auto-delete when it is switched on (`scheduler_jobs`).
The folder in Backups is the truth; the database holds an index of it and the runs.

## Rules that must hold

1. A copy that fails, is cancelled or is only rehearsed costs the library no
   file. Planned old files move only when every replacement is proven: at its final
   name, and there since the plan was made.
   Exceptions that keep the promise: a same-name file that rsync already swapped
   stays swapped, and a file standing where a folder must be made is set aside
   first and put back on failure, unless everything that was coming has arrived. (`test_a_copy_that_did_not_finish_moves_nothing`,
   `test_a_set_aside_file_goes_back_when_the_copy_fails`)
2. Only this engine puts a version into Backups, takes one out, or writes the
   index. rsync and `services/transfer_resume.py` write in the trays, nowhere
   else in Backups. (no direct test)
3. Folder beats index. The index can be rebuilt from paths and manifests.
   (`CheckTests`)
4. Unreadable is not empty. An empty or missing library root, or a season folder
   that cannot be read, stops a restore, and an unreadable Backups folder leaves
   the index alone. (`OfflineLibraryRestoreTests`, `UnreadableFolderTests`)
5. A delete by hand removes only versions the admin was shown, checked again on
   disk at that moment. "Run now" and "Keep newest" remove only what their preview
   listed; the automatic run is the one nobody previews. Whoever asks, a version goes
   only while its library can be read. (`DeleteByHandGuardTests`,
   `test_run_now_removes_only_what_the_preview_listed`)
6. A restore or Undo that is cut short is whole or nothing after a restart.
   (`test_a_restore_cut_short_anywhere_is_whole_or_nothing`, `LateRollBackTests`)
   Exception: when a newer file has taken the place meanwhile, the version stays in
   Backups.
7. Test mode moves no media and no kept file: the beta shares production's real
   folders. It still writes its own database, pins and index included. Check
   `rehearsed` before you act on a result. (`SharedDiskInTestModeTests`)

8. A restore or Undo refuses, it never waits. It plans again once the folder is
   locked, and is refused when it would put one episode in the library twice.
   (`SecondPlanTests`, `UndoBringsAnEpisodeBackTwiceTests`)
9. Auto-delete counts what is on disk, not the index. When one version of an episode
   cannot be read, nothing of that episode goes until "Check now" has put it right.
   Pinned versions, and one an Undo still needs, never go. (`AutoDeleteTests`,
   `LikeForLikeTests`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| The sync engine decides what is replaced; this engine moves and files it (operator, 2026-12-23) | Files reached Backups by several separate ways, and some were lost | Backup steps inside the sync engine |
| Download first, keep the old file after, Explore included (operator, 2026-12-18) | Explore moved the old file out first; a failed copy left neither | Moving files aside before a copy |
| Restore is a swap by rename (2.4.6) | Backups and the libraries share one disk here, so it is instant. The code still copies and checks when the disks differ | Copying back. Hard-linking a kept file to the live one: a tool that edits the library file in place would change the backup too |
| Undo works once per restore, while the restored file is unchanged by path, size and time | Otherwise it would undo someone else's newer file. Restoring again is always possible | |
| Folders named by library, title, season and episode, with a manifest in each version. Films, extras and unidentified files have their own shapes | A person can read it, and identity survives losing the manifest | Ids as folder names: many titles have none, and the two instances number titles differently |
| The manifest stores the Sonarr, Radarr or TMDB id when there is one, not the database id | Two databases share one folder | |
| Whether a version can go back is worked out when asked, and kept in memory for seconds only | A sync, rename or delete would make a stored answer wrong | A stored link |
| Restores show in Backups and Explore, not Transfers (operator, 2026-12-23) | They are not copies from the remote server and take no slot | The old `restore` kind of sync |
| Auto-delete is on: keep 2 newest (`BACKUP_RETENTION_KEEP`), 168 hours' grace (`BACKUP_RETENTION_GRACE_HOURS`) (operator, 2026-12-27) | Storage is short. A number per library, a size limit and more exist, all off (`settings_registry.py`) | |
| Versions are counted like for like: video against video | A newer subtitle must not push out the only video | Deleting "all but the newest N" of an episode by counting index rows. The safe form is live: `keep_newest`, over ticked versions |
| Renaming tracks keeps no copy (operator, 2026-12-23) | The edit table stores the names before and after | |
| No two versions side by side in Jellyfin on purpose (operator, 2026-12-18) | Swap and Undo cover it | An A/B mode |

## Traps

- Auto-delete runs after a copy that kept something, not after an edit, a repair or a
  delete that did.
- The age limit (`BACKUP_RETENTION_MAX_AGE_DAYS`, off by default) removes even
  the last kept version of an episode. The keep and size rules never do.
- One file can hold two episodes. It is stored once and listed under both. A
  restore moves out every library video that shares an episode with it, and the
  keep rule removes it only when it falls out for both.
- A film folder can hold several videos on purpose. When a restore cannot tell
  which one to replace, it warns and places the file beside them.
- `same_as_library` offers a version for removal. It compares size and, when
  known, fingerprints; it does not prove equal bytes. A feature that copies a
  file into Backups on purpose would be offered for removal at once.
- An in-place track edit would change every hard link to the file. A file with
  more than one link is rewritten instead, and its original is kept.
- After a crash, a swap is finished when it was marked `all_moved` or every file
  is already in place, and rolled back otherwise. If a disk is away, it waits.
- A Backups folder that is missing, or holds none of its library folders while
  versions are listed, reads as a disk that is not mounted: no new file is kept and
  nothing that replaces a file starts (`BackupFolderGone`). If it was emptied on
  purpose, an admin presses Rebuild index, then "Empty the list".
- To delete kept versions from another feature: `BackupEngine.delete` takes exact
  `capture_ids` (`BackupCaptureModel.for_title` finds them, before the title's folder
  link is cleared), and skips pinned ones unless `include_pinned` is set.
- A file name that is not valid UTF-8 is kept, and comes back, with `�` for the bad
  bytes.
- A version's id is its key in the index. A second version under the same id drops
  the first from the list. Get folder and id from `unique_capture_dir`, one per
  version: one per transfer once hid most kept folders (2026-08-02).
- The Backups folder stands beside the library folders, never inside one, or Explore
  reads kept versions as misplaced episodes. A wrong place gives only a warning at
  start.
- The index check drops an entry only when `folder_state` says gone. "Cannot tell"
  keeps the entry and its pin.
- Keeping that a crash cut short is tried again three times within 7 days
  (`RESETTLE_TRIES`, `RESETTLE_DAYS`), then left to a person.
- A symbolic link is never kept. (`DotsAndLinksTests`)
- `RetentionPolicy.enabled` reads an empty setting as on.
- A tray no transfer here knows may belong to the other instance. Look through
  this instance's own runs first, then leave it alone.
- Adding a reason for keeping a file takes five edits: `REASON_FOR_KIND`,
  `REASON_LABELS` and `REF_FOR_KIND` in `services/backup_engine/stages.py`,
  `reason_from` in `services/backups/indexer.py`, and `REASON_LABELS` in
  `frontend/src/lib/backup-types.ts`. Miss the third or fourth and the reason is
  lost when the index is rebuilt without a manifest.
- The code must not go back to 2.4.5: it would list the manifest as a kept file.
- Backups share the libraries' disk. They undo mistakes, not a disk failure.

## Where to start

| To change | Read |
|---|---|
| Stages, kinds of run, reasons, record names | `services/backup_engine/stages.py`; the shape every record shares: `services/records.py` |
| Keeping files after a copy | `services/backup_engine/intake.py`: `expect`, `settle_transfer`, `arrived` |
| Keeping files for an edit, repair or delete | `services/backup_engine/intake.py`: `keeping`, `displace`, `replace_file` |
| Restore and Undo | `services/backup_engine/swap.py`: `restore`, `undo_state`, `occupants`, `roll_back_interrupted` |
| Auto-delete, delete, clean-up after a restart | `services/backup_engine/housekeeping.py`: `auto_delete`, `delete`, `keep_newest`, `pickup` |
| Index check, "can it go back", Review list | `services/backup_engine/index.py`: `check`, `link_of` |
| The folder tree and what a file is | `services/backups/layout.py`, `services/backups/identity.py`, `services/backups/files.py` |

## Proof

`tests/test_backup_engine.py`, `tests/test_backup_index.py`,
`tests/test_backup_routes.py`, `tests/test_backups.py`,
`tests/test_track_edits.py`.
