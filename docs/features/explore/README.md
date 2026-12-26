# Explore

Explore compares your **local** library against the **remote** one and turns the
difference into a plan you review before anything is written. It replaces the
old Browse Media page, which walked the remote server and guessed at sync state
from transfer timestamps.

Last updated: 2026-12-24

## The idea in one paragraph

Sonarr and Radarr keep the remote library current and webhooks pull most of it
down automatically. Explore is for what the automation missed. It reads both
libraries as lists of files, gives every media file an **episode identity**
(`S01E23`), and labels each one: in sync, nested, missing, upgraded, or
local-only. Every badge, count and action on the page comes from those five
labels.

## Two views: Remote and Local

Since 2.4.3 every Explore page has a **Remote | Local** switch, and the two
views split by what they are for (operator, 2026-12-17):

| | Remote | Local |
| --- | --- | --- |
| Answers | What can I get from the remote server? | What do I have? |
| Lists | Only the titles the remote server has | Every folder on the media server |
| Does | Compare, sync, download, replace, dry run, past runs, put a backup back | Cut, copy, paste, rename, delete, and everything that changes a file |
| Tools | What's inside (both copies), episode titles | What's inside, Edit tracks, Repair, episode titles |

Each view starts with one list. Search, filter and sort it, then open a title
to see its contents. On a wide screen the list stays beside the files. The
arrow above the files returns to the full list. When the remote server is
unavailable, Explore shows the last saved comparison if there is one.
**Open Local** on an empty Remote list takes you to the media server.

On wide screens, the library, server, search and filters share one toolbar.
When space is tight, the filters become a menu. On phones, search and filters
sit below the library switch and disappear while you browse a folder. In
Local, the open folder has a search of its own there.

In Remote, use the arrow beside a show to see its seasons, or **Expand all**
to see every season in the list. The lines connect each season to its show.
The active branch turns violet. Click the line to collapse that show.
Each season has its own sync status, even when the list sits beside the files.

**Reading the markers.** Gold **Partial** means some files match and
others are missing or have a different version on the remote server.
Rose marks **Out of sync** and files to **Download**. Orange flags nested
files that need repair, blue marks upgrades and lilac marks **TBA** episodes.
For example, **TBA 2 ready** means two episodes can get their real titles now.
A green **Synced** title can still have episodes named TBA.

Until then the Remote view listed every title on either side: 311 of the 418
titles in it were **Not on remote**, and Repair and Edit tracks, which only
touch local files, sat in a view named after the other server.

What changed in the Remote view:

- A title the remote server has nothing of is no longer listed, and the **Not
  on remote** filter is gone. Such titles are in the Local view, which has an
  **Only here** filter. When the remote server has nothing of a whole library,
  the list says so and how many titles are in the Local view.
- **Repair** and **Edit tracks** moved to the Local view. A title with nested
  files still reads Nested here; its strip and its warning say **Repair in
  Local** and open the Local view on that folder.
- A link to a title the remote server does not have (from a Sonarr or Radarr
  title, or an alert) opens that title in the Local view.

The rest of this document describes the Remote view. The Local view is in
[File manager](../storage/file-manager.md), and sending files to it from your
own device is in [Uploads](../storage/uploads.md).

## Where it lives

| Concern | File |
| --- | --- |
| Filename → episode identity | `services/explore/identity.py` |
| Both libraries as flat file lists | `services/explore/inventory.py` |
| Lining them up and labelling | `services/explore/compare.py` |
| Turning a comparison into an operation + verdict | `services/explore/planner.py` |
| Carrying a plan out | `services/explore/executor.py` |
| Keeping the files a plan supersedes, once the copy has ended | `services/backup_engine/intake.py` (`expect`, `settle_transfer`) |
| Handing each season to the sync pipeline | `services/explore/executor.py` (`_sync_request`), `services/sync_engine/engine.py` |
| Snapshots, plan tokens, per-file outcomes | `services/explore/store.py` |
| Repairing files stranded a level too deep | `services/explore/repair.py` |
| The facade the routes call; how often the remote is read | `services/explore/service.py` |
| The SSH session to the remote server: reconnecting, and never hammering it | `services/remote_session.py`, `ssh.py` (`is_alive`, keepalive) |
| Endpoints, rate limiting, status codes | `routes/explore.py` |
| The rsync command for a plan | `services/transfer_service.py` (`_start_explore_rsync`) |
| Page, tree, table, inspector, review dialog | `frontend/src/components/explore/`, `frontend/src/components/pages/explore.tsx` |
| What's inside one file, and how two copies are compared | `frontend/src/components/explore/file-details-dialog.tsx`, `frontend/src/lib/media-details.ts`; reads through [media tools](../media-tools/README.md) |
| The nested and TBA strips, drawn by both views | `frontend/src/components/explore/tool-banners.tsx` |
| Episode titles: the review, the TMDB link, Apply all ready (both views) | `frontend/src/components/explore/use-title-renames.tsx` |
| Repair, Edit tracks and What's inside from the Local view | `frontend/src/components/explore/use-local-tools.tsx` |
| Thread-line geometry | `frontend/src/index.css` (`.explore-*`) |

## How the comparison works

1. **One ssh command** walks the whole remote library and returns every path,
   size and mtime. Records are NUL-separated with the path last, so a filename
   containing a tab or newline cannot forge entries.
2. **A directory walk** does the same locally (~65 ms for 7000 files).
3. **Episode identity** comes from the `S01E23` anchor. This is what lets an
   upgrade be recognised: the same episode under a different filename is a
   replacement, not a new file to sit alongside the old one. Which episodes a
   name holds is one rule for the whole app, see
   [Sync Engine](../sync-engine/README.md#which-episodes-a-file-holds). A
   local file that holds several episodes (a double, a range) is replaced only
   when the plan brings every one of them; when it brings fewer, the new file
   lands beside it and the plan says so (2.4.6).
4. **Seasons pair by number, not by folder name** — the library contains both
   `Season 01` and `Season 1`, and `Specials` is season 0.
5. **Roll-up**: a season with nothing missing and nothing upgraded is Synced;
   some present is Partial; none present is Out of sync. **A series' status
   covers all its seasons**, not just the newest.
6. **Upgrade is a tag, not a status.** A series, season or film with at least
   one upgraded file carries a sky **Upgrade** tag beside its status, and the
   episode's own label reads **Upgrade** (the action that fetches it is still
   called Replace). It is a tag because one series can be missing an episode
   and have an upgrade for another; "Partial" alone could not say which. The
   **Upgrade** filter lists every title with one, however old — as of the last
   Re-check sync.
7. **A file in a nested folder is never In sync** (2.3.2, operator,
   2026-10-21). Below the season folder means the media server cannot see
   it, so the episode reads **Nested**, not In sync, and nothing is
   downloaded again — the file is here; [Repair](#repairing-misplaced-files)
   moves it. A season or series that would otherwise be Synced reads **Needs
   repair**; Partial, Out of sync and Not on remote keep their status and gain
   an orange **Nested** tag, the way an upgrade gets its tag. See
   [Nested files on the page](#nested-files-on-the-page).

### "Not on remote" is an answer, not a gap

Since 2.4.3 a whole title in this state is not listed in the Remote view at
all (see [Two views](#two-views-remote-and-local)); it is in the Local view.
The status still appears on a season the remote server has nothing of, inside
a title it does have, and it is still what the comparison stores.

The fourth status is the one that confuses people. It does **not** mean the
comparison has not run — it means the comparison ran and found the remote holds
no episodes for that title. There is nothing to measure the local copy against,
so it can be neither Synced nor Out of sync, and re-checking will say the same.

Two ways to get there: the title is not on the remote at all, or its folder is
there and holds no media. Both are real — one library has a season folder on the
remote containing a single `folder.jpg`.

It is a common state, not an edge case: in the current library it covers 165 of
202 movies, 74 of 85 TV series and 64 of 82 anime, because the local library is
far larger than the remote. Rows in that state report **your** file count and
size rather than the remote's zeroes, and the actions panel explains why there
is nothing to compare.

The wire value is still `NO_INFO`; only what it is called on screen changed. It
used to read "Not checked", which said the opposite of what had happened and
sent people looking for a button to press.

Results are cached and timestamped. The page paints the saved result at once and
then checks the remote by itself — see [Keeping it current](#keeping-it-current).

## Keeping it current

Since 2.3.2 (operator, 2026-10-20) opening Explore brings it up to date without a
button, and repeated opening does not read the remote again and again.

1. **The page opens on the saved result**, instantly, then asks the server to
   check (`GET /explore/tree/<lib>?check=auto`). A small label beside Re-check
   says "Checking remote…", then "Checked just now" (or "3 min ago").
2. **One walk answers for two minutes.** A walk of a remote library from the
   last 2 minutes is reused — unless Sonarr or Radarr has sent an import webhook
   for that library since, which is the moment the remote changed. Even then a
   walk less than 15 seconds old is reused, so a burst of webhooks during a
   season pack does not make every click a walk. An anime import does not
   count against TV Shows.
3. **This disk is read every time.** It is a local walk (~65 ms) and where syncs
   land, so a finished copy shows at once even when the remote walk is reused.
4. **Series and seasons use the same walk.** Opening a season used to walk the
   whole remote library each time (production: 60 season opens, 60 walks, 5 of
   them refused as "too many"). Now it reuses the library's walk on the same
   two-minute rule, and the season answer carries its `checked_at`.
5. **Re-check always reads the remote**, except when a walk finished less than
   10 seconds ago or is still running — then it shares that one.
6. **One walk at a time per library.** A request that arrives during a walk
   waits for it and shares its result: two tabs, or a double click, are one
   walk.
7. **Plan, Dry run, Download, Replace and Sync still read the remote fresh
   every time.** A plan is never built on a reused walk.

The cost being saved: one walk is one `find` over the library, median 0.5 s
and at most 1.8 s on production (22 Re-checks measured, 2026-10-20).

### The SSH session

Explore reads the remote over one SSH session, shared by everyone. Before
2.3.2 it was opened only by Settings → Auto Connect, was gone after every
restart, and was believed open after the server had reset it — so Re-check
failed at once with "Re-check failed" (production: 9 times; "Connection reset
by peer" on 2026-10-19). Now (`services/remote_session.py`):

- **Before every walk the session is checked for real** — the transport is
  asked, not a flag set once at connect time.
- **A missing or dead session is reopened with the saved login**, if
  **Auto-connect** is on (Settings → Remote server; on by default). A walk that
  fails because the session died under it is retried once on a fresh one.
- **Keepalive every 30 seconds**, so an idle session is not dropped.
- **It never hammers the remote server** (operator, 2026-10-20): one connect at
  a time, whoever asks; after a failed automatic attempt the next waits 30 s,
  then 1, 2, 4 and 5 minutes; a refused login or a host key that does not
  match stops automatic attempts until a person connects; a person's own
  presses are spaced 60 s after a refused login and 10 s after anything else.
  A failed login is what gets an address banned, and a ban would stop every
  sync. rsync and the fast transfer server's set-up use their own SSH and are
  not affected.
- **When the remote cannot be read**, the page keeps the saved result and an
  amber strip says why and how old it is, with **Connect** on the page — greyed
  out with "Connect at 12:01:30" while the spacing above applies. The label
  beside Re-check reads "Offline". The old full-page "Remote browse session
  required" is gone.
- **With Auto-connect off**, nothing connects by itself: the strip says so, and
  Connect (here or in Settings) is how to open the session.

### Deliberate: local-only files do not break "Synced"

Holding everything the remote holds is what Synced means. Files the remote has
since dropped are reported as their own count, tagged **Kept here**, and left
alone.

### The media server keeps what the remote drops

The remote server is where media arrives. The media server is where it is kept.
Once an episode has been copied here, deleting it on the remote (to free space
there) changes nothing here: that is the expected state, not a difference to
settle.

So nothing on this page acts on a file that is here and not on the remote:

- no sync, download or replacement lists it, moves it or counts it;
- it does not change the status, and no safety check weighs it;
- the review says how many there are ("3 files kept only here are left as they
  are"), so a longer local list beside "Synced" is not a puzzle.

Until 2.4.0 a sync listed these files as removal candidates (moved to Backups
after review), with a second button, *Download & replace only*, that skipped
them. Both are gone: there is one kind of sync, and it never removes.

The one local file a plan moves is the copy an arriving file takes the place of
(an upgrade, or a file you ticked and asked to replace). It goes to Backups
once the new file has arrived (2.4.6): download first, keep after.

## The operations

| Operation | Does | What it moves to Backups |
| --- | --- | --- |
| **Sync series** | Brings every season up to date as one plan, grouped by season | Only a copy an arriving file replaces |
| **Sync seasons** | Brings the ticked seasons up to date as one plan | Only a copy an arriving file replaces |
| **Sync season** | Brings one season up to date | Only a copy an arriving file replaces |
| **Download** | Copies the ticked episodes, `--ignore-existing` | Nothing |
| **Replace** | Brings the remote file, then keeps the local one in Backups | Only the ticked episodes |

A sync computes, per episode: download what is missing, and replace what changed
(the old file goes to Backups once the new one is here, so no duplicate). A file kept only here produces no
action. It does **not** use `rsync --delete` — rsync is handed the plan's own
file list, so it cannot remove anything, artwork and subtitles included.

**One review, one transfer per season.** A transfer in this application *is* a
season folder: it is what the queue locks on, what a webhook produces, and what
history and backups are keyed by. So a five-season series sync is not one large
run — it is five ordinary ones. They land on distinct destinations, so the queue
runs them in parallel up to the queue's limit (3 over SSH, 2 on the fast
transfer server) instead of pushing
one run through every season in turn, and each shows its own progress.

The *plan* stays whole: one verdict, one set of safety checks, one review
grouped by season. Only the execution fans out.
Ticking several seasons behaves the same way — the plan covers what you ticked,
and each ticked season becomes its own transfer.

A season with nothing to do produces no transfer at all, and that includes a
season holding only files the remote has dropped.

Because each transfer is rooted at its own pair of season folders, a season
spelled `Season 01` on the remote and `Season 1` locally needs no special
handling: the run reads from one and writes into the other, and the file list is
bare filenames that cannot recreate a folder. See the naming note below.

**Each season's transfer is a sync like any other.** Since 2.3.0 an approved
plan hands every season to the sync engine as an *Explore* sync
([sync engine](../sync-engine/README.md)), and waits for the engine's answer
(`submit(..., wait=True)`). The run records what the review already
checked instead of running a second dry run — "Explore’s review checked this
before it started: 4 files to download, 1 local file moved to backups first."
(the sentence is the review's; the file itself moves after the copy),
or "Explore’s review flagged a problem, and an admin went ahead by typing its
name: …" when the plan was overridden. Its first stage names the button that
was pressed: "<who> pressed Download in Explore for <title>". Until 2026-10-06
these read "The Explore plan was judged safe before it was approved" and
"approved an Explore plan", which used a word the screen never shows. It never
takes in webhooks, because a plan is an exact file list, and it skips the ready
check. The queue still holds it behind anything writing to the same folder —
and, since 2.3.0, behind a copy of the whole series that folder belongs to. Its
finished or failed message on Discord is headed **MANUAL SYNC - EXPLORE**
(2.3.2); 2.3.x said "Explore", and before that "Manual Sync".

**Season folders that Sonarr would have named differently are flagged, not
blocked.** Sonarr writes `Season {season:00}`, so `Season 01` and `Specials`.
Anything else — `Season 1`, `Season 001` — still works, because seasons pair by
number and new files go into whichever folder is already on disk. The comparison
reports the drift (`odd_folders` on both the season and the series) and the
actions panel shows it, so it can be tidied up deliberately rather than
discovered later. Renaming the folders is not something Explore does.

**Replace is the only way to re-fetch a file that already matches.** Any file can
be ticked, in sync or not, and replacing an in-sync file backs the local copy up
and brings the remote one again — for when your copy is damaged. A *sync* never
does this: a matching file is left alone, because nothing about it needs doing.
Download still refuses, because download is defined as "never overwrites".

## Reading a filename

Sonarr and Radarr write a predictable shape, and the library holds ~4,300 files
in it:

```
Series - S01E03 - Third Episode [WEBRip-1080p][GROUP].mkv
Series (2025) - S02E04 - 016 - The Title [Anime Dual-Audio WEBDL-1080p][JA+EN][GROUP].mkv
Title (2025) WEBDL-1080p [HI+ML] [GROUP].mkv
```

### List and Compare

**List** shows the full filename, size, sync state and date where space permits.
Names wrap and the episode code stands out. Format and language tags stay in
the name. Unchecked episodes have a TBA marker. Once a title check has a
result, its proposed name or reason appears below.

**Compare** shows shared values once. Where names differ, each full name appears
beside its server label. Differences appear in amber with Local first. The
letters L and R identify local and remote values when space is tight.

On file rows in Compare, the **Copies** column sits beside Sync. A green disk
means a local copy, a blue cloud means a remote copy, and a dash means that
copy is absent. Both icons can appear beside **Nested**. The extra folder is
local. Season rows keep their folder icon.

Compare counts each row once in the breakdown. For example, **Local 12** and
**Remote 1** with **1 match** and **11 local only** means the one shared file
matches. For shared files the heading gives the first applicable reason in
order of nesting, size, name and modification date. The row shows all the
differences. A file can be in sync and still have a different name or timestamp.
When browsing seasons the counts refer to folders. Open a season to compare files.

In Compare, **TBA** sits beside the episode code. A proposed title or a reason
the rename was skipped appears below the filename. The source label is cyan
for TMDB and blue for Sonarr. The title review also marks changes to Sonarr’s
copy in green and replacements of earlier TMDB titles in violet.
Size and modification time
each have one column. When two sizes round to the same value, the larger copy
gets a marker showing the extra bytes.

When both copies exist and their names or sizes differ, expand **Quality from
filenames** in Compare. It shows resolution, source, codec, release group and
the size difference when available. It uses the names already loaded, so
opening it makes no request. **What’s inside** reads the actual media tracks.

The parser in `lib/media-filename.ts` leaves missing values unknown. Its rough
source ordering (HDTV → WebRip → WebDL → Bluray → Remux) describes the direction
of a change. It cannot determine which copy looks better.

The source is taken from the word joined to the resolution (`WEBDL-1080p`), and
that match is deliberately not anchored to the start of the tag: quality tags
carry other words in front of them (`Anime Dual-Audio WEBDL-1080p`), and
anchoring dropped the source on every one of those.

At the season level Compare shows folder names, file counts and sizes.
Only the remote modification date is available for a season. The local count
comes from the labels that describe a local file
(`in_sync + nested + upgraded + local_only`). Open a season to compare its files.

**Parsing titles and formats.** A name such as
`Example Show - S01E01 - 1080p x265.mkv` has format information in the title
slot. The parser leaves the title empty. In
`Sample Series - S01E01 - Pilot Bluray-1080p.mkv` it keeps `Pilot` as the title.
List displays the full original name in either case.

The original one-off check of `frontend/src/lib/media-filename.ts` found a
quality in all 4,316 files and identified the 48 files with no title. See
[`../../getting-started/testing.md`](../../getting-started/testing.md).

## What's inside one file

The window has two tabs since 2.4.5: **What's inside** (below) and
**History**.

**History** is what happened to the copy on the media server, newest first:
found here, arrived, replaced, upgraded, tracks edited, edit undone, renamed,
removed, restored. Each line says when, by whom, the old path after a rename
or an upgrade, a size change, and the transfer, Backups copy or edit it came
from. A replacement that took an edited copy says so. These are the lines the
[Media index](../media-index/README.md) shows for a file; here they are read
by the file's path (`GET /api/media-files/by-path`). A file with nothing
recorded says so, and on a test instance that is every file a rehearsal
touched.

**Get a fresh copy**, on the History tab in the Remote view when both servers
have the file, fetches the remote copy on purpose. It opens the usual
**Replace** review for that one file: the remote one is copied, and the copy
here goes to Backups as it lands. It is the way to get the unedited file back when its
tracks were edited here, and the way to fetch a repaired download of the same
name and size, which a sync skips.

Added 2026-11-14 (TASK-029). The file name says what the release claims; this
says what the file holds. Every file row has an **ⓘ** at its end (quiet until
the row is pointed at; always shown on a touch screen). It opens a window that
reads the file with the [media tools](../media-tools/README.md).
Picking exactly one file also offers
**What's inside** in the actions panel, and **i** opens the file under the
keyboard cursor.

In **Local**, the window reads only the selected file on the media server.
**Edit tracks** sits beside **Media server** and stays in reach as you
scroll through the tracks. It opens the editor for that file.
In **Remote**, the window
compares both copies when available. A disk marks the media server and a
cloud marks the remote server. The headings stay visible as you scroll,
including on a phone.

1. **Comparison** shows what taking the remote copy would change. Losses
   come first, followed by gains and other differences. If either copy
   cannot be read, **Try again** reads just that copy.
2. **File** groups the container, duration and size. The film icon marks
   picture resolution, HDR, format and frame rate. The gauge marks bitrate.
3. **Audio and subtitles** show the number of tracks and line up languages
   across copies, even when the files list them in different orders. Tracks
   in the same language stay in file order. **Only here** in amber marks
   languages you would lose. **New** in green marks languages you would
   gain. After eight subtitle rows, tap **Show all subtitles** for the rest.
4. **Extras** lists chapters and fonts. Expand **File paths and reader
   details** for full paths, tool versions and read times.

What counts as a difference: languages are compared by language, not by tag,
so `eng`, `en` and `en-US` are the same and Spanish (Latin America) next to
Spanish is not a loss. Lengths are only called different past a minute and 3 %,
so padding and credits do not raise a warning. Resolution is named by width as
well as height, so a cropped 1920×800 film is 1080p.

### Bitrate

How much data a copy spends on its picture is the best single sign of how good
it looks, so it has its own line under Picture. Each side shows three figures
in the same places, **Video**, **Audio** (every audio track together) and
**Total**, over a bar split into video (purple), audio (blue) and the rest
(grey: subtitles, fonts, the container). Both bars share one scale, so the
copy with more data has the longer bar. Under the remote side's bar, one line
says how it compares: "52% lower video bitrate than yours".

- **Total** is the file size over its length, so it is always there.
- **Video and audio** come from the statistics mkvmerge writes into a file it
  builds. A file built by another tool may not carry them: in a sample of 30
  files on the media server, 26 had a video figure. When only the picture's
  figure is missing and every audio track's is known, the picture gets what is
  left of the total, shown as ≈. When nothing is recorded, only the total
  shows, with a note saying so.
- **Judged only like for like.** The picture's bitrate is compared when both
  copies state it, otherwise the totals. A change of a fifth or more counts as
  better or worse only at the same resolution and video format (and, for
  totals, the same number of audio tracks). Across formats or resolutions the
  figures are given without a judgement: an HEVC picture needs less data than
  an H.264 one for the same look.
- **Audio** is compared per language, on the track with the most channels: a
  quarter less data with the same channels is a thinner encode ("English audio
  has less data: the remote copy is 384 kb/s, yours is 640 kb/s."). A change
  of channels already has its own line, so it is not repeated.

A file on one side only shows that side, with "Not on the media server yet.
This is what a download would bring." or "Only on the media server".

Each side is read once per file version (the key includes size and modified
time) and kept for 30 minutes, so reopening asks nothing; a replaced file is
read again. A read that fails says why in its own column with **Try again**;
nothing retries by itself. On the remote server the read goes through the
shared browse session, so its spacing rules apply; opening the window may open
the session with the saved login, like Re-check.

## Edit tracks

Added 2026-11-15 (TASK-029). Tidies track names (release groups, sites and
encoder credits out; `[GROUP] English` becomes `English`) and removes
subtitle tracks, in the media server's files only. Since 2.4.3 it is opened
from the **Local view**, because it changes local files: on the ticked videos,
else every video in the open folder, with **Edit tracks of N files** in the
panel's Media tools, the **t** key, **Edit tracks** in a video's ⋯ menu, or
**Edit tracks** in the What's inside window opened there. The Remote view no
longer offers it.

On a phone, switch between **Options** and **Preview**. Review the preview
before applying changes. On desktop, the window has the choices on the left (how to name video, audio and
subtitle tracks, the embedded title, words to remove, subtitles to remove, find
and replace) and the result on the right, recomputed as they change: each
track's old name struck through beside the new one, removed subtitles in red,
and per file **Names only** (edited in place, seconds) or **Rewrite** (a new
file, the original kept in Backups). Any track can be renamed or kept by
hand. Apply runs in the background, holds the title against syncs while it
runs, and offers **Undo**. A file whose tracks were edited reads In sync, not
Upgrade, and its row says *tracks edited*.

When the current options leave every file unchanged, the preview opens the
first file's tracks. Expand any other file to edit a track by hand, or choose
**Show every track** to inspect all files together.

How it decides and every safety rule:
[Media tools → Edit tracks](../media-tools/README.md#edit-tracks).

## The dry run

Every operation can be rehearsed before it runs. "Dry run" builds the plan as
normal, then hands rsync **the same command the real transfer would use**, with
`--dry-run` in front of it, and reports what rsync says back.

The command is built once, in `TransferService.build_explore_rsync_command`, so
the rehearsal cannot drift from the run it is rehearsing. A rehearsal that
differs from the real thing is worse than none.

rsync is asked for `--out-format=%i|%l|%n`, one line per item. The first field
is the itemised change string and carries the whole answer:

| itemise      | means                                       | shown as    |
| ------------ | ------------------------------------------- | ----------- |
| `>f+++++++++` | every attribute differs — the file is new  | `new`       |
| `>f..t......` | some attribute differs — it is overwritten | `replaced`  |
| `.f.........` | nothing differs                            | `unchanged` |
| `cd+++++++++` | a directory would be created               | `directory` |
| `*deleting`   | rsync would remove it                      | `deleted`   |

**The report reconciles two answers, and says where they disagree.** The plan is
worked out from two file listings; rsync is asked separately. Where they differ,
one of them is wrong and you want to know before anything moves.

One gap is expected rather than wrong: a local file the plan supersedes is
moved to Backups by the Backup Engine once its replacement has arrived, which
is not something rsync can report. A rehearsal asks rsync with those files
still in place, so it says nothing about them. Those are folded back in as
`replaced`. Leaving them out would read as "this file is safe" about a file that
is about to be overwritten. Any other disagreement becomes a warning.

A plan with nothing to transfer never reaches rsync at all, and the report says
so.

The plan is read with `peek_plan`, not `take_plan` — rehearsing an operation must
not be the thing that stops you performing it. You can dry run as many times as
you like and then approve the same plan.

## The backup view

While you are looking at a series or a season, the actions panel lists what an
earlier sync moved aside there and whether it is still recoverable. It answers
the question you actually have at that moment — "I replaced that episode, can I
get the old one back?" — without leaving the page.

**Restoring works here.** "Restore this version" asks the Backup Engine for
the same preview the Backups page shows, so the library file being replaced is
named the same way it would be there. The two screens cannot disagree because
there is one plan behind both: the `backup_id` in this view is the capture id
the `/backups/captures/{id}/plan` and `/restore` endpoints take.
`GET /api/backups/for-media` returns the same versions grouped by episode,
with the exact library path of each file.

A run narrowed to a season here still restores the **whole version**. Pinning,
the auto-delete rule and deleting stay on the Backups page, which is what the
link at the bottom of the panel is for.

A restore is a swap: the file the library holds becomes a new version, and
the chosen version's files go back to the path each had. It can be undone
while the library still holds exactly the file the restore put there. See
[Backup Engine](../backup-engine/README.md#restore-is-a-swap).

**The count loads with the selection, not with the click.** The panel's Backups
header carries how many kept files exist for what is selected. It used to fetch
nothing until the section was opened, so the one question the badge answers at a
glance — *is there anything to put back here?* — required the click that only
makes sense once you already know the answer. It is one small index read per
selection, and opening the section is then instant. While it is in flight the
badge shows a placeholder rather than nothing: an absent badge reads as "no
backups here", which is the single wrong answer it can give.

### Which backups belong to what you are looking at

Matched on the backup's **`folder_name`**, which is the series folder the
transfer ran against. Deliberately **not** on `context_series_title`: that column
is parsed by splitting the filename at the first `" - "`, so the production
library stores "Alpha - Bravo, Charlie of the Delta (2016)" as just `Re`,
and matching on it would hide that series' backups from itself.

Narrowing to a season uses each **file's own** `context_season`, not the backup's
`season_name`. One series-level sync produces a single backup holding files from
several seasons; filtering by the run's season would show all of them under every
season or none under any. Files with no parsed season — artwork, `.nfo` — fall
back to the run's `season_name`, which is the folder it was scoped to.

`context_season` and `context_episode` are stored zero-padded **as text** (`'03'`,
not `3`), so they are converted before being compared to a season number.

A run whose files all belong to other seasons is dropped from the list entirely,
and the counts shown describe what is being displayed, not the whole run — with
`N in the whole run` beside it when the two differ.

## The safety gate

Anything that can overwrite a local file requires a **fresh server-side plan
that passed**. The plan is stored with a short-lived id; the
transfer endpoint refuses without one, and a plan is single-use. A plan that
failed its checks needs an explicit override plus the season name typed out.

Checks (media files only — the library holds ~2× as many `.nfo`/`.jpg` as
episodes, so counting them would make the numbers meaningless):

- no episode matches more than one local file
- the destination has room

Three more checks weighed removals against arrivals until 2.4.0. A plan removes
nothing now, so they have nothing to check.

**Download first, keep after (2.4.6).** Approving a plan checks it and hands
the season to the engine with the plan's own lists (`explore_moves`,
`explore_fetch`); no file is touched. The engine asks Jellyfin about exactly
the files the plan takes away or writes over: the ones that will go to
Backups, and each arriving file whose name is already here. A Download asks
nothing, because it never overwrites.

- **Nobody is watching:** the engine has the executor hand the approved list
  to the Backup Engine (`ExploreExecutor.carry_out_moves`, which calls
  `BackupEngine.expect`) and hands the transfer to the queue in the same step.
  The Backup Engine opens a run that waits for the copy. Nothing is moved: the
  files the plan supersedes stay in the library while the copy runs.
- **One of them is being watched:** nothing has happened. The season is
  reported as **waiting**, not failed ("1 waiting for playback to end: someone
  is watching a file it replaces. Nothing has moved yet. Go now on the
  Transfers page skips the wait"), and its sync waits on the Transfers page
  like any sync held for a viewer. When playback ends, or on Go now, the same
  approved lists are carried out; they are kept on the sync, so a restart in
  between loses nothing. Cancel closes it with every file where it was.

**When the copy has ended**, the Backup Engine settles the run, like any sync
([Backup Engine](../backup-engine/README.md#the-handshake-with-the-sync-engine)):

- Each superseded file is moved to Backups only when the file replacing it is
  proven on disk. Its replacement did not arrive: it stays, and the run says so.
- A local file that several arriving files replace (one file holding episodes
  1 to 3, replaced by three single episodes) is one move. It leaves once, and
  only when every one of them has arrived. If one is missing it stays, also
  on a retry that brings only the rest.
- A file someone started watching during the copy stays, and is said so.
- The copy failed or was cancelled: nothing is moved.
- A retry of the same download finishes what the first try left.

Two special cases:

- **A file that blocks the download.** A file sitting inside a folder that has
  the very name of the arriving file cannot wait: the folder has to become a
  file. The Backup Engine sets that one aside before the copy and puts it back
  if the copy does not finish. A queue that refuses the transfer puts it back
  at once.
- **A file fetched again under the same name.** rsync replaces it itself and
  moves the old one into the transfer's tray as the new one lands. rsync skips
  a file whose size and time already match, so when a plan has such a file the
  executor writes `refetch.txt` beside the plan's file list and the copy runs
  with `--ignore-times`.

Every file a plan replaces becomes a kept version that knows its library path
and its episode, so it is restorable from the Backups page and from here. The
executor hands over only a file that an arriving file replaces: an entry of
any other kind in a stored plan is skipped.

## Repairing misplaced files

The old single-episode download built its destination with the filename included
and then created it as a *directory*, leaving files at `Season 01/ep.mkv/ep.mkv`
where no media server can see them. **There were 22 of these in the library when
this was written** (3 in TV Shows, 19 in Anime), plus 4 nested `Season NN/Season
NN` folders.

Explore flags them per season and per series. Since 2.4.3 **Repair** is in the
Local view (the strip above the file list, and **Repair nested files** in the
panel); the Remote view's strip and warning say **Repair in Local** and open
the Local view on that folder. It previews first: every file it will move is shown as both ends
of the move — where it is now and where it lands, each path in full — with the
folder that comes down under it, and the total. Nothing is renamed — the file
takes the name it already has, one level up.

The preview used to show a truncated filename and only the destination's season
folder, which left out where the file actually is; being in the wrong place is
the entire subject of a repair. The same applies to the two candidates in a
contested move: both are named by their full path, because "keep this one" is a
choice between two files that frequently share a filename.

Three rules shape what it will and will not do.

**A file is only moved when the destination is derivable.** Too *deep* is
repairable: the series and season folders are right there in the path above it.
Too *shallow* is not — an episode sitting loose in the series folder does not say
which season it belongs to, and reading that off the filename would be a rename
wearing a repair's clothes. Those are reported, never touched. The same applies
to a wrapper folder holding anything besides the file itself: it has to come
down for the file to take its name.

**A copy already in place is found by identity, not by name.** This is the
difference between the repair helping and the repair causing the problem it
exists to prevent. A competing copy of an episode is almost never named the
same — it is a different quality or release group — so comparing paths would
report no conflict, move the file up, and leave the episode in the folder twice
under two names for the media server to pick between. Episodes are matched on
their `SxxEyy` code; for a film the folder *is* the slot, so any media file
already in it is another copy of that film whatever it is called.

**Nothing is destroyed, only displaced.** When both copies exist the run stops
and asks: the dialog names both, with their sizes, and each one is kept or
dropped by an explicit choice. There is no default — no rule about which copy
wins is right often enough to be worth the times it would be wrong. Whichever
copy loses is moved into Backups by the Backup Engine and appears on the
Backups page, so both answers are undone by an ordinary restore. The whole
repair is one engine run (kind `repair`). If a copy cannot be kept, nothing is
removed; if the step after a keep fails, the kept copy is put back.

That second choice is the useful one in practice: when the copy already in place
is the good one, the stranded file is not something to repair at all, it is
wasted disk. Keeping the existing copy deletes it and reports the space back.

Mechanically, the wrapper case has to go via a staging name inside the season
folder: the destination *is* the directory that still contains the file, so it
cannot be emptied until the file leaves and cannot be written until it is
emptied. Staging is a rename within one directory, so nothing is copied and
there is no window where the file does not exist. If the folder will not clear,
the file goes back where it was rather than sitting under a name nothing
recognises.

A repair refuses while a transfer is active **against the same title** — that
transfer is writing into the folders being renamed inside. A transfer on another
title, or another library, does not block it. If the check itself cannot be made,
that blocks too: this guards a rename on the media library, so "the database did
not respond" has to mean wait.

**The repair endpoints never touch the remote**, and are deliberately built to
work with the browse session down — a file that is invisible to the media server
should not wait on a connection the fix does not use.

Since 2.4.3 the page delivers that: Repair is in the Local view, which reads
the disk and never the remote server, so it is reachable with SSH down. (Before
that it sat in the Remote view, where opening a title needed a walk under two
minutes old, so the button could not be reached offline.)

### Nested files on the page

Until 2.3.2 the only sign was a warning in the actions panel, which is off
screen below `xl`; the rows said **In sync** and **Synced**. Found when
Sonarr's Library tab said an episode was "Missing here" and Explore said "In
sync" for the same file: the Library tab looks only directly inside the season
folder, Explore at every level, and neither was the truth. Now:

- **The episode** reads **Nested** (label `NESTED`), with the path it is really
  at on hover. An upgrade or a local-only file that is nested keeps its label
  and gains **Nested** beside its name (`local_nested`).
- **The season and the series** read **Needs repair** instead of Synced, or
  carry a **Nested** tag beside any other status — in the tree, in the season
  list, and in the actions panel. A **Nested** filter lists every title with
  one.
- **Opening one** shows an orange strip above the list — "1 file in this
  season is inside a nested folder, where your media server cannot see it" —
  at every screen width, with **Repair** in the Local view and **Repair in
  Local** in the Remote view.
- **A sync leaves it alone and says why**: an empty plan reads "Nothing to
  download — but 1 file here is inside a nested folder. Repair moves it into
  place." The Library tab's **Get** says the same instead of "nothing to
  copy".
- **Replace still works on it**: the stranded copy is set aside before the
  copy, because the arriving file has the very name of its folder, and the
  remote one lands in the season folder. The emptied wrapper folder is
  removed, never the season folder itself. If the copy does not finish, the
  stranded copy is put back where it was.
- **Two copies of one episode**, one in place and one nested: the one in
  place is the match (it is what plays), and the nested one still marks the
  season Needs repair. Repair then asks which to keep.

**The first run against the real library** was the operator's, on production
2.3.1, 2026-10-21: one TV episode, the banner gone afterwards, the file in its
season folder and the wrapper folder deleted. All 22 wrappers left in the
library then predated 2026-07-12; nothing creates them any more.

## Behaviour worth knowing


**Removal-only runs are history.** Until 2.4.0 a sync that only removed files
wrote a completed transfer (`operation_type='explore_prune'`) and a backup
record with the same reason. No new ones are written. The old versions stay
listed in Backups and can be restored.

**A queued sync moves nothing while it waits.** The files being superseded
stay in the library until the copy has ended and their replacements are on
disk. A transfer that fails to start, or that the sync pipeline turns away,
changes nothing.

**Restarting a failed Explore transfer re-runs the plan's file list.** The rerun
uses the stored file list (`transfers.explore_*`) and goes through the pipeline
as a *Restart*, not as Explore: the plan's review is not repeated, and the
safety check is skipped, with its reason on the stage — the retry copies the
plan's own files and deletes nothing, the plan was checked before it was
approved, and a dry run of the whole season folder would judge a different
copy. Fixed 2026-10-05: before, the restart was judged by that folder dry run,
with files only this disk has counted as deletions
(`tests/test_sync_engine.py::FinishTests::test_a_retried_explore_plan_is_not_judged_by_a_folder_dry_run`).

**There is no background comparison.** Explore reads the remote when the page
is opened or Re-check is pressed, never on a timer or on returning to the tab
(see [Keeping it current](#keeping-it-current)).

**One browse session is shared by everyone.** Unchanged from before, and a
deliberate single-operator assumption. Disconnecting in Settings closes it for
everyone; with Auto-connect on, the next Explore read opens it again.

**A season view while the remote is out of reach** shows the season pane's own
message ("Not connected to the remote server…") rather than "empty on both
sides". It is served from the last walk while that is under two minutes old;
older than that it needs the remote, because the saved result keeps seasons but
not their episodes (TASK-018).

**A plan is only spent when it actually runs.** `execute` checks the safety
verdict and the typed confirmation *before* claiming the plan, so a rejected
request leaves it usable — mistyping the confirmation used to consume it, and
the corrected retry then met "expired or already used". The claim itself is a
single `UPDATE ... WHERE consumed = 0`, so two callers racing each other cannot
both run the same destructive plan.

**Rate limiting is per user and only on the expensive endpoints.** Twelve a
minute for Re-check, Plan and Dry run. Opening the page and its series and
seasons are not limited since 2.3.2: they reuse one walk for two minutes, so
they rarely reach the remote at all.

**Switching library throws the selection away.** The page is keyed on the media
type, so moving from TV Shows to Anime clears the open series, the open season,
the expanded rows and the ticked files. Carrying them over used to leave a TV
series selected inside Anime, showing an empty file list with no way back to it.

## Right click

A right click on a row opens a menu with what can be done to that row. It is
a shortcut: each item is something the actions panel, a banner or the row
itself already offers.

| Right click on | Remote | Local |
|---|---|---|
| A title | Open, Sync, Dry run, Episode titles, Open in Local | Open, Repair nested files, Episode titles, Rename, Cut, Copy, Delete |
| A season | Open, Sync this season, Dry run, Episode titles, Open in Local | the same as a title |
| A file | What's inside, Download, Replace, Dry run, Open in Local | What's inside, Edit tracks, Add subtitles, Preview (a picture), Rename, Cut, Copy, Delete |
| The space around the rows | the browser's own menu | Paste here, Merge into this folder, forget the cut or copy, New folder, Upload files, Select all |

- An item is listed only when it applies: Episode titles for a title with
  episodes still named TBA, Open in Local for something the media server has.
- **Several rows ticked:** a right click on one of them acts on all of them
  (Sync 3 seasons, Download 4 files, Cut 5 items) and offers Clear selection.
  A right click on a row that is not ticked acts on that row alone.
- **A right click selects nothing.** In Remote, opening a season asks the
  remote server about it, so the menu works from what is already on screen.
  The row the menu belongs to stays marked while the menu is open.
- In Local a row's **⋯** holds the same list as its right click.
- A row that cannot be changed (a link, or a title a sync is using) still
  opens the menu. It says why, and the items that would change it are off.
- Download and Replace are off for a file the remote server does not hold.
- Every item opens the same review as its button. The menu runs nothing.
- Arrow keys and Enter move inside an open menu and do not move the page.
- On a touch screen a tap works as before. The menu opens on a long press
  where the browser treats one as a right click (Android).

Code: `components/explore/row-menu.tsx`. One menu serves a whole view; a row
only says what its menu holds at the moment it is right-clicked.

## On a phone

Choose a library beside **Remote | Local**. The filter menu shows counts for
each choice. Open a title to replace the list with its contents. The arrow
returns to the list with the same search and filter.

- Tap **Local files** beside the info icon for disk space and the last
  comparison. The list has more room because these details open on demand.
- When you type, the sheet fits above the keyboard and browser controls.
  Scroll within a long review to see the rest.
- **List** and **Compare** keep their labels. The path stays on one line: it
  shows the open folder in full and the folder above it, shortened when it
  does not fit. The library is not repeated; it is in the switch above.
  Scroll past nested file and title notices to see more files.
- In Local, the magnifier beside **Actions** opens **Search this folder**. It
  narrows the files by name and shows how many match. Select all, the picked
  bar and Edit tracks follow what is listed. Typing clears the ticks. The
  search closes when you tap the magnifier again or open another folder.
  **New folder** is an icon here.
- The amber test mode line is left out on a phone. The **Test** chip in the
  top bar says it, and each review still says a run is a rehearsal.
- **Actions** opens a bottom sheet. Picking a movie file opens it directly.
- Picking files or seasons shows a bar below the list with a count, the main
  action, **More actions** and **Clear selection**. On wide screens the actions
  are already beside the files.

The tick box hands its click to a hidden `input` that Base UI renders *beside*
it, not inside it. That click reaches the row, so anything that stops the row
handler has to sit around both elements — not on the tick box. Getting this
wrong ticks and immediately unticks, which reads as the tap not registering at
all.

## API

```
GET  /api/explore/libraries                      media types, both paths, config health
GET  /api/explore/tree/<media_type>[?check=auto|refresh]  series with rolled-up status
GET  /api/explore/session                       the SSH session: connected, Auto-connect, last failure, when it may retry
POST /api/explore/connect                       connect now (spaced like any attempt; 409 with the reason and the time)
GET  /api/explore/series/<media_type>/<folder>   seasons
GET  /api/explore/season/<...>/<season>          episodes with labels
GET  /api/explore/history/<media_type>/<folder>  past runs + per-file records
GET  /api/explore/repair/<media_type>/<folder>  what a repair would move; moves nothing
POST /api/explore/repair/<media_type>/<folder>  move misplaced files back into place
POST /api/explore/plan                           evaluate; returns verdict + plan_id
POST /api/explore/dry-run                        rehearse a plan; leaves it runnable
POST /api/explore/transfer                       execute a plan by id
```

`/plan` takes `seasons: [...]` for the sync_seasons operation, and `codes: [...]`
for download and replace. `/dry-run`, `/plan` and `?check=refresh` are rate
limited — each walks the remote. `?refresh=1` is the older spelling of
`check=refresh`. The two `repair`
routes are the exception to everything above: local only, no ssh, no rate limit,
and the POST body carries the scope and nothing else so it cannot name a file.

The kept versions Explore shows beside a file, and restoring one, are not
Explore routes: `GET /api/backups/for-media` lists them and
`POST /api/backups/restore` puts one back (see
[Backup Engine](../backup-engine/README.md)). The pop-up's link to the
Backups page carries the title, season or episode it was showing, so the
page opens on exactly those versions. In Local, a file is matched to its
kept versions by the episode list the server sends with the folder listing
(`episodes` on a video of `GET /api/file-manager`).

Failures return real status codes: 400 bad input, 401 no session, 404 unknown
library/series, 409 no browse session or expired plan, 422 needs override, 429
rate limited, 502 remote listing failed.

## Data

| Table | Holds |
| --- | --- |
| `explore_snapshot` | the cached comparison per library |
| `explore_plan` | an evaluated operation, its verdict and expiry |
| `transfer_file` | what a run did, file by file |
| `transfers.explore_*` | the approved file list, so a queued or restarted run rebuilds the same command |
| `sync_run` (kind `explore`) | one run per season transfer; the plan id, mode and counts in `options`. Linked from the transfer by `transfers.sync_run_id` |
| `backup_run` (kind `explore` or `repair`) | the Backup Engine's run for that transfer, or for a repair: which files it kept, each with its library path and episode |

## Tests

```bash
PYTHONPATH=venv/lib/python3.12/site-packages python3 -m unittest \
  tests.test_explore_identity tests.test_explore_compare \
  tests.test_explore_planner tests.test_explore_service \
  tests.test_explore_routes tests.test_explore_dryrun \
  tests.test_explore_backups tests.test_explore_repair
```

183 tests: the identity parser against real filename shapes from the library, the
comparison labels, planning and safety, multi-season plans, re-fetching a file
that already matches, nested files (never In sync, never re-downloaded, the
emptied wrapper folder removed and put back on rollback), reading rsync's
itemised dry-run output and reconciling it
with the plan, scoping backups to a series and season, an end-to-end run with the
ssh boundary faked, and the HTTP layer.

They run without the sync engine: the fake coordinator has none, so the executor
takes its direct `start_transfer()` fallback. The engine side of an approved plan
is pinned in `tests/test_sync_engine.py`
(`test_explore_runs_synchronously_and_stands_alone`).

The repair tests run against a real directory on disk — the repair is a rename
and an rmdir, so faking the filesystem would test nothing. They cover the shape
the bug actually produced, finding a rival copy by episode code rather than by
filename, both decisions end to end (including that the losing copy really does
land in the backup index and not merely on disk), the refusals (two copies
wanting one path, a file above its season folder, a wrapper holding something
else), that a failed capture aborts the deletion, the transfer guard in both
directions, and that the whole thing works with the browse session down.

The backup scoping was additionally checked against the 160 real backups in the
production database — including "Alpha - Bravo", the series whose stored context
title is wrong.

## Related

- [../../plans/explore-rebuild.md](../../plans/explore-rebuild.md) — the design and why the old code was replaced
- [../sync-engine/README.md](../sync-engine/README.md) — the pipeline each approved season runs through
- [../queue/README.md](../queue/README.md) — what happens after a transfer starts
- [../backups/README.md](../backups/README.md) — restoring what a sync moved
