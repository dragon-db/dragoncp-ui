# Jellyfin

DragonCP shows what Jellyfin is playing right now — who, what, on which
device, how far in — and, for every stream Jellyfin converts instead of
sending the file as it is, the reasons in plain words with what usually avoids
them. With **Record plays** on it also keeps a record of every play, which
Jellyfin itself does not: Jellyfin's activity log says who started what, but
not whether it was converted, why, or how long anyone watched.

From 2.4.5 it also tells Jellyfin when files have arrived: after a sync, an
upload or a track edit, Jellyfin is asked to scan that one library, so new
files show up within a minute instead of at its next scheduled scan.

Last updated: 2026-12-22
Primary files: `services/connectors/adapters/jellyfin.py`, `services/jellyfin/`,
`routes/jellyfin.py`, `frontend/src/components/integrations/now-playing-panel.tsx`,
`frontend/src/components/integrations/plays-panel.tsx`

## Where it lives

| Concern | File |
| --- | --- |
| Address, API key, the Record plays switch, the calls to Jellyfin | `services/connectors/adapters/jellyfin.py` |
| One Jellyfin session as a stream: who, what, how it is played, why | `services/jellyfin/sessions.py` |
| One row per play, opened, updated and closed | `services/jellyfin/recorder.py` |
| Asking Jellyfin, the scheduler job, poster addresses | `services/jellyfin/service.py` |
| Pairing folders with Jellyfin libraries, one scan for many requests | `services/jellyfin/refresh.py` |
| Endpoints | `routes/jellyfin.py` |
| The table | `models/database.py` (`_create_jellyfin_tables`), table `jellyfin_play` |
| Now playing and Plays tabs | `frontend/src/components/integrations/now-playing-panel.tsx`, `plays-panel.tsx` |
| The words for play methods and reasons | `frontend/src/components/integrations/jellyfin-vocab.ts` |
| Data | `frontend/src/hooks/useJellyfin.ts`, `frontend/src/lib/jellyfin-types.ts` |

## How it works

### 1. Connecting

**Integrations → Jellyfin → Connection** takes Jellyfin's address and an API
key (Jellyfin: Dashboard → API Keys). Test connection asks Jellyfin for its
name and version. DragonCP sends the key in the `Authorization: MediaBrowser
Token="…"` header, the form Jellyfin 10.11 documents, so it keeps working if
Jellyfin's "legacy authorization" setting is turned off. Every call goes to
Jellyfin on the media server; nothing here reaches the remote server.

### 2. Now playing

The **Now playing** tab asks Jellyfin's session list every 5 seconds while it
is on screen. Each stream shows:

- the title (series, episode code and episode title, or film and year) with
  its poster;
- who, the device, the app and its version, and **At home** or **Away**
  (home network and tailnet addresses count as home);
- a progress bar with position and length, dimmed while paused;
- how it is played: **Direct** (the file as it is), **Repackaged** (Jellyfin's
  direct stream: a new container, same picture), **Sound converted** (only the
  audio is converted) or **Converting** (the picture is converted — the
  expensive kind). Converted streams come first and are tinted;
- for a converted stream, **each reason** Jellyfin gives, with what it means
  and what usually avoids it — "Subtitles. The app cannot draw these subtitles
  (styled ASS, or picture-based PGS), so Jellyfin burns them into the picture.
  A plain-text subtitle track, or an app that draws styled subtitles itself.";
- three quiet lines: the file's tracks (container, video, the audio that is
  playing), the subtitles that are on, and what Jellyfin sends instead
  (codec, size, bitrate, on the GPU or the CPU).

### 3. Recording plays

With **Record plays** on, the scheduler job `jellyfin_plays` asks Jellyfin
every 10 seconds while something plays and every 30 seconds when nothing does.
Every answer — the job's, and the Now playing tab's while it is open — is
folded into the record:

- A play is one (session, item). The next episode is a new play.
- A play stays open until it has been missing for 45 seconds, so a stream that
  drops out of one answer (Jellyfin does this for a moment when a track is
  switched) is not split in two. It is closed at its last sighting.
- Watched time adds the time since the last sighting when the stream was
  playing then, at most 30 seconds per gap. Paused time is not counted, nor is
  time DragonCP was not looking.
- The play method kept is the heaviest seen: a play that was converted at any
  point counts as converted. Every reason seen during the play is kept.
- A stream seen again after more than 45 seconds unseen is a new play, and
  the old one is closed at its last sighting, even when no answer in between
  was late enough to close it (answers at +40 and +50 s, say).
- After a restart, a play still going carries on in the same row if it was
  last seen less than 45 seconds before; one that ended while DragonCP was
  down is closed at its last sighting by the first answer.
- Switching **Record plays** off, or Jellyfin off, closes every open play at
  its last sighting, so none is left reading "Playing". The Plays tab and the
  Now playing tab both do this when they find recording off.

While Jellyfin is not answering, the job asks after 60 seconds, then 120, then
every 5 minutes, and three failures in a row open the scheduler's alert. With
Record plays off, the job does not run, and Now playing still works.

### 4. Plays

The **Plays** tab lists the record, newest first: poster, title, who, device,
app, when, how long was watched (and "to the end" past 90%), **Playing** while
it is still open, how it was played, and a chip per reason (hover for what it
means). Filters: **All / Converted / Not converted**, a person, and a search
over title, device and app. It reads DragonCP's own table, so it works with
Jellyfin off or down.

### 5. Scanning a library when files arrive (2.4.5)

**Integrations → Jellyfin → Connection → Syncs → Scan the library when files
arrive**, on unless switched off. When DragonCP has put files into Movies, Series or
Anime, it asks Jellyfin to scan that one library: what **Scan library** does in
Jellyfin's own dashboard (`POST /Items/<library id>/Refresh`, recursive). It
looks for new and changed files and fills in what is missing; nothing Jellyfin
already has is replaced. This is the only request DragonCP makes of Jellyfin
that is not a read.

What asks:

| What happened | Where it says so |
| --- | --- |
| A sync completed (webhook, auto-scanner, manual, Explore, retry) | Lines on the sync's **Finish** stage |
| A restore or an Undo put a file into a library | A record on the Backup Engine run's **Finish** stage |
| A file was uploaded in Explore (Local): video, subtitle, picture, any kind | The upload's result line |
| **Edit tracks** changed a video file, or **Undo** put one back | The end of the edit's summary |

What never asks: a sync that failed or was cancelled, a sync that had nothing
to copy, a simulation, and anything in test mode. In test mode each of the
three says what it would ask ("Test mode: Jellyfin would be asked to scan
"Shows"."), which is how the pairing is checked on the beta.

**Which library.** Jellyfin here runs in a container and sees the library
folders under other paths than DragonCP writes to (`/data/tvshows` for a folder
DragonCP calls `…/tv_shows`). So a Jellyfin library is paired with a DragonCP
library folder (`match_library`) when one of its folders:

1. is the same path, or
2. has the same last name once case and punctuation are set aside
   (`tv_shows` = `tvshows`).

Exactly one match is used. None, or two, is not guessed at: no scan is asked
for, and the line says why ("no Jellyfin library has a folder named like …").
The kind of library is never used to guess, because Series and Anime are both
"tvshows" to Jellyfin. `GET /api/jellyfin/library-scan` lists each folder with
the library it is paired with. Jellyfin's library list is kept for ten minutes
and read again when a folder finds no match or a scan is refused.

**One scan for many requests.** A request is held for 10 seconds
(`QUIET_SECONDS`); another request for the same library in that time starts
the 10 seconds again, and the scan goes out at most 60 seconds after the first
(`MAX_WAIT_SECONDS`). A season arriving as six syncs, or ten subtitles uploaded
one after another, asks once. A sync and an upload into one library share the
same wait: there is one `LibraryRefresher` in the app.

**Never in the way.** Asking only reads Jellyfin's library list and sets a
timer; the request to Jellyfin is sent from the timer, once, with no retry. A
Jellyfin that is down, a rejected key or a library that is gone becomes a
warning line where the request came from ("Jellyfin did not start scanning
"Shows": …") and nothing else: no alert, no failed sync, no failed upload.
Jellyfin's own scheduled scan still finds the files.

### 6. Not replacing a file someone is watching (2.4.5)

**Integrations → Jellyfin → Connection → Syncs → Wait while a file is being
watched**, on unless switched off. An upgrade moves the old version of an
episode out of the library. When a TV was playing that old file, playback
broke, and Jellyfin logged an error for every progress report that named an
item it no longer had. So a sync asks Jellyfin what is playing before it
replaces a file, and waits while one of those files is being watched.

`PlaybackGuard` (`services/jellyfin/playback.py`) asks one thing: Jellyfin's
session list, the same read **Now playing** uses. It needs neither Record
plays nor a page open.

- **Which files.** Only the files the sync takes away or writes over: the old
  versions its plan moves to Backups, and each arriving video whose name is
  already here. A sync that only adds files asks nothing. Someone watching
  another episode of the same season does not hold it, and neither does
  someone watching a file whose tracks were edited here when the copy keeps
  that file.
- **Matching.** Jellyfin names a file by its container's path, so a file is
  "being watched" when the playing path ends with the file's path below its
  library folder (`Example Show/Season 01/x.mkv`). When a session carries no
  path, the item is read once to get it. A wrong match can only make a sync
  wait; it cannot let one through.
- **Paused counts.** A paused player still has the file open. A stopped one is
  no longer listed with an item, and then the file is free.
- **Four answers.** Being watched; nobody is; not asked (Jellyfin off, not set
  up, or this switch off); Jellyfin did not answer.

**When it is asked.** A sync asks before it is queued, once more when its
copy is about to start after waiting in the queue or being paused, and again
before old versions are moved after the copy (that last question is the
Backup Engine's). An Explore plan asks before it is queued, and the Backup
Engine asks again before it moves what the plan replaced. A restore and an
Undo ask before anything moves, and are refused, not held.

What the sync does with each answer, the moments it asks, and what Go now
does are in [the sync engine's safety check](../sync-engine/README.md#5-safety-check--dry-run-first)
and [its queue](../sync-engine/README.md#6-queue--wait-for-a-turn); restores are
in [the Backup Engine](../backup-engine/README.md#restore-is-a-swap).
All of it is between DragonCP and Jellyfin on the media server; the remote
server is not asked anything while a sync waits.

## Behaviour worth knowing

- **A same-name upgrade can still be overwritten mid-play.** rsync writes the
  new file over the old one when the names match. The sync asks before it is
  queued and again when its copy is about to start; someone who presses play
  after that, while rsync is copying, is not seen. rsync cannot be told to skip
  one file part-way, and stopping the copy would lose the other files' turn.
  An upgrade with a new file name (the usual case: the quality is in the name)
  is covered at both of those moments and again before the old file is moved.
- **One missed answer at the start of a copy lets it start.** A copy that has
  already waited its turn is not held because Jellyfin did not answer once; the
  log says so. Before the queue, and during a wait, it takes three.
- Not verified live: a sync held by a real viewer. No one was watching while
  the beta was tested, and the beta's copies are dry runs. The session list
  read and the path matching were checked against this Jellyfin's own paths.

- **A scan is of the whole library, not of one folder.** Jellyfin checks every
  folder's date and reads only what changed. Jellyfin can be told about a
  single path instead (`POST /Library/Media/Updated`), which needs each path
  translated into the container's; not built.
- **A scan asked for is not a scan finished.** DragonCP says Jellyfin took the
  request. How long the scan takes is Jellyfin's business and is not watched.
- Not verified live: the scan request itself against this Jellyfin, because
  the beta runs in test mode and asks nothing. The library list is read live.
- **Nothing is recorded until Record plays is switched on**, and nothing from
  before then can be recovered from Jellyfin with the play method or reasons.
  Both tabs say so while it is off, with a link to the switch.
- **Posters come through DragonCP.** The browser cannot reach Jellyfin's
  address, and an `<img>` cannot carry the sign-in token, so a poster address is
  signed by the server instead. Only addresses DragonCP handed to a signed-in
  page load; any other answers "not found".
- **A play shorter than one check may be missed** while nothing else is
  playing: the job asks every 30 seconds when idle.
- **The Converting tint is the picture being converted.** A stream converting
  only its sound is labelled Sound converted and is not tinted; it costs little.
- Not verified: whether a repackaged stream (Jellyfin's direct stream) carries
  reasons. The tab shows them when Jellyfin sends them.
- Not verified: whether Jellyfin 10.11 includes the file's tracks in the session
  list. When it does not, the File and Subtitles lines are left out.
- The scheduler's alert for three failures in a row is the general one
  (`scheduler.failing`), not an "integration down" alert.
- **Seerr borrows this connection** to count the episodes Jellyfin has of a
  half-finished requested series ("6 of 10" on Seerr's Requests tab): one
  read of that series' episode list, files only, kept 10 minutes. See
  [Seerr](../seerr/README.md).

## Data

`jellyfin_play`, one row per play, written by `PlayRecorder` in
`services/jellyfin/recorder.py`. Columns and indexes:
[database schema](../../reference/database-schema.md#table-jellyfin_play).
The scheduler keeps the job's last run in `scheduled_job` under
`jellyfin_plays`.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/jellyfin/now-playing` | Every stream playing now, converted first; recorded when Record plays is on |
| GET | `/api/jellyfin/plays` | Recorded plays, newest first, with filters |
| GET | `/api/jellyfin/library-scan` | Each library folder and the Jellyfin library scanned for it |
| GET | `/api/jellyfin/image/<item_id>?s=…` | A poster, guarded by a signature rather than a sign-in |

Details: [API reference](../../reference/api.md#jellyfin). No socket events.

## Related

- [Integrations](../integrations/README.md) — connectors, the Connection tab, the scheduler
- [Sync engine](../sync-engine/README.md) — the scheduler the recorder runs on; the Safety stage waits for a viewer; the Finish stage asks for the scan
- [Uploads](../storage/uploads.md) and [media tools](../media-tools/README.md) — the other two that ask
- [Frontend reference](../../reference/frontend.md#integrations-page) — how the page picks its tabs
- [Seerr](../seerr/README.md) — requests and issues; uses Jellyfin's episode counts
