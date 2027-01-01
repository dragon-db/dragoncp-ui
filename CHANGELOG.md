# Changelog

What changed in each release, in terms of what an operator would notice.

The version lives in [`VERSION`](VERSION), which is the file you edit; package
metadata is synchronized to it rather than read from it. How to choose the next
number, and when to bump it, is in
[`docs/operations/deploy.md`](docs/operations/deploy.md).

Newest first.

---

## 2.4.8

- **A log you can read.** Every line says which part it comes from, by the name you know:
  Sync Engine, Queue, Backup Engine, "Integration: Sonarr", Discord. Settings → Logs shows
  one part at a time, and a line opens to everything it knows.
- **The whole story of a sync.** "Show the whole story" on a line lists every step, from the
  webhook to the copy, the kept old version, the Jellyfin scan and the Discord message.
- **A report for an AI.** Download in Settings → Logs gives the last 7 days: what failed,
  what never ran, what is unfinished and what got slower. How often, how much and how long
  things took is kept for good. Titles, paths, addresses and account names are left out.
- **Nothing breaks in silence.** DragonCP now writes down what it decided not to do and why,
  how it stopped, and errors in an open page. A page that breaks says so and offers Reload.
- **Back up now.** Explore → Local can put a full copy of a video into Backups before you
  change it with another program. The library file is not touched. The copy is pinned
  unless you untick it, and it is never offered for removal as "same as the library file".

## 2.4.7

A clean-up release. No new features: old faults fixed, sign-in made stricter, and
the documentation rewritten.

- **Stricter sign-in and live updates.** Signing out ends the session on the server. The
  sign-in limit counts each real visitor, and changing a password uses the same limit.
  Live updates need a sign-in before they connect. Sessions from before the update
  stay valid for up to 8 days.
- **A saved key never goes to another address by itself.** Changing a service to a new
  host asks for its key again, for Test and for Save.
- **One refused login stops them all.** When the remote server refuses the login, new
  syncs wait instead of each trying again, so the server has no reason to block this
  address. One alert says so. Press Connect in Settings → Remote server and they go on
  by themselves. After a restart they try the login again, one after another.
- **Test mode holds back in more places.** The test server no longer removes anything
  over SSH, and refuses to install, stop, restart or remove the shared transfer server
  or to restart the disk API.
- **Screens say what is true.** The dashboard no longer reads "No active transfers" when
  it could not ask. "Measuring" shows until the measurement ends. A page opened before
  live updates were switched on now updates too, and live updates that were left off no
  longer switch themselves on. A sync's details name the right server. Numbers that are
  still loading show a dash, and sizes in messages match the page.
- **Explore, titles and track edits:** some 20 small faults, among them two files left
  for one episode, a title matched to the wrong show, and "Sync again" forgetting
  which old files to replace. A plan reviewed just before this update has to be made
  again; DragonCP says so and starts nothing.
- **The fast transfer server is stopped after the last copy,** also when the fast route
  was switched off or DragonCP restarted in the middle of it.
- **Discord:** after a retry the message shows the last try's size and speed, and it no
  longer arrives twice after a timeout.
- **About 2,500 lines of code nothing used are gone,** thirteen addresses of the API with
  them.
- **Libraries updated,** with every known security fix at release time.

---

## 2.4.6

The Backup Engine: one flow for everything that keeps a file, puts one back
or deletes a kept version. Backups is the shelf; the engine does every move.

- **One Backup Engine does every keep, restore and delete.** A sync, Explore,
  a repair, Edit tracks, a delete in the file manager and the Backups page
  all go through the same seven steps, with the same checks.
- **Every kept file knows where it came from.** Its library, its full path,
  its title, season and episode are stored with it, beside the file on disk
  and in the database.
- **The new file arrives first, the old one is kept after.** Explore now works
  the way a sync does: nothing leaves the library until the download is in. A
  copy that fails or is cancelled leaves every file where it was.
- **Restore is an instant swap, with Undo.** The file in the library and the
  kept version change places; nothing is copied through a transfer. Several
  versions can be restored in one go, all or nothing. Undo swaps them back.
- **Restores show on Backups and in Explore, not in Transfers.** A restore
  takes no transfer slot and sends no message. It is refused, with the reason,
  while a copy is writing to that folder or someone is watching the file.
- **Auto-delete defaults to a 7-day grace period, with new optional parts and an upfront
  preview.** By default, auto-delete keeps the 2 newest backups per movie or episode
  and protects any backup younger than 7 days (168 hours). Optional limits include a
  keep count per library, a maximum age, ages for artwork and for unidentified files,
  a size limit and a daily run (all off until set). The top of Backups previews which
  backups will be eligible for auto-delete in the next run or next 3/7/14/30 days, with
  a 1-click Pin button on each row. That list is the rule's own answer, so it
  matches what a run really removes.
- **A subtitle, a trailer or an empty file never pushes out the only video.**
  "Keep the 2 newest" counts like for like: videos against videos, side files
  against side files. A kept video that was renamed or cut short inside
  Backups is neither counted nor removed until "Check now" has looked at it.
- **"Run now" removes exactly the list you saw.** If more versions match by
  the time you press it, they are left alone and the answer says how many.
- **Every run is on record.** Backups lists each keep, restore, undo and
  delete with every step it took, what moved where, and who asked.
- **The list of kept files always matches the Backups folder.** DragonCP
  checks the folder at startup, every six hours and when the Backups page
  opens. A version the list was missing is added; one whose folder is gone is
  dropped. The live server and the test server now show the same versions.
- **Every backup says whether it can go back.** The unified Backups tab lists
  each backup grouped by title across all libraries with its path, season and
  episode, restore status, Newest/Largest sort, Pinned filter, and multi-select
  restore or delete. A season filter appears for a title with several seasons.
  Sorting covers the whole list and "Show more titles" reaches every backup,
  however many there are.
- **"Keep newest…" clears older backups in one go.** Tick backups, choose how
  many to keep of each movie and episode, and check the list before anything
  is deleted. Pinned backups and ones an Undo needs always stay.
- **Explore opens Backups where you were.** The kept-versions pop-up links to
  the Backups page showing just that title, season or episode.
- **A Review tab shows what is worth a look.** Versions with no clean place
  to go back to, versions that are the very file the library already holds,
  and leftovers in the Backups folder. Nothing there is removed unless you
  choose it.
- **Pinned versions can be listed on their own.** A Pinned filter on the Backups
  tab shows only what auto-delete never removes.
- **One side-by-side file compare everywhere a backup appears.** Opening a
  backup on the Backups page (Backups or Review) or in Explore offers a direct
  Compare view modelled on File details: verdict first, then picture
  (resolution, HDR, codec, frame rate), video/audio/total bitrate with a
  shared-scale bar, language-aligned audio and subtitle tracks, and extras.
  When a movie or episode holds several backups, you can switch between them in
  place and restore directly from the compare view.
- **A disk that cannot be read is never treated as empty.** If the Backups
  folder or a library is offline, or one folder cannot be opened, nothing is
  dropped from the list, auto-delete removes nothing for that movie or
  episode, and a restore that a restart cut short waits until the disk is
  back. A restore into a library that is offline, and a delete of its
  backups, are refused until it can be read again.
- **Restore, Undo and Compare agree on which file is which.** Two backups of
  the same episode cannot be restored together, also after the title's folder
  was renamed. Undo is refused when it would leave an episode in the library
  twice. Compare shows the file a restore would really swap with, not a
  trailer that sorts first.
- **A file holding several episodes leaves only when all of them arrived.**
  When Explore replaces one file of episodes 1 to 3 with three single
  episodes, the old file is kept in Backups once, after the last one is in.
- **A restore that a restart cut short is finished or put back at the next
  start.** If every file had moved, it is completed. If not, the files go back
  where they were, before any waiting sync copies into the folder.
- **An episode title that starts with a number is one episode.** A file named
  like "S01E01 - 12 Examples" used to count as episodes 1 and 12, so a sync
  could set aside the wrong file or leave two files of one episode. Syncs,
  Explore, renames and Backups now read a name the same way, and a range
  ("S01E01-E03") counts for every episode in it.
- **Backups sits under Library in the menu.**
- **The test server only rehearses.** Every flow runs its checks and records
  what it would do. Nothing kept is moved or deleted there, and auto-delete
  does not run.

## 2.4.5

The sync engine, round two: steadier copies, less waiting, and Jellyfin kept
in step. A sync still only adds files and replaces old versions.

- **Pause and Resume are dependable.** Pause answers once the copy has really
  stopped, and Resume carries on with the half-copied file instead of
  starting it again.
- **Retry and Cancel no longer collide.** Retry waits for the old copy to
  stop. A failed copy names its reason, not just a number. A copy that
  could not be recorded or watched is stopped before its slot is handed on.
- **A sync with nothing to copy ends at the safety check.** It closes in
  seconds, takes no slot, and sends no message. A folder that differs only
  by a file you edited here counts as nothing to copy, and someone watching
  that file no longer holds up new episodes.
- **The queue follows the route.** Three copies at once over SSH, two on the
  fast transfer server, where one copy already fills the link. A slot is
  handed on only when the copy before it has gone. With the fast server
  down, a third copy starts over SSH straight away.
- **The fast transfer server stays up for two minutes** after its last use,
  so the safety check and the copy, and a season arriving as several syncs,
  share one start.
- **The ready check asks Sonarr alone.** A slow TMDB no longer reads as
  "Sonarr did not answer".
- **Jellyfin scans the library when files arrive**: after a sync, an upload
  in Explore, or Edit tracks. Many arrivals become one scan. There is a
  switch for it in the Jellyfin connection.
- **A file being watched is not replaced.** The sync waits at the safety
  check and asks Jellyfin every minute; Go now skips the wait. A file someone
  starts during the copy stays, and a follow-up sync moves it later.
- **A sync that replaces a file you edited says so.** The safety check names
  it before the copy, "Sync finished" arrives as a warning, and an alert
  offers Re-apply last edit for every file that lost its edit. An edited file
  is reported as kept only when it really is: a newer remote file of the same
  name is listed as written over it.
- **Playback is asked about at every step that replaces a file.** Again when
  a copy that waited in the queue or was paused is about to start (it waits
  without holding a slot), before an Explore plan moves anything, and before a
  restore, which is refused with a Restore anyway button.
- **A resumed copy can no longer leave a half-copied file as the finished
  one.** Half-copied files are finished first, in a step rsync verifies, and
  the rest of the folder is copied after it.
- **Edited files no longer look out of sync.** The Library tab and the safety
  check read a file whose tracks you edited as the file it was made from.
- **An upgrade ends with a clear result**: "Transfer completed. 2 old
  versions moved to Backups."
- **A sync no longer claims a message nobody got.** With Discord switched
  off, the last step says "Not announced" and why.
- **File history in Explore.** A file's details have a History tab and Get a
  fresh copy.
- **Live progress on every page.** A progress card in the sidebar and a pill
  in the top bar show what is copying, waiting or being checked. The pill
  opens a list with Pause and Resume on each copy.
- **Transfers says more.** Pause all and Resume all, slot counts that follow
  the route, a countdown to the next check on a waiting sync, and the
  duration and outcome on each History row. Syncs that closed with nothing
  to copy have their own filter.
- **Webhooks shows where each one went.** A live sync status with View sync,
  the reason on a Manual or Failed webhook, and a library filter.

## 2.4.4

The download clients, round two: more to see before deciding what goes.
Nothing new is removed on its own.

- **SABnzbd's page shows what it is doing.** Its Downloads tab has the
  status, speed and free space at the top, then each job's progress while
  something is arriving or being unpacked. It updates by itself.
- **SABnzbd's history is in DragonCP**, on the same tab. Search it, show only
  failed jobs, try a failed one again, or take a job off the list. A job
  that still holds space on the remote server says how much and links to
  Leftover downloads.
- **A Problems tab for SABnzbd.** Its orphaned jobs, which can be put back in
  the queue or deleted after your password, and its own warnings.
- **qBittorrent has a Torrents tab.** Every torrent with Private or Public
  marked plainly, its category, state, ratio and tracker. Stop, Start, Force
  start and Reannounce work on any torrent. Delete works on public torrents
  only, asks for your password, and removes the files only if you tick the
  box.
- **Cross-seeds are marked.** A torrent on the same files as another says so
  on its row, there is a Cross-seeds filter, and deleting one never deletes
  files another torrent still seeds. That holds for a torrent DragonCP has
  not measured yet, and when it cannot tell which files are a torrent's own
  the files stay.
- **Cross-seeds on hard links are understood.** Torrents in folders of their
  own that hold the same data know each other, a season's review counts
  their space once, and both can now be removed with the season.
- **Open a torrent to check its trackers yourself.** The full tracker list
  by site, whether each answers, what Prowlarr lists it as, and whether DHT,
  PeX and LSD are off, which is how a private torrent looks.
- **Each torrent says where it comes from and what it is doing.** Its tracker
  by name, private or public, ratio, how much it uploaded, and whether it is
  seeding to someone right now. **Details** opens the rest: live speed,
  whether its tracker still answers or has dropped it, and every other
  torrent on the same files.
- **Prowlarr double-checks private torrents.** A torrent on a tracker
  Prowlarr lists as private is kept even if qBittorrent calls it public.
  Prowlarr can only add a lock, never lift one.
- **Tick downloads one by one.** The season review has a tick box per
  download instead of one switch for all, and says when a torrent's files
  stay because another torrent still seeds them. The downloads review lists
  the other torrents on the same files and can add them in one tap.
- **Usenet jobs are cleaned up with their season.** A SABnzbd job the season
  came from is offered in its review: its leftover folder, if any, and its
  line in SABnzbd's history go with it. A failed job that left nothing
  behind can now be removed too.
- Private torrents stay locked: there is still no way to remove one.

## 2.4.3

Managing the media server's files from Explore, one rule for every time
shown, and the old v1 migration script removed.

- **Explore has a Remote | Local switch.** Local shows the library as it is
  on the media server, in the same layout, where you can open folders and
  cut, copy, paste, rename, merge two folders into one, make a folder and
  delete, without an SSH login. It works with the remote server unreachable.
- **Remote lists only what the remote server has.** A title that is only on
  the media server is no longer listed there, and the Not on remote filter is
  gone. Local lists every title, tags the ones the remote server has, and has
  an Only here filter.
- **Everything that changes a file is in Local.** Repair (files in a nested
  folder) and Edit tracks moved there from Remote, and What's inside is there
  for any video. Episode titles for files still named TBA are in both views.
  A title with nested files in Remote says Repair in Local and takes you
  there.
- **Right click works across Explore.** A right click on a title, a season
  or a file opens a menu with what can be done to it, in both views. With
  several rows ticked it acts on all of them. In Local, the empty space in a
  folder has Paste here, New folder and Select all.
- **Upload files from your phone or computer.** In Local, **Add subtitles**
  on a video (its ⋯ or a right click) takes a subtitle file from your device
  and names it after the video, with the language, so Jellyfin attaches it.
  **Upload files** (Actions, a right click in the folder, or files dragged
  onto the page) sends several at once. Only what Jellyfin reads goes in:
  video, subtitles, audio tracks, artwork, `.nfo` and `.strm`. Each file is
  also checked from the inside, so a program renamed to `.mkv` or `.srt` is
  refused. Nothing is written over, and a `.strm` may only hold web
  addresses.
- **Preview pictures.** In Local, a poster, backdrop or thumbnail opens in a
  pop-up: **Preview** on its ⋯ or a right click, a double click, or the space
  bar. Previous and Next (or the arrow keys) step through the other pictures
  of the folder. It only looks; nothing on the disk changes.
- **Two renames, two names.** **Rename** is the one where you type a new
  name, in Local. The tool that gives TBA episodes their real title is
  **Episode titles**, and its buttons now say **Apply N titles** and **Apply
  all ready** in place of Rename.
- **Edit tracks keeps a correct embedded title.** The title stored inside a
  file was cleared by default, even when it was simply the film's name. The
  default is now **Clean**: a release name or a credit is cleared, a plain
  name stays. The setting is called **Embedded title** and says that the
  file's name never changes. **Clear** is still there.
- **Cut or Copy, open another folder, Paste.** The target can be in another
  library. A copy is read back and checked, and the original stays.
- **You read every step first.** Each action shows what will happen to each
  file and folder. Nothing is ever written over: a name that is taken blocks
  that step, and a merge leaves a file with a taken name where it is.
- **A delete goes to Backups.** The files leave the library and are kept in
  Backups, where a video can be put back. It asks for your password. Delete
  for good is a separate choice that also asks for the name typed. No older
  backup is removed to make room. (Closes GitHub #11.)
- **The review warns you first.** Renaming, moving or deleting something the
  remote server still has is allowed. An amber block at the top of the review
  says what a later sync will do about it: copy it again, bring it back, or
  make a second folder.
- **The media index follows every change.** A renamed, moved, copied or
  deleted file is recorded as it happens, with its history kept, also when a
  title moves to another library.
- **Syncs are kept out of the way.** A title a sync is waiting on or copying
  into cannot be changed until the sync is done, and a folder being changed
  is held against syncs. A renamed or moved title keeps its Sonarr or Radarr
  id, so later syncs follow it.
- **A move to another disk is copied, checked, then removed** from the old
  place. Stop leaves the original untouched.
- **Every time is shown the same way.** Indian time, 12-hour, everywhere:
  `6 Dec 2026, 12:59 PM`. Times no longer shift by the browser's or the
  server's time zone. (GitHub #72.)
- **The v1 to v2 migration script is gone**, with its schema check and its
  test. The only installation has been v2 since 2.0.0.
- **Three more leftovers from older versions are gone.** The Backups page no
  longer offers to adopt folders in the old per-transfer layout, and the
  addresses and the settings format that only the retired old page used are
  removed. The two old backup tables and the last five old-layout backup
  folders are deleted. `AGENTS.md` now says DragonCP runs in one place only.
- In test mode a change in the Local view is a rehearsal and touches nothing.
- **More room for the files on a phone.** The path above the files stays on
  one line, and the amber test mode line is left to the Test chip in the top
  bar. In Local, a magnifier searches the open folder by name.

## 2.4.2

Sync engine: a sync adds and upgrades. It no longer removes what the remote
server has cleaned up.

- **Files that are only on the media server stay.** The remote server is a
  staging box. When it drops old episodes and a new one arrives, the sync
  copies the new one and touches nothing else. Until now those episodes were
  moved to Backups, and the safety check often passed it.
- **An upgrade still replaces the old file, in a safer order.** The new file
  is copied first. Once it is here, the old version of that same episode or
  film is moved to Backups with its subtitles and .nfo. A copy that fails or
  is cancelled leaves the old file in place, and a retry of that copy still
  finishes the replacement.
- **The safety check shows the plan.** Each sync lists what it will copy,
  which old versions it will replace, and which files are only here and left
  alone. It no longer stops a sync because the remote server holds fewer
  files; it stops only when the dry run itself cannot finish.
- **One show, one folder.** A Sonarr or Radarr webhook now copies into the
  folder the media server already keeps that title in, even when the remote
  server spells it differently ("Example Show" here, "Example Show (2019)"
  there, or "Season 1" and "Season 01"). The title is matched by its Sonarr
  or Radarr id first, then by name. The sync says so when it does this.
- **Only imports start a sync.** A grab, a delete, a health check or any
  other Sonarr or Radarr event is written to the activity trail and starts
  nothing.
- A file with no episode code in its name is never replaced automatically.
  Neither are extras (trailers, deleted scenes, anything in an Extras
  folder) or anything in a subfolder of a film.
- Explore, restores and single-file copies work as before.

---

## 2.4.1

Free the space a delete used to leave behind: see what qBittorrent and SABnzbd
still hold on the remote server, and remove what nothing uses.

- **Two new connections: qBittorrent and SABnzbd**, under Integrations, each
  with a Test button and a Downloads tab showing what it holds.
- **New tab: Remote space → Leftover downloads.** Every torrent, usenet job
  and stray folder in the download folders, with its size, age, client and
  what removing it would free. Each is marked: leftover, stuck or failed,
  used by the library, private, or busy.
- **Remove what you tick.** Review it, enter your password, and DragonCP
  removes each one and confirms it is gone. A torrent is removed through
  qBittorrent. A finished usenet job's folder, or a folder no client lists,
  is deleted on the remote server, one checked folder at a time.
- **Nothing is removed automatically**, as before.
- **Private-tracker torrents are never removed.** They are listed, greyed,
  with no tick box. A torrent whose tracker type is not known yet is treated
  as private.
- **Cross-seeds are safe.** When two torrents seed the same files and one is
  private, the public one cannot be ticked either. When all are public, a
  torrent is taken off qBittorrent without its files until the last one goes.
- **Delete a season and its download in one run.** The Library review lists
  the downloads that hold each season or film. Switch on **Also remove the
  downloads that hold it** and they go once the season's delete is confirmed.
  The switch is off every time. A private torrent, or a download another
  season still uses, is kept and says so.
- **One tap for old leftovers**: "Pick the ones over 90 days old" ticks them.
  The review and the password still follow.
- **Stuck and failed downloads are shown**: torrents in error, failed usenet
  jobs, downloads with nothing arriving for 7 days, and ones Sonarr or Radarr
  could not import.
- **Dashboard: where the remote space went.** One bar under Storage splits
  the remote server's space into library, library still seeding, leftover
  downloads, private torrents, other downloads and everything else. Measured
  every 6 hours while a download client is connected.
- **The storage alert says what can be freed.** When the remote server is at
  90% or more, the Discord alert and each reminder add, for example,
  "38.2 GiB in 14 leftover downloads".
- **Download client alerts on Discord**: a client that has not answered for
  30 minutes, SABnzbd paused with jobs waiting (it pauses itself when the
  disk is nearly full), qBittorrent with torrents in error. One more when it
  is well again. They follow the **Send storage alerts** switch.
- The remote server is measured in one command on the connection that is
  already open, at low priority: no login per file and no retries.
- On a test instance a removal is a rehearsal: every check, no changes.
- The sync engine is unchanged in this release.

---

## 2.4.0

Storage monitor: know how full every disk is, and hear about it on Discord
before the remote server stops. And a way to free space on the remote server.

- **New page: Library → Remote space.** Every season and film on the remote
  server, largest first, with its poster, a link to it in Sonarr or Radarr,
  and what DragonCP suggests: clear to delete, still airing, not on the media
  server, or busy.
- **Delete from the remote server**, a whole season or a film at a time. Tick
  what should go, review it, enter your password. DragonCP unmonitors the
  season (the series stays monitored) or the film, then has Sonarr or Radarr
  delete the files, then confirms they are gone.
- **Nothing is ever deleted automatically**, and the media server's copy is
  never touched.
- **Titles before a delete.** A season with episodes still named TBA is
  checked against Sonarr in the review. When Sonarr has the real titles, the
  review lists each new name and offers **Rename first**, which renames the
  copy here and Sonarr's own. When Sonarr has none yet, the delete goes ahead.
  The list marks such seasons ("3 still named TBA").
- **Still named TBA is kept in the file records.** Each file's record says
  whether its name still has TBA, and every rename, Undo and sync updates it
  with the name. Browse media's TBA tags and the title check read it instead
  of reading file names, and Media index lists the files under **Named TBA**.
  A file renamed outside DragonCP is counted until **Check files** records it.
- "Still airing" and "Not on the media server" are warnings: typing the title
  overrides them. Something syncing, downloading or importing cannot be
  deleted, and neither can anything while the service's recycle bin is on.
- **A delete is for what was reviewed.** If a season gains a file or a
  warning between the review and the delete, the delete is refused and the
  review runs again; the same is checked right before each item's turn. A
  delete that neither Sonarr/Radarr nor the remote server can confirm is
  reported as failed, never as deleted. A delete made while the remote
  server cannot be read says its size is unknown instead of "freed 0".
- The page shows how much each delete frees now and how much stays until its
  torrent is removed.
- Each delete is in Activity, in the file's history on Media index, and on
  Discord as **REMOTE CLEANUP**.
- On a test instance a run is a rehearsal: every check, no changes.
- **Browse media never removes what the remote server dropped.** A sync used
  to list episodes that are here and no longer on the remote as removal
  candidates. It now downloads what is missing, replaces what changed, and
  leaves everything else. Those episodes are tagged **Kept here**, the review
  says how many, and the *Download & replace only* button is gone because
  every sync is that now.

- **The remote disk figure no longer disappears.** It is read through the
  remote server's disk API, and over SSH when that API is down. The
  dashboard keeps showing the last known figure, in amber, if both fail.
- **Discord alerts** when any disk reaches 90% (warning) and 95% (critical),
  sent the moment it crosses the line.
- **Reminders twice a day**, 09:00 and 18:00, while a disk stays at or above
  90%. The times can be changed.
- **These messages always ping.** Who is pinged and which channel they go to
  is on the Discord page, under Routing.
- **Remote traffic** is on the dashboard, with a warning at 90% of the month.
- **Dashboard → Storage** now shows, per disk: how it was read and when, the
  last 7 days as a line, and "full in about N days" when it is filling. Any
  cell opens a pop-up with the details, **Read the disks now**, **Restart
  disk API** and the alert settings.
- The bar turns amber at 90% and red at 95% (it was 78% and 92%), the same
  lines the alerts use.
- **Sizes are in GiB**, the unit the remote server itself reports. The old
  remote figure was about 7% too high.
- A disk that cannot be read for 30 minutes is announced too.
- Disks are read every 15 minutes in the background. Opening the dashboard no
  longer calls the remote server.

## 2.3.6

Media tools: see what is inside a video file, tidy its tracks, and keep a
record of every file on the media server.

- **New: Settings → Tools.** Finds MKVToolNix, MediaInfo and ffprobe on the
  media server and the remote server (including ones installed outside the
  usual path), and checks they can read a file from each library. On the
  remote server it only reads; nothing there is changed.
- **New in Explore: What's inside.** The ⓘ at the end of a file row (or `i`)
  compares the copy here with the remote copy: a verdict first (same,
  better, loses something, mixed), then picture, length, size, audio,
  subtitles and extras side by side, with languages only one side has
  marked.
- **Bitrate:** video, audio and total for both copies, with bars on one
  scale and "52% lower video bitrate than yours" on the remote side.
- **New in Explore: Edit tracks** for one file, several episodes or a season.
  Tidy track names (drop release group names Jellyfin would show), remove
  subtitle tracks you don't want, preview every change first, then Undo.
  The original of a rewritten file is kept in Backups. Syncs to that folder
  wait while an edit runs. In test mode it only rehearses.
- An edited file shows as **In sync** with a "tracks edited" note instead of
  being offered for replacing.
- **New page: Media index** (Library in the menu). It opens on **Needs
  you**: one card per thing to look at (files moved, added, gone or changed
  outside DragonCP, a show in two folders, titles to pick on TMDB). Each
  card opens a pop-up with DragonCP's list and the disks side by side and
  one button. Below it, **At a glance** (shows and films, video files, space
  used) and the **Library**. Details open in pop-ups, which rise from the
  bottom on a phone. **Titles:** every show
  and film folder on the media server, whether Sonarr or Radarr has it or
  not, with its TMDB id: from Sonarr and Radarr, or from a TMDB search when
  a key is set. Search, filter and sort them, as a list or as posters,
  each with a link to TMDB; a title TMDB can't match clearly waits under
  Need a pick, and any match can be changed by hand. Each title
  shows its TMDB poster, and so does every result in the pick window and a
  file's window; posters load only as their rows come on screen. TMDB is
  asked one request at a time, at most 4 a second; an unanswered read is
  tried again, a missed poster gets a second round, and TMDB asking to slow
  down pauses every TMDB request. A show whose files are in two folders is
  named on the card and both rows, and the pick window warns before a pick
  takes a match from another folder. Titles only in Sonarr or Radarr stay
  out of this list.
- **Files:** every video file on the media server, with a history of what
  DragonCP did to it: arrived, replaced, upgraded, edited, undone, renamed,
  removed, restored. Search and filter them, see what DragonCP changed,
  and open one for its whole history. **Index files** fills it once from
  the media server's own disks; after that it checks the table against the
  disks and changes nothing. What the check finds (files moved, added,
  deleted or changed outside DragonCP) is recorded with a **Record** button
  in its pop-up, after a confirm, with a history line naming who
  approved it; a moved file keeps its history under its new name. Syncs, Explore, Edit tracks, renames and Restore keep it up to
  date, and only with what the disk shows: a file a sync didn't really
  write, or a file missing without proof it was removed, is left for the
  check. In test mode nothing is added to a file's history; Index files and
  the check work as normal.
- What's inside keeps what it read from a file here until the file changes.

## 2.3.5

Prowlarr search, built for a phone.

- **New: Integrations → Prowlarr.** **Search** asks every indexer, only
  torrent or only usenet ones, or ones you pick, in the categories you tick,
  as a plain, TV (season and episode) or film search, or by IMDb, TVDB or
  TMDB id. Results appear as each indexer answers instead of after the
  slowest one, and a line says who answered, who failed and why.
- Sort and filter the results on the phone without asking again: words
  (`-word` to exclude), torrent or usenet, resolution, seeders, age, size,
  freeleech, indexer.
- Tap a result for its whole name and facts, then **Send to** one of
  Prowlarr's download clients, **Copy magnet**, or **Save .torrent / .nzb**.
  On a test instance, sending stays off until allowed on the Connection tab.
- **Indexers** shows which indexers are healthy, failing, paused by Prowlarr
  or off, how fast each answers and how often it fails over 30 days,
  Prowlarr's own warnings, and a **Test** for one indexer.
- Easy on the trackers: nothing is retried, the same search within 5 minutes
  is shown again rather than asked again, and paused indexers are skipped.
- **Before you send, the release says whether Sonarr or Radarr will import
  it:** which category it lands in on the download client, whether Sonarr or
  Radarr watches that category, and which show and episodes or which film
  they read the name as. A warning when nothing watches that category, the
  title is not in their library, or the name cannot be read. After sending,
  it follows the release in their queue until it is imported.
- **Indexers → Download clients** shows which release categories go in which
  client category.

---

## 2.3.4

Jellyfin and Seerr, tracked from DragonCP. In progress: this entry grows as
each part lands.

### Jellyfin

- **Now playing.** Integrations → Jellyfin opens on what is playing right now:
  who, what, on which device and app, at home or away, and how far in. Each
  stream says whether Jellyfin plays the file as it is or converts it, and a
  converted stream lists **why**, in plain words, with what usually avoids it
  ("the app cannot draw these subtitles, so Jellyfin burns them into the
  picture"). Checked every 5 seconds while the tab is open.
- **Plays: the history Jellyfin does not keep.** With **Record plays** on
  (Connection tab, off by default), every play is kept: who, what, device,
  when, how long was watched, and whether and why it was converted. The
  **Plays** tab lists them with filters for converted plays, a person and a
  search.
- The Jellyfin page no longer shows Sonarr's Library, Queue and History tabs,
  which had nothing to show for it.
- The API key is sent the way Jellyfin 10.11 documents, so the connection keeps
  working if Jellyfin's legacy sign-in setting is switched off.

### Seerr

- **New: Integrations → Seerr**, the admin side of Seerr. **Requests** lists
  the ones waiting for approval with **Approve**, **Change, then approve**
  (quality, folder, seasons) and **Decline**, and failed ones with **Retry**.
  Every button asks first.
- **Where every approved request has got to**, which Seerr only calls
  "processing": searching (flagged after 3 days), downloading on the remote
  server with percent and time left, held back by the safety check (with the
  reason), syncing here, synced, partly or fully in Jellyfin. A series shows
  each season, with "6 of 10 episodes" when Jellyfin is connected. Listing
  requests adds no calls to the remote server beyond Seerr's own hourly one.
- **Issues** lists what users reported (video, audio, subtitles), with the
  episode and the conversation. **Reply**, **Reply and resolve**, **Resolve**
  and **Reopen** go through Seerr, which tells the user as usual.
- Counts of waiting requests and open issues on the tabs and beside Seerr in
  the sidebar. With Seerr's webhook pointed at DragonCP (instructions on the
  Connection tab, guarded by a password) they update the moment something
  changes; **Check every 5 minutes** is a backup, off by default.
- On a test instance, changes in Seerr are refused until **Allow changes from
  this instance** is on: approving starts a real download. Every change, and
  every refusal, is in the activity log.

## 2.3.3

Renames, rebuilt: DragonCP now works out each file's real name itself and
renames it here, instead of only repeating what Sonarr renamed.

### Renames

- **A TBA tag in Explore.** Every series and season with an episode Sonarr
  named TBA gets a tag, and a **Needs titles** filter lists only those. It is
  read from file names Explore already lists, so it costs nothing.
- **Rename from Explore.** A strip above the episode list says how many
  episodes can get their real titles now and how many still wait, with
  **Rename** and **Refresh titles**. **Rename** opens a review of every file,
  old name → new name, with the subtitles, `.nfo` and artwork that move along,
  and what is left alone and why. Nothing changes until you confirm, and if
  anything changed in between the rename is refused and you review again.
- **Rename all ready** does the same for every ready episode in a library, one
  series at a time, with progress and one Discord message at the end.
- **Sonarr renames its own copy too** when it still holds the file, so both
  ends carry the same name and Explore sees them in sync. This is the only
  write DragonCP makes to Sonarr besides asking it to refresh a series;
  nothing is sent in test mode.
- **Real titles for what Sonarr lacks.** With a TMDB token on Sonarr's
  **Connection** tab, TMDB fills the titles of episodes Sonarr still calls
  TBA or TBD, only when the episode matches safely (same number, same air
  day). A series Sonarr does not have can be linked to a TMDB show once, with
  **Find titles on TMDB**. Titles taken from TMDB are marked, and Explore
  offers Sonarr's title once it has one. Without a token everything Sonarr has
  a title for still renames.
- **Titles are written the way Sonarr writes them** (its cleaning rules and
  colon and illegal-character settings). Files are never overwritten; a name
  already taken is left alone with the reason.
- **Undo** puts the old names back, for renames from Explore and from
  Sonarr's webhook alike. Both stay in the **Renames** tab under Webhooks.
  A file whose old name is taken keeps Undo available, so a second Undo
  finishes the job; files the webhook found already renamed are left alone.
- **Title check on demand.** **Check titles** and **Refresh titles** read
  Sonarr (and TMDB where needed); page views ask nothing. The scheduled check
  is off by default and, when on, only opens a **Titles ready** alert and one
  Discord message — it never renames by itself.
- **Check titles and Rename all ready finish on the page even with live
  updates off** (they close after a while idle): the page asks every
  3 seconds until the run is done.

### Webhooks

- **Sonarr's rename webhook finds the file by its episode.** A file already
  renamed here under another title, or synced under a different name, is
  still matched.
- **"Not on this disk" is no longer a failure.** Sonarr renames everything it
  holds, synced here or not; a run where nothing was here finishes as
  completed and Sonarr gets HTTP 200 instead of 400.
- **A Sonarr rename updates Explore's TBA tags and strip** by checking that
  series again in the background.
- **A Radarr Rename notification is ignored.** It used to be read as a new
  download and synced the film again.

### Settings

- **Connector settings are grouped** into clearer sections, and Explore's row
  tags share one pill shape.

### Upgrading

- The database migrates itself on start: new tables for title checks,
  TMDB links and stored titles, and a Sonarr message on rename history.
  Nothing to do by hand.
- To get titles for TBA episodes, paste a TMDB API Read Access Token on
  Sonarr's Connection tab. Optional.

## 2.3.2

Quality of life, round two: connection tests that test what you typed,
upgrades you can find, Discord pings, and Discord messages that say what was
synced and how.

### Integrations

- **Test connection tests what is in the form** (issue #63). Sonarr, Radarr
  and Jellyfin used to test only the saved settings, so a freshly typed address
  and key answered "Not configured yet". The test now uses the form's values,
  saved or not, saves nothing, and shows its answer under the fields — "not
  saved yet" when it tested unsaved values. **Unsaved changes** shows beside
  Save. Saving a new address or key tests it straight away.
- **The On/Off switch no longer wipes what you typed**, and switching a
  connector on with nothing saved says so.
- **Clicking through a saved API key no longer deletes it on Save.**
- **On a phone, a page's title and its controls share one row** — "Sonarr"
  and its On/Off switch, Webhooks' Auto-sync and Refresh, Transfers' Refresh.
  Less used actions (Remove duplicates, Retention, Rebuild index) move into a
  "⋯" menu there. Backups' "Adopt old folders" and "unidentified" now sit
  under its description.
- **Integration pages and Notifications lose the line under their title**
  ("Film library manager. Already sends notifications here…", "What needs a
  person: …"), so the content starts higher.
- The activity log gives a failed test's real reason ("Sonarr test failed:
  Not configured yet") instead of always "Could not reach Sonarr".

### Upgrades

- **An Upgrade tag** (issue #25) marks a show, season or film whose remote
  file is newer than the one here — in Explore's list and on the Sonarr and
  Radarr Library tabs, each with an **Upgrade** filter. The episode label reads
  **Upgrade** instead of "Replace" (Explore) or "Different" (Library tab); the
  Replace button keeps its name. Explore's filters wrap onto a second line on a
  narrower desktop instead of hiding **Re-check sync**.

### Settings

- **Rebuilt to match the rest of the app**, in five tabs by task: **Remote
  server** (connection, Auto-connect, login details, fast transfers),
  **Syncing** (auto-sync per library, library folders as remote → local pairs,
  backup retention), **Account**, **System** (test mode, disks) and **Logs**.
  Each topic now lives in one place.
- **New Logs tab with WebSocket diagnostics.** Tiles show at a glance how many
  browsers are getting live updates, how many are on WebSocket, and how often
  this browser had to reconnect. One card lists every session with its real
  transport (it used to say "polling" for everyone), who, how long, and a bar
  counting down to when it closes. This browser is always the first row, with
  Turn on / Keep open / Turn off and its own drops and retries since the page
  loaded. The backend log sits below.
- **Fast transfers: stopped between transfers is green now.** On demand, an
  idle server read "Installed but not running" in amber. It now reads **Ready.
  It starts for each transfer and stops when they finish.** when nothing stands
  in the way of the next start.
- Values from the environment file read as locked text instead of greyed-out
  fields; coloured icons show real states (connected, running, on, test mode).
- **One save model**: switches and choices save as you change them, numbers on
  Enter; an out-of-range number is refused with its range. No more Save
  buttons.
- The tab is in the address (`/settings?tab=logs`). Switch focus rings are
  easier to see.
- The log no longer gets a "Configuration key … not found" warning each time a
  database setting with nothing saved is read.

### Explore

- **Opening Explore brings it up to date by itself.** It shows the last result
  at once, then checks the remote server and swaps in what changed — no
  Re-check needed. A check from the last 2 minutes is reused unless Sonarr or
  Radarr imported something for that library since, so reopening the page does
  not read the remote again and again. Seasons use the same check instead of
  reading the whole remote library on every click.
- **No more trips to Settings when SSH drops.** Explore reconnects with the
  saved login when the session is missing (after a restart) or dead (reset by
  the server — what made "Re-check failed"). When it cannot, it keeps showing
  the last result, says why and how old it is, and offers **Connect** on the
  page.
- **The remote server is never hammered**: one connection attempt at a time,
  growing waits after a failure (30 s up to 5 min), and a refused login is
  never retried by itself, so the server has no reason to ban this address.
- **New: Auto-connect** (Settings → Remote server, on by default). Off: connect
  by hand. The **Auto Connect** button there is now called **Connect**.
- **A file stuck in an extra folder is never "In sync" any more.** An episode
  at `Season 04/episode.mkv/episode.mkv` — invisible to the media server —
  reads **Nested**. Its season and series read **Needs repair** instead of
  Synced, or carry a **Nested** tag beside Partial / Out of sync / Not on
  remote, in the tree and the season list; a **Nested** filter lists them, and
  opening one shows a strip with **Repair** above the list. A sync never
  downloads it again and says why, and Sonarr's **Get** for it now points to
  Repair instead of "nothing to copy".
- **Replacing or syncing away a nested file removes the empty folder it
  leaves**, so the library keeps the shape Jellyfin expects.

### Sonarr and Radarr pages

- **A file in a nested folder reads the same as in Explore.** The episode
  says **Nested** instead of "Not here", the title **Needs repair** (or an
  amber **Nested** tag beside Out of sync), and a **Nested** filter appears
  when any title has one. Opening it says "S01E38 is here, but inside a nested
  folder your media server cannot see" and offers **Repair in Explore**,
  which opens Explore on that season.
- **The pop-up's buttons lead with what fits.** One action is filled: Repair
  in Explore when a file is nested, otherwise Get, then Replace, then Copy the
  series. **Open in Explore** is now an outlined button beside them instead of
  a quiet link, and filled when it is the only way on. Its copy sentences say
  "remote server" for where files come from.
- **Copy the series and Copy the film ask first**, as Get does: what will be
  copied and roughly how big, with **Copy now** and **Cancel**. Nothing starts
  from a single press any more.

### Auto-scanner

- **New: Alert only, and it is the default.** The Sonarr and Radarr
  auto-scanner has a **When it finds something** setting. **Alert only** opens
  a *Missed auto-sync* alert in Notifications — with **Open in Explore** — and
  sends one Discord message per scan, and copies nothing, so a download you
  stopped by hand stays stopped. **Sync it** keeps the old behaviour. Alert
  only also catches syncs that were skipped or cancelled within its **Look
  back (days)** (7 by default, up to 30),
  alerts each folder once, comes back after Dismiss only on a newer import,
  and closes itself once the folder is synced.
- **Open in Explore** on the safety check's alert too.

### Discord

- **Pings** (issue #35). A new **Mentions** tab holds who a message can ping —
  a Discord role, a person, @here or @everyone — each with a Test ping. Each
  webhook can ping people by default, and each notification on the Routing tab
  chooses when it pings (never, on warnings and failures, or always) and whom.
  By default failures, refusals and anything needing a person ping; "Sync
  finished" and other reports do not. Only the chosen people can be pinged: a
  title containing "@everyone" never pings anyone.
- **New: Waiting for a manual sync.** With automatic sync off, a batch waiting
  for someone to press Sync is announced once.
- **Sync messages say what was synced and how**: one line per episode copied
  (with "upgrade to …" when it replaced an older file), the route — ⚡ FAST,
  SSH or SSH FALLBACK — and size and speed.
- **One look for every message.** The line above the title names what
  happened in one upper-case scheme — AUTO SYNC - SONARR, MANUAL SYNC -
  EXPLORE, AUTO SYNC FAILED - SCANNER, SAFETY CHECK - AUTO SYNC STOPPED — and
  every message carries the same footer, `DragonCP v2.3.2`. The safety-check
  message no longer repeats its reason and counts.

### Upgrading

- The database gains one table and four columns on first start; nothing to
  run by hand.
- Nobody is pinged until someone is added on Discord's Mentions tab.
- An auto-scanner that was switched on now alerts instead of syncing. Set
  **When it finds something** to **Sync it** on the Sonarr or Radarr
  Connection tab to keep it syncing.

---

## 2.3.1

Fast transfers work again, and can no longer fail a copy on their own.

### Fast transfers

- **Explore copies work over the fast route again.** Since the remote server
  moved to Debian 13 (2026-08-20), its rsync fails every file of an Explore
  copy over the fast route — "file has vanished", nothing copied — while the dry
  run before it passes. The cause is an rsync security fix (CVE-2026-29518)
  that changes how a server without chroot opens files. Explore now asks the
  fast route for its files from the top of the library; files land where they
  always did. Normal transfers were never affected. No rsync version needs
  changing on either machine.
- **A copy that fails on the fast route finishes over SSH by itself.** Same
  transfer, same backup and partial folders, so files already copied are kept
  and a half-copied one carries on. Not retried after a pause, a cancel or a
  shutdown. The safety check and Explore's dry run do the same, so a broken
  fast route can slow syncing down but cannot stop it.
- **A fallback is never silent.** It opens one **Fast transfers** alert,
  announced once on Discord; later fallbacks add to that alert instead of
  sending more messages. The transfer's log says why in rsync's own words.

### Transfers

- **Every transfer row shows its route** — on the dashboard's Active Transfers
  and on the Transfers page's Activity and History: green **Fast**, blue
  **SSH**, amber **SSH fallback**. Before, only the fast route was marked, so an
  unmarked row could mean SSH, not started, or an old run. Nothing is shown
  while a copy is queued (the route is chosen when it starts) or for runs from
  before routes were recorded.

### Upgrading

- The fast-transfer server was removed from the remote server on 2026-08-22.
  After deploying: Settings → Connections → Fast transfers → **Install**, then
  switch **Use it for transfers** on. See
  [`docs/operations/remote-server.md`](docs/operations/remote-server.md).
- No database migration.

---

## 2.3.0

The release that made DragonCP extensible — outside services are now
**connectors**, each with its own page under a new Integrations section in the
sidebar — and gave every sync one pipeline.

### One pipeline for every sync

- **Every sync now passes the same nine stages** — receive, identify, batch,
  ready check, safety check, queue, transfer, finish, tell — whether a webhook,
  the auto-scanner, a press of Sync, an Explore plan, a restart, a restore or a
  simulation started it. Each stage records what it decided and why, including
  why it was skipped, with its own log lines.
- **Every sync can be read stage by stage on the Transfers page.** Opening a
  transfer shows its sync as nine stage cards where the queued / started /
  completed timeline used to be; picking a card shows what that stage decided
  and why (Sonarr's answers, the safety check's counts) and its log, in plain
  words — "pressed Download in Explore", "No webhook is linked to this sync".
  Syncs that have not started copying are listed on the Activity tab under
  **Waiting to start**, with Sync now or Go now on the row; syncs that ended
  before copying — stopped by the safety check, cancelled, failed — are on the
  History tab. Any sync opens in a side panel with Go now, Sync anyway, Retry
  and Cancel where they apply, and an alert or an episode on the Webhooks page
  leads straight to it.
- **Episodes no longer sync before the season has finished downloading.** A
  Sonarr webhook now waits ten seconds, then asks Sonarr whether anything else
  for that season is still downloading, and asks again by Sonarr's own time
  estimate. A download stuck in Sonarr does not hold the season up; a slow one
  holds it for at most 30 minutes. When Sonarr cannot be asked, the old fixed
  timer takes over — Settings now calls it the **Fallback wait** and says so.
- **A burst of episode webhooks is one transfer, and one arriving mid-copy is
  one more** — queued behind the copy, never a third.
- **A restart no longer loses episodes silently.** A batch waiting to sync was
  held only in memory, so a restart dropped it and nothing said so. Batches now
  live in the database, and nothing restarts by itself: what a restart
  interrupted becomes an alert, with Sync now (which repeats exactly that sync:
  the same folder, single file or Explore list), Mark as done, Mark as wrong
  and Dismiss.
- **Restart goes through the queue and the safety check** like every other
  sync, instead of starting at once. Pressing Restart says so, and a refusal
  says why.
- **Two seasons of one series may copy at the same time; the same season never,
  and a whole-series copy waits for any season copy of that series.**
- **A new scheduled auto-scanner** catches what a lost webhook would have
  missed: on a schedule, it asks Sonarr and Radarr what they imported since the
  last scan and syncs whatever no webhook delivered. An import counts as synced
  only once a copy that started after it has finished. One switch per service on its
  integration page, off by default, where a card shows when it next scans, what
  the last scan found, and a Scan now button. It never fetches the whole
  backlog.
- **Alerts, on a new Notifications page.** Anything that needs a person — a
  sync the safety check stopped, a failed transfer, a download stuck in Sonarr,
  a restart that interrupted a sync — opens an alert with the actions that fit
  it: Sync now, Retry, Sync anyway, Mark as done and so on. The Notifications
  page lists them, open and closed. The bell in the header now leads there and
  lights up when something is waiting for you — it used to light up for every
  webhook still pending — and the sidebar shows how many. An episode or movie
  the safety check stopped reads **Manual** on the Webhooks page instead of
  Pending.

### Backups

- **In test mode, the Backups page says its deletions are real.** Test mode
  rehearses syncs, restores and repairs, but deleting a backup, the retention
  clean-up and adopting old folders act on the real backup folder — which a
  test instance set up beside production shares with it. A banner says so, and
  each of those confirmations shows a red "This WILL delete real backups"
  notice whose button stays off until its tick-box is ticked.

### Integrations

- **New Integrations section** in the sidebar, with one page per connector.
  Discord, Sonarr, Radarr and Jellyfin are there today; adding another is a
  single file on the server, and it appears in this menu on its own.
- **Discord now supports several webhooks**, each with a name you choose. One is
  the default.
- **Every notification can be pointed at a specific webhook.** A new
  Routing tab lists all ten announcements DragonCP makes — sync finished,
  sync failed, rename finished, old backups deleted, automatic sync refused,
  sync may have been skipped, synced without a stuck download, auto-scanner
  found something, Sonarr or Radarr not answering, background job failing —
  each with a destination and an on/off switch. Anything left on "use default"
  goes where the default webhook points, so a notification added in a future
  version arrives instead of shipping silent.
- **A new Activity tab shows the last hundred messages** and what happened to
  each: delivered, failed with the reason, or held back and why. Answering "why
  didn't I get told about that" previously meant reading the server console.
- **Each webhook has its own Test button**, so a test proves *that* webhook
  rather than whichever one happened to be saved.
- **Sonarr, Radarr and Jellyfin can be connected and tested.** Sonarr decides
  when a season is ready to sync, and the auto-scanner reads Sonarr and Radarr;
  Jellyfin is connected but nothing reads it yet.
- **The Sonarr and Radarr pages were rebuilt to be read at a glance.** The
  Library tab shows small posters — three across on a phone — each with one
  state (Out of sync first) and a line like "Sonarr 1 · here 7". A new episode
  on Sonarr beside older ones here reads Out of sync: the first build of the
  tab called that Synced, because every season held *some* file here. Clicking
  a title opens it in a pop-up: one sentence on what is missing and a **Get
  S01E08** button that copies just that file (through Explore, with a one-line
  check of what will move), each season's episodes as not here, different,
  here, only here or not downloaded, and a **History** tab listing what
  Sonarr did to the title beside what DragonCP did about it, with what is still
  not done marked. History reads like
  Sonarr's own — series, 1x08, episode title, quality, custom formats — with
  filters for imported, grabbed, deleted, failed and renamed; Queue says what
  each download is doing in plain words. Every integration page now has the
  same tab bar as Transfers and Webhooks, with counts.
- **Your existing Discord setup is carried over automatically.** The webhook you
  had becomes a destination called "Default", nothing is re-routed, and messages
  keep going exactly where they went before.

### Fixed

- **Test mode now covers Explore's Repair.** With test mode on, Repair reports
  what it would move, delete or replace and leaves every file where it is;
  before, it changed the library for real.
- **A dry run that could not run no longer counts as safe.** When rsync could
  not reach the media server, or the folder was missing, the safety check saw
  an empty list of changes and let the sync through. It now stops the sync and
  shows the error that caused it — a host name that could not be resolved, a
  folder that is not there.
- **The Transfers page shows who started each transfer, and the fast route.**
  The transfer lists never sent either, so every transfer said "not recorded"
  for who started it and the Fast badge never appeared.
- **A copy cut short by a restart is no longer reported as a success, or as a
  failure nobody saw.** When DragonCP restarts during a copy and cannot tell how
  rsync ended, the transfer now says "Result unknown" and an alert asks you to
  check the folder, with Retry and Mark as done.
- **A queued transfer that cannot start now says so.** When the queue started a
  waiting transfer and it failed at once (no backup folder, or rsync refusing
  to start), its episodes stayed "syncing" and nothing was announced. Its sync
  now ends failed, with "Sync failed" on Discord and an alert offering Retry.
- **Deleting a waiting transfer no longer blocks its folder.** A queued or
  paused transfer deleted from the list kept its place in the queue until the
  next restart, so later syncs to the same folder waited behind nothing. It is
  now cancelled first.
- **A movie waiting for its folder says so.** A movie webhook whose transfer
  moved from waiting for a slot to waiting for the folder kept saying it waited
  for a slot.
- **A rename notification no longer holds up Sonarr.** The Discord message was
  posted inside the HTTP request Sonarr made, so Sonarr waited up to ten seconds
  for Discord to answer. Messages are now delivered in the background.
- **A very long title, path or error no longer costs the whole message.**
  Discord rejects a message outright when any field runs past its limit, and
  nothing enforced those limits before.
- **A failed send no longer prints the webhook URL to the log.** A Discord
  webhook URL is the credential; it is now redacted everywhere it could surface.
- **A Discord destination must be a Discord address.** The server posts to
  whatever is stored, and previously that could be anywhere.
- **Rate limiting is handled.** A message refused for arriving too fast is
  retried once, after the wait Discord asks for.

### Removed

- The Discord card on the Settings → Automation tab, and the
  `/api/discord/settings` and `/api/discord/test` endpoints. The Automation tab
  links to the new page.

---

## 2.2.0

The release that put the version number back in service — it had been stuck at
2.1.4 while three hand-maintained copies of it drifted apart.

### Backups

- **Deleted backups are now accounted for.** Every deletion records the versions
  themselves — title, size, and the full path on both the library and the backup
  side — written *before* anything is removed, because afterwards there is
  nothing left to read. Previously the automatic cleanup left only a count.
- **An automatic cleanup announces itself**, over Discord and with a banner on
  the page. It is the one deletion nobody asks for, so it comes and finds you
  rather than waiting to be discovered.
- **New History tab** listing what was kept, restored and deleted, with the full
  paths of every file each entry touched, filterable down to just deletions.
- **Versions created by a sync or an Explore repair are recorded too**, so the
  trail can say where a backup came from as well as where it went.
- **Full paths across every modal and list.** The delete confirmation is the one
  that mattered: it used to show a friendly label and a size, and nothing else,
  for the only action on the page with no undo.
- **The version panel was reworked** — it leads with what the library holds now,
  labels its three actions instead of showing bare icons, and keeps its own
  selection instead of pooling it with the list behind.
- Restore states its two paths as one swap: the shared folder printed once, the
  two filenames aligned beneath it.

### Explore

- **Three views replace the compact/comfortable switch**, which only changed row
  height. *List*, *Compare* and *Quality* each answer a different question.
  Compare puts local and remote side by side — the table had been collapsing
  both sides into one value and hiding the difference the page exists to reveal.
- **Quality reads both file names** and reports resolution, source, codec, group
  and the size difference, with a line saying which way a sync would move the
  quality. This is the question the `Upgraded` label raises and never answers.
- **The sync and repair previews show whole paths** instead of a truncated
  basename behind a hover, on both ends of a move.
- **Backup counts load with the selection**, so the badge answers before the
  click rather than after it.
- Browse Media has an icon that reads at nav size.

### Fixes

- **Hashed assets are served from cache.** A contradictory `no-cache` overrode
  the one-year policy, so every asset was revalidated on every page load —
  invisible on a LAN, a round trip per asset over a tunnel.
- **The backup list has a stable order when captures tie.** A season sync writes
  several versions in the same millisecond, and the list had nothing to break
  the tie, so the same page reloaded twice could show them in a different order.
- **The delete preview no longer crashes** when the server answers without file
  detail.
- **Fixed a source-detection bug** that dropped the source tag from every
  `Anime Dual-Audio WEBDL-1080p`-shaped name.

### Under the hood

- `VERSION` at the repository root is the single source of the version number.
  `config.py`, the Vite build and `frontend/package.json` all read or match it,
  and `tests/test_version.py` fails the build if a copy reappears or drifts.
- The running server reports its version on `/api/runtime/status`, and the
  navbar shows that rather than a number baked into the bundle.
- **A tab left open across a deploy now says so** and offers a reload. Assets
  were already busted by content hash, so a reload always landed on the new
  build — the gap was the session that never reloads and keeps running old code
  against the new API.

---

## 2.1.4 and earlier

Not recorded here. This file starts at 2.2.0; earlier history is in the git log
and on the pages under [`docs/`](docs/README.md).
