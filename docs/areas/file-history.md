# File history: what to know before changing it

## What it is for

One row for every video file on the media server, and a line for each thing
DragonCP did to it: arrived, replaced, edited, renamed, removed, restored. It
answers "what happened to this episode, when, and who did it". It is the **Files**
half of the Media index page and the **History** tab in Explore. Which show or film
a file belongs to is in [media index](media-index.md). The old copies are in the
[Backup Engine](backup-engine.md), track edits in [media tools](media-tools.md). It
records changes; it never makes one.

## How it flows

There are three ways in.

1. **A feature changes a file** and then tells the recorder
   (`services/media_files/__init__.py`): a sync or Explore copy, Repair, track edits
   and Undo, renames, a restore from Backups, the file manager, an upload. The row
   (`media_file`) and its history line (`media_file_event`) are written together.
2. **Index files**, pressed by an admin, fills a library the first time: one walk, and
   2 MiB read from each file for a fingerprint. It adds a row only where none exists.
3. **Check files** is the same button once a library is filled. It reads no contents
   and changes nothing. It lists files moved, new, missing or changed outside
   DragonCP. **Record** saves one kind in one library.

After a sync, the recorder runs when the Backup Engine has filed the old files, so a
history line can point at the kept copy. If a sync replaced a file with edited tracks,
the Discord message becomes a warning and an alert offers "Re-apply last edit".

## Rules that must hold

1. The row's own id is the file's identity. A path changes with a rename, and a
   checksum changes with every edit. (`test_a_rename_keeps_the_row`)
2. The row and its history line are written in one transaction, through
   `MediaFileStore.record`. (`test_a_file_gets_a_row_and_a_history_line_together`)
   Exceptions that write no line: the "last synced" time, "last checked", and
   filling in a fingerprint.
3. One episode or film keeps one history. An upgrade under a new name moves the same
   row, matched by the key Backups uses (`slot_key`).
   (`test_an_upgrade_moves_the_same_row`) A move to another library does too.
   (`test_a_file_moved_to_another_library_keeps_its_row`)
4. A removed file keeps its row. If a file comes back at that path, the history goes
   on. (`test_a_removed_file_coming_back_keeps_its_history`)
5. **The disk has to show it.** A sync is given credit for a file only when the file is
   there, rsync's log names it (when there is a log), and it changed on disk after the
   run began, with 5 seconds of slack (`_START_SLACK_SECONDS`). A run without a start
   time skips that last test. (`test_a_file_named_by_rsync_but_here_before_the_run_is_left_for_the_index`)
6. A sync's removal needs the file gone, and either rsync naming the delete or Backups
   holding the copy from that run. (`test_a_missing_file_without_proof_is_not_removed`,
   `test_a_missing_file_kept_by_backups_is_removed`) For an Explore copy only Backups
   counts, because rsync never names those files.
7. A rename or a removal is refused while the old path still holds the file.
   (`test_a_rename_is_refused_while_the_old_name_still_holds_the_file`,
   `test_removed_is_refused_while_the_file_is_still_there`)
8. A synced folder that is not on disk records nothing.
   (`test_a_folder_that_is_not_on_disk_records_nothing`)
9. Recording never fails the feature that called it. The error is logged and the next
   Check files finds the difference. (no direct test)
10. In test mode no change to a file is recorded (`TestModeTests`). Index files, Check
    files, Record and the saved "What's inside" readings still work, because they only
    read the disks. (`test_index_files_and_whats_inside_still_work`,
    `test_it_works_in_test_mode_like_index_files`)
11. Record saves what the admin saw or nothing. It lists the disk again and compares
    the count and a fingerprint of the whole list (`findings_token`).
    (`test_one_file_swapped_for_another_since_the_check_records_nothing`,
    `test_a_token_names_the_whole_list`) Then it looks at each file once more and skips
    one that no longer fits its finding. (`test_a_file_not_as_the_check_saw_it_is_skipped`)
12. A library that reads as empty is an unmounted disk, not a deleted library.
    (`test_an_empty_library_is_not_filled`)
13. One index, check or record job at a time. (`test_cannot_start_twice`)
14. When a file's contents change, its saved "What's inside" reading is dropped.
    (`test_metadata_is_dropped_when_the_file_changes`)
15. Undo returns the file to the state before that edit, which may still be "edited".
    (`test_undo_returns_to_the_state_before_that_edit`)
16. A sync started by hand that replaces an edited file is listed in the message
    without a warning or a ping.
    (`test_one_started_by_hand_lists_it_and_stays_a_plain_finished`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| A table of every file, plus a timeline for each (operator, 2026-11-24) | A table alone does not know what happened. A timeline alone drifts from the disk without anyone seeing it | Either one alone |
| One history per episode or film, not per path (operator, 2026-11-24) | A rename or an upgrade must not cut the history | A new row per version, which splits it |
| The title is the file's parent (operator, 2026-11-27) | Every folder now has a title | "No link", the choice on 2026-11-24, when half the folders had none |
| A fingerprint of the size and the first and last 1 MiB | About 70 ms a file. A full checksum of the library needs about 10 hours | MD5: no faster, the disk is the limit. Checksums on the remote server: reading everything there would hammer it |
| A repair with the same name and size is fetched by hand, with Replace in Explore (operator, 2026-11-27) | The sync engine stays as it is | "Make way": moving the old file aside before rsync. Also dropping `--size-only`, which could copy large parts of the library again |
| An edit is re-applied only when an admin asks (operator, 2026-11-24) | reason not recorded | Automatic re-apply |
| No "changed outside" state (operator, 2026-11-27) | A size and time check before Undo and Re-apply is enough | |
| Findings are worked out new each time | A check takes seconds | Tables for jobs and findings |

## Traps

- Production and the beta share the media folders but not the database. Each records
  only its own syncs. The other one's files show in Check files as "new", labelled "Put
  here outside DragonCP". Index files also waits only for its own instance's syncs.
- Do not press "Mark removed" for a disk that is only partly there. A library that
  reads as empty is caught; one with some folders missing is not.
- A move is matched by disk, inode, size and time together. The disk gives a freed inode
  to a new file. By inode alone, a test read an upgrade as a rename.
- Files loose in a library folder, hidden files, and endings outside
  `MEDIA_EXTENSIONS` in `services/explore/identity.py` are not indexed.
  Subtitles never are.
- A new feature that changes a video must call the recorder after the change. Nothing
  else will notice until someone presses Check files.
- `recorder()` is `None` until start-up has registered it. Every caller must accept that.
- "Named TBA" goes by the name in the table. A file renamed outside DragonCP stays in
  the list until Check files records it.
  (`test_a_file_titled_outside_dragoncp_stays_marked_until_the_check_records_it`)
  Until a library is filled, `named_tba` answers `None`, which means "not known".
- "Deleted from the remote server" is a history line too. The file here is untouched.
  Remote space writes it straight to `MediaFileStore`, not through the recorder.
- `full_hash` is always empty, so the count built on it is always 0. The full checksum
  was planned and never built, and so was a check on a schedule. Reason not recorded.
- The history of files that were here before the first fill starts with "Found here".
- The replaced-edit warning cannot happen on the beta, which records no changes. It is
  tested, but no real case is on record.

## Where to start

| To change | Read |
|---|---|
| Rows and history lines | `models/media_file.py`: `record`, `_record`, `add_indexed`, `edits_replaced` |
| What a sync is given credit for | `services/media_files/service.py`: `transfer_finished`, `_folder_synced` |
| What a feature reports | `services/media_files/service.py`: `arrived`, `removed`, `renamed`, `edited`, `restored` |
| Index files, Check files, Record | `services/media_files/service.py`: `_fill`, `_findings`, `start_fix`, `_fix_one` |
| Fingerprints | `services/media_files/fingerprint.py`: `read_file`, `segment_uid` |
| Wording when an edit was replaced | `services/media_files/replaced_edits.py`: `describe`, `lines` |
| The lists and one file's history | `routes/media_files.py`, `models/media_file.py`: `search`, `events` |
| The screens | `frontend/src/components/media-index/needs-you.tsx`, `frontend/src/components/media-index/glance.tsx`, `frontend/src/components/media-index/pop.tsx` |

## Proof

`tests/test_media_files.py`, `tests/test_edit_replaced.py`,
`tests/test_media_index_lists.py`, and the file manager's steps in
`tests/test_local_files.py`.
