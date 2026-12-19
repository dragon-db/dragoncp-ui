# Media index

Every show and film folder on the media server, whether Sonarr or Radarr has
it or not, each with its TMDB id; and every video file in them, with a
history of what DragonCP did to it. Built in TASK-034 (steps 0, 1, 1a, 1c,
1d and 2b). What is still to build is in `planning/media-tools-next.md`
(local only).

## Where it is

Its own page since 2026-11-29: **Library → Media index** in the menu
(`/media-index`), on a phone in the menu sheet. It was a Settings tab for two
days; `/settings?tab=index` redirects here. It moved because it is used, not
set up once, and it covers all three libraries (operator, 2026-11-29).

| Address | Opens |
| --- | --- |
| `/media-index` or `?tab=titles` | Library on Titles |
| `?tab=files` | Library on Files |
| `?tab=files&title=<id>` | Files, only that title's (a title's **Open its files** links here) |
| `?tab=files&q=<text>` | Files, starting with that search |

## The page (2.3.6)

One page, three parts, top to bottom (approved 2026-12-06 from the local
`demo/media-index/final.html` render). No side panels: every detail opens in
one pop-up in the middle of the screen, which rises from the bottom on a
phone.

1. **Needs you.** One card per thing to look at, side by side and the same
   height in each row, the button at the bottom right: files moved, new,
   gone or changed outside DragonCP (one card per kind and library, from the
   last Check files), one show in two folders, titles that need a TMDB pick.
   Each card names the show or folder it is about and shows its poster when
   the title is known. **See …** opens the pop-up: DragonCP's list on the
   left, what happened in the middle, the disks (or TMDB) on the right, with
   the folder or file names and the changed part in colour, then the one
   action in a footer that stays in view. When nothing is left, one line
   says "Nothing needs you."
2. **At a glance.** Three cards: **Shows and films** (with Scan folders),
   **Video files** (with Index files, then Check files, and Stop while it
   runs) and **Space used**, each split into Movies, TV and Anime. A running
   job shows a progress bar on its card; "What does … do?" opens a short
   explanation with the last run's outcome.
3. **Library.** Two tabs, **Titles** and **Files**, described below.

**Order of work:** Scan folders first, then Index files. Index files links
each file to its title by folder, and makes a local-only title for a folder
the scan has not seen.

## Titles and Scan folders

The **Shows and films** card shows how many titles have a folder here, how many of those
Sonarr/Radarr also list and how many are only here, how many have a TMDB id, how many need a person to
pick one and how many are not looked up yet, plus one line about the last
scan. **Scan folders** runs in the background and cannot run twice; while it
runs, the card says which pass it is on and counts the TMDB lookups.

1. **Catalogues.** Sonarr's and Radarr's title lists, one request each when
   they are connected (the Library tab's Refresh does the same read). Every
   Sonarr series and Radarr film comes with its TMDB id.
2. **Folders.** One listing of each library folder; no file is opened and
   nothing reaches the remote server. A Sonarr/Radarr title learns its folder;
   a folder they do not list becomes a local-only title; a title whose folder
   is gone forgets it. A library folder that reads as empty is treated as an
   unmounted disk and left alone.
3. **TMDB.** Titles with a folder and no TMDB id: a Sonarr title by its TVDB
   id, anything else by a search on the folder name. A result is taken only
   when it is the one result with the same name and year. Each title is
   searched once; a search TMDB did not answer is asked again next scan.
   Needs the TMDB key on Sonarr's Connection tab; without it the card says
   so and this pass is skipped.
4. **Posters.** Every match in pass 3, and every pick by hand, keeps the
   poster TMDB sent with it, so most titles need nothing more. A title
   matched another way (a Sonarr or Radarr id, or before posters were kept)
   gets one read of its TMDB entry, once; a title TMDB has no poster for is
   remembered as having none. Posters TMDB did not answer for get a second
   round 30 seconds after the first ("Trying missed posters again"); any
   still missed stay "not looked up", the last-scan line counts them, and
   the next scan asks again. Skipped without a TMDB key.

**How the scan treats TMDB.** One request at a time for the whole app, at
most 4 a second (TMDB's ceiling is about 40), and answers are reused for an
hour. A read with no answer, or a 5xx, is tried up to 3 times, 2 then 5
seconds apart: from the media server TMDB's connection is sometimes cut
during the secure handshake. A 404 or a refused key is never tried again.
A 429 pauses every TMDB request in the app for TMDB's Retry-After (10
seconds when it names none); when that is longer than 30 seconds, reads
answer "TMDB asked us to slow down" without asking. The TMDB and poster
passes stop on a refused key, on that answer, and after 3 reads in a row
with no answer.

**Library → Titles** lists every title with a folder on the media server,
100 at a time with **Show N more**, as a **List** (the default) or
**Posters**. The list sorts by Name (A to Z), Files or Size (biggest first)
from its column headings; Posters has a sort menu that adds Year (newest
first). The view and the sort are remembered in this browser. Each row shows
the poster, the name with a tag when it needs something (Needs a pick, In
two folders, Not looked up), the folder, its library, who knows it (Sonarr,
Radarr or Only on the media server), its files and size, and a **TMDB** link
that opens the title on TMDB in a new tab, or Pick one, No match or Not on
TMDB. On a phone the columns fold into lines under the name.

**One show in two folders.** A TMDB entry belongs to one title. When a
second folder here turns out to be the same show (Sonarr's TVDB id, a clear
name match, or a pick says so), the folder that lost the match is not left
as "Not looked up": Needs you shows **One show is in two folders**; its pop-up names
both folders and the TMDB show, and says what to do (move the files into one
folder on the media server, then Scan folders; if they are different shows,
pick the right one for the folder with the wrong match). Both rows say
"Same show as …", the **In two folders** filter lists both, and the card is
not green while any is left. The pick window marks a result another folder
already has ("Already the match for …") before it is picked, and a pick
that takes a match away says so. A pick never moves files: DragonCP has no
way to move files between title folders. After moving them by hand, Scan
folders sorts the titles out, and **Check files** lists the moved files
with a **Record** button (Files tab, below).

**Titles only in Sonarr or Radarr** (wanted, still downloading, or not synced
yet) are kept in the same table but not shown here, not counted on the card
and given no poster; the table's `presence` column says which is which
(`local` or `arr_only`). The Library tab lists them as not here yet, a new
download's webhook needs the row before any file arrives, and Seerr's
arrivals find a sync started by hand through it. A title shows up here as
soon as its folder does: after its first sync, or the next Scan folders.

**Posters.** Each row starts with the title's TMDB poster (from a 92 px wide
picture; Posters view and the pop-up use a larger one), or a film or TV mark
when there is none: no TMDB id yet, TMDB has no poster, the poster pass has
not reached it, or the picture does not load. The browser fetches the
pictures straight from TMDB's image host, only for rows on or near the
screen, and sends the image host no referrer. Nothing is stored on the media
server but the poster's path.

- **Filters**, each with its count: Need a pick, In two folders, Not looked
  up, Matched, Not on TMDB (each only when it holds a title), All. The list
  opens on All; **Show both in the library** and **Pick them in the library**
  in a Needs you pop-up open it on In two folders or Need a pick. The counts follow the search and the library, not the
  filter.
- **Search** matches the folder, the title, the TMDB name, or a TMDB id typed
  as a number. `%` and `_` are plain characters. **Library** narrows to
  Movies, TV or Anime.
- **A title** opens its pop-up: poster, folder, who knows it, its TMDB
  match and who made it, files and size. **Open its files** shows the Files
  tab with only that title's files; **Open on TMDB** opens TMDB in a new tab.
- **Pick on TMDB** (no TMDB id) or **Change match** (has one) turns the
  pop-up into a search, the folder's name first. Each result shows its poster, and the window's header shows
  the current match's. **This one** saves the pick; a person's pick replaces any
  other match and nothing automatic replaces it. **Not on TMDB** stops the
  scan asking. **Search again** (after a pick by hand, or Not on TMDB)
  forgets that answer so the next scan looks it up. These need the TMDB key;
  without it the buttons are not shown and the scan card says why.

Measured on the test database (2026-11-27): 414 folders, all 250
Sonarr/Radarr titles matched from their own lists, 185 local-only folders
left for the TMDB search.

## Files, Index files and Check files

**Files** is the master media table: every video file under the Movies, TV
and Anime folders (`media_file`, see
[the schema](../../reference/database-schema.md#master-media-table-in-full)).
The **Video files** card shows how many files there are, per library, and
which libraries are not indexed yet; **Space used** adds up their sizes.

- **Index files** fills a library the first time: one walk of its folder, a
  `stat` and a 2 MiB read per file (the quick fingerprint and the MKV segment
  id), on the media server's own disks. It runs in the background, cannot
  run twice, shows "Reading files: N of M", waits while a sync is copying and
  can be stopped (files already read stay). Measured 2026-11-27: Movies, 234
  files (1 TB), in 9 seconds.
- Once every library is filled the button reads **Check files**: a `stat` of
  every file compared with the table, which reads no contents and changes
  nothing. What it found goes to **Needs you**, one card per kind and
  library: files moved (same inode, size and time under a new name), new on
  disk, gone from disk, and changed since recorded. The pop-up lists up to
  50 of each with the full count; moves are grouped by folder.
- **Record** in the pop-up (built 2026-12-05, TASK-034 step 2b) has the
  table take what the disk shows for every file of that kind in that
  library, not only the 50 listed. It asks once more in the pop-up's footer
  (Yes or Cancel), counts up while it runs, then says what was recorded and
  offers the next card. It lists the disks
  again first and records nothing if the list is no longer the one shown
  ("The disk changed since the check": the list is then the fresh one). The
  check hands out a fingerprint of each list (every path, plus the size and
  time of each file on disk) and Record hands it back, so a file swapped for
  another since the check is caught even when the count is the same.
  Each file is looked at once more and skipped if it is no longer as the
  check saw it. Then every library is checked again, so the list empties.
  **Record N moves** keeps each file's row and history under its new name
  and the title of its new folder (a show folder renamed by hand keeps all
  its files' history). **Add N files** reads each new file as Index files
  does. **Mark N files removed** keeps their rows and history, marked
  removed; a file that comes back is listed as new and adding it carries
  its history on. Do it only when the files are really gone, not on a disk
  that is not mounted. **Record N changes** reads each file again for its
  new size and fingerprint. Every recorded file gets a history line
  "Corrected", by the admin who pressed it, saying what happened outside
  DragonCP. Only the table changes, so it also works in test mode. The
  pop-up says how many were recorded or why none were.
- A library folder that reads as empty is not trusted (an unmounted disk).

After the first fill the table is kept up to date by the features that change
files, each writing the file's row and one history line together:

| When | History line |
|---|---|
| A sync or an Explore download finishes (after Backups has filed what it displaced) | `arrived`, `replaced` (same name), `upgraded` (new file for the same episode: the same row moves), `removed`; files still there get the sync's time |
| An Explore run that only removes files, and an Explore repair | `removed`, `renamed` |
| Edit tracks, Undo | `edited`, `undone` (back to the state before that edit) |
| Sonarr's rename webhook, Explore episode titles, Apply all ready, rename Undo | `renamed` |
| Restore from Backups | `restored` (the row of the file it replaced moves to it) |
| Explore's Local view (2.4.3): rename, cut and paste, merge | `renamed`. The row and its history follow the file, into another title or another library too (the row's library changes; the history line notes both) |
| Explore's Local view: copy | `arrived`, for a new row |
| Explore's Local view: delete | `removed`, with a link to the backup when it was kept |

**Only what the disk shows is recorded** (2026-11-29). A sync is blamed for
a file only when the file is on disk, its rsync log names it, and the file
changed on disk (its inode change time) after the run began; a file named in
the log but untouched, as in a dry run, is left for Index files or the
check. A removal needs the file gone and either rsync naming the delete or
Backups holding the copy from that run; a missing file without that proof
(an unmounted disk, a folder that is not there) stays as it was. A removal
by Explore or a repair is recorded only once the file is gone, and a rename
only once the old name no longer holds the file. An Explore run that only
removes files adds nothing. A record never fails the feature that made it.
What's inside also keeps each local read in `media_file_metadata` until the
file changes.

**Test mode** records no change to a file: syncs, Explore downloads and
removals, renames, Edit tracks and Restore all rehearse, so none of them
writes a history line or a "last synced" time. Index files, Check files and
its Record buttons, What's inside's cache and Scan folders only read the
disks and work as normal, so a test instance can fill, check and correct
its table. The card says so.

**Library → Files** lists every file, 100 at a time with **Show N more**,
sorted by library and path. Each row shows its title's poster, the episode,
the file name, its folder, its library, a tag when it was edited or
removed, its newest history line with the time, and its size.

- **Filters**, each with its count: **Here** (not removed; the list opens on
  it), **DragonCP changed** (here, and with any history line after the first
  fill's *Found here*: what a sync, Explore, Edit tracks, a rename or a
  restore did), Edited, Removed and **Named TBA** (each only when it holds a
  file), All. On a test instance DragonCP changed stays at 0, because a
  rehearsal changes no file. **Named TBA** is every episode whose name still
  has TBA where its title goes (`media_file.placeholder`); Explore's TBA tags
  count the same list, see
  [Renames](../renames/README.md#where-the-count-comes-from). A file renamed
  outside DragonCP stays in it until Check files records the move.
- **Search** matches part of the path inside the library (folder or file
  name). **Library** narrows to one library. Opened from a title, a line
  says whose files these are, and **Every title** goes back to all of them.
- **A file** opens its pop-up: where it is now (here, edited, removed), size,
  title, when it was first recorded, last synced and last checked, then its
  history newest first. Each line says what happened (Found here, Arrived,
  Replaced, Upgraded, Tracks edited, Edit undone, Renamed, Removed, Restored),
  when, by whom, the old path after a rename or upgrade, a size change, and
  the transfer, Backups copy or edit it came from.

## Behaviour worth knowing

- **Nothing on this page reaches the remote server.** Scan folders asks
  Sonarr, Radarr and TMDB and lists folders; Index files reads the media
  server's own disks. Both lists read only the database.
- **Each DragonCP records only its own syncs.** Two instances on the same
  media folders (a test instance beside production) keep separate
  databases. A file the other one synced shows up in this one's Check files
  as new, and Record labels it "Put here outside DragonCP". Only this
  instance's database changes. Its pause while a sync copies also sees only
  its own syncs.
- **The lists poll only while a scan or the index runs** (every 3 seconds),
  then read once more when it finishes. Otherwise they read on opening and
  after a pick.
- **API:** `GET /api/media-titles/list`, `GET /api/media-files/list` and
  `GET /api/media-files/<id>` in [the API reference](../../reference/api.md).
