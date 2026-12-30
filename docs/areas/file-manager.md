# File manager: what to know before changing it

## What it is for

It lets an admin change the media server's own files from Explore's **Local**
view: cut, copy, paste, rename, merge, new folder, delete, and upload from a
phone or computer. Before it, each of these was a command typed over SSH and
nothing was recorded. It never touches the remote server. Keeping what a delete
removes belongs to the [Backup Engine](backup-engine.md), Repair to
[Explore](explore.md), and the records it updates to the
[media index](media-index.md) and [file history](file-history.md).

## How it flows

1. **Review.** `LocalFiles.review` reads the disk and answers with one step per
   item: ready, or blocked with the reason. It changes nothing. Warnings say what
   a later sync will do about the change.
2. **Run**, always pressed by an admin. `start` builds the plan again. It runs only
   if the plan is the same as the one shown (`seen`, a fingerprint of the review).
3. A background thread does one step at a time. Each step holds its title folders
   in the queue, so a sync for them waits, and lets go when the step ends.
4. The same step tells the file history and the title table.
5. The run and each step's outcome are kept in `local_file_job`.

An **upload** is shorter: a review from the name, size and first bytes
(`HEAD_BYTES`, 8 KiB), then one request per file. The file arrives under a hidden
temporary name and takes its real name when it is whole and checked.

## Rules that must hold

1. Nothing is written over. A taken name blocks the step, and the rename itself
   fails if the name was taken since the review. A merge leaves such a file where
   it is. (`test_a_file_that_appears_after_the_review_is_not_written_over`,
   `test_a_file_with_a_name_already_taken_stays_and_is_never_written_over`)
   On a disk that cannot do that rename, the code looks first and then renames.
2. A run does what the review showed or nothing.
   (`test_a_run_is_refused_when_the_disk_is_not_as_reviewed`)
3. Only inside the three library folders, never a library folder itself, never
   through a link. (`test_nothing_outside_the_libraries_can_be_listed`,
   `test_the_library_folder_and_links_are_never_moved`) Two exceptions for links:
   a folder moved on the same disk takes its links along, and deleting a folder
   removes links in it without following them.
4. A folder with another disk attached inside is left alone.
   (`test_a_folder_with_another_disk_attached_inside_is_left_alone`)
5. A title that a sync waits on or copies into is not changed. "Could not check"
   counts as busy. (`test_a_title_a_sync_is_using_is_left_alone`,
   `test_a_sync_that_starts_after_the_review_stops_the_step`)
6. To another disk: copy, read back, compare, take the real name, and only then
   remove the original.
   (`test_a_folder_is_copied_checked_and_only_then_removed`,
   `test_a_copy_that_does_not_match_leaves_the_original`)
7. Either kind of delete needs the admin's password again, and wrong ones count
   towards the sign-in lockout.
   (`test_a_delete_needs_the_password_and_a_wrong_one_is_logged`,
   `test_too_many_wrong_passwords_lock_the_delete`)
8. Delete goes to Backups. A file that cannot be kept stays where it was, and with
   no Backups folder the delete is blocked.
   (`test_a_file_that_cannot_be_kept_stays_where_it_was`,
   `test_with_no_backups_folder_the_default_delete_is_blocked`) Exceptions: links,
   empty folders and half-made copies are removed, not kept.
9. "Delete for good" is a separate choice with its own review, and needs the name
   typed, or `delete N items` for several. (`test_for_good_needs_the_name_typed`,
   `test_a_review_of_one_kind_cannot_run_the_other`)
10. One run at a time, one upload at a time, and never both.
    (`test_one_run_at_a_time`, `test_one_upload_at_a_time_and_no_run_beside_it`)
11. A run cut short by a restart is closed as interrupted and never resumed.
    (`test_a_run_cut_short_by_a_restart_is_closed_and_never_resumed`)
12. The review asks the remote server nothing. What it says comes from Explore's
    saved comparison. A title is called "not there" only when that is under a day
    old (`_REMOTE_VIEW_FRESH`); older means "may still be there".
    (`test_the_review_never_asks_the_remote_server_anything`,
    `test_an_old_or_failed_or_missing_look_is_not_trusted_to_mean_gone`)
13. An upload passes twice: its ending is on the list in
    `services/local_files/upload_rules.py`, and its bytes are what the ending
    says. The server checks again what really arrives.
    (`test_the_ending_alone_is_never_enough`,
    `test_a_program_renamed_to_a_video_is_refused_from_what_arrives`)
14. A `.strm` file holds web addresses only, so it can never point Jellyfin at a
    file on the media server.
    (`test_a_stream_link_holds_web_addresses_and_nothing_else`)
15. An upload never lands loose in a library folder and never gets permission to
    run. (`test_nothing_goes_loose_into_a_library_folder`,
    `test_an_upload_can_never_be_run_as_a_program`)
16. A picture is shown as what its bytes say, not its name.
    (`test_the_type_comes_from_the_bytes_not_the_name`)
17. In test mode the review's checks run and nothing is touched. An upload is read to its
    end and dropped. (`test_test_mode_runs_every_check_and_touches_nothing`,
    `test_test_mode_reads_the_file_and_saves_nothing`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| Inside Explore, behind Remote / Local (operator, 2026-12-17) | One place per library. Remote is what the remote server has; Local is everything here | A page and menu entry of its own |
| Cut, copy and paste (operator, 2026-12-17) | Works like a file manager people know | A "move to" picker |
| Delete keeps the files in Backups unless told otherwise (operator, 2026-12-17) | A mistake can be undone | Delete for good as the only delete |
| A delete never clears older backups for room (operator, 2026-12-17) | A delete must not cost another file | |
| Password for every delete (GitHub #11) | The app is built as if a stranger can reach it | |
| Renaming or moving a title the remote server still has is allowed, with a warning first (operator, 2026-12-17) | The admin decides, knowing a later sync may copy it again | Blocking it, as first planned |
| The media index changes in the same step as the disk | A title moved to another library lost its history, and a renamed local title left a ghost | Pressing Check files afterwards |
| Merge is its own action | Paste never mixes two folders by surprise | Pasting over an existing folder |
| Only file types Jellyfin reads can be uploaded (2.4.3) | A program or script has no place in a library | Disc images: nothing in the first bytes proves them. `.svg`: it can carry scripts. `.txt`, `.xml` and others: not needed |
| An upload asks Jellyfin to scan, once per batch (2.4.5) | A new subtitle shows only after a scan | |
| An upload is one raw request, not a form | A film stays out of memory, and the 16 MB limit on other requests stays | |

## Traps

- In `_do_rename` the order matters. A folder that stays a title: the title table
  first, then the files, so each keeps its title. A folder that goes inside another
  title: the files first, then its old title is forgotten.
- Move, rename, merge, copy and delete do not tell Jellyfin. It sees the change at
  its next scan.
- Only "Move to Backups" asks who is watching, and one watched file stops that
  whole step. Rename, move, merge and delete for good do not ask.
- A title renamed here is still followed by webhooks when Sonarr or Radarr knows
  it. Explore's Remote view and Sonarr's rename notices go by the remote folder
  name and no longer find it.
- A title moved to another library is made again in the old one by the next
  automatic sync, until its library is changed in Sonarr or Radarr.
- A title with no Sonarr or Radarr id is found by name only. A name that differs
  by more than capitals, punctuation or the year gets a second folder.
- A video renamed or moved below its season is downloaded again by the next sync
  if the remote server still has it.
- Posters, `.nfo` files and names without an episode are kept too, but with the
  title, not with an episode.
- A restart during a move to another disk leaves a `.dragoncp-move` copy. It is
  listed as "Leftover", blocks the same move until it is deleted, and is safe to
  delete.
- Renaming a video takes its subtitles, artwork and `.nfo` along. A companion that
  cannot be renamed keeps its old name, and the step says so.
- Names are checked by `clean_name` in `services/local_files/paths.py`, not by
  `security.py`. It is stricter: no leading dot, no control characters, no spaces at
  the ends.
- The title table and the warning about Sonarr's library follow a whole title folder
  only (one folder deep). A season moved alone updates neither, and pasted at the top
  of a library it becomes a title called "Season 01".
- A step that says "Stopped by an error" may be half done. Look at the disk.
- An upload with nothing arriving for two minutes (`_STALL_SECONDS`) is dropped.
  It cannot be resumed.
- Jellyfin attaches a loose subtitle only when its name starts with the video's
  name. In that name `hi` means "hard of hearing", so Hindi must be `hin`.
- Uploads accept more video endings than the rest of the app reads
  (`MEDIA_EXTENSIONS` in `services/explore/identity.py`). A `.vob` plays in Jellyfin
  but gets no file history.
- The beta only rehearses, and nobody has yet checked the Local view, an upload, a
  picture or a real move or delete on production (DCP-R2, 2026-12-21).

## Where to start

| To change | Read |
|---|---|
| What a step may do, the warnings | `services/local_files/service.py`: `_plan_into`, `_plan_merge`, `_plan_delete`, `_title_warnings` |
| The review, the run, and the password a delete asks for | `routes/local_files.py`: `api_local_files_review`, `api_local_files_run`; `routes/remote_space.py`: `confirm_password` |
| What a step does | `services/local_files/service.py`: `_do_rename`, `_do_merge`, `_do_backup`, `_title_moved` |
| Renaming and copying on the disk | `services/local_files/disk.py`: `rename_noreplace`, `copy_to`, `move` |
| Which paths and names are allowed | `services/local_files/paths.py`: `split`, `clean_name` |
| Allowed uploads | `services/local_files/upload_rules.py`: `content_problem`, `stream_problem` |
| Taking an upload | `services/local_files/uploads.py`: `take`, `_write`; `routes/local_files.py`: `api_local_files_upload` |
| Showing a picture | `services/local_files/pictures.py`: `open` |
| Tags in the Local list | `services/local_files/service.py`: `facts` |
| The screens | `frontend/src/components/explore/local-view.tsx`, `frontend/src/components/local-files/files-pop.tsx`, `frontend/src/components/local-files/upload-pop.tsx`, `frontend/src/lib/upload-names.ts` |

## Proof

`tests/test_local_files.py`, `tests/test_local_uploads.py`,
`tests/test_local_pictures.py`, `frontend/src/lib/upload-names.test.ts`.
