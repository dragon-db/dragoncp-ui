# Renames: what to know before changing them

## What it is for

Episode files on the media server get a better name in two ways. When Sonarr
renames files on the remote server, its message is replayed here. When a file still
says TBA instead of its episode title, an admin renames it from Explore. Series and
season folders are never renamed. Lifting stranded files out of nested folders is
Repair, in [Explore](explore.md).

## How it flows

**Sonarr renamed something.** `RenameService` works inside the webhook request:

1. The message is stored in `rename_webhook` as `pending`.
2. Each file is looked up in the folders this disk has for that series and season,
   found the way a sync finds them (`TitleFolders`). If neither the old nor the new
   name is there, the one file of that episode in the season folder is used. Two
   candidates means none.
3. The file is renamed, with its subtitles and artwork. Then the results, the file
   history and the Discord message are written.

A file ends as renamed, already renamed, not on this disk, or failed. When this disk
has no folder for the series, the whole run reads "Not here" (`not_here`), not
completed. Sonarr gets an error only when files failed and none succeeded, or when the
results could not be saved.

**An admin renames from Explore.** `RenamesService` handles files whose name says TBA
or TBD, and files named from TMDB that Sonarr now has a title for:

1. A title check asks Sonarr, then TMDB, and stores what it found. It renames
   nothing.
2. `plan` builds the exact new names for the preview. `apply` builds them again,
   compares, and renames.
3. Sonarr is then asked to rename its own copy of what was renamed here.

Both kinds are listed under Renames on the Webhooks page, where a run can be undone.

Which title is used, in this order (operator, 2026-10-23):

| Case | New name |
|---|---|
| Sonarr holds the same file | Exactly the name Sonarr gives it |
| Sonarr has a title, but not this file | Only the title in the file's own name changes |
| Sonarr has no title | TMDB's, when a key is set and the match is safe |

## Rules that must hold

1. A rename never overwrites. If the new name is taken, that file fails.
   Exception in the replay: the old name is gone and the new one is here, which counts
   as already renamed.
   (`test_a_name_already_taken_is_never_overwritten`; no direct test for Sonarr's
   replay)
2. A rename never leaves the library folder.
   (`test_a_folder_name_cannot_escape_the_library`)
3. What the preview shows is what is renamed. One name that no longer matches
   refuses the whole run (`test_one_stale_name_refuses_the_whole_rename`).
   Exception: "Apply all ready" sends no list. It plans each series again and
   renames everything ready, so a name can differ slightly from the one shown.
4. An Explore rename and an undo refuse while a transfer for that series is running,
   queued or paused, or when that cannot be told (`_blocker`).
   (`test_a_transfer_into_the_series_blocks_a_rename`)
   Exceptions: Sonarr's replay checks nothing, and neither kind looks at a folder
   held by a restore, a track edit or a file manager job.
5. An Explore rename opens its history record before the first file moves, and stops
   if a result cannot be saved. Sonarr is not asked then.
   (`test_no_history_means_no_rename`,
   `test_a_rename_stops_when_its_history_cannot_be_saved`)
6. A TMDB title is used only when it is surely the same episode: air dates at most
   `AIR_DATE_SLACK_DAYS` apart, or, for a series Sonarr does not have, a TMDB link
   and a season no longer here than on TMDB. If Sonarr cannot be reached, no TMDB
   title is used. (`test_a_series_not_in_sonarr_waits_for_a_tmdb_link`,
   `test_a_season_longer_here_than_on_tmdb_is_not_matched`)
7. A TMDB title is replaced only by Sonarr's.
   (`test_a_tmdb_title_is_never_replaced_by_another_tmdb_title`)
8. The scheduled check is off until its hours are set, and it renames nothing. It
   alerts only about titles that are newly ready.
   (`test_the_scheduled_check_is_off_until_switched_on`,
   `test_a_scheduled_check_alerts_once_for_new_titles`)
9. In test mode both kinds rehearse, and Sonarr is sent nothing.
   (`test_test_mode_does_not_touch_the_file`,
   `test_test_mode_rehearses_and_changes_nothing`,
   `test_test_mode_never_sends_a_command`)

## Decisions

On 2026-10-23 the operator chose TMDB, where its key sits and Explore, and accepted
the rest of the plan.

| Decided | Why | Dropped |
|---|---|---|
| Work out titles here, per episode | Of the TBA files, Sonarr's own rename could ever fix 11%, because the remote server is cleaned. For another 31% Sonarr knew the title but no longer had the file | Only replaying what Sonarr does |
| TMDB as the second source | For 58% of those files Sonarr had no title: it said TBA too, or did not have the series. Why TMDB over TVmaze is not recorded | TVmaze; leaving those files alone |
| The TMDB key sits on Sonarr's connection | Only episode renames use it. The cost: TMDB stops when Sonarr is switched off. Move it out if films ever need it | A connector of its own |
| Renaming lives in Explore | It is the one page that shows every series here, and it works like Repair | A Renames page; a tab under Sonarr |
| History and undo sit under Webhooks | Sonarr's renames happen with nobody in Explore | |
| A check finds titles, a person renames | Reason not recorded | Renaming automatically |
| Sonarr is asked to rename its copy too | Reason not recorded. Without it, the next sync of that season copies the TBA file again and replaces the named one, because a sync goes by file name | Renaming on this disk only |
| A series in Sonarr may take a TMDB title, and Sonarr's is offered once it has one | Reason not recorded | Waiting for Sonarr's title only |
| Episodes only | No film here had a placeholder name. Radarr's renames are DCP-78 | Films |
| The replay runs inside the request, with no queue | A rename on one disk takes milliseconds | A queue |

## Traps

- A folder here can be spelled differently from Sonarr's. Take the folder from the
  files' local paths, never from `series_path`
  (`test_the_file_is_found_in_a_folder_spelled_differently_here`,
  `test_undo_waits_for_a_sync_when_sonarr_spells_the_folder_differently`).
- **Known gap** (DCP-78): Radarr's renames are not copied and leave no record. A film
  renamed there keeps its old name here, and its next sync copies it again. To build
  it: `services/renames/service.py` knows only TV and anime (`LIBRARIES`), so Undo
  refuses a film, and the hooks that check titles after a replay expect a series.
- **Known gap** (DCP-76): a replay whose results cannot be saved leaves its record
  `pending` for good, although the files were renamed. No Discord message goes out.
  A few old ones exist.
- "Not on this disk" is not a failure. It is normal for an episode never synced, so a
  run in a folder that is here reads completed even when none of its files is.
  "Not here" is no error for Sonarr either
  (`test_a_series_with_no_folder_here_does_not_read_completed`).
- No rename asks Jellyfin to scan.
- "Verify" on a rename only looks. It repairs and stores nothing.
- "Episode 5" is not a title. Sonarr and TMDB both use it as a placeholder.
- `services/renames/naming.py` copies Sonarr's rules for cleaning a title. It was
  checked against the library on 2026-10-23 and agreed on every file. A difference
  makes Sonarr's next rename undo ours.
- A double episode is skipped unless Sonarr names it. A stranded file must go
  through Repair first.
- Undo restores the names here. Sonarr's copy keeps its new name. A replay that moved
  a file to another season folder cannot be undone, nor can a file it found already
  renamed.
- "Apply all ready" lives in memory. A restart ends it between files; what was
  renamed stays, with its history.
- TBA counts come from the media index. A file changed outside DragonCP counts wrong
  until Check files runs there. Production and the test instance do not see each
  other's renames.
- Opening a page asks Sonarr nothing. Calls are spaced (`SONARR_SPACING`) and the
  series list is kept for ten minutes. Keep it so: the remote server is rented.
- Remote space also uses `apply`, to give a file Sonarr's title before the remote
  copy is deleted. A change here changes that.

## Where to start

| To change | Read |
|---|---|
| Replaying Sonarr's rename | `services/rename_service.py`: `process_rename_webhook`, `_execute_renames`, `_find_by_episode` |
| Which title a file gets | `services/renames/service.py`: `plan`, `_sonarr_copy`, `_tmdb_title` |
| How a name is built | `services/renames/naming.py`: `retitle` |
| Renaming one series, or all | `services/renames/service.py`: `apply`, `apply_library`, `_run_library` |
| Undo | `services/renames/service.py`: `undo` |
| The title check and its alert | `services/renames/service.py`: `check_all`, `check_folder`, `_tell` |
| What is remembered per file | `models/title_store.py` |

## Proof

`tests/test_renames.py`, `tests/test_rename_service.py`.
