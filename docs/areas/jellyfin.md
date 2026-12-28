# Jellyfin: what to know before changing it

## What it is for

Jellyfin plays the library at home, on the same machine as DragonCP. DragonCP asks
it four things: what is playing now and why a stream is converted, whether anyone
is watching a file that is about to be replaced, to scan a library when files have
arrived, and for posters. With **Record plays** on it also keeps its own record of
every play, because Jellyfin does not keep how a file was played or why. Users,
devices and metadata stay in Jellyfin.

## How it flows

- **Who is watching.** `PlaybackGuard.watching` reads Jellyfin's session list and
  answers one of four things: watched, clear, off (nobody was asked) or unknown
  (Jellyfin did not say). The caller decides what to do. The
  [sync engine](sync-engine.md) holds an upgrade; the
  [Backup Engine](backup-engine.md) leaves a watched file where it is after a
  copy, and refuses a restore, an Undo, or any repair, track edit or delete that
  puts the old file in Backups. A repair that only moves files, and a title changed
  in place, do not ask. On unknown, a sync asks three times and then goes ahead, but at
  the first look just before a copy starts one unknown is enough; the Backup Engine goes ahead at once.
  An admin can skip the wait with Go now, and confirm a restore or Undo anyway.
- **A scan.** When files land in a library, `LibraryRefresher.request` finds the
  Jellyfin library for that folder and starts a short wait. When the wait ends it
  asks once for a scan of that whole library. Asked by: a completed sync, a
  restore or Undo, an upload, Edit tracks and its Undo.
- **Plays.** The scheduler job `jellyfin_plays` and the Now playing tab share one
  read, `JellyfinService.poll`. The tab asks every 5 seconds while it is open
  (`useNowPlaying` in `frontend/src/hooks/useJellyfin.ts`). Each answer is folded into the table
  `jellyfin_play` by `PlayRecorder`.
- **Posters.** The browser cannot reach Jellyfin, so DragonCP fetches the picture
  behind a signed address.

## Rules that must hold

1. Unknown is not clear. When Jellyfin does not answer, the guard says so and
   never answers "nobody". (`test_jellyfin_not_answering_is_unknown`,
   `test_a_crash_while_asking_is_unknown_too`) Off is a separate answer: with
   Jellyfin or the switch off, nothing waits.
   (`test_jellyfin_switched_off_is_off_not_clear`)
2. A paused player counts as watching: it still has the file open.
   (`test_a_paused_player_still_counts`)
3. Only the files being replaced count. Another episode of the same season does
   not hold a sync, and one that only adds files asks nothing. When the caller
   does not know its files, anything playing inside the folder counts.
   (`test_another_episode_of_the_season_does_not_count`,
   `test_a_sync_that_replaces_nothing_asks_nobody`,
   `test_anything_playing_inside_a_folder_counts`)
4. Playing files are matched by their path below the library folder, whole names
   only, because Jellyfin runs in a container and sees other paths. A stream
   without a path is looked up once by its item. One that still cannot be placed
   does not count, so a replace can go through while it plays.
   (`GuardTests`, `test_a_session_nobody_can_place_does_not_count`)
5. A library is scanned only when exactly one Jellyfin library matches the folder:
   the same path, or the same last folder name with case and punctuation set
   aside. None or two means no scan, and the reason is written where it was
   asked. The kind of library is not used: Series and Anime are the same kind to
   Jellyfin. (`MatchingTests`)
6. A scan request replaces nothing Jellyfin has, and it is the only change
   DragonCP asks of Jellyfin. (`test_a_scan_is_one_post_that_replaces_nothing`)
7. Trouble with a scan never fails the sync, upload or edit that asked. It is one
   line, with no retry and no alert: Jellyfin's own scheduled scan finds the
   files. (`test_trouble_asking_never_touches_the_sync`,
   `test_jellyfin_being_down_asks_nothing_and_says_so`)
8. A failed, cancelled or simulated sync, or one with nothing to copy, asks for no
   scan. Test mode asks for none and says which library it would have been.
   (`AfterASyncTests`, `test_test_mode_says_what_it_would_do_and_asks_nothing`)
9. Requests close together make one scan: 10 quiet seconds, 60 at most
   (`QUIET_SECONDS`, `MAX_WAIT_SECONDS`). There is one `LibraryRefresher` for the
   whole app. (`OneScanForManyTests`)
10. Nothing is recorded unless Record plays is on, and it is off by default.
    Switching it or Jellyfin off closes open plays at their last sighting. Now
    playing and the guard work without it.
    (`test_nothing_is_recorded_while_recording_is_off`,
    `test_switching_recording_off_mid_play_closes_the_play`)
11. The poster address is the only one here that works without signing in. It is
    served only with the signature DragonCP made for that item; anything else is
    "not found". A link works today and tomorrow (UTC). Changing `SECRET_KEY` ends
    every link made before. (`test_an_image_needs_a_valid_signature_not_a_sign_in`,
    `test_a_poster_address_stops_working_after_two_days`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| DragonCP records plays itself from the session list (plan of 2026-10-24) | One place for the data, with the reasons for each conversion | Jellystat: development paused, needs its own database server. Streamystats: no documented API. Playback Reporting and Webhook plugins, and Jellyfin's activity log: no reasons |
| Ask on a timer: every 10 seconds while something plays, every 30 when idle | Simple, and survives a restart on either side | Jellyfin's live feed |
| Scan after files arrive, on by default (2026-12-22) | New files showed up only at Jellyfin's next scheduled scan | |
| Scan the whole library | Jellyfin reads only folders whose date changed | Telling it one path: every path would have to be translated into the container's |
| Wait while a file is watched, on by default (2.4.5) | Moving a file that was playing broke playback | |
| The key goes in the `Authorization: MediaBrowser` header | It is the form Jellyfin 10.11 documents, and works with legacy sign-in off | `X-Emby-Token` |
| Posters are signed, not signed in | An image tag cannot carry the sign-in token | |
| A sync waits for the viewer and never interrupts them (2026-11-13) | An upgrade seemed to break playback on a TV that had the file open. The Android TV app offers no remote control | Stopping playback, or a message on the viewer's screen: never approved |

Not built, and part of DCP-3: users, devices and activity, bringing in old plays
from Jellyfin's activity log, and editing metadata. Two warnings for that work:
Jellyfin's device list contains each device's access token, which must be removed
on the server; and the Movies library writes `.nfo` files, which a later sync may
replace.

## Traps

- An upgrade with the same file name can still be written over while someone
  watches it, if they press play after the copy has started. The last question is
  asked just before rsync. An upgrade with a new name is asked about once more,
  before the old file moves.
- Deleting for good, moving and renaming by hand in Explore do not ask who is
  watching.
- "Scan asked for" is not "scan finished". Nothing watches the scan.
- A scan waiting for its quiet seconds is kept in memory. A restart in that minute
  loses it.
- A play is one session and one item. It survives 45 unseen seconds
  (`GRACE_SECONDS`), and a gap adds at most 30 seconds of watched time
  (`MAX_STEP_SECONDS`). Paused time does not count. A play converted at any point
  counts as converted, with every reason seen. With nothing else playing, a play
  shorter than 30 seconds can be missed.
- Jellyfin leaves old conversion details on a stream it now plays directly.
  `services/jellyfin/sessions.py` drops them.
- Jellyfin's library list is kept 10 minutes. It is read again when nothing
  matches or a scan fails.
- [Seerr](seerr-and-prowlarr.md) uses this connection to count the episodes of a
  requested series. It works only while Jellyfin is switched on here.
- Not seen in real use when this was written: a sync held for a real viewer. The
  beta can show it, because a rehearsed upgrade waits too; only a simulation does
  not. The beta cannot send a scan.

## Where to start

| To change | Read |
|---|---|
| Whether a file counts as watched | `services/jellyfin/playback.py`: `PlaybackGuard.watching`, `_path_of` |
| What a watched file does to a sync | `services/sync_engine/engine.py`: `_hold_for_playback`, `hold_at_launch` |
| What it does to a restore, repair or edit | `services/backup_engine/intake.py`: `_watched_by`; `services/backup_engine/swap.py`: `_ask_playback` |
| Which library is scanned, and when | `services/jellyfin/refresh.py`: `match_library`, `request` |
| How a stream and its reasons read | `services/jellyfin/sessions.py`; words in `frontend/src/components/integrations/jellyfin-vocab.ts` |
| Recording | `services/jellyfin/recorder.py`, `services/jellyfin/service.py`: `poll`, `interval` |
| Posters | `services/jellyfin/service.py`: `poster_url`; `routes/jellyfin.py` |
| Every call to Jellyfin, and the switches | `services/connectors/adapters/jellyfin.py` |

## Proof

`tests/test_jellyfin.py`, `tests/test_jellyfin_refresh.py`,
`tests/test_playback_guard.py`, `tests/test_playback_launch.py`,
`tests/test_explore_playback.py`.
