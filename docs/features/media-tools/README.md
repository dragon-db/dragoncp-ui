# Media tools

Which media tools each machine has, and proof that they read the library.
**Settings → Tools** shows two cards. **Media server** is the machine
DragonCP runs on, where files land. **Remote server** is the machine files are
synced from. Each card lists the tools found and their versions, the install
command for any that are missing, and the result of reading one real file from
each library (Movies, TV Shows, Anime) with every reader found: whether it
worked, how long it took, and what the file holds (video, audio and subtitle
tracks, length, attachments, chapters).

Explore uses the same reading for **What's inside**: a window showing one
file's picture, audio and subtitles on both servers side by side, with what
would change if the remote copy replaced yours (see
[Explore](../explore/README.md#whats-inside-one-file)).

**Edit tracks** (Explore's Local view) is the one part that writes: it tidies track names
and removes subtitle tracks in the media server's files, for one file, the
picked episodes or a whole season, with a preview first and Undo after (see
[Edit tracks](#edit-tracks) below).

This is TASK-029. Collecting track metadata after a sync and standards checks
come later: see the plan in `planning/media-tools-next.md` (local only) and
Nexus project `DCP`. The remote server is only ever read. DragonCP
never edits a file there (operator, 2026-11-14).

Last updated: 2026-12-17
Primary files: `services/media_tools/`, `routes/media_tools.py`, `ssh.py`
(`run_command`), `frontend/src/components/settings/media-tools-tab.tsx`,
`frontend/src/hooks/useMediaTools.ts`,
`frontend/src/components/explore/file-details-dialog.tsx`,
`frontend/src/components/explore/track-edit-dialog.tsx`,
`frontend/src/lib/media-details.ts`

## Where it lives

| Concern | File |
| --- | --- |
| The tools DragonCP knows, how to ask each for its version, install commands | `services/media_tools/catalog.py` |
| Each reader's command line, and its JSON answer turned into one shape | `services/media_tools/readers.py` |
| Finding the tools, the sample reads, one file's basic information, spacing on the remote server | `services/media_tools/service.py` |
| Endpoints | `routes/media_tools.py` |
| A remote command with a deadline, reading its output while it runs | `ssh.py` (`SSHManager.run_command`) |
| The tab | `frontend/src/components/settings/media-tools-tab.tsx` |
| Reading and checking | `frontend/src/hooks/useMediaTools.ts`, `frontend/src/lib/media-tools-types.ts` |
| Explore's What's inside window, and how two copies are compared | `frontend/src/components/explore/file-details-dialog.tsx`, `frontend/src/lib/media-details.ts` |
| Track names: cleaning, rewriting, release-group words, subtitle kinds (pure functions) | `services/media_tools/track_names.py` |
| Edit tracks: preview, the job, rewrites, Undo, the edit record | `services/media_tools/track_edits.py` |
| Edit tracks window | `frontend/src/components/explore/track-edit-dialog.tsx` |
| Holding a folder against syncs while a job runs | `services/queue_manager.py` (`hold_folder`) |
| An edited file read as In sync by Explore | `services/explore/service.py` (`_mark_edited`), `services/explore/inventory.py` (`edited_from`) |
| Wiring (shares the Explore browse session) | `app.py` |

## How it works

### 1. The tools

| Tool | Family | Looked for on | Used for |
| --- | --- | --- | --- |
| `mkvmerge` | MKVToolNix | both | Reads an MKV file's tracks, languages, names, flags, attachments and chapters. **Required**: without it the card says the server cannot read MKV files |
| `mkvinfo` | MKVToolNix | media server | Raw element tree, for a file mkvmerge rejects |
| `mkvextract` | MKVToolNix | media server | Pulls a subtitle, font or chapter list out |
| `mkvpropedit` | MKVToolNix | media server | Edits names, languages and flags in place (not used yet) |
| `ffprobe` | FFmpeg | both | Reads any container, MP4 included |
| `ffmpeg` | FFmpeg | media server | Full decode check (not used yet). Never used to re-encode |
| `mediainfo` | MediaInfo | both | A second reading from a different library |
| `nice`, `ionice` | coreutils, util-linux | both | Every read runs at the lowest CPU and idle disk priority |
| `timeout` | coreutils | remote server | Stops a remote read that runs too long |

On the media server a tool is looked for on DragonCP's own `PATH` and in
`/usr/local/bin`, `/usr/bin`, `/bin` and `/snap/bin`. The production unit's
`PATH` has no `/snap/bin`, and MediaInfo is often installed as a snap. A tool
found outside the process's `PATH` says so. A snap also gets a note that it can
only read files inside a home folder. On the remote server the search adds
`~/.local/bin` and `~/bin`.

### 2. A check

**Check** on a card finds the tools, asks each for its version, then reads
one file per library with each reader found. The file is the first `.mkv` in
name order (hidden files skipped), or the first other video when a library has
no MKV. On the media server the search looks at no more than 5,000 folder
entries. On the remote server it is one `find … -print -quit`, stopped after
15 s.

The card's state:

| State | Meaning |
| --- | --- |
| Reads your media (green) | mkvmerge works, and every reader read its file |
| Reads your media, with gaps (amber) | mkvmerge works, but a tool is missing or not working, or a reader failed on a file. The sentence names which |
| Cannot read your media (rose) | mkvmerge is missing or broken, or failed on an MKV file |
| Could not check (amber) | The remote server could not be reached. The sentence is the browse session's own reason |
| Not checked yet (grey) | Nothing has been checked since DragonCP started |

An empty library is not a tool problem. Its row says "No video file found"
and the card can still be green.

On the media server each sample also says whether DragonCP could write to the
file, and whether the file has another hard link on the disk. Track edits
use both answers.

### 3. When a check runs

- Opening the tab reads the last results and runs nothing.
- **Media server**: the first time the tab opens after DragonCP starts, it
  checks by itself. A check takes about 1–2 s.
- **Remote server**: it checks by itself only when the browse session is
  already open. A page view never causes a login. **Check** by hand goes
  through the shared browse session (`services/remote_session.py`). Auto-connect,
  its back-off after failures and its pause after a refused login all apply. A
  check by hand within 30 s of the last one returns the last result instead of
  running again. A remote check uses one command to find the tools and one per
  library, all on the one session. Measured 2026-11-14: about 6 s including the
  login.
- Results live in memory. A restart forgets them, and the next visit checks
  again.

### 4. One file's basic information

`POST /api/media-tools/probe` reads one file in a library on either machine.
It returns the container, title, length, fonts, chapters and every track in
the same shape whichever tool answered:

| Per track | What it holds |
| --- | --- |
| `format` | The name a person knows: `HEVC`, `H.264`, `DD+`, `TrueHD Atmos`, `SRT`, `ASS`, `PGS`. `codec` keeps the tool's own name |
| `language`, `language_ietf` | As the file states it (`eng`, `en`); mkvmerge also gives the full tag (`es-419`, `pt-BR`) |
| `default`, `forced`, `hearing_impaired`, `visual_impaired`, `commentary`, `original` | The track's flags. SDH is `hearing_impaired`; audio description is `visual_impaired` |
| `channels`, `width`, `height`, `frame_rate`, `bitrate` | Sound and picture. `bitrate` (bits per second) is what the file records; mkvmerge writes it into files it builds, other tools may not |
| `hdr` | `HDR10`, `HDR10+`, `HLG`, `Dolby Vision`, or `null` |

mkvmerge reads Matroska files (`.mkv`, `.mka`, `.mks`, `.mk3d`, `.webm`).
ffprobe reads everything else. The next installed reader steps in when one is
missing, or the caller can name one. Explore's What's inside window is its
first user; collecting metadata after a sync builds on it next.

Before any check has run, the first probe on a server only looks up which
tools it has (one command; on the remote server, one command on the browse
session) and keeps the answer. It does not run the full check, so Settings
still says "Not checked yet". Measured 2026-11-14: the first remote read 1.3 s,
later ones about 0.5 s; on the media server 0.07–0.3 s.

What the tools can and cannot say:

- **Dolby Vision**: mkvmerge reports only the colour information, so a Dolby
  Vision file with an HDR10 base reads `HDR10` there. ffprobe and MediaInfo
  see the Dolby Vision record.
- **Atmos**: mkvmerge names TrueHD Atmos; it cannot see Atmos inside DD+.
  MediaInfo can. On the media server an `.mkv` is read by mkvmerge, so DD+
  Atmos shows as `DD+`.
- **MediaInfo** gives no fonts and no hearing-impaired flag (`null`).

## Edit tracks

Releases fill track names with credits: the release group (`[GROUP]
English`, `Signs & Songs@GROUP`), the encoder (`Encoded by …`), a site
(`… @ example.tv`). Jellyfin shows the name as the track's title, so the junk
lands in every player menu. Releases also carry subtitles in languages nobody
here reads. **Edit tracks** fixes both, from Explore's Local view (since 2.4.3;
it was in the Remote view before, see
[File manager](../storage/file-manager.md#everything-that-changes-a-file-is-here)):

- the actions panel: **Edit tracks of the season**, or **of N files** when
  episodes are picked (a movie: **Edit this movie's tracks**);
- the **t** key, on the same files;
- **Edit tracks** in the What's inside window, for that one file.

### Choices

| Choice | Options | Default |
| --- | --- | --- |
| Video names | Keep, Clean, Clear | Clear: video names are almost always encoder credits |
| Audio names | Keep, Clean, Rewrite, Clear | Clean |
| Subtitle names | Keep, Clean, Rewrite, Clear | Clean |
| Embedded title (the title stored inside the file, the Matroska segment title; never the file's name) | Keep, Clean, Clear | Clean: cleared when it is a release name, kept when it is a plain name |
| Words to remove | Ticked words, removed with the brackets around them | Release groups and bracketed credits, and words removed before |
| Remove subtitles | Groups by language and kind: `French`, `English · SDH`, `English · Forced`, `English · Signs & Songs` | None |
| Find and replace | Up to 5 rules, plain text or a pattern, run on the new names | None |

- **Embedded title → Clean** (the default since 2.4.3; it was Clear) clears
  the title only when it reads as a release name or a credit: quality, source
  or codec words (`1080p`, `WEB-DL`, `x265`), a dotted or underscored name with
  no spaces (`A.B.C`), square brackets, a file extension, a site, `Encoded by
  X`, or a ticked word. A plain name (`Example Film`, `E.T.`, `Episode Name`)
  stays, and when in doubt it stays. Some players show this title in place of
  the file's name, and Jellyfin can be set to prefer it, so a correct one is
  worth keeping. **Clear** removes it from every file. The file's own name is
  never touched by Edit tracks.
- **Clean** (track names) drops the ticked words, sites (`example.tv`), a credit after an at
  sign (`Signs & Songs@GROUP`), the uploader before `@ site`, and encoder
  credits (`Encoded by`, `Presented By`, `Remux by`, a name that is only
  `By X`). It keeps what describes the track: `SDH`, `Forced`, `Signs &
  Songs`, `Commentary by the director`, a bitrate after an at sign
  (`FLAC 2.0 @ 1418 Kbps`). A bracket holding a ticked word goes whole
  (`[GROUP Modified]`) unless the rest describes the track (`[SDH GROUP]`
  keeps `[SDH]`). A word matches whole: `GRP` never cuts `GRPS`.
- **Rewrite** builds the name from what the track is: language, the region
  (from the IETF tag, else words like `Brazilian`, `Latin American`,
  `Castilian`, `Traditional`) and the kind (`Forced`, `Signs & Songs`, `SDH`,
  `Commentary`, `Audio Description`): `English (SDH)`, `Portuguese (Brazil)`,
  `Spanish (Latin America, Forced)`. Audio can add the channels (`English
  5.1`). A track with no language is cleaned instead: a rewrite would say
  "Unknown".
- **Suggested words** come from the audio and subtitle names of the picked
  files: pieces that describe nothing (not a language, kind, codec, channel
  layout, region or number). One is pre-ticked when it is the release group in
  the file name (the last bracket, `[GROUP-Tag]` giving `GROUP-Tag` and
  `GROUP`, or a scene `-GROUP` suffix), a credit the name marks as one (in
  brackets or after an at sign: a subtitle often credits another group,
  `Signs & Songs [OTHER]`), or was ticked before. Ticked words are saved on
  Apply (`media_name_word`); one unticked is forgotten.
- **Any one track** can be renamed by hand, or a subtitle removed or kept, in
  the preview. That choice wins over the rest.

Sampled 2026-11-15 on one file per season folder (360 files): 309 of 359 video
tracks had no name and the rest were credits; 405 of 606 audio and 2,087 of
3,781 subtitle tracks had no name; most named subtitles described the track
(`SDH`, `Brazilian`, `Forced`) and about 120 carried a group or a site.

### Preview, then Apply

The preview reads every file with `mkvmerge -J` (header only, cached by path,
size and time, so changing a choice answers in a moment) and shows each
track's old name struck through beside the new one, removed subtitles in
red, and per file what will happen:

| Per file | When | How |
| --- | --- | --- |
| **Names only** | Names or the title change | `mkvpropedit` in place, by track UID. Seconds per season. The size normally stays the same (files made by mkvmerge reserve room in the header). Nothing goes to Backups, but the edit is written down as a Backup Engine run of kind `track_rename` (`note_in_place_edit`), so the file's story has no gap |
| **Rewrite** | A track is removed, or the file has another hard link on the disk (link count above 1) | `mkvmerge` writes a new file (removed subtitles left out, new names and title set in the same pass), on the backup disk's work folder `BACKUP_PATH/.track-edits/<job>/` when that is the same disk, else beside the file. It is checked (the kept tracks in order, same types and languages, the new names, length within 1.5 s), then the Backup Engine swaps them in one step (`replace_file`, a run of kind `track_edit`): the original is kept in Backups as a version that knows its library path and episode, and the new file takes its place |
| **Can't edit** | Not MKV, outside the library, a link, not writable, or a removal of every track | Left alone, with the reason |

Apply starts a background job and answers at once; the window polls it every
0.8 s and shows each file, with a percentage while a file is rewritten. The
window can be closed: Explore keeps following the job and says when it ends.
One job runs at a time.

Before anything is written:

- **The files must be what the preview read.** Apply sends each file's size
  and time from the preview; a file that changed is refused (`409`), and each
  file is checked again just before it is edited (skipped if it changed).
- **The title's folder is held** in the transfer queue for the whole job
  (`QueueManager.hold_folder`, which takes no transfer slot). A sync for the
  series, or a season in it, waits and starts by itself afterwards. A title a
  sync is copying into right now is refused. The hold is in memory, so a
  restart drops it with the job. A job that cannot start (the database
  busy, no thread to run it) gives the folder back at once and leaves no
  job behind.
- **Room on the disk.** A rewrite needs the new file's size plus 1 GB free.
  The originals stay in Backups (labelled *Original of an edited file*) until
  auto-delete removes them, so a season's rewrite adds about the season's size.
- **Fonts, chapters, attachments and tags are always kept.** Only subtitle
  tracks are ever removed.
- **A file a backup shares is never edited in place**: the backup would
  change with it. It is rewritten instead, which gives the library its own
  copy and leaves the backup as it was.

### Undo

Every edited file is recorded (`media_edit`: names before and after, size and
time after, the Backups copy). **Undo** (in the finished job, or in the "Last
edit of this title" strip when Edit tracks opens again) works backwards:

- names: `mkvpropedit` puts the old names and title back;
- a rewrite: the original comes back from Backups as a Backup Engine restore,
  which is a swap. The original takes the edited file's place, and the edited
  file is kept in Backups as a version ("Swapped out by a restore"). So
  undoing a rewrite does not free space by itself; auto-delete or a manual
  delete removes the edited copy later.

A file that changed since the edit (another edit, a sync, a restore) is left
alone and reported. A rehearsal has nothing to undo.

- **Undo follows a renamed file (2.4.5).** An edit is recorded against the
  path the file had then, and linked to the file's row in the
  [file history](../media-index/README.md), which moves with a rename. Undo
  looks the file up where it is now, and puts the old names or the original
  back under the new name. The copy in Backups is still found by the name
  the file had when it was edited.

- **Undo stays open until every file is back.** An Undo that puts back some
  files and fails on others leaves the edit undoable; the next Undo works
  on the files still edited. The edit reads *undone* once none is left.
- **Edits stack.** Putting names back writes the file again, so its time
  moves on. The edit beneath (a subtitle removal made before the rename)
  takes the file's new size and time in its record, so Explore still reads
  the file as *tracks edited* and that edit can be undone next. The file's
  own time is never set back: a sync skips a file newer than the remote one.
- **A restart mid-job.** At start-up a job still marked running is closed:
  *partial* when some files were finished (they stay edited, and Undo is
  offered for them), *failed* when none were. Leftovers in the work folder
  are removed then too, except in test mode (see
  [test mode](../../reference/test-mode.md)).

### Explore after an edit

Explore compares local and remote by size, so a rewritten file would read
**Upgrade** and its Replace would bring the original back. The edit record
fixes that: a file whose size and time are still what an edit left is
compared at its size before the first edit, so it reads **In sync**, and its
row says *tracks edited*. A sync keeps the edited file too: its rsync runs
with `--update`, which skips a local file newer than the remote one. A real
upgrade (a new release, a new name) replaces it as usual.

**Everything that compares by size reads the same record (2.4.5).**
`services/edited_ledger.py` answers one question: given a file's path, size and
modified time, the size it had before its first edit when it is still exactly
what an edit left, else the size it has.

| Who asks | What it changes |
| --- | --- |
| Explore (above) | In sync, *tracks edited* |
| The Sonarr / Radarr **Library** tab | A rewritten film or episode reads **In sync**; it read *Out of sync* for good. All of the tab's measurements go through it (`local_library._measured`) |
| The safety check | An edited file rsync lists is reported as **edited here, kept**, not as a file to copy (see [sync engine](../sync-engine/README.md#5-safety-check--dry-run-first)) |

- **A rename keeps the edit.** The record is looked up where the file is now
  (`TrackEditService.ledger_rows`, through the file history's row), and a
  rename keeps size and time, so a renamed edited file still reads In sync. A
  second edit after a rename keeps the first edit's original size.
- **Cheap.** The record is one row per edited file, read whole and kept for
  20 seconds; an edit, an undo or a recorded rename drops the kept copy at
  once. The Library list's per-season size cache also carries the record's
  generation, because an edit in place does not touch the folder.
- **Test mode records no rename**, so on a test instance a renamed file's
  edit is found only at the old path.

### When a sync replaces an edited file (2.4.5)

A real upgrade replaces an edited file like any other, and the edited copy
goes to Backups. The edit is not carried over to the new file. Until 2.4.5
only the file's history showed that. Now the sync says so:

Two kinds of replacement count, and both are named before the copy at the
sync's safety check ([sync engine](../sync-engine/README.md#5-safety-check--dry-run-first)):
an upgrade under a **new name** ("1 of them edited here" among the old
versions), and a newer remote file of the **same name** written over the
edited one ("1 of them over a file edited here"). An edited file that is newer
than the remote file of its name is kept and reported as kept.

1. **Its own Discord message.** "Sync finished" gains **Edited copy replaced
   (N)**: each file, when its tracks were edited, by whom and what the edit
   was, that the edited copy is in Backups, and how to re-apply. One message,
   not two. For a sync that started by itself the message is a **warning**
   (orange), which is what makes it ping; for one a person started it is
   listed and stays a plain "finished".
2. **The ping rule.** "Sync finished" now pings on a warning or failure by
   default (it was never). A plain finish is a success and still pings
   nobody. A route already set to never stays never.
3. **An alert**, *Edited file replaced*, on the Notifications page, with the
   same lines and a **Re-apply last edit** link. It is not announced a second
   time. The sync's **Tell** stage says the message went out as a warning.

**Each file keeps its own edit.** An Apply writes one record per file
(`media_edit`: that file's tracks before and after) under one job
(`media_edit_job`: the choices). Twelve episodes edited together are twelve
records under one job; an episode edited on its own has its own job. The file
history pairs each replaced file with the new file for the same episode, so
the alert names exactly the files that lost an edit, each with when it was
edited, by whom and what the edit was. An episode nobody edited is not listed,
whatever else the sync replaced.

**Re-apply last edit** opens Explore (Local) on the folder and Edit tracks on
the new files, with the options filled in from the edit that was lost
(`media_edit_job.recipe`, returned as `recipe` on a job). The alert has one
link per folder and per edit (`data.reapply`, a list: `media_type`, `path`,
`files`, `job`): two episodes that lost the same edit open together
("Re-apply to 2 files"), and one that lost another edit has its own link with
its own choices. Explore asks which files those are
(`GET /api/media-files/replaced-edits?transfer=…`), so the link stays short
however many files it covers. **Dismiss** is the other answer: the new file
is left as it arrived. Nothing is
written: the preview shows what those choices do to the new file's tracks, and
Apply is still a press. Choices made per track are not carried over; they
belonged to the old file's tracks. The same button is on the **Last edit of
this title** strip whenever that edit's choices were kept. Apply already
refuses a file that changed since its preview, and Undo one that changed since
its edit.

Which files count is read from the file history
(`MediaFilesService.edits_replaced_by`: `replaced` or `upgraded` lines of that
transfer marked `edit_replaced`, with the last `edited` line before each). An
edit that was undone before the sync is not reported. **Test mode records no
history, so none of this fires on a test instance.**

### Jellyfin after an edit (2.4.5)

Jellyfin reads a file's tracks when it scans the file, so after an edit it
goes on offering the old track list until its next scan. When an Apply or an
Undo has changed at least one file, Jellyfin is asked to scan that library:
one request for the whole job, not one per file. The job's summary ends with
what was asked ("Edited 9 of 9 files. Jellyfin will be asked to scan "Shows" in
a moment."), or why it could not be. With Jellyfin's connection or its "Scan
the library when files arrive" switch off, the summary says nothing about it.
The job carries the same sentence as `jellyfin`. It can never fail the edit.
See [Jellyfin](../jellyfin/README.md).

### Test mode

Apply and Undo rehearse: the same reads, checks and per-file report
(*Would rename 9 tracks, …*), nothing run, nothing recorded per file, no
folder held. The window says so. Jellyfin is asked nothing; the job's
`jellyfin` says what it would be asked.

## Behaviour worth knowing

- **Reading is read only, both machines.** Only Edit tracks writes, and only
  on the media server. `ffmpeg` is only looked for.
- **Test mode changes nothing here.** A test instance reads the real library
  like Explore does, and Edit tracks rehearses.
- **The three readers do not report the same things.** MediaInfo does not count
  attachments, so its `attachments` is `null`, never `0`. ffprobe counts
  cover art and fonts as attachments, not tracks. Languages are kept as the
  file states them: mkvmerge and ffprobe say `eng`, MediaInfo says `en`.
- **Measured 2026-11-14.** On the media server, mkvmerge takes about 0.1 s and
  MediaInfo about 0.3 s per file, and they agreed on every count. On the remote
  server, a single file read takes about 0.7 s from request to answer, of which
  the tool itself takes 0.1–0.25 s.
- **A file path is relative to the library folder.** A path that leaves the
  folder (`..`) is refused with `403`. A link or a missing file is refused with
  `404`. On the remote server the path is shell-quoted, and the file must be a
  regular file, not a link.
- **Only one file is read at a time per machine.** A second `probe` waits up to
  40 s, then gets `429`.
- **A remote command that goes quiet is abandoned.** `run_command` reads the
  output while the command runs and gives up at its deadline (exit `124`).
  `execute_command`, used by Explore, reads only after the command ends.

## Data

Each machine's last check is kept in memory until a restart. Edit tracks
stores its jobs (`media_edit_job`), one row per edited file (`media_edit`)
and the words to strip (`media_name_word`): see
[`../../reference/database-schema.md`](../../reference/database-schema.md#media-edit-tables).

The master media table (Media index → Files) also records each
edited or undone file: an `edited` or `undone` line in the file's history,
the recipe on the file's row for Re-apply, and `media_edit.media_file_id`
pointing at the row. After an Undo the file is back in the state it was in
before that edit (still edited if an earlier edit remains). What's inside
keeps a local read in `media_file_metadata` for a file the table knows, and
answers from it (with `cached_at`, and `seconds` null) until the file's size
or time changes. Remote reads are never kept.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/media-tools` | The last check on each machine. Runs nothing |
| POST | `/api/media-tools/check` | `{"side": "local" \| "remote", "auto": false}`: find the tools and read one file per library |
| POST | `/api/media-tools/probe` | `{"side", "library", "path", "tool"?, "raw"?}`: one file's basic information |
| POST | `/api/media-tools/edits/preview` | `{"library", "paths", "recipe", "overrides"}`: what an edit would do, per file and track. Reads only |
| POST | `/api/media-tools/edits` | The same plus `stamps`: start the job (`202`) |
| GET | `/api/media-tools/edits/<job>` | A job's progress, file by file |
| POST | `/api/media-tools/edits/<job>/undo` | Undo a job (`202`, a new job) |
| GET | `/api/media-tools/edits?library=&folder=` | The last 5 jobs of one title, each with the `recipe` it applied |

Full shapes: [`../../reference/api.md`](../../reference/api.md#media-tools).

## Related

- [Settings](../settings/README.md): the tab's place on the page
- [Explore](../explore/README.md): owner of the browse session this shares
- [Test mode](../../reference/test-mode.md)
