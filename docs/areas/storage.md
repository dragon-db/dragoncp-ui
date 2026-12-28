# Storage: what to know before changing it

## What it is for

It shows how full each disk is, warns before one fills up, and lets an admin
delete a finished season or film from the remote server to make room. A full
remote disk stops new media from arriving. This area never deletes on the media
server. Torrents and usenet jobs, which can hold the same bytes, are in
[downloads](downloads.md).

## How it flows

- **Readings.** The `storage_check` job runs every 15 minutes
  (`CHECK_INTERVAL_SECONDS` in `services/storage/service.py`). It reads the local
  disks (`DISK_PATH_1` to `DISK_PATH_3`, and Backups when it is on another
  filesystem) and the remote account, stores the figures for 90 days, and decides
  what to announce. Pages read the stored figures.
- **The remote figure.** The provider's disk API answers first and also gives the
  month's traffic. If it fails, `quota` is asked over the shared SSH session: one
  attempt, and none while that session is paused.
- **Remote space list.** Every season and film Sonarr or Radarr has a file for,
  each with one suggestion. It asks the two services, not SSH.
- **Review.** What was ticked is checked again, file by file, with an SSH read of
  exactly those files (150 paths a command).
- **Run.** Password, then a background run, one item at a time: check again,
  unmonitor, delete through Sonarr or Radarr, confirm it is gone, remove the
  downloads that were ticked. The run is one row in `remote_cleanup_job`.

## Rules that must hold

1. No file on the remote server is deleted unless an admin ticked it, saw the
   review and typed their password. No job on a timer starts a delete. The same goes
   for the qBittorrent and SABnzbd pages; taking a job off SABnzbd's history deletes
   no file and asks for no password.
   (`test_a_delete_that_was_not_reviewed_is_refused`,
   `test_a_body_that_is_not_what_the_page_sends_is_a_400`)
2. The media server's copy stays. A run only adds a line to that file's history.
   (no direct test)
3. Deletes go through Sonarr and Radarr by file id, never `rm`, so their records
   stay right. Only a short list of changes may be sent to them, and none is
   retried. Ticked downloads have their own way out
   ([downloads](downloads.md)). (`test_only_listed_changes_may_be_sent`)
4. Five things stop an item, whatever the admin types: a sync, download or import
   in motion for it, or a service that cannot say; a recycle bin that is on or
   cannot be read; a service that does not answer or list the title; a file with
   no id; a torrent that seeds from the library files themselves and is not known to
   be public, or a qBittorrent that does not answer.
   (`test_something_in_motion_stops_that_item`,
   `test_a_sync_running_here_stops_the_item`,
   `test_a_recycle_bin_stops_every_delete`,
   `test_a_season_file_without_an_id_stops_the_item`,
   `test_a_private_torrent_on_the_library_files_stops_the_season`,
   `test_a_season_is_not_deleted_while_qbittorrent_is_silent`)
5. Everything else is advice: still airing, not all here, a folder here that could be
   another title of the same name, a public torrent seeding from the library files
   themselves, a title ready in Sonarr for
   a file still named "TBA". The admin overrides it by typing the title. This includes deleting the only copy of
   something never synced. When Sonarr now knows a TBA title, the review offers the
   rename first and never does it by itself.
   (`test_an_item_that_is_not_clear_needs_its_title_typed`,
   `test_a_public_torrent_on_the_library_files_is_named_and_needs_the_title`,
   `test_a_title_whose_folder_here_is_in_doubt_is_not_called_synced`,
   `test_a_title_waiting_in_sonarr_holds_the_season`)
6. What the admin confirmed is what goes. New files or a new warning since the
   review refuse the run; if they appear while the run waits, that item is
   skipped. (`test_a_title_typed_for_one_warning_does_not_confirm_a_new_one`,
   `test_a_file_that_appears_while_the_run_waits_skips_the_item`)
7. Unmonitor first, then delete, or Sonarr would download it again. If
   unmonitoring fails nothing is deleted. If the delete fails, the item stays
   unmonitored and the message says so. The series and its other seasons stay
   monitored. (`test_a_refused_delete_says_the_season_is_left_unmonitored`,
   `test_unmonitoring_a_season_leaves_the_series_and_other_seasons_alone`)
8. "Deleted" is said only when the service or the disk confirms it. If neither can
   be read, the item failed. A size nobody could read is never shown as "freed
   0". (`test_a_delete_nobody_could_confirm_is_not_reported_as_deleted`,
   `test_a_delete_whose_size_could_not_be_read_does_not_say_freed_nothing`)
9. One cleanup at a time, shared with Leftover downloads. A run cut short by a
   restart is closed and never carried on.
   (`test_a_run_cut_short_by_a_restart_is_closed_and_not_resumed`)
10. Opening a page causes no SSH login. A review, a run, a check by hand and "read
    what is still seeding" do use SSH. (`test_overview_reads_only_stored_figures`)
11. A crossing is announced once, and a restart sends nothing again. A disk leaves
    a band 2 points under its line, so it does not flap.
    (`test_crossing_a_line_is_announced_once`,
    `test_a_restart_sends_nothing_again`,
    `test_a_disk_leaves_two_points_under_its_line`)
12. A storage alert that is sent pings: warning, critical, unreadable and traffic.
    With nobody chosen it pings everyone saved, which can be nobody. The Discord page cannot turn the ping off, but it can
    switch the whole message off. So can `STORAGE_ALERTS_ENABLED` and
    `STORAGE_MUTED_DISKS`; those disks are still read and shown. "Disk API down" and
    "recovered" do not ping. (`CompulsoryPingTests`,
    `test_a_muted_disk_is_read_but_never_announced`)
13. In test mode a run checks the plan and changes nothing. The delete and its
    confirmation are not rehearsed. Readings and alerts
    are real, and marked as sent by the test instance.
    (`test_test_mode_checks_everything_and_changes_nothing`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| No automatic deletes, strictly (operator, 2026-12-06) | A remote delete cannot be undone, so the care goes in before it | Rules that clean up by age or fullness |
| Recycle bins stay off in Sonarr and Radarr (operator, 2026-12-06) | A bin on the same full disk frees nothing, and old versions are already kept in Backups here | |
| The password again before a delete (operator, 2026-12-06) | The app is built as if a stranger can reach it | |
| Unmonitor only the season that goes (operator, 2026-12-06) | New seasons should still arrive | Unmonitoring the show; removing the title from Sonarr or Radarr |
| Checks are advice, and typing the title overrides them (operator, 2026-12-08) | The admin knows more than the checks | Locks |
| A season with no finale mark counts as over 30 days after its last episode (`ENDED_AFTER`; operator, 2026-12-08) | Many shows never get the mark | |
| A season that still seeds may be deleted, showing that it frees nothing yet (operator, 2026-12-08) | The space comes back when the torrent goes | Refusing it |
| Whole seasons and films only (plan, 2026-12-06) | Syncs still mirrored a season folder then, so a half-emptied season was a risk. That reason ended with 2.4.2 | Single episodes; titles neither service manages |
| Disk API first, SSH second (2026-12-06) | A check every 15 minutes over SSH could mean 96 logins a day | SSH first. `df`: it shows the whole shared disk, not the account. Sonarr's and Radarr's own disk figures: they fail when the disk is full |
| Warn at 90% (`STORAGE_WARNING_PERCENT`), critical at 95% (`STORAGE_CRITICAL_PERCENT`), traffic at 90% (operator, 2026-12-06) | One pair of lines for the bar and the alerts | Separate settings for each |
| Remind at 09:00 and 18:00 while a disk is over its line (`STORAGE_REMINDER_TIMES`; operator, 2026-12-08) | One message is easy to miss | |

## Traps

- A remote read that ended early is "could not read": a file missing from half a list
  is not a file that is gone. (`test_a_remote_read_cut_short_is_not_a_read`)
- The list takes "named TBA" from the stored file records; the review reads the names
  again from Sonarr and the disk. Keep it so: the review guards a delete.
- Hard links: a library file and the torrent seeding it are one set of bytes with
  two names. Deleting one frees nothing until the other goes. The link count says
  which case it is.
- A torrent that seeds straight from a library folder has one name only, and the
  downloads measurement leaves library folders out. So the review and the run ask
  qBittorrent for it (`seeding_in_place`). Paths are compared as text: a torrent that
  reaches the library through a link is not seen, nor is any while qBittorrent is not
  connected.
- `quota` marks an account over its limit with a `*` after the number. That star
  crashed the provider's disk API exactly when the disk was full. `parse_quota`
  handles it.
- The disk API on the remote server is patched for that star. Do not run the
  provider's script with Install (it fetches the unpatched file and may change the
  token) or Restart (it weakens the restart setting).
- Files are read before episodes, so an import in between shows up as a file that
  matches nothing. Do not swap the order (`test_the_files_are_read_before_the_episodes`).
- A wrong password answers 403, not 401: the browser signs the admin out on a 401.
  It counts towards the sign-in lockout.
- Alerts do not pause anything. A sync can still start on a full disk.
- If alerts were off when a disk crossed its line, switching them on says nothing
  until the next reminder time.
- `STORAGE_ALERTS_ENABLED` also silences alerts about the download clients.
- A muted remote disk still sends "Disk API down".

## Where to start

| To change | Read |
|---|---|
| When a disk is announced, reminders | `services/storage/service.py`: `check`, `band_for`, `due_slot` |
| How a disk is read | `services/storage/readers.py`: `parse_quota`, `read_quota_over_ssh`, `without_addresses` |
| Readings and what was already announced | `models/storage.py` |
| What counts as busy, airing, not here or clear | `services/remote_space/checks.py`: `verdict`, `airing`, `files_matched` |
| The list, review and run | `services/remote_space/service.py`: `overview`, `review`, `start`, `_run_item`, `_confirm_gone` |
| Who still holds the bytes | `services/remote_space/links.py` |
| What may be sent to Sonarr and Radarr | `services/connectors/adapters/_arr.py` |
| The password check, shared by every delete | `routes/remote_space.py`: `confirm_password` |

## Proof

`tests/test_storage.py`, `tests/test_remote_space.py`. Season and film deletes have run on
production (2026-12-15). A delete that also removes a download has only been rehearsed.
