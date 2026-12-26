# File manager (Explore's Local view)

Managing the files on the media server from inside Explore (2.4.3): open
folders, cut, copy, paste, rename, merge two folders into one, make a folder,
delete, and [upload files from your own device](uploads.md).

It is not a page of its own. Each Explore page (**Movies**, **TV Shows**,
**Anime**) has a **Remote | Local** switch at the top, beside the library
switch:

- **Remote** is Explore as it always was: the library compared with the remote
  server, and syncing from it.
- **Local** is the same library as it is on the media server's own disks, with
  tools to change files and folders.

Address: `/media/<library>?view=local`, plus `&path=<folder>` for an open
folder. Without `view=local` the address is the Remote view, so every existing
link to Explore still lands where it did.

Before this, every one of these changes meant an SSH login to the media server
and an `mv`, `cp` or `rm` by hand, with nothing recorded.

Everything in the Local view is on the media server's own disks. Nothing asks
the remote server anything, so it works with the connection to it down.

## What never happens

- **Nothing changes without a review.** Every action shows each step first.
  The server works the plan out again when the button is pressed and runs it
  only if it is still exactly what the review showed.
- **Nothing is written over.** A name that is already taken blocks that step.
  A merge leaves a file whose name is taken where it is.
- **Nothing outside the three library folders is reachable.** The library
  folder itself cannot be renamed, moved or deleted. A link is listed and
  left alone; a folder reached through a link cannot be opened.
- **A folder with another disk attached inside it is left alone**, and so is
  the folder a disk is attached at.
- **A delete goes to Backups unless you say otherwise.** The files leave the
  library and are kept in Backups, where they can be put back. Removing for
  good is a separate choice in the same pop-up.
- **Nothing is deleted without a password.** Either kind of delete asks for
  the signed-in admin's password again. Removing for good also asks for the
  name typed, the same as a delete on the remote server.
- **Nothing is removed from Backups to make room.** A delete here never
  clears an older backup.
- **The remote server is never asked.** What the review says about the remote
  server comes from what Explore's Remote view last saved.
- **Nothing happens on a schedule.** Every run is one an admin started.
- **A title a sync is using is left alone** until the sync is done.

## The Local view

**Browse the library.** Every folder and file at the top of the library
appears in one list. Search titles, choose a [filter](#what-it-knows-about-a-title)
or sort by name or most recent change. **Refresh** reads the media server.
Switching libraries keeps you in Local. A title a sync is waiting on or
copying into is marked **Sync running**.

**Check disk space.** Tap **Local files** at the top of the library for
free space, total capacity and the time of the last saved comparison. The
numbers cover the whole local disk, including space shared across libraries.

**Pick whole titles.** Tick them in that list, including on a phone. Select
all picks the available rows in the current results. Changing the library
search or filter clears those ticks. **New folder** works here too.

**Open a folder.** The arrow beside a series expands its folders. Tap the
name to open it. Movies has a flat list. A folder row opens it and a file
row ticks it. The list shows sizes or item counts and, where space permits,
when each item changed. Use the path or the browser's back button to return.

Opening a folder reads that one folder and nothing below it. Sizes of whole
folders are counted in the review.

**Actions.** For the ticked rows, or for the open folder when
nothing is ticked: **Cut**, **Copy**, **Rename** (one thing at a time),
**Delete**, and **New folder**. When something has been cut or copied, a
**Clipboard** block appears on top with **Paste here** and, for cut folders,
**Merge into this folder**. Below the widest screens the panel opens from the
**Actions** button, and a bar at the bottom of the screen shows what is ticked
or on the clipboard.

Every row also has a **⋯** menu with Open, Rename, Cut, Copy and Delete for
that one row, and What's inside and Edit tracks on a video. The menu acts on just that row even if other rows are ticked.

Keys, with rows ticked: `Ctrl+X` cut, `Ctrl+C` copy, `Ctrl+V` paste into the
open folder, `F2` rename, `Delete` delete, `Esc` clear the ticks, `i` what's
inside (one video ticked), `t` edit tracks.

A link is listed and cannot be ticked. Inside a title a sync is using, nothing
can be ticked and a note says why.

## Everything that changes a file is here

Decided 2026-12-17: the Remote view is for what the remote server has; anything
that changes or reads a file on the media server is in the Local view, for
every title, whether the remote server has it or not. Before this, these tools
were in the Remote view, so a local file had to be edited from a view named
after the other server, in a list three quarters of which was not on it.

The panel's **Media tools** block, for the ticked files or the open folder:

| Tool | Shown when | What it does |
| --- | --- | --- |
| **What's inside** | One video is ticked | Picture, audio and subtitles, read from the file. [Explore](../explore/README.md#whats-inside-one-file) |
| **Edit tracks** | Videos are ticked, or the open folder holds some | Tidies track names, removes subtitles. [Media tools](../media-tools/README.md#edit-tracks) |
| **Repair nested files** | The open title or season has files in a nested folder | Moves them into place, after a review. [Explore](../explore/README.md#repairing-misplaced-files) |
| **Episode titles** | The open title or season has episodes still named TBA | Gives them their real titles from Sonarr, else TMDB. [Renames](../renames/README.md) |

Nested files and TBA episodes also show as an orange and a violet strip above
the file list, with **Repair** and **Refresh titles** / **Apply N titles** on them, the
same strips the Remote view draws. With the **Needs titles** filter on, the
strip under the top bar offers **Check titles** and **Apply all ready** for
the whole library.

Two things are both called a rename, and they are different:

- **Rename** (the pencil, `F2`): you type the new name of one file or folder.
- **Episode titles**: DragonCP works out the real title of each episode still
  named TBA and shows every old and new name before anything changes.

### What it knows about a title

Beside a title in the list:

| Tag | Meaning | Where it comes from |
| --- | --- | --- |
| Blue cloud (On remote) | The remote server also has this title | Explore's last saved comparison |
| Mint disk (Only here) | The last comparison found no remote copy | A saved comparison less than a day old |
| **Nested** | Video files in a nested folder, where the media server cannot see them | The disk, read now |
| **TBA** | Episodes still named TBA, with how many have a title ready | The file records and the last title check |

The filters use the same facts: **All**, **On remote**, **Only here**,
**Nested** and (TV Shows, Anime) **Needs titles**, each with its count.
The filter buttons use the same cloud and disk icons as the titles. Hover
over either icon for its meaning. The compact filter menu spells out both names.

Folders containing files offer **List** and **Compare**. List shows the files
without location icons. Compare adds a **Copies** column on the right for
individual files. The green disk shows the local copy. A blue cloud means
Remote also had the file at the last comparison. A dash means the remote copy
was absent. A cloud with a question mark means Local has no reliable comparison
for this file. Opening the season or movie in Remote lets Local reuse its file
list while it is still in memory. Refreshing the page clears that list.

The Local view never logs in to the remote server to learn this.

- **On remote** is read from the comparison the Remote view saved. With no
  saved comparison, or one whose read of the remote server failed, nothing is
  tagged and the two filters are not offered.
- **Only here** is offered only when that comparison is under a day old. An
  older one can still say a title was there; it cannot say a title is not.
  Opening the Remote view (or its **Re-check sync**) saves a new one.
- **Nested** is counted from the disk every time, by the rule Repair uses, so
  the tag goes as soon as a repair has run.
- **TBA** is counted from the file records. Before a library has been indexed
  the count from the disk stands in.

One request carries all of it: `GET /api/file-manager/facts`. It walks the
library folder once; the folder lists themselves still read one folder each.

## Cut, copy and paste

Cut and Copy change nothing. They only note what was picked. The note survives
opening another folder, another library, or the Remote view and back. It is
gone when the browser tab is reloaded.

1. Tick rows (or use a row's **⋯**, or right-click it), then **Cut** or
   **Copy**.
2. Open the folder it should go to. It can be in another library.
3. **Paste here**, in the actions panel or by right-clicking the empty space
   in the folder. The review shows each step. Nothing has changed yet.
4. Press the review's button to run it.

Right click is described in
[Explore: Right click](../explore/README.md#right-click).

A cut row is shown faded with a **Cut** tag until it is pasted or the
clipboard is cleared with **Forget it**. After a cut is pasted the clipboard is
empty. After a copy is pasted it stays, so the same thing can be pasted again
somewhere else.

## The actions

**Paste after Cut (move).** The files and folders go into the open folder,
keeping their names. If something with the same name is already there the step
is blocked, and the review says to use Merge.

**Paste after Copy.** A second copy of each file or folder is made in the open
folder. The original is not touched. Each file is copied under a hidden
temporary name, read back and compared with what was written, and only then
given its real name. The review checks the disk has the room first and says how
much more space the copy uses. A name that is already taken blocks the step,
so a copy cannot be pasted next to its original. A folder with links in it is
not copied. Both the title copied from and the title copied into must be free
of syncs.

**Merge into this folder.** Offered when the clipboard holds cut folders.
Everything inside them goes into the open folder, folder by folder, so two
halves of one season or two folders for one title become one. A file whose
name is already taken in the target stays where it is; the review lists those
and says whether the two are the same size. The emptied folder is removed. If
any file stayed, the folder stays too.

**Rename.** One file or folder gets a new name in the same folder. A video
keeps its ending (`.mkv` stays `.mkv`), and the files that share its name go
with it: subtitles (`.en.srt`), artwork (`-thumb.jpg`), `.nfo`. The review
lists each of those with its old and new name.

**New folder.** Made in the open folder.

**Upload files.** Use **Upload** by the folder path (an up arrow on small
screens) to send files from your phone or computer into the open folder.
The review accepts video, subtitles, audio tracks, artwork, `.nfo` and `.strm`, and
nothing else. **Add subtitles** on a video names what you choose after that
video, so Jellyfin attaches it. All of it is in [Uploads](uploads.md).

**Preview a picture.** Tap the purple picture button beside the filename.
You can also choose **Preview** from the ⋯ or right-click menu, double-click
the row, or press Space when just that picture is ticked.

The preview shows the file type, dimensions in pixels and file size. A faint
grid shows through transparent areas. Swipe sideways, use **Previous** and
**Next**, or press the left and right arrow keys to browse the folder's
pictures. Choose **Zoom in** to inspect details. While zoomed, swipe or
scroll to move around the picture. **Fit** shows the whole picture again.

- It only looks. Nothing on the disk changes, so it works the same in test
  mode and while a sync is using the title.
- Pictures only: `.jpg`, `.jpeg`, `.png`, `.webp`, `.gif` and `.tbn`, the
  same endings an upload may have. `.svg` is left out because it can carry
  scripts.
- The file's first bytes are read before anything is sent. A file that is
  not really a picture is not shown, whatever its name says. The type the
  browser is told comes from those bytes, so a PNG named `.jpg` still shows.
- A link is never followed, and a picture over 64 MiB is not shown.
- Video is not previewed here.

**Delete.** See [Delete](#delete) below.

When the open folder itself is renamed, cut and pasted, or deleted, the view
steps out to the folder above it.

A new name cannot contain a slash or a line break, cannot start or end with a
space, cannot start with a dot, and cannot be longer than the disk allows.

## Delete

The pop-up opens on **Move to Backups**. **Delete for good** is the other
choice beside it. Picking one reads the disk again and shows that plan.

**Move to Backups (the default).** Each file leaves the library and is kept
in Backups by the [Backup Engine](../backup-engine/README.md), the same way a
file replaced by a sync is, with the reason **Deleted in the file manager**.
The whole delete is one engine run, and every kept file is written down with
the exact library path it had. To confirm: your password.

- A video, and the subtitles and artwork named after it, becomes a version of
  its episode or film. The Backups page can put it back, one episode or film
  at a time.
- A file that belongs to no single episode or film (a poster, a title's
  `.nfo`, a file not named like an episode) is kept with the title. It can be
  put back from the title's kept versions in Explore. The review counts these
  and says so.
- A link is removed, not kept. An empty folder and a half-made copy from a
  move that was cut short are just removed.
- The folder itself is not kept. Restoring an episode makes the title and
  season folders again.
- Backups keeps the newest versions of each episode or film (2 unless that
  was changed). The deleted file is one of those versions: it leaves Backups
  only when that many newer versions of the same episode or film have
  arrived. Pin it on the Backups page to keep it whatever arrives.
- If Backups is on another disk, each file is copied there, read back and
  checked before it leaves the library. The review checks the Backups disk
  has the room. On the same disk the move is a rename and is instant.
- If a file cannot be kept, it stays where it was. The files already kept
  stay in Backups, and the step fails saying how many were kept, how many
  were not, and why. Nothing is lost either way.
- With no Backups folder set, or one that cannot be written to, this choice
  is blocked and says why. Nothing is deleted for good unless that is chosen.

**Delete for good.** The files are removed from the media server. Nothing
goes to Backups and nothing can be put back. To confirm: type the name (or,
for several, `delete N items`) and enter your password.

A wrong password counts towards the sign-in lockout and is written to
Activity, for either kind.

## What the review shows

One line per step: what happens to it, how many files and how much. A step
that cannot run says why and is left alone; the others can still go ahead.

**Read this before you...** An amber block at the top of the review, above
the steps, lists everything the change will cost later. Each line has a
headline and one or two sentences. Renaming, moving and deleting something
the remote server still has is allowed; this block is where DragonCP says
what a later sync will do about it.

| Headline | When | What it means |
| --- | --- | --- |
| A sync can bring it back | A delete of something that is, or may be, on the remote server | The delete only removes it here. The next sync of it copies it here again. |
| The next sync may copy it again | A file, or a folder below a season, was renamed or moved | A sync matches files by name and folder. If the remote server still has it under the old name or in the old place, the next sync of that season downloads it again, and the renamed copy of the same episode goes to Backups. |
| Sonarr still files it under TV Shows | A title Sonarr or Radarr lists was moved to another library | The service's next automatic sync makes a new folder for it in the old library and copies everything again. Change the title's library in the service first. |
| Syncs find this title by name only | A title with no Sonarr or Radarr id was renamed or moved | A new name that differs by more than capitals, punctuation or a year gets a new folder and a full copy on the next sync. |
| Explore still goes by the old name | Any title folder that was renamed, moved to another library, or moved inside another title | The Remote view pairs titles by folder name and library, so it shows the title as missing here. A sync started from there makes a new folder under the old name and copies everything again. |
| Some files are kept with the title, not with an episode | A delete to Backups that includes posters, `.nfo` files or files not named like an episode | They are kept too, under the title's kept versions in Explore, and can be put back from there. A file that matches no title at all can only be taken from the Backups folder by hand. |
| Removed for good | Delete for good | Nothing is kept. This block turns red and holds the box to type the name in. |

**Good to know.** A plain block under the steps, for what costs nothing:

| Headline | When |
| --- | --- |
| Goes to Backups | Every delete that is kept. |
| How long Backups keeps it | Every delete that is kept, when Backups keeps a set number of versions. |
| Backups is on another disk | A delete whose files are copied to the Backups disk. |
| Goes to another disk | A move whose target is on a different disk. See below. |
| A copy uses more space | Every copy. It says how much. |
| Files with the same name stay | A merge found names taken in the target. |
| Automatic syncs follow it | A title Sonarr or Radarr lists was renamed. Syncs those services start go to the new name. |
| Syncs find a season by its number | A season folder was renamed. Syncs keep using it as long as the new name still has the season number in it. |
| Also still by the old name | A title folder was renamed or moved. Sonarr's rename notices for the title no longer find its files. A backup of a title that is not in the title table restores into the old folder name. |

**How it knows what is on the remote server.** It does not ask. Each time the
Remote view compares a library it saves the result, and the review reads that
saved result. So a warning says "is on the remote server (last looked 3 h
ago)" when the saved result lists the title, says "may still be on the remote
server" when there is no saved result, the last one failed, or it is more
than a day old, and says nothing about syncs only when a look from the last
day did not find the title there.

## Moving to another disk

On the same disk a move is instant: the file is not copied. Between disks it
is a copy, and the review says so and checks the target disk has the room.

1. Each file is copied to the target under a hidden temporary name.
2. The copy is read back and compared with what was written.
3. The copy takes its real name.
4. Only then is the original removed.

If anything fails, or **Stop** is pressed, the half-made copy is cleared away
and the original is where it was. A folder containing links is not moved to
another disk.

A Copy does steps 1 to 3 and stops there, on the same disk or another one.
**Stop** works the same way.

A restart in the middle can leave the temporary copy behind. It is listed in
the target folder with a **Leftover** tag and is safe to delete from the Local
view.

## While it runs

A run happens in the background; the pop-up can be closed. One run at a time.

Each step holds its title folder against syncs for as long as it takes, so a
sync arriving in the middle waits behind it instead of writing into a folder
that is moving. A step whose title became busy after the review is skipped.

A run cut short by a restart is marked **cut short** and never picked up
again. The step that was in progress says to check it by hand; the steps after
it say nothing was changed.

## The media index stays in step

Every change made here is written to the [media index](../media-index/README.md)
as it happens, in the same step that changes the disk. There is nothing to
press afterwards: an index check right after any of these finds nothing to
fix. That is the difference from a change made outside DragonCP (an `mv` over
SSH, another program): DragonCP cannot see that one happen, so the index is
wrong until **Check** on the Media index page finds it and an admin records
it.

| Change | The file table | The title table |
| --- | --- | --- |
| Rename a file | The same row, new path. History gains "renamed". | Unchanged |
| Rename or move a season or other folder | Every video in it keeps its row under the new path | Unchanged |
| Rename a title folder | Every video keeps its row | The title's row points at the new folder. A title only DragonCP lists is still one title, not two |
| Move a title to another library | Every video keeps its row and history, now listed under the new library | The title's row moves to the new library |
| Move a file or folder into another title | Rows kept; they now belong to that title | A title folder moved down inside another title stops being a title |
| Merge two folders | Moved videos keep their rows | One title is left |
| Copy | The copy gets a row and a history of its own, starting "Copied in the file manager" | A copied title folder is a new title only DragonCP lists; the Sonarr or Radarr id stays with the original |
| Delete to Backups | Marked removed. History gains "Deleted in Explore, kept in Backups" with a link to the backup | A title Sonarr or Radarr lists keeps its identity with no folder; one only DragonCP lists is dropped |
| Delete for good | Marked removed | The same |
| Restore from Backups later | The removed row comes back as "restored", history intact | The title gets its folder back |

Only videos have rows; subtitles and artwork are not in the index. In test
mode nothing is written, because nothing on the disk changed.

Also recorded:

- **Backups.** A delete that is kept adds versions with the reason "Deleted
  in the file manager", one Backup Engine run (kind `file_delete`) listing
  every file, and one line in Activity (`backup.capture`).
- **Activity.** One entry per run, naming the admin: `files.rename`,
  `files.move`, `files.copy`, `files.merge`, `files.mkdir`, `files.delete`.
  An upload is one entry per file, `files.upload`.
  A delete's entry says "kept in Backups" or "for good". A failed step and a
  wrong password are recorded too.
- **The other pages.** When a run ends the browser reads Explore, the media
  index, Backups and the disk figures again.

## Test mode

In test mode a run is a rehearsal: every check is made, each step is listed as
*Would run*, and no file or folder is touched. Nothing reaches Backups and
nothing is written to the media index. The password is still asked for a
delete. Activity records it as `files.rehearsal`.

## Known limits

- A backup of a title that is in the title table follows a renamed folder: it
  restores into the folder as it is named today, and Explore finds it under
  the new name. One that is not linked to a title restores into the folder
  name it had then.
- Explore's Remote view pairs a title with the remote server by folder name.
  A renamed title shows there as missing until the remote folder has the same
  name.
- A title Sonarr or Radarr lists that was moved to another library is put
  back in the old library by that service's next automatic sync, as a new
  folder. Change the library in the service to make the move stick.
- Sonarr's rename notices build the path from the remote folder name. After a
  title folder is renamed here they no longer find its files.
- An **Undo** of a track edit made before a file was renamed or moved cannot
  find the file under its old path.
- A deleted folder is not kept as a folder. Posters, `.nfo` files and files
  not named like an episode are kept in the Backups folder but can only be
  taken back by hand.
- A sync that was already queued for a folder when it was renamed still writes
  to the old name once the run lets it through. The review blocks a title with
  a sync waiting or running, so this needs a sync to arrive during the run.
- Jellyfin is not told. It picks the change up at its next library scan.
- The Remote view shows a folder as it was at its last check. **Re-check sync**
  there reads it again.
- Disk figures on the dashboard update at the next storage check, up to 15
  minutes later. The free space in the Local view is read live.
- The clipboard lives in the browser tab. It is not shared between admins and
  is gone after a reload.
- A copy cannot be given a new name in the same folder. Copy it to another
  folder, rename it there, then move it back.

## Where it lives

| Piece | File |
| --- | --- |
| Reading paths and names from the browser | `services/local_files/paths.py` |
| The few things done to the disk | `services/local_files/disk.py` |
| Listing, the plan, the run | `services/local_files/service.py` |
| Runs kept in the database | `models/local_files.py`, table `local_file_job` |
| Routes | `routes/local_files.py` (`/api/file-manager/...`) |
| Uploads | `services/local_files/upload_rules.py`, `services/local_files/uploads.py`; see [Uploads](uploads.md) |
| Showing a picture | `services/local_files/pictures.py`, `frontend/src/components/local-files/picture-pop.tsx` |
| Keeping a delete in Backups | `BackupEngine.keeping` (one keep session per job) in `services/backup_engine/intake.py`, called by `_do_backup` in `services/local_files/service.py` |
| A file's row following it to another library | `MediaFileStore.record(type_before=...)` in `models/media_file.py` |
| What is known about each title (`facts`) | `LocalFiles.facts` in `services/local_files/service.py` |
| The Local view | `frontend/src/components/explore/local-view.tsx` |
| Repair, Edit tracks and What's inside, opened from the Local view | `frontend/src/components/explore/use-local-tools.tsx` |
| Episode titles (both views) | `frontend/src/components/explore/use-title-renames.tsx` |
| The nested and TBA strips (both views) | `frontend/src/components/explore/tool-banners.tsx` |
| Shared toolbar and actions pop-up | `frontend/src/components/explore/view-switch.tsx` |
| The clipboard | `frontend/src/stores/file-clipboard.ts` |
| The review pop-up | `frontend/src/components/local-files/files-pop.tsx` |
| Which view an address opens | `frontend/src/routes/_authenticated/media/$type.tsx` |
| Tests | `tests/test_local_files.py`; the keep-session tests in `tests/test_backup_engine.py` |

API: [`../../reference/api.md`](../../reference/api.md#file-manager).
Table: [`../../reference/database-schema.md`](../../reference/database-schema.md).
