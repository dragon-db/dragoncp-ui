# Backup Engine

The Backup Engine is the one door to Backups (2.4.6). Every part of DragonCP
that keeps a file, puts one back, or deletes a kept version goes through it,
the same way every sync goes through the [Sync Engine](../sync-engine/README.md).

It exists for three reasons:

- **One flow.** A file that leaves a library, or comes back to one, always
  passes the same seven stages in the same order. No feature has its own way
  of moving a file into Backups.
- **It knows what every file is.** For each file the engine records the
  library, the exact path inside that library, and the media it belongs to: a
  movie, or a series, its season and its episode.
- **Everything is on record.** Each request is a *run* with its stages, its
  records and one line per file. "What happened to this file" has one place
  to look.

The Backups folder itself (the tree, the naming, the index) is described in
[backups](../backups/README.md). This page is about the engine that works on it.

## Where it lives

| Concern | Location |
| --- | --- |
| The engine: runs, stages, records, the playback question | `services/backup_engine/engine.py` |
| Keeping files: after a sync, Explore, repair, edits, deletes | `services/backup_engine/intake.py` |
| Restore and Undo | `services/backup_engine/swap.py` |
| Auto-delete, manual delete, pin, rebuild, pickup after a restart | `services/backup_engine/housekeeping.py` |
| The index check, the restore link of every version, the review list, leftovers | `services/backup_engine/index.py` |
| The flow as data: stages, kinds of run, states, record names | `services/backup_engine/stages.py` |
| Runs, stages, records and per-file lines in the database | `models/backup_run.py` |
| One file's facts, the version manifest, the one move | `services/backups/files.py` |
| The record format shared with the rest of DragonCP | `services/records.py` |
| Routes | `routes/backups.py` |

`TransferCoordinator` builds the engine (`backup_engine`) on top of the
Backups folder service (`backups`). `app.py` gives it the Jellyfin playback
check and the Jellyfin library scan, the same two the Sync Engine uses.

## The rule every flow follows

**New file first, old file after.** Nothing leaves a library until whatever
takes its place is proven on disk. A copy that fails, is cancelled, or is only
rehearsed leaves every file where it was.

The only exception is a file that would *block* a download: a file sitting
where a folder of the same name has to be created. That one is set aside
first, and put back if the copy does not finish.

## The seven stages

Every run passes these in order. A stage that does not apply to a kind of run
is marked skipped, with the reason, so every run shows the same seven steps.

| # | Stage | What it does |
| --- | --- | --- |
| 1 | **Receive** | Writes down the request before anything is touched: which part of DragonCP asked, for whom, and why. |
| 2 | **Identify** | For every file: the library, its exact place inside it, and what it is (movie, or series, season, episode). A path outside the library folders is refused. |
| 3 | **Guard** | Keeps syncs out of the folder, asks Jellyfin whether someone is watching, and for an upgrade checks that the new file really arrived. Nothing has moved yet, so a "no" changes nothing. |
| 4 | **Move** | Moves each file between the library and Backups. On the same disk that is a rename: instant, no second copy. If a step fails, what already moved is put back. |
| 5 | **File** | Writes the manifest beside the kept files, updates the index, and adds the line to the file's history. |
| 6 | **Verify** | Looks at the disk again and compares it with the plan: every file is where it should be, or listed with the reason it is not. |
| 7 | **Finish** | Frees the folder, applies the auto-delete rule when it is due, asks Jellyfin to scan, and writes the result to Activity. |

## Kinds of run

| Kind | Who asks | What it does |
| --- | --- | --- |
| `sync` | The Sync Engine, when a copy ends | Keeps the old file of each upgrade the Sync Engine planned. |
| `explore` | Explore (Sync, Download, Replace) | Same as a sync, for the list an admin approved. Opened when the queue takes the download and waits for the copy. |
| `repair` | Explore repair | Keeps the duplicate a repair removes. |
| `track_edit` | Edit tracks, when it rewrites a file | Keeps the original; the rewritten file takes its place. |
| `track_rename` | Edit tracks, when it only renames tracks | Moves nothing. It is recorded so the file's story has no gap. |
| `file_delete` | File manager "Delete, keep in Backups" | Keeps every file of the delete. |
| `restore` | Backups page, Explore | Swaps a kept version with the file the library holds now. |
| `undo` | The Undo button of a restore | Swaps them back. |
| `auto_delete` | After a run that kept something, the daily job, or "Run now" | Removes the versions the rule picks. |
| `manual_delete` | Backups page | Removes the versions an admin chose. |
| `pickup` | Startup, and every six hours | Files what an ended copy left unfiled. |
| `rebuild` | Backups page | Rebuilds the index from the folder. |
| `check` | Startup, every six hours, when the Backups page opens, or "Check now" | Compares the Backups folder with the index and fills in what is missing. Listed only when an admin asked or something changed. |
| `leftovers` | Backups page, Review tab | Removes chosen things in the Backups folder that belong to no kept version. |

A run ends in one of these states: `completed`, `partial` (some files could
not be done; each is listed), `failed`, `refused` (stopped before anything
changed), `rehearsed` (test mode), or `interrupted` (a restart cut it short).
While it works it is `waiting` (for a copy to end) or `running`.

## The handshake with the Sync Engine

The two engines split one job:

- The **Sync Engine decides which** old file each new file replaces. It does
  that at its safety check, from the dry run (`replacements.plan`).
- The **Backup Engine does every move.** When a copy ends, in any way, the
  coordinator calls `settle_transfer` with the transfer's final status and the
  plan. The Sync Engine moves no file into Backups.

What `settle_transfer` does:

1. **Completed copy.** For each planned replacement it checks the disk: the
   new file is at its final name and got there after the plan was made. Only
   then is the old file moved. A replacement that did not arrive leaves the
   old file in place, and says so. An old file that several new files replace
   (one file holding episodes 1 to 3, replaced by three single episodes) is
   one move: it leaves once, and only when **every** one of them has arrived.
2. **Someone is watching the old file.** It stays. The Sync Engine is told
   (`left_while_watched`) and a later sync of the folder finishes the job.
3. **Failed or cancelled copy.** Nothing is moved. A file that was set aside
   because it blocked the download is put back.
4. **Nothing to keep.** No run is opened, so clean syncs do not fill the list.
5. **Test mode.** The run only rehearses: it says what it would move.

The move is the last step before the folder is given to the next transfer, so
no other sync can write into the folder in between.

An Explore download works the same way. When the queue takes it, Explore hands
the engine the approved list (`expect`); the run waits until the copy ends and
then settles like any other. When a plan replaces a file that has the same
name on both sides, that file is still in the library when the copy starts,
so rsync would skip it as "already here". For such a plan the whole copy is
told to copy again even when name, size and time match (`--ignore-times`). The
plan marks this by writing `refetch.txt` beside its file list.

## How a feature uses the engine

| Feature | Call | Notes |
| --- | --- | --- |
| A copy ended | `settle_transfer(transfer_id, status, replace_plan)` | Called by the coordinator for every transfer, whatever its ending. |
| Explore approved a plan | `expect(transfer_id, dest_root, media_type, moves)` | Returns something to commit or undo, depending on whether the queue took the download. |
| Several keeps in one job | `keeping(kind, label=...)`, then `keep(paths)` per step, `put_back(paths, because)`, `close()` | One run for the whole job. Explore repair and file-manager delete use this. |
| One keep | `displace(paths, kind, ...)` | A one-step session. |
| Replace a file with a new one made here | `replace_file(path, incoming, kind)` | Edit tracks: the original is kept, the rewrite takes its place. |
| An edit that moves nothing | `note_in_place_edit(path, ok, what)` | Edit tracks, rename only. |
| Restore | `plan_restore(ids, files)`, `restore(ids, files, ignore_playback)` | One run, one or many versions. |
| Undo | `undo_state(run)`, `undo(run_id)` | |
| Delete kept versions | `delete(capture_ids, include_pinned, seen_links)` | By version id only, unidentified files included. `seen_links` is what the screen showed for each. |
| Keep the newest N of a selection | `keep_newest_preview(capture_ids, keep)`, `keep_newest(capture_ids, keep, approved)` | The auto-delete count, run by hand over the ticked versions only. |
| Auto-delete | `auto_delete_rule()`, `save_auto_delete()`, `auto_delete_preview()`, `auto_delete(approved=...)`, `auto_delete_queue(days)` | A run by hand removes only what its preview listed. |
| Pin, rebuild | `set_pinned(id, pinned)`, `rebuild_index()` | |
| Is the index right? | `check(asked, deep)`, `check_quietly()` | Reads the folder; writes only this DragonCP's index. |
| Can this version go back, and where? | `link_of(capture)` | Worked out from the library as it is now. Never stored. |
| Every kept file with its place and link | `index_view(filters, sort, titles_limit, titles_offset)` | The Backups tab. Filters, sorts and pages here, not on the screen. |
| What needs a look | `review()`, `leftovers()`, `remove_leftovers(paths)` | The Review tab. |
| Compare a kept file with the library's | `compare(capture_id, file)` | Reads only; uses the media tools. Compares with the file a restore would swap with. |

**No feature ships without its records.** A new feature that needs Backups
adds a kind (or reuses one) in `stages.py` and calls one of the doors above.
It does not move a file into the Backups folder itself, and it does not write
to the index itself.

## What the engine knows about each file

Each file a run touches is one line (`backup_run_item`):

- which library it belongs to (`movies`, `shows`, `anime`),
- its exact path inside that library (`library_path`),
- the title, and for an episode its season and episode number,
- its role: the video, a subtitle, artwork, an info file,
- where it was moved from and to, and whether that was a rename or a copy,
- the version it became, or came from,
- its size and time once placed, which is how Undo knows a file is untouched.

The same facts are written into the version's manifest
(`.dragoncp-version.json`, see [backups](../backups/README.md)), so they
survive a rebuilt index.

A title is linked to the title table by its stable reference (the id Sonarr or
Radarr gave it, and its TMDB match), so a version still belongs to its title
after the folder is renamed. A title only this machine knows has no Sonarr or
Radarr id; its TMDB match still names it.

Each kept file also knows:

- **where its library path came from** (`path_source`): `recorded` when the
  engine wrote it down as it kept the file, `derived` when it was worked out
  later from the folder the version sits in (every version kept before
  2.4.6). The screen says so, so a worked-out path is never taken for a fact.
- **the media file it stands behind** (`media_file_id`): the row of the media
  file index that holds its movie or episode in the library.
- **its quick fingerprint** (`quick_hash`), the same one the media file index
  uses. It is what proves "this kept file is the very file the library holds".

## The index check

The Backups folder is the truth. The index is what the screens read. Two
DragonCPs (production and the beta) share one Backups folder, and each has its
own index. So each one compares its index with the folder:

1. A version folder the index does not list is **added**.
2. An index entry whose folder is gone is **dropped**, and named in the run.
3. A version whose files changed on disk is **read again**. Its pin stays.
   "Changed" is judged file by file: the same names, each with the same size
   and the same time. A count and a total size are not enough, because a kept
   file renamed inside its folder has both, and a restore looks for it under
   the name the index lists.
4. Missing **links** are filled in: the title, each file's place in the
   library, the media file it stands behind, its fingerprint.
5. A version folder with no **manifest** gets one. Never in test mode.

When it runs: at startup, every six hours, at most once a minute when the
Backups page opens, and when an admin presses "Check now". It reads the folder
and writes only to this DragonCP's own database, so it is safe in test mode.

What it will not do:

- **Drop an entry it cannot be sure about.** Every version folder gets one of
  three answers: it **holds** files, it is **gone**, or it **cannot be told**
  (`indexer.folder_state`). It is gone only when it is absent and the folder
  above it could be read and does not name it, or when it was read in full and
  holds no file. A folder that cannot be opened, a folder above it that cannot
  be read or entered, a disk error, or a Backups folder that holds none of its
  usual folders (an empty mount point) is "cannot be told", and the entry and
  its pin stay. So does a version filed while the check was walking.
  "Read in full" means every file in it could be looked at, not only named: a
  folder that lists its names but cannot be entered was not read.
- **Shorten an entry.** A version folder that could only be read in part is
  not written down again. Its entry keeps every file it listed, and the check
  reports the folder as one it could not read. A short entry would make the
  version look like less than it is to everything that judges it.
- **Take a version from a restore.** A version a restore, an Undo or a delete
  is working on is skipped until that run has ended.
- **Wait.** A second check asked for while one is running answers "busy" at
  once and does not queue behind it.
- **Write an info file while the library is offline.** The manifest records
  where each file goes back to; with the library away that cannot be worked
  out, so the folder waits for a later check.
- **Empty the index because the disk is offline.** If the Backups folder is
  missing, or holds no version at all while the index lists some, the check
  stops and leaves the index as it is. "Rebuild index" is the only action
  that accepts an empty folder, and only after it has asked: when the folder
  holds none of its own folders while versions are listed, it changes nothing
  and the screen says the disk is probably not mounted. The admin has to
  press "Empty the list" for the entries to go.
- **Touch a folder being written.** A version folder changed in the last
  minute waits for the next check; the DragonCP that is filing it lists it.
- **Rename anything in test mode.** Two version folders with one id are
  reported, not repaired, on the beta.

When two folders carry one version id, the entry stays with the folder the
index already lists, and the other is reported.

A check is written down as a run when an admin asked for it, when it could not
finish, or when the list changed (a version added, dropped or read again, an
info file written). A quiet check that only filled in a missing detail, or
found everything in step, leaves no run.

## Restore links

For every kept version the engine answers one question: can it go back, and
where to. The answer is worked out from the library as it is right now, every
time it is asked (and reused for a few seconds). It is never stored: a stored
answer would be wrong the moment a sync, a rename or a delete changed the
library.

| State | Means | Group |
| --- | --- | --- |
| `replaces` | The library holds another file for it. A restore swaps the two. | ok |
| `slot_empty` | The title is in the library but has no file for this one now. A restore puts it back. | ok |
| `title_files` | Artwork or info files of a title that is in the library. | ok |
| `same_as_library` | The library already holds this exact file. Keeping it saves nothing. | reclaim |
| `title_gone` | The title's folder is no longer in the library. A restore would create it again. | review |
| `unidentified` | Nothing matched these files to a movie or an episode. | review |
| `library_offline` | The library folder cannot be read, so this cannot be judged. | unknown |

Flags add what the state does not say: the version holds no video (then it is
in the review group even when it could be restored), its path was worked out
and not written down, or its title is not in the media index.

"The same file" means the same size and the same fingerprint (the kept file's
from the index, the library file's from the media file index). When a
fingerprint is missing, the same size and the same time to the second.
A version is `same_as_library` only when that is true of **every** file in it:
a second video or a subtitle that exists only in Backups makes it `replaces`,
because deleting the version would lose that file.

The library is `library_offline` when its folder is missing, is empty, or
cannot be entered. An empty library folder is read as a disk that is not
mounted, never as "every title was deleted". A title folder that gives an
error is offline too; only a title that is plainly absent is `title_gone`.

**An offline library refuses, it does not guess.** While a library cannot be
read:

- a **restore** into it is refused. It would create the folder again on the
  wrong disk, where the real library hides it once it is back;
- a **delete** of its versions is held back. Nobody can tell whether a kept
  file is the last copy.

Both look at the library again at the moment they act, under the lock, and do
not reuse the answer from a few seconds ago.

**One rule says which library file a version swaps with** (`_swaps_with`).
Restore, the "swaps with" line on the screens and Compare all use it, so all
three name the same file:

- the same path wins, then the same name;
- for an episode, otherwise any video of that episode in the folder;
- for a movie, otherwise the only video in the folder. A movie folder can
  hold other videos on purpose (a trailer, another cut), so with several
  videos and no match there is no single file: the restore places the kept
  file beside them, and Compare says so (`note`) and compares with nothing.

The file a version would replace is looked for first in the folder the kept
file goes back to, so a show with no season folders, or a season folder with
its own name, is followed correctly.

## Review and leftovers

The Review tab lists everything worth an admin's look, and nothing else:

- versions with **no clean place to go back to** (`title_gone`,
  `unidentified`, no video),
- versions that are **the very file the library holds** (safe to remove),
- **leftovers**: things in the Backups folder that are no kept version.

| Leftover | What it is | Can be removed here |
| --- | --- | --- |
| Empty folder, empty version folder | A title, season or version folder with no file in it. | Yes |
| File or folder outside any version | Anything in the tree that is not part of its shape. | Yes |
| Half-copied pieces of an old copy | `.rsync-partial`, `.partials` at the top, from before each copy had its own tray. | Yes |
| Empty tray | `.staging/<id>` with nothing in it. | Only a tray of a copy this DragonCP knows, and not while that copy is alive. |
| Tray with files | Replaced files not filed yet. | Never. The pickup files them. |
| Explore plan files | `.explore-plans/<id>`. | Only for a download this DragonCP knows, that ended more than 7 days ago. |
| Version folder not listed | Kept files the index could not list. | Never. A check lists it as a version. |

**Nothing is removed unless an admin chooses it.** Removing leftovers is a run
(`leftovers`): the folder is read again at that moment, and only a path that
is still a leftover, that nothing wrote to in the last 15 minutes, and that
lies inside the Backups folder is removed. A kept version can never be removed
through this door. In test mode it only rehearses.

The list and the removal use the same tests, so a thing offered as removable
is not refused a moment later. Three more guards:

- **Unreadable is never empty.** A folder that cannot be read is not offered,
  and neither is a folder above or below a listed version. The same goes for
  anything that cannot be looked at, for a version folder that holds a
  half-copied piece, and for a folder moved aside by hand that still has
  version folders in it.
- **The Backups folder's own names are never loose files.** If a library
  folder, the tray folder or the plans folder is a link, a file or unreadable,
  it is named and never offered.
- **An "empty" folder is removed folder by folder**, each only if it is still
  empty at that instant. A file kept there between the look and the removal
  survives, and the removal reports nothing removed.
- **A link is never followed.** A link standing where a folder should be is
  left alone, and nothing outside the Backups folder can be reached.

**Every delete by hand is checked against what the screen showed.** The
screen sends the state it showed for each version (`seen_links`; `seen_link`
for a delete of one version). A request without it is refused, so no screen
can delete on an old view of the library. A version whose state has changed
since (for example the library's copy was deleted, so the kept one is now the
last copy) is held back and named, not deleted.

## Restore is a swap

Restoring version B of an episode:

1. The file the library holds now becomes a new version A, with the reason
   "Swapped out by a restore".
2. B's files move into the library, to the exact path each had.
3. B leaves Backups: it is in the library now.

On the same disk both steps are renames, so a restore is instant and uses no
extra space. On another disk it runs in the background with a checked copy.

A restore of several versions is **all or nothing**. If one move fails, what
already moved is put back and the run ends `failed` with nothing changed. The
closing message says "Everything was put back as it was" only after a look at
the disk. A file that could not go back is named with the place it is at.

The plan is made twice: once to answer, and again once the folder is locked,
because another restore may have ended in between. The second plan is the one
that runs.

**A file with two episodes** (`S01E01E02`) counts for both. Restoring it swaps
out every library video that holds either one. Restoring a single episode over
it is allowed, and the plan warns which episode leaves the library with it.
Explore lists such a version under each of its episodes.

**One episode is restored once.** A restore of several versions is refused
when two of them would put back the same episode. "The same" is judged four
ways, so a renamed title folder or a changed season layout cannot hide it: the
slot, the title's id in the title table, the title's folder as it is now, and
the folder each file goes back to, each with every episode the file holds.

A range counts for every episode in it: `S01E01-E03` and `S01E01-03` hold
episodes 1, 2 and 3. A number without an E counts only when it follows the dash
directly, is higher, and is at most 20 further. `S01E01 - 12 Examples` is one
episode. This is the one reader of episode numbers
(`services/explore/identity.parse_episode_keys`); the Sync Engine, Explore and
the media file index read a name the same way (see
[Sync Engine](../sync-engine/README.md#which-episodes-a-file-holds)).

**A version in use is never deleted.** While a restore or an Undo works on a
version, auto-delete and manual delete leave it alone and report it in
`held_back` with the reason. A version being deleted cannot be restored.

**A version folder is removed only when it was read and is empty.** After a
restore, an Undo or a roll-back, the folder a version left is removed with its
entry only when the folder could be read in full and holds no file
(`_folder_state_of`). If it could not be read at that moment, nothing is
removed, the entry stays, and the run says so. The files that were not
restored (a subtitle, a second video) may be in it.

**Every delete looks at the folder first.** Just before a version is removed,
by the rule or by hand, its folder is compared with its entry. A folder that
cannot be read in full, or that holds other files than the entry lists, is
held back with the reason.

A restore is refused while someone is watching a file it would replace. The
answer names who; the admin can restore anyway.

**Undo** reverses a restore: B goes back to Backups as it was, A goes back to
the library. Undo is offered only while

- the library still holds exactly the file the restore put there (same size
  and time), and
- version A is still in Backups.

A later sync, an edit or a delete ends the offer, and the screen says which.

Undo is also refused when it would **put an episode in the library twice**.
A single episode was restored over a file holding episodes 1 and 2; episode 2
was downloaded again since. Bringing the double file back would leave two
files of episode 2, so the Undo says which file is in the way and changes
nothing.
A version an available Undo needs is protected from auto-delete.
A pin that was set or removed while the restore was moving the files is the one
the Undo gives back.

Restores and Undos are listed on the Backups page and beside the file in
Explore. They are not transfers and are not listed in Transfers.

## The auto-delete rule

The default is what it has always been:

- on,
- keeps the 2 newest old versions of each movie and each episode,
- never removes a version younger than 7 days (168 hours),
- never removes a pinned version.

Optional parts, all off (0) by default:

| Setting | What it does |
| --- | --- |
| `BACKUP_RETENTION_KEEP_MOVIES` / `_SHOWS` / `_ANIME` | A different "keep" for one library. |
| `BACKUP_RETENTION_MAX_AGE_DAYS` | Removes any version older than this, even the last one kept of a file. |
| `BACKUP_RETENTION_EXTRAS_DAYS` | Removes kept artwork and info files older than this. |
| `BACKUP_RETENTION_UNSORTED_DAYS` | Removes unidentified files older than this. |
| `BACKUP_RETENTION_MAX_GB` | Keeps Backups under this size: oldest first, never the newest version of a file. |
| `BACKUP_RETENTION_DAILY` | Also runs once a day. |

When it runs:

- after a sync or an Explore download that kept something,
- once a day, when the daily switch is on,
- when an admin presses "Run now" (this works even with the rule off).

**"Run now" removes the list the admin saw, and nothing else.** The preview
lists the versions; the run is sent those ids (`approved`). A version is
removed only when it is in that list and the rule still picks it. Anything
the rule picks now that was not in the list is left alone and counted
(`not_previewed`), so the admin can preview again.

It never runs after a restore, and never in test mode. Every auto-delete is a
run: each removed version is listed with the part of the rule that removed it.

How it counts and what it will not do:

- **The disk has the last word.** Only versions whose folder really holds
  files are counted, so an index entry with no folder, or an emptied folder,
  cannot fill one of the "keep N" places and push out a version that exists.
  When the Backups folder cannot be read, auto-delete does not run.
- **An episode it cannot fully read loses nothing.** If any version of a
  movie or an episode cannot be read, none of that movie's or episode's
  versions is removed in that pass: the unreadable one may be the good one.
- **Like for like.** "Keep the 2 newest" counts copies of the same thing. A
  version counts as the **video** only when its folder holds the video the
  index lists: the same name, the same size, not empty, and for an episode a
  name that holds the episode it is filed under. A version with only a
  subtitle, an info file, artwork or a trailer counts only against versions
  of that same kind. So newer side files, an empty file or a trailer can
  never push out the only real video.
- **A video nobody can vouch for freezes its episode.** A kept video that was
  renamed, cut short or swapped inside its folder is neither counted nor
  removed, and nothing else of that movie or episode is removed until "Check
  now" has put the list right.
- **A pin set during the pass is respected.** Each version is read again just
  before it is removed; one that was pinned or left Backups since it was
  chosen is held back.
- **The count is taken again at the moment of removal.** "Keep the 2 newest"
  chose a version because 2 newer ones existed. If an admin's delete or a
  restore took one of those in the meantime, the version stays, and the rule
  looks at it again next time.
- **A renamed title is one title.** Versions are counted per title and
  episode by the title table's id, not by the folder name, so a title that
  was renamed does not keep N versions under each name.
- **The grace period holds for every part of the rule**, including the age
  limits.
- **The size limit never takes the only copy.** It never removes the newest
  version of a file, and never artwork, info or unidentified files (each of
  those is the only copy of itself; their own age rules apply).

The rule explains itself in sentences (`in_words`), with an example, and the
preview lists exactly what would go before anything is deleted.

### What goes next

`auto_delete_queue(days)` is the rule's own answer to "what goes on the next
run, and what within N days if nothing changes" (0 to 90 days). It makes the
same choice the run makes, at two moments: now, and N days from now. So pins,
an Undo still on offer, like for like, double episodes and the size limit are
all in it. The Backups page shows this list and works nothing out itself.

### Keep the newest N, by hand

An admin ticks versions on the Backups tab and asks to keep the newest N of
each movie and episode among them. It is the auto-delete count, run once:

- **only ticked versions can go**, but every version counts. A newer version
  that is not ticked still counts as one of the N, so all the ticked ones of
  an episode can go;
- the **grace period does not apply** (the admin chose these), and the other
  parts of the rule (ages, size limit) are off for this run;
- everything else holds: pins, a version an Undo needs, like for like, a file
  with several episodes goes only when each of them has N newer copies, and
  an episode with an unreadable version loses nothing;
- it is **previewed first**, and the run removes only the versions the
  preview listed (`approved`), each counted again on disk as its turn comes.

There is no other bulk rule. Deleting "every version of this episode but the
newest N" by slot was retired with it: it counted index rows, so a newer
subtitle could push out the only video.

## Records

The engine writes records in the format shared across DragonCP
(`services/records.py`):

- a fixed **event name** from the catalogue in `stages.py` (for example
  `guard.arrival`, `move.kept`, `file.version`),
- an **outcome**: `ok`, `failed` or `skipped`, with a reason when it is not `ok`,
- the **facts** as data,
- a **sentence** an operator can read.

Every run ends with `run.closed`: how many files were expected, and how many
were done, failed and skipped. `GET /api/backups/engine/coverage` counts, from
the records alone, which events have really happened on this machine and which
never have.

## After a restart

At startup, and every six hours:

- a run that was `running` when the process stopped is closed as `interrupted`,
- a restore or an Undo that was cut short is settled first (see below),
- a run still `waiting` for a copy is settled if its copy has ended,
- the index is checked against the Backups folder (see "The index check"),
- files an ended copy left in its tray are filed as versions.

Trays of copies this DragonCP does not know are left alone: the two instances
on this machine share one Backups folder.

### A restore or an Undo that was cut short

What happens depends on how far the files got:

- **Only some files had moved: it is rolled back.** Every file goes back, from
  the run's own file lines checked against the disk. The run ends `interrupted`
  and Activity says the restore failed. A file whose place is taken is never
  written over it: it stays in Backups, is listed there, and the run says where.
- **One episode never gets two files.** Before a library file goes back, the
  library is looked at: when it now holds another video for that episode or
  movie (a later restore, a sync's upgrade, or the restored file that could
  not leave), the old file stays in Backups as a kept version and the run
  names it. This holds for a roll-back after a restart and for one made at
  once when a restore fails half-way.
- **Every file had moved: it is finished.** No file moves. The missing records
  (index, Undo data, file history, Activity) are written and the run ends
  `completed`, so a restore can still be undone. A restore the admin was told
  had worked is never reversed, not even days later.

How it tells the two apart: once the last file is in place, and before the
admin gets an answer, the run is marked `all_moved` in the database. If that
mark cannot be written, the swap is put back and reported as failed. A run
without the mark is still finished when the disk shows every file in its new
place, and the mark is the first thing written then. File history and "Restored" in Activity are only written after the mark,
so neither can name a restore that was rolled back.

If the database fails after the mark, the missing records are tried again
twice within a few seconds, so a short error still ends `completed` with Undo.
If it keeps failing, the run is finished as soon as the database works again:
when the next run opens, at the next pickup or at the next start.

**The rollback goes before the queue.** The folders are locked while DragonCP
starts, before the queue moves. A sync that only waits in the queue has written
nothing, so the rollback goes ahead of it and the sync starts afterwards.
When two cut-short swaps need the same folder, the lock is handed from the
first to the second, so the folder is never free in between.

**When it cannot be settled yet, it stays open.** That is when a copy is really
running into the folder, or the Backups folder or the library folder cannot be
read (an empty mount point counts). Nothing is changed, the run says what it
waits for, and its versions cannot be deleted. It is tried again at every
pickup and every start.

In test mode nothing is moved.

## Test mode

In test mode (`TEST_MODE=1`, the beta instance) every flow **rehearses**: the
run records what it would do and moves nothing. Auto-delete, pickup, manual
delete and removing leftovers do not act. This is what makes it safe for the
beta to share the real Backups folder and libraries with production.

What still works in test mode, because it only reads the shared folder:

- the **index check**, so the beta's Backups page shows what is really in the
  folder (it writes no manifest and renames nothing),
- **restore links**, the Backups and Review tabs, the auto-delete queue, and
  comparing a kept file.

A **pin made in test mode** is kept in the beta's own index only. The live
server never sees it, and the screen says so.

A caller must check `rehearsed` before it removes anything itself: a rehearsed
keep answers "ok" with nothing kept.

## Data

| Table | Holds |
| --- | --- |
| `backup_run` | One row per request: kind, state, who asked, the title it is about, expected and actual file counts. |
| `backup_run_stage` | The seven stages of each run, with status and a sentence. |
| `backup_run_event` | The records. |
| `backup_run_item` | One row per file. |

Version rows (`backup_capture`, `backup_capture_file`) gained the run that made
them, the title link, when the folder was last checked, and per file the
library path and where it came from, the role, season and episode, the media
file it stands behind and its fingerprint.
See [database schema](../../reference/database-schema.md).

## API

| Route | Does |
| --- | --- |
| `GET /api/backups/engine` | The flow: stages, kinds, states, record names. |
| `GET /api/backups/engine/coverage` | Which records have really been written here. |
| `GET /api/backups/runs` | Runs, newest first. Filters: `kind`, `state`, `search`, `library`, `title`, `season`. |
| `GET /api/backups/runs/<run_id>` | One run: stages, records, files, and whether it can be undone. |
| `POST /api/backups/runs/<run_id>/undo` | Undo a restore. |
| `POST /api/backups/restore/plan` | Preview a restore of one or more versions. |
| `POST /api/backups/restore` | Restore one or more versions as one run. |
| `GET /api/backups/for-media` | Every kept version of one title, grouped by episode, for Explore. |
| `POST /api/backups/captures/<id>/compare` | A kept file and the library file a restore would swap it with, read side by side: length, video, audio and subtitle tracks. |
| `GET /api/backups/index` | Every kept version with its files, each file's library, path, season and episode, and the restore link. Filters: `library`, `state`, `group`, `reason`, `kind`, `search`, `pinned`, `media_title_id`, `title`, `season`, `episode`, `same_as`. `sort` and paging by whole titles. |
| `POST /api/backups/delete/preview`, `POST /api/backups/delete` | Preview and delete chosen versions (`capture_ids`, `seen_links`). |
| `POST /api/backups/keep-newest/preview`, `.../apply` | Keep the newest N of the ticked versions (`capture_ids`, `keep`, and `approved` to apply). |
| `GET /api/backups/retention/queue` | What auto-delete removes next, and within `days`. |
| `POST /api/backups/retention/preview`, `.../apply` | What the rule would remove now, and "Run now" (`approved`). |
| `GET /api/backups/review` | What needs a look: versions with no clean restore link, versions that are the same as the library file, and leftovers. |
| `POST /api/backups/check` | Compare the Backups folder with the index now. |
| `POST /api/backups/leftovers/delete` | Remove chosen leftovers (`paths`, `confirm`). |

The rest of the Backups API is in [API reference](../../reference/api.md).

Socket.IO: `backup_run` (a run changed) and `backup_run_event` (a record was
written).

## Related

- [Backups](../backups/README.md): the folder tree, the manifest, the index, the screen.
- [Sync Engine](../sync-engine/README.md): the other half of the handshake.
- [Explore](../explore/README.md), [file manager](../storage/file-manager.md),
  [media tools](../media-tools/README.md): the features that call the engine.
- [Test mode](../../reference/test-mode.md).
