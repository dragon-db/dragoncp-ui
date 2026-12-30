# Media tools: what to know before changing it

## What it is for

It reads what is inside a video file on either server (tracks, languages, names,
HDR), and edits files on the media server: tidy track names, clear the embedded
title, remove subtitle tracks. An edit can be undone, and made again when an
upgrade replaces the file. It never re-encodes, never edits a file on the remote
server and never runs by itself. Keeping the original is the job of the
[Backup Engine](backup-engine.md).

## How it flows

- **Read.** `MediaToolsService.probe` picks a tool (mkvmerge for Matroska, else
  ffprobe, then MediaInfo) and returns one shape whichever answered. On the remote
  server it uses the SSH session Explore uses. A local reading of a known file is
  kept until the file changes.
- **Preview.** `TrackEditService.preview` reads each file and says what would
  change. It writes nothing.
- **Apply.** One background job at a time, for one title. It holds the title's
  folder in the [queue](queue.md), so a sync for it waits, and works through the
  files:
  - names or title only: `mkvpropedit` changes the file in place, then reads it
    back;
  - a track removed, or a file with more than one hard link: `mkvmerge` writes a new
    file, it is checked, and the Backup Engine swaps it in and keeps the original.
- **Record.** One row per file in `media_edit`, one per job in `media_edit_job` with
  the choices made. Jellyfin is asked to scan once per job.
- **Undo.** Names are written back; a rewritten file is swapped with its original
  from Backups.
- **After an upgrade.** A sync that replaces an edited file says so in its Discord
  message and opens an alert. **Re-apply last edit** opens Edit tracks on the new
  file with the choices of the edit that file had, however old. A file that never
  had one is offered none.

`services/edited_ledger.py` tells everything that compares sizes how big an edited
file was before its first edit.

## Rules that must hold

1. The remote server is only read. Only the readers are looked for there.
   (no direct test)
2. Opening a page never logs in to the remote server. A check by hand or reading
   one remote file may. (`test_the_page_asking_never_logs_in`)
3. A value a tool does not report is empty, not zero and not a guess.
   (`test_mediainfo_answer_and_what_it_does_not_count`)
4. Paths stay inside the library folder, and links are refused, on both servers.
   (`test_not_mkv_and_outside_the_library_are_blocked`,
   `test_probe_never_leaves_the_library_folder`)
5. Only Matroska files can be edited, and only subtitle tracks can be removed.
   Fonts, chapters and attachments stay: a kept subtitle may need the font.
   (`test_not_mkv_and_outside_the_library_are_blocked`; the fonts: no direct test)
6. What was previewed is what is edited. A file changed since the preview refuses
   the job; one that changes while the job runs is skipped.
   (`test_a_changed_file_is_refused`)
7. A file with more than one hard link is never edited in place, because the other
   name would change too. It is rewritten. (`test_a_removal_or_a_shared_file_means_a_rewrite`)
8. A rewrite takes the original's place only after the new file has the expected
   tracks and languages, the names that were changed, and a length within 1.5 seconds
   (`DURATION_TOLERANCE`; not compared when the tool reports none). The original is kept in Backups; without Backups there is
   no rewrite. (`test_remove_subtitles_keeps_the_original_and_undo_puts_it_back`)
9. An edit and a copy never work on one title together. A title being copied is
   refused, and a job that cannot start gives the folder back.
   (`test_a_title_being_synced_is_refused`,
   `test_a_job_that_cannot_start_gives_the_folder_back`)
10. Undo touches only a file that is exactly as the edit left it, by size and time.
    It follows a rename inside the same library, and holds every title folder its
    files are in now. It stays available until every file is back.
    (`test_undo_follows_the_renamed_file`,
    `test_undo_holds_every_folder_its_files_are_in_now`,
    `test_undo_stays_open_until_every_file_is_back`)
11. Everything that compares a local size with the remote one asks the ledger, so an
    edited file does not read as out of sync. A file changed since its edit counts
    as itself again. (`test_an_edited_file_is_measured_at_its_size_before_the_edit`,
    `test_a_file_changed_since_the_edit_is_no_longer_the_edited_one`)
12. An upgrade wins over an edit, and the admin is told: a warning when the sync
    started by itself, a line in the normal message when a person started it. Nothing
    is applied again without a press of Apply.
    (`test_an_automatic_sync_that_replaced_an_edit_is_a_warning`,
    `test_one_started_by_hand_lists_it_and_stays_a_plain_finished`)
13. In test mode an edit or undo makes the checks and changes no file.
    (`test_test_mode_rehearses`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| Never edit on the remote server (operator, 2026-11-14) | reason not recorded | |
| Renaming tracks keeps no copy in Backups (operator, 2026-12-23) | The edit record holds the names before and after | A kept copy for each rename |
| An edited file is protected by rsync's `--update`: it is newer than the remote one, so a sync skips it | Tested with the webhook sync's options, 2026-10-24 | Setting the file's time back after an edit: the next sync would overwrite it |
| The upgrade warning is part of the "Sync finished" message (2.4.5) | One message, not two | A message of its own |
| Re-apply fills in the choices and stops (2.4.5) | The new file has other tracks; a person should see the result first | Applying it again automatically; carrying names typed for one track |
| Release-group words are suggested and ticked, then remembered | Quicker than writing patterns | A list kept by hand |
| Embedded title: "clean" by default, was "clear" (2.4.3) | A correct title is worth keeping; some players show it | |
| Call the installed programs directly | Same as rsync, no extra packages | Python wrapper libraries |
| Never re-encode, never turn MP4 into MKV | Out of scope since the first plan | |

Proposed and not built: reading every new file after a sync, checks per library
(original language present, unwanted subtitles), setting language and default flags,
automatic fixes, fixing subtitle timing. They wait for the operator's answers in
DCP-2.

## Traps

- Undo of a rewrite needs the original in Backups. Auto-delete can remove it, and
  Undo then fails and says so. See the settings in
  [Backup Engine](backup-engine.md).
- Undo of a rewrite frees no space: the edited file goes to Backups in exchange.
- Nobody asks Jellyfin before a names-only edit. The check for someone watching is
  in the Backup Engine, so it covers rewrites only.
- A names edit that fails its read-back is reported as failed. The job and the
  Backup Engine record it, but there is no row to undo from, even if part of it was
  written.
- A cache of season sizes must include the ledger's `generation`: an edit in place
  leaves the folder's time unchanged.
- Edits stack. Undoing names writes the file again, so `_carry_stamp` moves the
  earlier edit's record to the new time.
- Look an edit up by the file's row in the file history (`media_edit.media_file_id`).
  The path in the record is the one the file had that day.
- The list of a title's edits holds the last 5. Never take a file's edit from it:
  `last_edit_of` finds that one.
- The file history finds a renamed or replaced edit. Test mode writes no history, so
  neither the alert nor following a rename can be seen on the beta.
- A same-name upgrade with an older time than the edit is skipped by `--update`. The
  safety check reports it as "edited here, kept". Explore's Replace and "Get a fresh
  copy" run without `--update`, so they do write over an edited file, on purpose; the
  edited copy goes to Backups.
- mkvmerge shows Dolby Vision with an HDR10 base as HDR10, and cannot see Atmos in
  DD+. MediaInfo gives no fonts and no hearing-impaired flag.
- A tool installed as a snap can read only inside a home folder, and production's
  `PATH` has no snap folder, so `services/media_tools/catalog.py` looks there itself.
- The work folder `.track-edits` in Backups is shared by both instances. Only a
  start outside test mode empties it; Backups > Review never offers it.

## Where to start

| To change | Read |
|---|---|
| Which tools, and how they are asked | `services/media_tools/catalog.py`, `services/media_tools/readers.py` |
| Checks and reading one file | `services/media_tools/service.py`: `check`, `probe`, `probe_kept` |
| How a name is cleaned or rebuilt, suggested words | `services/media_tools/track_names.py`: `clean`, `rewrite`, `release_title`, `suggest_words` |
| Preview, job, rewrite | `services/media_tools/track_edits.py`: `_plan_file`, `_edit_one`, `_rewrite`, `_verify_rewrite` |
| Undo, following a rename, restart | `services/media_tools/track_edits.py`: `_undo_one`, `path_now`, `ledger_rows`, `recover_interrupted_jobs` |
| Sizes before an edit | `services/edited_ledger.py`: `as_arrived`, `edited_among` |
| The upgrade warning | `services/media_files/replaced_edits.py`, `services/alert_service.py`: `edit_replaced` |
| Filling in the old choices | `services/media_tools/track_edits.py`: `last_edit_of`; `frontend/src/components/explore/track-edit-dialog.tsx` |

## Proof

`tests/test_media_tools.py`, `tests/test_track_edits.py`,
`tests/test_edited_ledger.py`, `tests/test_edit_replaced.py`. The edit tests make
real MKV files and are skipped where MKVToolNix is not installed. The upgrade alert
and Re-apply are tested and have not been seen in real use (DCP-67).
