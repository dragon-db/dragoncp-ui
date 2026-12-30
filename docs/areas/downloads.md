# Downloads: what to know before changing it

## What it is for

It shows what qBittorrent and SABnzbd hold on the remote server, says which
downloads nothing uses any more, and lets an admin remove those. It also gives the
two clients a page each, with a few buttons. The library copies on the remote
server, disk warnings and the review for a season are in [storage](storage.md).

## How it flows

- **Look.** The `downloads_check` job runs every 15 minutes. It asks both clients
  how they are and, every 6 hours (`MEASURE_EVERY` in
  `services/downloads/service.py`), takes a measurement: one SSH command that
  runs a low-priority `find` per folder and lists every file in the library and
  download folders, with its link count and file id. A listing that was cut off is
  thrown away. One that could not read every folder is kept and says so.
- **Judge.** `entries.build` joins that list with what the clients say. Each
  torrent, usenet job and unlisted folder gets one verdict: private, unchecked,
  unread, busy, library, stuck or leftover. Only stuck and leftover can be ticked.
- **Remove.** Review, password, background run. Each item is judged again
  first, from client and queue answers at most 15 seconds old (`RUN_READ_SECONDS`).
  Then `Downloads._remove` asks qBittorrent live, and the result is confirmed.
- **With a season.** The Remote space review lists the downloads that hold its
  files, one tick box each, unticked. The ticked ones go after the season is gone.
- **The clients' own pages.** `QbittorrentPage` and `SabnzbdPage` read the clients
  live. Deleting a torrent there ends in the same `Downloads._remove`.

## Rules that must hold

1. **A private-tracker torrent is never removed,** and one DragonCP cannot judge
   counts as private. This is the rule that matters most here. There is no override,
   and no ratio or seeding time that unlocks a torrent. How it is decided, the tests
   and the limits are below.
2. Nothing is removed on a timer. Leftovers, a torrent and orphaned folders ask
   for the password. Taking one job off SABnzbd's history does not: it never
   touches files. (`test_nothing_is_removed_without_the_right_password`,
   `test_taking_a_job_off_the_history_never_asks_for_its_files`)
3. Files stay while another torrent seeds them. The torrent leaves qBittorrent and
   the last one on those files takes them. If nothing says which files are its
   own, they stay. (`test_files_stay_until_the_last_torrent_seeding_them_is_removed`,
   `test_files_stay_when_nothing_says_which_are_its_own`)
4. A silent client or service never makes something removable. A measurement taken
   while a connected client is silent is thrown away and the last one kept. While
   Sonarr or Radarr does not answer, client downloads count as busy.
   (`test_a_client_that_did_not_answer_keeps_the_last_measurement`,
   `test_an_unread_torrent_is_not_deleted_while_radarr_is_silent`)
   The same goes for a folder the measurement could not read: the page names it, and
   nothing is offered until a measurement reads everything.
   (`test_a_folder_that_could_not_be_read_offers_nothing_for_removal`)
5. A download the remote server's own library folders still use is not a leftover: it
   goes with its season. The
   exception is the qBittorrent page, which can delete such a torrent; the library's
   own name keeps the bytes. Files inside a library folder never go with a torrent.
   (`test_a_download_the_library_uses_is_not_a_leftover`,
   `test_files_inside_the_library_folder_are_not_deleted`,
   `test_a_stuck_torrent_inside_the_library_never_takes_its_files_with_it`)
6. On Leftover downloads, anything finished or changed in the last 24 hours is left
   alone. The qBittorrent page follows this too, except for a torrent it could not
   read or one that shares files with a private torrent.
   (`test_anything_still_in_motion_is_left_alone`,
   `test_a_torrent_that_changed_today_is_left_alone_in_the_review`)
7. `rm` over SSH exists only in `services/downloads/remove.py`, for what no client
   can delete: finished usenet jobs, folders no client lists, and what a failed job
   leaves behind. It takes one exact path, strictly inside a measured download
   folder, never a library folder or one around it, never a link.
   (`RemoveGuardTests`, `test_a_folder_a_client_started_using_is_not_deleted`)
8. A download that changed since the review is refused, and one cleanup runs at a
   time together with Remote space. A delete on the qBittorrent page holds the same
   lock, so the two never overlap.
   (`test_a_download_that_changed_since_the_review_is_refused`,
   `test_one_run_at_a_time_with_remote_space`,
   `test_a_cleanup_cannot_start_while_a_torrent_is_being_deleted`)
9. A season's download goes only after the season's files are gone, and only if
   nothing outside that cleanup uses it.
   (`test_a_holder_goes_only_after_its_library_files_are_gone`,
   `test_a_download_another_season_uses_is_kept`)
10. "Removed" needs proof. A client that said yes while the files are still there is
    a failure. Where files are kept, and on the qBittorrent page always, only the
    torrent list is asked. If it does not answer, the result and the record say "not
    confirmed". (`test_a_removal_that_left_its_files_is_not_called_done`,
    `test_a_removal_that_kept_the_files_is_not_done_until_qbittorrent_says_so`)
11. A refused qBittorrent sign-in is not repeated for 6 hours, or until the details
    change or Test is pressed: qBittorrent bans the address.
    (`test_a_refused_sign_in_is_not_tried_again`)
12. Tracker addresses carry the account's passkey. Only the host name may leave the
    server. (`test_the_list_says_private_or_public_and_never_an_address`)
13. Test mode checks the plan and changes nothing. It stops before `_remove`, so the
    last-moment checks and the confirmation are not rehearsed.
    (`test_test_mode_checks_everything_and_changes_nothing`)

### Rule 1: how a torrent is judged private

The answer comes from these, in this order:

1. The flag on qBittorrent's own row (`private_flag`). Only a real true or false
   counts.
2. No flag: qBittorrent's properties for that torrent, then its tracker list
   (`private_from_trackers`). It reads the list's own rows for DHT, PeX and LSD.
   None there, or one whose state cannot be read: not known. Otherwise one in use
   means public, and all off, each with a note, means private. The rest: not known.
3. Prowlarr's list (`services/downloads/trackers.py`). A tracker listed there as
   private or semi-private locks the torrent even when qBittorrent says public.
   Prowlarr can only lock, never unlock.
4. It shares files with a torrent that is private or not known: locked too, on
   Leftover downloads.

**When it cannot tell,** the torrent counts as private. It cannot be ticked, and a
season review keeps it.

**At the moment of removal** `Downloads._remove`, the one caller of the adapter's
`remove`, reads the live list and asks qBittorrent again. Only an answer of
exactly "not private" goes on; a remembered answer is not used. Then every tracker
of the torrent is checked against Prowlarr's list. When there is such a list, the
tracker request failed and no tracker is known from before, it is kept.

The list on the page uses remembered answers and one tracker per torrent. Only the
removal looks at all of them.

**Tests.** The list: `test_a_private_torrent_is_never_pickable_whatever_else_is_true`,
`test_a_tracker_type_not_known_is_treated_as_private`,
`test_a_tracker_row_that_cannot_be_read_never_means_public`,
`test_a_public_torrent_on_a_private_torrents_files_is_kept`. The last moment:
`test_a_torrent_found_private_at_the_last_moment_is_kept`,
`test_an_answer_kept_from_before_is_not_used_to_delete_by`,
`test_prowlarr_is_asked_about_every_tracker_at_the_last_moment`,
`test_a_torrent_with_no_tracker_to_check_is_not_deleted`. The page:
`test_a_private_torrent_is_never_deleted`,
`test_a_torrent_of_unknown_tracker_type_is_never_deleted`. Prowlarr:
`test_prowlarr_never_unlocks`.

**Limits of the rule.**

- Without Prowlarr's list, qBittorrent's word is the only one.
- If the tracker list cannot be read but the row names one tracker, only that one
  is checked against Prowlarr. (no direct test)
- On the qBittorrent page a public torrent that shares files with a private one
  can be taken off. The files stay, so the private one keeps seeding.
- Stop, start, force start and reannounce work on private torrents. They remove
  nothing, but a stopped torrent does not seed, so the page asks first.
- A private torrent seeding straight from a library folder stops the delete of that
  season. How it is found, and what it cannot see, is in [storage](storage.md).

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| Private torrents are never deleted (operator, 2026-12-06; kept 2026-12-21) | Each tracker has its own seeding rules, which DragonCP does not know; keep seeding as long as possible | Allowing it after some days or a ratio. An opt-in delete |
| Prowlarr as a second check that can only lock (operator, 2026-12-21) | If qBittorrent is wrong about a tracker, a second source catches it | The `qui` app: its private flag comes from qBittorrent too, and its own rules can delete on a timer |
| Talk to both clients directly (operator, 2026-12-06) | Only they know what is seeding or unpacking | |
| One tick box per download in a season review, unticked (2.4.4) | Removing a download stops its seeding, so it is a choice each time | One switch for all |
| One `find` for everything, every 6 hours | Goes easy on the remote server, and one picture cannot disagree with itself | A read per download |
| Pausing and reordering SABnzbd's queue stay in SABnzbd | reason not recorded | |

**Open:** should the qBittorrent page be able to delete a private torrent? The
operator has not answered (DCP-44). Until they do, no.

## Traps

- Neither client tells us anything by itself. `downloads_changed` comes only after the
  15-minute check or a removal. For something faster, mind that SABnzbd is on the remote
  server.
- Cross-seeds are normal: many public torrents seed the files of a private one. An early version gave the files to one of each pair, so removing the
  public twin would have deleted the private torrent's files.
- Two kinds of cross-seed: the same path (`_sharers`), and hard links with names of
  their own (`_linked`). The first keeps the files; the second may go, and the
  space comes back with the last one.
- To tell somebody about a removal, do it after `_confirm_gone`, never in `_remove`:
  that runs before the proof. A cleanup already sends one message for the whole run
  (`storage.cleanup`); a delete on the qBittorrent page sends none.
- An indexer deleted in Prowlarr loses its lock at the next good read. A silent or
  empty Prowlarr keeps the last list.
- SABnzbd cannot delete a finished job's files, which is why the SSH delete exists.
- Only the last 5,000 SABnzbd history rows are read (`HISTORY_MAX`). Folders of older
  jobs look like folders no client lists.
- A download folder that is, holds or sits in a library folder, or is less than 3
  levels deep, is not measured. Its downloads read as not judged.
- `missingFiles` in qBittorrent means stuck, not an error alert. Its own page offers
  no file delete for it; Leftover downloads still asks for any files that remain.
- Deleting an orphaned SABnzbd job (`delete_orphans`) does not go through `_remove`:
  it checks only that SABnzbd still lists the job as orphaned.

## Where to start

| To change | Read |
|---|---|
| Whether a torrent is private | `services/connectors/adapters/qbittorrent.py`: `private_flag`, `private_from_trackers`, `is_private`; `services/downloads/trackers.py`: `match`, `locks` |
| The verdicts | `services/downloads/entries.py`: `build`, `_judge` |
| Review, run and the last checks | `services/downloads/service.py`: `review`, `start`, `_remove`, `_prowlarr_locks`, `_others_seeding`, `_confirm_gone` |
| Downloads of a season | `services/downloads/service.py`: `holders`, `seeding_in_place`; `services/remote_space/service.py`: `_settle_holders` |
| The measurement | `services/downloads/measure.py`: `plan_roots`, `parse`, `unread_roots` |
| The SSH delete | `services/downloads/remove.py`: `check_target`, `delete_command` |
| The clients' pages | `services/downloads/qbittorrent_page.py`, `services/downloads/sabnzbd_page.py` |

## Proof

`tests/test_downloads.py`, `tests/test_download_trackers.py`,
`tests/test_qbittorrent_page.py`, `tests/test_sabnzbd_page.py`, `HolderTests` in
`tests/test_remote_space.py`. Reading was checked against the real clients. As of
2026-12-21 no real removal, stop or start had been made; everything that changes
something has only been rehearsed.
