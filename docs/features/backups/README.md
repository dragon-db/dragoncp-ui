# Backups

Every movie and every episode is a **slot**. The library holds the slot's
current file. Backups holds the earlier ones, newest first, in a folder tree
that says what each one is.

This page is about the **shelf**: the Backups folder, how a kept version is
named and described, the index that lists them, and what the page reads.

Nothing on this page moves a file. Keeping a file, putting one back, undoing
that, and deleting a kept version are all done by the
[Backup Engine](../backup-engine/README.md), in one flow with seven stages.
Read that page for any "what happened to this file" question.

Last updated: 2026-12-26
Primary files: `services/backups/`, `models/backup_capture.py`, `routes/backups.py`

## Where it lives

| Concern | File |
| --- | --- |
| What a file is: the movie or episode it belongs to | `services/backups/identity.py` |
| One file's facts, the version manifest, the one move | `services/backups/files.py` |
| Where a version lives on disk, and reading it back | `services/backups/layout.py` |
| A tray of set-aside files → the identity tree | `services/backups/sorter.py` |
| Rebuilding the index by walking the tree | `services/backups/indexer.py` |
| The saved auto-delete settings, and free disk space | `services/backups/retention.py` |
| A version described for a record or a message | `services/backups/reporting.py` |
| The wiring, and every read the page makes | `services/backups/service.py` |
| Every move on to the shelf or off it | `services/backup_engine/` ([Backup Engine](../backup-engine/README.md)) |
| Index reads and writes | `models/backup_capture.py` |
| Table definitions and indexes | `models/database.py` |
| HTTP endpoints | `routes/backups.py` |
| Path-boundary checks | `security.py` |
| UI page and data hooks | `frontend/src/components/pages/backups.tsx`, `frontend/src/components/backups/`, `frontend/src/hooks/useBackups.ts` |

## Vocabulary

| Term | Means |
| --- | --- |
| **Slot** | One movie, or one episode of one series. The unit everything hangs off. |
| **Version** | One earlier file of a slot, with the subtitles and info files that travelled with it, kept at one moment. The code and the API call it a **capture**. |
| **Tray** | `<BACKUP_PATH>/.staging/<transfer id>`. Where one copy's replaced files are collected before they are filed. |
| **Manifest** | `.dragoncp-version.json`, inside every version folder. What each file is and where it came from. |
| **Extras** | Files that belong to a title but to no episode: season artwork, a series `.nfo`. |
| **Unidentified** | Files nothing can place. Kept and listed, never guessed at. The folder is `_unsorted`. |
| **Run** | One request to the Backup Engine, with its stages and one line per file. |

## How it works

### 1. The tree

```
<BACKUP_PATH>/
  movies/
    Example Film (2024)/
      20260730T142205.311Z__t1a2b3/
        .dragoncp-version.json
        Example Film (2024) [Bluray-1080p].mkv
        Example Film (2024).nfo
  shows/
    Example Show (2024)/
      Season 01/
        S01E01/
          20260730T142205.311Z__t1a2b3/
            .dragoncp-version.json
            Example Show (2024) - S01E01 - An Episode [WEBDL-1080p].mkv
            Example Show (2024) - S01E01 - An Episode.srt
          20260804T091033.007Z__t9f8e7/
            .dragoncp-version.json
            Example Show (2024) - S01E01 - An Episode [HDTV-720p].mkv
      _extras/
        20260730T142205.311Z__t1a2b3/
          poster.jpg
  anime/
    ...
  _unsorted/
    20260730T142205.311Z__t1a2b3/
      <the path the file had inside the copy's destination>
  .staging/
    <transfer id>/
```

A version is a *folder*, not a file, so an episode's subtitles and info files
stay with the video they belong to. They need no pairing rule: a file named
`... - S01E01 - Title.srt` carries the same episode code as the video, so it
lands in the same version.

A version's folder name is its id: the UTC time to the millisecond, then a
short tag for what made it (`20260730T142205.311Z__t1a2b3`). One copy usually
makes **several** versions (one per episode, one for a title's extras, one for
unidentified files). They share the time and the tag, and a `__2` ending keeps
them apart. The id is unique across the whole tree.

**`BACKUP_PATH` must be set.** With it unset a copy refuses to start, resume
or restart: a copy that could replace a file must not run without somewhere to
keep the old one. There is no fallback folder.

**The Backups folder must not sit inside a library folder.** Explore reads
those to work out what is on this machine, so kept versions inside one would
be read as misplaced library files. Beside the libraries, on the same disk, is
the right place: then every move is a rename, instant and with no second copy.
A misplacement is reported at startup.

### 2. The tray

Each copy has one tray, `<BACKUP_PATH>/.staging/<transfer id>`. It is
dot-prefixed so it never shows up as content, and it is made only when needed.
Two things put files in it:

- **rsync**, during the copy. A file overwritten by a new one of the same name
  is moved here as the new one lands (`--backup --backup-dir <tray>`).
- **the Backup Engine**, after the copy. The old version of an upgrade whose
  new file has a different name is moved here once the new file is proven on
  disk.

When the copy has ended the engine files the tray into the tree
(`BackupSorter.sort_transfer`) and removes it. A file the sorter cannot place
stays in the tray and is said so. A tray left behind by a restart is filed at
the next startup, and every six hours.

rsync also keeps its half-copied pieces in the tray (`.rsync-partial`). They
are skipped when filing, never listed as kept media, and removed once their
copy is old and was never retried.

Filing is safe to run unattended:

- it only touches files that are **already out of the library**,
- it is a **rename inside the Backups disk**, instant whatever the size,
- it can be **repeated**: if it stops part-way the tray still holds what is
  left, and the next pass finishes the job.

### 3. Identity

Episode parsing is **not** redone here. `services/explore/identity.py` already
takes its rules from the real library and handles what breaks simple parsers:
titles that sometimes carry a year, anime absolute numbers, `Season 01` versus
`Season 1`, Specials, and files holding two episodes.

`services/backups/identity.py` adds the movie half (title and release year,
taken from the library folder) and the naming rules of the tree.
`services/backups/files.py` puts it together for one file (`describe`): the
library, the exact path inside it, the title, the season and episode, and the
file's role (video, subtitle, info file, artwork).

A file with no usable identity is never guessed at. Under a known title it
goes to that title's `_extras`. Otherwise it goes to `_unsorted`, keeping the
path it had, where it can still be taken out by hand.

**A file holding two episodes.** `S01E01E02` is stored once, under `S01E01`,
and listed under both slots in `backup_capture_key`. It can be reached from
either episode without being kept twice.

### 4. The manifest

Every version folder holds `.dragoncp-version.json`. It is written when the
version is filed, to a temporary name and then renamed, so it is whole or not
there. Everything that lists, counts, sizes or restores a version's files
skips it.

| Field | Holds |
| --- | --- |
| `manifest` | The format number (1). |
| `version_id` | The version's id, the same as its folder name. |
| `kind` | `slot`, `extras` or `unsorted`. |
| `captured_at` | When it was kept, UTC. |
| `reason` | Why it was kept (see Data below). |
| `origin` | Which kind of engine run made it (`sync`, `explore`, `restore`, …). |
| `run_id` | That run. |
| `source_ref` | The transfer or job behind it. |
| `library`, `title`, `season`, `episode`, `year` | What the version is. |
| `title_ref` | The title's stable reference: `{source, external_id}` (the id Sonarr or Radarr gave it) and `tmdb: {kind, id}` (its TMDB match, which a title only this machine knows also has). |
| `files[]` | One entry per file: `name`, `size`, `mtime`, `library`, `library_path` (its exact path inside the library), `path_source` (`recorded` when written down as the file was kept, `derived` when worked out later from the folder), `role`, `level`, `season`, `episode`, and `episodes` for a file holding more than one. |
| `swap` | Only on a version a restore swapped out: which restore, and what took its place. |
| `pinned` | Only when pinned. |
| `actor` | Who asked, when a person did. |

The manifest is why a version knows where each of its files goes back to, even
after the index is rebuilt or a title's folder is renamed. `title_ref` is used
instead of a database id because the two DragonCP instances on this machine
share one Backups folder and number their titles differently.

A version without a manifest is still a version. Its folder names its library,
title, season and episode, and it is listed and restorable. Failing to write a
manifest never loses a file.

Versions kept before 2.4.6 have no manifest. The live server writes one for
each of them the first time its index check runs (the test server never
writes one). From then on **the code must not go back to 2.4.5**: that version
does not know the manifest and would list it as a kept file.

**Why the folders stay as they are.** The layout was looked at again for
2.4.6 against the real folder (454 versions). It stays: every version already
maps to its title and episode by its folder names alone, and the facts that
were missing (the exact library path, the title's stable id, the file it
stands behind) are ones no folder name can hold. Folders named by an id would
not work: many titles have no Sonarr or Radarr id, and the two DragonCPs
number their titles differently. A flat store would lose a version's identity
with its manifest. So the manifest and the index carry the new facts, and the
tree keeps being readable by a person.

### 5. The index

Three tables: `backup_capture`, `backup_capture_file`, `backup_capture_key`.
**None of them is the source of truth.** The tree is. The folder path and the
manifest together hold every fact the index needs.

`POST /api/backups/rebuild` reads the whole tree and writes the index again.
It is a Backup Engine run, so it is on record. It needs no transfer record and
no earlier index, and running it twice gives the same index. For a version
with no manifest, the facts a folder name cannot hold (pinned, the reason, the
transfer behind it) are carried over from the index as it was.

It deletes no media and moves nothing, with one exception. A version folder
whose name is already in use elsewhere in the tree is renamed, and the count
is reported as `repaired`. The name *is* the version's identity, so two
folders sharing one means only one can be listed. On a tree written by the
current sorter this is always zero. In test mode nothing is renamed.

A rebuild is rarely needed. The **index check** keeps the index in step with
the folder by itself: at startup, every six hours, and when the Backups page
opens. It adds what the index does not list, drops what is really gone, and
fills in each file's links. It is what keeps the two DragonCPs, which share
this folder but each have their own index, showing the same versions. See
[Backup Engine: The index check](../backup-engine/README.md#the-index-check).

Per file the index also holds what links it to the library: `library_path` and
where that came from (`path_source`), the media file it stands behind
(`media_file_id`), and its quick fingerprint (`quick_hash`). From these and the
library as it is now, the engine works out each version's **restore link**:
whether it can go back, where, and whether it is still worth keeping. See
[Backup Engine: Restore links](../backup-engine/README.md#restore-links).

### 6. What the page reads

All of these only read:

- the overview: totals, how full the disk is, the auto-delete rule in
  sentences, and where the space goes (by library, by reason, by kind, and the
  ten largest titles),
- titles, seasons and slots holding versions, with counts and sizes; the slot
  list sorts by newest or by largest,
- one slot: its versions, newest first, and the file the library holds for it
  right now,
- one version: its files, the slots it belongs to, why it was kept, and every
  engine run that touched it,
- every version of one title, grouped by episode, for Explore,
- the unidentified files,
- the engine's runs,
- the index: every version with its files, each file's library, path, season
  and episode, and its restore link. The server filters it (library, title,
  season, episode, link, reason, pinned, search), sorts it over everything
  that matches (newest or largest) and hands it out by whole titles, so the
  page never works on a part of the list,
- the auto-delete queue: what the rule removes on its next run, and within
  the next days if nothing changes,
- the review list: versions with no clean place to go back to, versions that
  are the same as the library's file, and leftovers in the folder.

### 7. Restore

A restore is a **swap**, done by the Backup Engine. The file the library holds
now becomes a new version ("Swapped out by a restore"), and the chosen
version's files go back to the exact path each had. The restored version
leaves Backups, because it is in the library now. On the same disk this is
instant and uses no extra space.

Several versions can be restored at once, as one run that is all or nothing.
A restore can be undone while the library still holds exactly the file it put
there. The preview and the run use the same plan, so what is approved is what
happens.

The rules (the playback check, roll-back, when Undo is offered) are in
[Backup Engine: Restore is a swap](../backup-engine/README.md#restore-is-a-swap).

Things worth knowing here:

- **A video only replaces a video.** Restoring a subtitle can never remove an
  episode. The same path wins, then the same name; otherwise the one video the
  slot holds, which is what catches an upgrade that renamed the file. A movie
  folder with several videos and none of that name has no single file to
  swap with: the kept file is placed beside them.
- **The screens name that same file.** "Swaps with" on a version and Compare
  use the rule the restore uses.
- **One episode is restored once.** Two versions of the same episode cannot
  go back in one restore, also when the title's folder was renamed in between.
- **A library that cannot be read refuses the restore.** A missing or empty
  library folder is what an unmounted disk looks like.
- **Unidentified files cannot be restored.** There is nowhere to put them
  back, so the preview says so and offers no guess.

### 8. Deleting, to get space back

Auto-delete runs by itself. This is the manual half, for when a disk is full
now. Each delete is a Backup Engine run.

- **One version**: the delete control on any version.
- **Several versions**: tick them. A title's tick box ticks every version
  listed under it. For one season, filter the list to that title and season
  first, then tick the title: only the versions on screen are ticked.
- **Keep the newest N**: tick versions and choose "Keep newest…". Of each
  movie and episode, the newest N stay and older ticked ones go. It counts
  the way auto-delete counts, without the grace period. See
  [Backup Engine: Keep the newest N, by hand](../backup-engine/README.md#keep-the-newest-n-by-hand).
- **Unidentified files**: listed on the Review tab and deleted like any
  other version, by ticking them. There is no "clear all" action.
- **Find what is worth deleting**: the list sorts by largest.

Rules that hold throughout:

- **Every delete is previewed first** (`POST /api/backups/delete/preview`,
  `POST /api/backups/keep-newest/preview`). The count, the total size and the
  files are shown before anything happens. Deleting has no undo: those files
  are the last copy of that version.
- **A delete names its versions.** The delete routes take version ids only.
  There is no "every version of this episode" request.
- **A delete carries what the screen showed** (`seen_links`). A version whose
  restore link changed since, or whose library cannot be read now, is held
  back and named.
- **Pinned versions are held back** unless explicitly included, and how many
  were held back is reported.
- **Files and index entry go together.** There is no way to drop the index
  entry alone: the index comes from the tree, so a row removed without its
  files frees no space and returns at the next rebuild.
- **The library is never touched.**
- **Only space that really left the disk is counted.** A version whose files
  were already gone is removed from the index and counts as zero.
- **In test mode a delete only rehearses.** The run says what it would remove
  and removes nothing, because the test server shares the real Backups folder.

### 9. Pinning

A pinned version is never removed by auto-delete, and is held back from a
bulk delete. The pin is written to the index and to the version's manifest, so
it survives a rebuild.

The Backups tab has a **Pinned** filter that lists only the pinned versions,
with their count and size. The slot and title lists of the API take the same
`pinned` option.

### 10. The auto-delete rule

By default: on, keeps the 2 newest old versions of each movie and episode,
never removes a version younger than 7 days (168 hours), never removes a
pinned one. Optional parts (a different keep per library, a maximum age, a
size limit, a daily run) are off until switched on.

It counts **like for like**: a kept subtitle, info file, trailer or empty
file is never a "newer version" of a kept video, so it cannot push the only
video out.

The rule is saved in the database, so it survives a restart and the
background work that applies it can read it. `BACKUP_RETENTION_*` in the env
file is the default when nothing has been saved.

What the rule picks, when it runs, and how each removal is recorded and
announced are in
[Backup Engine: The auto-delete rule](../backup-engine/README.md#the-auto-delete-rule).
A version of a file holding two episodes is removed only when it has fallen
out of the rule in **every** slot it belongs to.

An automatic removal is announced on Discord (`backup.retention_deleted`, see
[notifications](../notifications/README.md)), listed in Activity with the full
path of every file that went, and pushed to the open page.

## Behaviour worth knowing

- **Timestamps are UTC everywhere**, to the millisecond. Versions inside a slot
  are ordered by the time they were kept, and two filings are never given the
  same millisecond.
- **Explore reads the same index.** It lists a title's kept versions by slot,
  and a title is matched through the title table, so a renamed folder keeps
  its history.
- **A restore is not a transfer.** It is listed on the Backups page and beside
  the file in Explore, not in Transfers, and it takes no transfer slot. It
  keeps syncs out of the folder while it works.
- **The two instances share this folder.** The test server only rehearses, so
  it never moves or deletes anything here. Each instance checks its own index
  against the folder, so both list the same versions. Neither removes the
  other's working files: a tray, a plan file or a half-copied piece that
  belongs to a copy this instance does not know is left alone.

## Data

Created in `models/database.py`, read and written through
`models/backup_capture.py`. Full column reference:
[../../reference/database-schema.md](../../reference/database-schema.md).

`backup_capture`, one row per version:

| Column | Notes |
| --- | --- |
| `capture_id` | `<UTC time>__<short tag>`, the folder name, unique across the tree |
| `library` | `movies` / `shows` / `anime` |
| `title` | The title's folder name when it was kept |
| `media_title_id` | The title in the title table. Follows a renamed folder |
| `season_number`, `episode_number` | Null for movies |
| `release_year` | Movies only |
| `slot_key` | `shows\|example_show\|S01E01` |
| `capture_path` | Relative to `BACKUP_PATH` |
| `captured_at` | UTC, to the millisecond |
| `source_transfer_id`, `source_ref` | The transfer or job behind it |
| `reason` | `sync_replace`, `explore_replace`, `explore_repair`, `track_edit`, `file_manager_delete`, `restore_swap` |
| `origin`, `run_id` | The kind of engine run that made it, and the run |
| `swap` | For a version a restore swapped out: the details Undo needs |
| `kind` | `slot`, `extras`, `unsorted` |
| `file_count`, `total_size` | From the files inside |
| `pinned` | Auto-delete skips it |
| `status` | Whether the files are still on disk: `present` or `files_removed` |
| `checked_at` | When the index check last read this version's folder |

`backup_capture_file`, one row per file: its name inside the version, size,
time, whether it is a video, and what the engine knows about it: `library_path`
(its exact path inside the library), `path_source` (`recorded` or `derived`),
`role`, `season_number`, `episode_number`, `media_file_id` (the media file it
stands behind) and `quick_hash` (its fingerprint).

`backup_capture_key`: `(capture_id, slot_key)`. One row per version, except a
file holding two episodes, which has one per episode.

The engine's own tables (`backup_run`, `backup_run_stage`, `backup_run_event`,
`backup_run_item`) are described in
[Backup Engine: Data](../backup-engine/README.md#data).

## API

All endpoints require authentication. Full contracts:
[../../reference/api.md](../../reference/api.md).

| Endpoint | Purpose |
| --- | --- |
| `GET /api/backups/overview` | Totals, disk, the auto-delete rule, where the space goes, libraries |
| `GET /api/backups/titles?library=&pinned=` | Titles holding versions. `pinned=1` keeps the titles with a pinned version |
| `GET /api/backups/seasons?library=&title=` | Seasons within a title |
| `GET /api/backups/slots?library=&title=&season=&search=&limit=&offset=&sort=&pinned=` | Slot list with version counts. `sort=size` puts the biggest first. `pinned=1` keeps the items with a pinned version |
| `GET /api/backups/slot?slot_key=` | One slot's versions and what the library holds now |
| `GET /api/backups/captures/<id>` | One version with its files and the runs that touched it |
| `GET /api/backups/unsorted` | Files that could not be identified |
| `GET /api/backups/for-media?media_type=&folder=&season=` | Every kept version of one title, grouped by episode |
| `POST /api/backups/restore/plan` | Preview a restore of one or more versions |
| `POST /api/backups/restore` | Restore one or more versions as one run |
| `POST /api/backups/captures/<id>/plan` | Preview a restore of one version. Omit `files` for all; `[]` is rejected |
| `POST /api/backups/captures/<id>/restore` | Restore one version. `ignore_playback: true` restores while a file it replaces is being watched |
| `POST /api/backups/runs/<run_id>/undo` | Undo a restore |
| `GET /api/backups/runs`, `GET /api/backups/runs/<run_id>` | The engine's runs, and one in full |
| `GET /api/backups/engine`, `GET /api/backups/engine/coverage` | The flow as data, and which records have really been written |
| `POST /api/backups/captures/<id>/pin` | `{"pinned": true\|false}` |
| `POST /api/backups/captures/<id>/delete` | Remove one version, files and index entry together. `seen_link` is required |
| `POST /api/backups/delete/preview` | What a delete would remove, and the space it frees: `capture_ids`. Reads only |
| `POST /api/backups/delete` | Remove many at once: `capture_ids`, `seen_links` (required), `include_pinned` |
| `POST /api/backups/keep-newest/preview` | What "keep the newest N" would remove out of the ticked versions: `capture_ids`, `keep`. Reads only |
| `POST /api/backups/keep-newest/apply` | Remove that list: `capture_ids`, `keep`, `approved` (the ids the preview showed) |
| `POST /api/backups/rebuild` | Write the index again from the tree |
| `GET /api/backups/index?library=&title=&season=&episode=&same_as=&state=&group=&reason=&kind=&search=&pinned=&media_title_id=&sort=&titles_limit=&titles_offset=` | Every version with its files, places and restore link. Filtered, sorted and paged by whole titles on the server |
| `GET /api/backups/review` | What needs a look: unmapped versions, versions the library already holds, leftovers |
| `POST /api/backups/check` | Compare the folder with the index now |
| `POST /api/backups/leftovers/delete` | Remove chosen leftovers. `{"paths": [...], "confirm": true}` |
| `GET /api/backups/retention` | The auto-delete rule and disk usage |
| `POST /api/backups/retention` | **Save** the rule |
| `GET /api/backups/retention/queue?days=` | What the rule removes on its next run, and within `days` |
| `POST /api/backups/retention/preview` | What the rule would remove now |
| `POST /api/backups/retention/apply` | Run the rule now. `approved` (the ids the preview showed) is required |

## The screen

The Backups page (`components/pages/backups.tsx`) has five tabs: Backups,
Review, Runs, Storage, History. Details open in a pop-up (a bottom sheet on a
phone), never in a side panel.

**Above the tabs.** Four totals (items, versions, size, pinned) and **what
auto-delete removes next**: the versions due on the next run and those that
come due within 3, 7, 14 or 30 days, each with a Pin button. That list is the
rule's own answer from the server; the page works nothing out itself.

**Backups.** Every kept version, grouped by title. A title opens to a flat
list of its versions; each version names its season and episode and shows its
files, where each belongs in the library, why it was kept ("Replaced by a
sync", "Deleted in the file manager", "Swapped out by a restore", ...) and
its **restore link**: what the library holds for it now and whether it can go
back.

- **Filters.** Library, link chips (fine, needs a look, same as the
  library), Pinned, and search. Each chip shows how many versions and how
  much space it holds. A **season** filter appears once the list is down to
  one title that has more than one season.
- **Sort.** Newest or largest, over everything that matches.
- **Paging.** Titles load 60 at a time with "Show more titles". No version
  is out of reach, however many there are.
- **Scope.** The address can name a title, a season or an episode
  (`?library=&title=&season=&episode=`). The page then shows only that, says
  so in "Showing only" chips, and each chip can be removed. Explore's kept
  versions pop-up opens the page this way. Choosing another library, or a
  title on the Storage tab, drops the scope: the page shows what was asked
  for last.
- **Ticking.** Tick single versions, or a title to tick every version listed
  under it. There is no tick box for a season: filter to the title and the
  season, then tick the title. The bar that appears offers Restore, "Keep
  newest…" (with more than one ticked) and Delete.
- **A version's pop-up** lists every file with its path, says when a path was
  worked out from the folder instead of written down, and lists the other
  kept versions of the same movie or episode. From it a version can be
  restored, compared, pinned or deleted.
- A line at the top says when the list was last checked against the folder,
  with **Check now**.

**The restore pop-up** shows which file goes back and exactly where, and what
the library holds now, which is kept as a new version (a restore is a swap).
It says whether the restore is instant or runs in the background. When someone
is watching the file it is refused, names who, and offers "Restore anyway". On
the test server the button reads "Rehearse the restore" and the answer says
nothing was moved.

**The Keep newest pop-up** asks how many to keep (1, 2, 3 or 5) and lists
exactly what would go for that number. It says in words that newer versions
that are not ticked still count, that the grace period does not apply, and
that pinned versions and ones an Undo needs stay. "Delete" sends the list on
screen and nothing else. When nothing would go it says why that can be.

**Review.** Only what needs a look, in groups, biggest first: versions whose
title is gone from the library, unidentified files, versions with no video,
versions that are the very file the library already holds, and leftovers in
the folder. Versions are removed with the same delete pop-up as everywhere
else. Leftovers have their own confirm pop-up, and one that must not be
removed says why. Versions of a library that cannot be read are listed
without tick boxes, so an offline disk never offers its versions for removal.
On the test server every removal only rehearses.

**Runs.** Every run of the Backup Engine: what kind, how it ended, the title,
when, who asked, and how many files. Filters for kind and state, search, and
paging. A run's pop-up shows the seven stages, the records, and one line per
file (library, path, season and episode, from where to where, and the reason
when a file was left). A restore's pop-up has **Undo**, or the reason Undo is
no longer offered.

**Storage.** The auto-delete card, and where the space goes: by library, by
the reason a version was kept, artwork and unidentified files, and the
largest titles. A title is a link to its versions on the Backups tab.

**History.** The Activity entries about Backups.

**The auto-delete card** states the rule in plain sentences with an example.
Its pop-up edits every part of the rule (0 switches a part off), lists exactly
what would be removed before anything is, and has "Run now". "Run now" removes
the versions that list showed and no others; if more match by then, it says
how many and asks for a new preview. The Settings page shows the same rule
read-only and links here, so it is changed in one place.

A banner at the top says so when this is the test server, where every action
only rehearses.

**In Explore**, Remote and Local, a row that has kept versions carries a small
"kept N" marker (one request per open title, not per row). In Local, which
episodes a file holds comes from the server with the listing, so a file
holding episodes 1 to 3 carries the marker when only episode 2 has a kept
version. Its pop-up
shows the current file beside the kept versions, with Compare, restore one,
restore several (one per episode), Undo of the last restore, and a link that
opens the Backups page on that title, season or episode for pinning and
deleting. The listing refreshes after a restore or an undo. Versions of an
episode that is no longer in the library are reached from the title's own
"Kept N" count.

| Piece | File |
| --- | --- |
| Page and tabs | `components/pages/backups.tsx` |
| Backups tab | `components/backups/index-view.tsx`, `index-bits.tsx`, `index-check.tsx` |
| Version card, its facts, side-by-side compare | `components/backups/version-card.tsx`, `version-facts.tsx`, `version-compare.tsx` |
| Restore, delete and keep-newest pop-ups | `components/backups/restore-dialog.tsx`, `delete-dialog.tsx`, `keep-newest.tsx` |
| Review tab and leftovers | `components/backups/review-view.tsx`, `leftovers-dialog.tsx` |
| Runs tab and the run pop-up | `components/backups/runs-view.tsx`, `run-pop.tsx`, `run-bits.tsx`, `undo-block.tsx` |
| Storage tab | `components/backups/storage-breakdown.tsx` |
| Auto-delete card and pop-up, what goes next | `components/backups/auto-delete.tsx`, `upcoming-deletes.tsx` |
| History tab | `components/backups/history.tsx` |
| The address-bar scope | `routes/_authenticated/backups.tsx` |
| Disk space, rebuild | `components/backups/housekeeping.tsx` |
| Kept versions in Explore | `components/backups/kept-versions.tsx`, `lib/kept-versions.ts` |
| Types and hooks | `lib/backup-types.ts`, `lib/backup-runs.ts`, `hooks/useBackups.ts` |

## Related

- [../backup-engine/README.md](../backup-engine/README.md): every move on to the shelf or off it
- [../explore/README.md](../explore/README.md): the identity and inventory this reuses
- [../sync-engine/README.md](../sync-engine/README.md): which old file a sync replaces
- [../../plans/backup-restore-rework.md](../../plans/backup-restore-rework.md): the design of the tree, and the measurements behind it
- [../../reference/database-schema.md](../../reference/database-schema.md)
- [../../reference/api.md](../../reference/api.md)
- [../../reference/test-mode.md](../../reference/test-mode.md)
