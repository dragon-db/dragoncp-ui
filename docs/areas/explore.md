# Explore: what to know before changing it

## What it is for

It compares each library on the media server with the remote server, file by
file, and fetches what the automation missed after the admin has read a review.
Each library page has two views. **Remote** answers "what can I get". **Local**
answers "what do I have" and is on the [file manager](file-manager.md) page,
except Repair, which is here. The copy itself belongs to the
[Sync Engine](sync-engine.md) and the [queue](queue.md), and old files to the
[Backup Engine](backup-engine.md). Track edits and What's inside are in
[media tools](media-tools.md), episode titles in [renames](renames.md).

## How it flows

1. **Compare.** One `find` over SSH lists a whole remote library; a disk walk
   lists the local one. `compare_library` pairs titles by folder name, or as a
   webhook would when it is spelled differently here (`TitleFolders`), seasons
   by number and episodes by the code in the file name. An episode counts as here
   from any folder of its season, or loose in the show's folder. Each media file
   gets one label: in sync, nested, missing, upgraded or local only.
2. **Plan.** Sync, Download or Replace builds a plan on the server from a fresh
   walk, runs two checks (`evaluate`) and saves it for `PLAN_TTL_MINUTES` (15).
   The browser gets a plan id.
3. **Dry run**, if asked. The same rsync command with `--dry-run`, set against
   the plan. Differences become warnings. One flag differs: when a file is fetched
   over one of the same name, the real run adds `--ignore-times` for that season.
4. **Run.** `ExploreService.execute` spends the plan. `ExploreExecutor` writes
   the exact file list and submits one `explore` sync per season to the Sync
   Engine.
5. **After the copy** the Backup Engine keeps each old file whose replacement
   has arrived.

**Repair** is separate: a local rename that lifts a file out of a folder that is
one level too deep. It needs no SSH and no plan id.

## Rules that must hold

1. A file that is only here is never listed for work, moved or counted against
   "Synced". (`test_files_the_remote_dropped_are_kept_and_never_listed`,
   `test_a_plan_saved_before_this_rule_cannot_remove_a_file`)
2. The browser quotes a plan id. It never sends paths to copy or replace.
   (`test_transfer_quotes_a_plan_rather_than_describing_the_work`)
3. A plan runs once and then expires. A dry run, or a run refused by a
   check, does not spend it. Once accepted it is spent, also when the start fails.
   A plan saved before an update that changed its shape (`PLAN_UNIT_KEYS`) is
   refused whole, never half of its seasons. (`test_a_plan_can_only_be_executed_once`,
   `test_rehearsing_does_not_spend_the_plan`, `OldPlanTests`)
4. A plan is built on a new walk, never on a saved or shared one.
   (`test_a_plan_always_walks`)
5. A plan that failed a check needs the season or title name typed.
   (`test_an_unsafe_plan_needs_an_override_and_the_typed_name`)
6. Download never writes over a file. Only Replace fetches a file that already
   matches. (`test_download_will_not_replace_an_upgraded_episode`,
   `ReplaceAnInSyncFileTests`)
7. An upgrade or a Replace takes away a local file holding several episodes only
   when all of them arrive. Otherwise the new file lands beside it.
   (`SharedFileTests`)
8. A nested file is never "In sync" and a sync does not download the same file
   again (a different size is an upgrade): the file is here, but Jellyfin cannot see it. Replace may still fetch it.
   (`test_a_nested_copy_is_never_in_sync`, `NestedFileTests`)
9. A remote listing that failed is an error, not an empty library. The page then
   shows the saved result with the reason.
   (`test_a_failed_remote_listing_is_reported_not_treated_as_empty`,
   `test_unreachable_remote_shows_the_saved_result_and_why`)
10. Reads go through the shared SSH session, which is never retried fast
    ([remote connection](remote-connection.md)). Re-check, plans and dry runs are
    limited to 12 a minute for each user. (`RemoteSessionTests`)
11. Repair moves a file only when the folders above it say where it belongs. It
    never renames, and leaves alone a wrapper folder holding anything else.
    (`test_a_file_above_its_season_folder_is_reported_not_guessed`,
    `test_a_wrapper_holding_anything_else_is_reported_not_emptied`)
12. When Repair finds a second copy of the episode, the admin chooses. There is
    no default. The loser goes to Backups, and if it cannot be kept nothing is
    removed. (`test_a_contested_file_with_no_choice_is_reported_not_guessed`,
    `test_nothing_is_deleted_when_the_copy_cannot_be_preserved`)
13. Repair refuses while a transfer of the same title is active, and when it
    cannot tell. While it works it holds the title's folder in the queue, so a
    sync that arrives waits. (`test_not_being_able_to_check_blocks_too`,
    `test_the_folder_is_held_while_files_move_and_given_back`)
14. Test mode moves nothing, in a plan or a repair.
    (`test_test_mode_does_not_move_local_files`,
    `test_test_mode_rehearses_the_repair_and_moves_nothing`)
15. A plan takes away only files it names. When an episode has more than one file
    here, one at most is replaced and the review names each one that stays.
    (`SeveralCopiesTests`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| Compare the files themselves (2.2.0) | The old Browse Media badge compared a transfer's end time with a remote date. A deleted season still read "Synced" | Status from the transfer log |
| An explicit list of files per plan | It can be reviewed episode by episode | `rsync --delete`: blind, and takes subtitles and artwork too. Add-only: an upgrade leaves two copies |
| No plan removes files (2.4.0) | The remote server is cleaned to save space; the media server is where files are kept | Removal candidates, "Download & replace only", and three checks that weighed removals |
| Download first, keep the old file after (operator, 2026-12-18) | A failed copy left neither file | Moving old files aside before the copy |
| One review, one transfer per season | Queue locks, history and backups are all per season folder | One large run for a series |
| Remote lists only titles the remote server has. Whatever changes a local file is in Local (operator, 2026-12-17) | Three of four listed titles were not on the remote server | One list for both |
| Nested is its own label (operator, 2026-10-21) | Explore said "In sync" while the Sonarr tab said "Missing" for one file | |
| Opening the page checks by itself, and one walk answers for two minutes (`FRESH_FOR`) unless an import arrived (operator, 2026-10-20) | 60 season views had cost 60 walks, 5 of them refused | A button only |
| No comparison on a timer | A walk costs the remote server work for a page nobody has open | Scheduled comparison |
| "Upgrade" is a tag beside the status | One show can miss an episode and have an upgrade for another | A status of its own |
| Odd season folder names are shown, never fixed | They pair by number and work | Renaming them |
| Size, not checksum | A checksum reads whole files on the remote server | "Verify with a checksum". When in doubt, use Replace |
| "Get a fresh copy" is Replace for one file (2.4.5) | An ordinary sync skips a file of the same name and size | |

## Traps

- For picked episodes one **Dry run** stands beside both Download and Replace. It
  rehearses Download while any of them is missing here, otherwise Replace.
- "In sync" means same episode and same size. A damaged file of the right length
  passes.
- "Not on remote" (`NO_INFO`) is an answer: the comparison ran and the remote
  server holds nothing for it. Checking again will not change it.
- A folder here of the exact remote name always wins, also when the title's id
  points to another one. A local folder that could be two remote titles is given
  to neither: both then show as missing.
- A folder used again on the remote server is the title's that arrived there last.
  One folder name in two places there stands for two titles, and then only a folder
  of exactly that name counts here. (`SameNameFolderTests`)
- A copy writes into one folder: the one spelled like the remote's when a season
  has two here. A file in the other folder, or loose in the show's folder, is
  counted but cannot be replaced, so an upgrade of it leaves both files.
- On the remote side only one folder of a season is read, and an episode loose in
  the show's folder is not compared.
- A film whose file name changed on the remote server is matched by size alone,
  and only within its own folder. A webhook sync still copies it again (DCP-78).
- A plan fetches video files only. Subtitles and artwork on the remote server are
  counted, not copied; a webhook sync of the folder brings them.
- `MEDIA_EXTENSIONS` in `services/explore/identity.py` says what a video file is
  for the whole back end. Do not start a second list. The page has short lists of
  its own (`frontend/src/lib/kept-versions.ts`, `frontend/src/lib/dry-run.ts`).
- Free space is checked when the plan is made, not again when it runs.
- On the fast route the list is read from the library folder, not the season
  folder. The remote rsync refuses lists from inside a library
  (`test_the_fast_route_reads_the_list_from_the_library_root`).
- rsync skips a file whose size and time match, so a Replace of such a file must
  be named in `REFETCH_LIST` or nothing is copied.
- The walk uses `find -printf`, so the remote server must have GNU `find`.
- The seasons view needs a walk under two minutes old. The saved result keeps
  seasons but not their episodes.
- "Sync again" on an Explore sync repeats the approved plan, old files to replace
  included. If its saved list of files is gone it refuses: plan again.
- An Explore sync has its transfer's id before that transfer has a record. A missing
  record means "deleted" only once it was queued, or for a Retry.
- One file of a folder is Explore's job. The old single-file download left files
  stranded in folders of their own (the last in 2026-07), so `api_transfer` in
  `routes/transfers.py` refuses anything but a whole folder.

## Where to start

| To change | Read |
|---|---|
| What a file name means | `services/explore/identity.py`: `parse_episode_keys` (used by the whole app) |
| Which folder here is which title | `services/title_folders.py`: `TitleFolders` (used by renames too) |
| Labels and statuses | `services/explore/compare.py`: `compare_season`, `_season_pairs` |
| What a plan does, and its checks | `services/explore/planner.py`: `_episode_actions`, `add_warnings`, `evaluate` |
| When the remote server is read | `services/explore/service.py`: `_usable`, `tree`; `services/remote_session.py`: `ensure` |
| Running a plan | `services/explore/executor.py`: `_execute_unit`, `carry_out_moves` |
| The rsync command | `services/transfer_service.py`: `build_explore_rsync_command` |
| The dry run report | `services/explore/dryrun.py`: `reconcile` |
| Repair | `services/explore/repair.py`: `plan_repair`, `apply_repair` |
| The page | `frontend/src/components/explore/view-switch.tsx`, `frontend/src/components/explore/plan-dialog.tsx`, `frontend/src/components/explore/row-menu.tsx` |

## Proof

`tests/test_explore_identity.py`, `tests/test_explore_compare.py`,
`tests/test_explore_planner.py`, `tests/test_explore_service.py`,
`tests/test_explore_routes.py`, `tests/test_explore_dryrun.py`,
`tests/test_explore_playback.py`, `tests/test_explore_repair.py`,
`tests/test_remote_session.py`, `tests/test_transfer_routing.py`. Repair has run
on production (2026-10-21).
