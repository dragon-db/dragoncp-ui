# Backups and Restore

Every movie and every episode is a **slot**. The library holds the slot's
current occupant; this feature holds the previous ones, newest first. A sync
that replaces a file moves the old copy here, and a restore
promotes an old copy back to current — which pushes the file it replaced into
the same slot's history.

Since 2.4.2 a folder sync deletes nothing, so two things reach Backups from a
sync: a file overwritten by one of the same name (rsync's `--backup-dir`,
during the copy) and the old version of an episode or film whose new file has
a different name (moved after the copy succeeded, by
`TransferCoordinator._replace_old_versions`). Both land in the same staging
folder and are filed the same way, with reason `sync_replace`. A file the
remote server no longer has is not moved any more; captures of such files from
before 2.4.2 are still here and restorable.

That last part is why there is no separate "undo". Undoing a restore is
restoring the version the restore itself created.

Last updated: 2026-12-15
Primary files: `services/backups/`, `models/backup_capture.py`, `routes/backups.py`,
`services/transfer_coordinator.py`, `services/sync_engine/engine.py`

## Where it lives

| Concern | File |
| --- | --- |
| What a displaced file is — the slot it belongs to | `services/backups/identity.py` |
| Where that slot lives on disk, and reading it back | `services/backups/layout.py` |
| rsync's staging output → the identity tree | `services/backups/sorter.py` |
| Rebuilding the index by walking the tree | `services/backups/indexer.py` |
| Planning and running a restore | `services/backups/restore.py` |
| Keeping N versions per slot | `services/backups/retention.py` |
| The facade routes and the coordinator use | `services/backups/service.py` |
| Recording a restore in the sync pipeline | `services/backups/service.py` (`restore`, `_run_restore`), with `services/sync_engine/engine.py` (`begin_restore`, `on_transfer_finished`) |
| Index reads and writes | `models/backup_capture.py` |
| Table definitions and indexes | `models/database.py` |
| HTTP endpoints | `routes/backups.py` |
| Path-boundary checks | `security.py` |
| UI page and data hooks | `frontend/src/components/pages/backups.tsx`, `frontend/src/components/backups/`, `frontend/src/hooks/useBackups.ts` |

## Vocabulary

| Term | Means |
| --- | --- |
| **Slot** | One movie, or one episode of one series. The unit everything hangs off. |
| **Capture** | One previous occupant of a slot: the media file plus the sidecars that travelled with it, taken at one moment. |
| **Version** | A capture, as the UI says it. |
| **Staging** | Where rsync's `--backup-dir` writes during a transfer, before anything is sorted. |
| **Extras** | Files belonging to a title but to no episode — season artwork, a series `.nfo`. Kept, never restorable as a slot occupant. |
| **Unsorted** | Files carrying no usable identity. Kept and listed, never guessed at. |

## How it works

Most captures arrive the way steps 1–2 describe: rsync displaces a file during
a transfer and what it displaced is sorted into the tree afterwards. There is
one other door in, used when something removes a library file outside a
transfer — today that is Explore's repair, choosing between two copies of the
same episode.

`BackupsService.capture_library_file(library, relative_path, absolute, reason)`
copies one library file into its slot, verifies the copy, indexes it, and only
then reports success. Callers must treat a failure as "do not delete": the
capture is the thing that makes the removal reversible, so proceeding without
it would turn a reversible choice into a permanent one. Anything arriving this
way is an ordinary version of its slot afterwards — same page, same restore,
same retention.

A third door (2.4.3): a delete in Explore's Local view.
`BackupsService.keep_removed(ref, media_type, library_root, summary)` files
what the file manager has already moved into `staging_dir(ref)`, each file
under the path it had in its library. It sorts and indexes them exactly as
step 2 below does for a sync, with reason `file_manager_delete` ("Deleted in
Explore" on the page). Two differences from a sync: there is no transfer
behind it, and **retention is not applied**, so deleting one thing never
removes an older version of another. The ref is `<run id>-fmremove`
(`BackupsService.removal_ref`); its ending is in the capture's folder name,
which is how the reason survives a rebuilt index. What the sorter cannot
place stays in staging and the file manager puts it back in the library. See
[`../storage/file-manager.md`](../storage/file-manager.md#delete).

### 1. rsync displaces files into staging

`TransferCoordinator` asks `BackupsService.staging_dir(transfer_id)` for a
folder before starting rsync, in all four places a transfer can begin, so a
resumed run keeps writing into the folder its first attempt used.

The folder is `<BACKUP_PATH>/.staging/<transfer id>`. It is dot-prefixed so it
never appears as content in the tree, and it is created lazily — a transfer
that displaces nothing leaves nothing behind.

rsync runs with `--backup --backup-dir <staging>` as before, so a file at
`<dest>/Season 01/ep.mkv` lands at `<staging>/Season 01/ep.mkv`.

**If `BACKUP_PATH` is unset the transfer refuses to start.** There is no
fallback. See "Failing closed" below.

### 2. What was displaced is sorted into the tree

Once the transfer settles, `_post_transfer_completion` calls
`BackupsService.sort_after_transfer`. It walks staging, identifies every file,
and moves each into the slot it belongs to:

```
<BACKUP_PATH>/
  movies/
    Example Film (2024)/
      20260730T142205.311Z__t1a2b3/
        Example Film (2024) [Bluray-1080p].mkv
        Example Film (2024).nfo
  shows/
    Example Show (2024)/
      Season 01/
        S01E01/
          20260730T142205.311Z__t1a2b3/
            Example Show (2024) - S01E01 - An Episode [WEBDL-1080p].mkv
            Example Show (2024) - S01E01 - An Episode.srt
          20260804T091033.007Z__t9f8e7/
            Example Show (2024) - S01E01 - An Episode [HDTV-720p].mkv
      _extras/
        20260730T142205.311Z__t1a2b3/
          poster.jpg
  anime/
    ...
  _unsorted/
    20260730T142205.311Z__t1a2b3/
      <the path the file had inside the transfer's destination>
  .staging/
    <transfer id>/
```

Three properties make this safe to run unattended after every transfer:

- it only touches files that are **already out of the library**, so a failure
  cannot damage media;
- it is a **rename within one filesystem** — instant regardless of file size,
  because staging and the tree share a device even though the backup area and
  the library do not;
- it is **idempotent**. If it dies part-way the staging folder still holds what
  is left and the next run finishes the job.

A capture is a *folder*, not a file, so an episode's subtitles and metadata stay
welded to the copy they belong to. Sidecars need no pairing heuristic: a file
named `... - S01E01 - Title.srt` carries the same episode code as the video, so
it lands in the same capture on its own.

One transfer usually produces **several** captures — a slot per episode, one
per title's extras, and the unsorted bucket — and each gets its own id. They
share a timestamp and a source reference because they share a cause, and a
`__2` suffix keeps them apart. Reusing a single id across them all meant the
second capture's index row replaced the first's, so a transfer that displaced a
whole season left one episode listed and the rest on disk with nothing able to
find them.

### 3. Identity

Episode parsing is **not** reimplemented here. `services/explore/identity.py`
already derives its rules from the real library and handles the four things
that break naive parsers: titles that sometimes carry a year, anime absolute
numbers, `Season 01` versus `Season 1`, Specials, and multi-episode files.

`services/backups/identity.py` adds the movie half — title and release year,
taken from the library folder first because Radarr names it `Title (2024)` and
it stays stable while the file inside carries quality tags — and the naming
rules for the tree.

A file with no usable identity is never guessed at. If it sits under a known
title it goes to that title's `_extras`; otherwise it goes to `_unsorted`,
keeping the relative path it had, where it is still recoverable by hand and can
be re-sorted later once the parser improves.

**Multi-episode files.** `S01E01E02` is stored once, under `S01E01`, and
registered against both slots in `backup_capture_key`. It is therefore
reachable from either episode without being duplicated.

### 4. The index

Three tables — `backup_capture`, `backup_capture_file`, `backup_capture_key` —
and **none of them is the source of truth**. The tree is. Every fact needed to
rebuild the index is in the path: library, title, season, episode, capture time
and provenance.

`POST /api/backups/rebuild` regenerates the whole index by walking the disk. It
needs no transfer record and no prior index, and is idempotent. Four things are
carried over from the existing index rather than regenerated, because a path
cannot hold them: whether a capture is **pinned**, **why** it was displaced,
**which transfer** produced it, and **when it was last restored**.

It deletes no media and moves nothing, with one exception. A capture folder
whose name is already in use elsewhere in the tree is renamed, and the count is
reported as `repaired`. The name *is* the capture's identity, so two folders
sharing one means only one of them can be indexed and the other's files sit on
disk unlistable — a rename inside the backup disk is instant and loses nothing,
so the invariant is repaired rather than reported and left broken. On a tree
written by the current sorter this is always zero.

This is a direct answer to the state the previous implementation left: on the
live disk it had 864 folders and 330 files, and the index knew about 19 of them.

### 5. Restore

`plan_restore(capture_id, files)` is the read-only half and backs both the
preview and the run, so what is approved is what happens.

For each file it resolves:

- **target** — where it will be written, derived from the slot, not from a
  destination recorded months ago,
- **replaces** — the file currently occupying that slot, from a listing of the
  slot's own folder filtered by episode identity.

A media file only ever replaces a media file and a sidecar only ever replaces a
sidecar, so restoring a subtitle can never delete an episode. An exact filename
match wins; failing that, the single occupant of the matching kind is used,
which is what catches an upgrade that renamed the file.

The run is a swap, ordered so nothing is destroyed before its replacement is
safely written:

1. **Capture the current occupant** — put it into a new capture in the same
   slot, and verify it landed at the expected size. A failure here aborts
   with `Nothing was changed`.
2. **Write the restored file** to a temporary name beside the target, verify,
   then `os.replace` it into position — atomic, because it is within the
   library disk.
3. **Remove the previous occupant** only if its path differs from the target.
   When the names match, step 2 has already overwritten it.
4. **Index** the capture the restore created.

The restore runs as a normal queued transfer with live progress and logs.

**Not while a file it replaces is being watched (2.4.5).** A restore takes a
library file away, so it asks Jellyfin first, with the same guard a sync uses
([Jellyfin](../jellyfin/README.md#6-not-replacing-a-file-someone-is-watching-245)),
about exactly the files it removes or writes over: each slot's current
occupant, and a file already at the name it writes
(`BackupsService.files_replaced`). It asks at two moments:

1. **When it is asked for**, before the folder is reserved and before anything
   is kept or written. If one of the files is being watched, paused included,
   the restore is **refused**, not parked: "Not restored: … is being watched.
   … Restore it when playback has ended, or choose Restore anyway." No slot is
   held and no transfer or sync is recorded. The page shows the refusal with a
   **Restore anyway** button, which sends the same request with
   `ignore_playback: true`.
2. **Just before each file is replaced** (`RestoreRunner._watched_now`), after
   the old version has been written beside it. Writing a large file back takes
   minutes, long enough for someone to press play. That file is left exactly
   as it is ("Left as it is, someone started watching it: …"), its temporary
   copy is removed, the second name kept for it in Backups is dropped, and the
   other files of the restore carry on. A restore that replaced nothing for
   this reason ends failed with "Not restored: … started being watched during
   the restore. Nothing was replaced."

Any other answer lets the restore through, and the transfer's log and the
sync's Safety stage say which: nobody is watching; not asked (Jellyfin off,
not set up, or the switch off); Jellyfin did not answer; or "Restored anyway,
by choice, while this was being watched: …". Restore anyway is not asked the
second time. A restore that replaces nothing asks nobody.

Since 2.3.0 it is also recorded in the sync pipeline as a *Restore* sync, so it
is listed with every other sync ([sync engine](../sync-engine/README.md)). The
run is opened once the destination is reserved and closed when the restore
finishes, and its stages say what a restore is: no batch and no ready check; the
Safety stage records what the preview named ("… 2 file(s) put back, 1 replacing
a file in the library."); the Queue stage records that the folder was free; the
Transfer stage is the local copy from the backup area; and Tell records that
restores are not announced. A restore the queue refuses is not recorded as a
run — it never started. The record is bookkeeping and nothing more: if writing
it fails, the restore carries on. No test exercises it yet — the backup tests run
without the sync engine.

A restore records **when** it happened and changes nothing else about the
version it restored. The files are still in the backup tree, so the same
version can be restored again, and it stays subject to retention like any
other. Marking it "restored" instead made a successful restore its own last:
the next attempt was refused with a message about the files having been removed
while they were sitting right there, and retention skipped it forever, so every
restore added a version the rule would never prune. A **partial** restore —
some files back, some not — is not recorded as a restore at all, because the
run has to be repeated.

### 6. Deleting, to get space back

Retention runs on its own; this is the manual half, for when a disk is full
now.

- **One version** — the trash control on any version in the inspector.
- **Several versions** — tick them in the inspector, or tick whole items in the
  slot list to mean *every version of these*, then **Delete selected**.
- **Keep a safety net** — a slot deletion can leave the most recent N versions
  (`keep_newest`), which is the shape of "free some space but do not leave me
  with nothing".
- **The unidentified bucket** — one action clears all of it. By definition
  nothing can tell you what those files are, which on a full disk makes them
  the least painful thing to lose.
- **Find what is worth deleting** — the slot list sorts by **Largest** as well
  as **Newest**. Reclaiming space is a question about size, not recency.

Two rules hold throughout:

**Every delete is previewed first.** The count and the total size are shown
before anything happens, whether one version was picked or fifty. This is the
only action in the feature with no undo — those files are the last copy of that
version — so it never runs on a bare click.

**Pinned versions are held back** unless explicitly included, and the number
held back is reported rather than silently absorbed. A pin that a bulk sweep
ignored would be worthless.

**Test mode does not rehearse a delete.** Restore is a rehearsal under
`TEST_MODE`; deleting and applying retention by hand are
not, and a test instance that mirrors production shares its backup folder. So
with test mode on, the page carries a banner saying so, and each of those two
confirmations shows a red "This WILL delete real backups" notice with a
tick-box that must be ticked before its button works. See
[../../reference/test-mode.md](../../reference/test-mode.md).

Deleting removes the files and the index entry together, and prunes the folders
it emptied. The library is never touched. There is deliberately no way to drop
the index entry on its own: the index is derived from the tree, so a row
removed without its files frees no space and returns at the next rebuild — the
version looks deleted right up until it silently is not.

### 7. Retention

Keep the newest `N` captures per slot, `N` from `BACKUP_RETENTION_KEEP`
(default 2). Runs automatically after a capture is added.

Three things protect a capture:

- being within the newest `N` for its slot,
- being **pinned**,
- being younger than `BACKUP_RETENTION_GRACE_HOURS` (default 24) — which stops
  an accidental sync immediately pushing the copy you wanted off the end.

A multi-episode capture is only pruned when it has fallen out of the window in
**every** slot it belongs to; otherwise restoring the other episode would find
nothing.

**Nothing is removed silently, and a count is not enough.** Retention is the
only deletion in the application that nobody asked for — it runs by itself
after a sync, on the one feature whose promise is that nothing is destroyed.
`Removed 3 old versions` and `removed the only copy of the thing you were
looking for` read identically, so every prune records the versions themselves:
title, which version, when it was captured, its size, and the full path on both
sides — where the file lived in the library and where the kept copy sat on the
backup disk.

That description is built **before** anything is deleted. Afterwards the folder
and the index row are both gone and there is nothing left to read, so the entry
is the only surviving record of a file that no longer exists anywhere.

It is then announced three ways, because an unattended deletion that has to be
gone looking for is one nobody finds:

- **Discord**, as the `backup.retention_deleted` announcement, routed like sync
  and rename notifications (see [notifications](../notifications/README.md)), so
  it reaches whoever is not looking at the app. Never allowed to raise — the
  versions are gone either way, and a webhook being down must not turn a
  completed sync into a failed one.
- **A banner on the Backups page**, until dismissed. Acknowledgement is stored
  per browser rather than on the server: the question is "have *I* seen this",
  and one administrator dismissing it should not hide it from another.
- **The History tab**, permanently — see below.

The same detail is recorded for manual deletions, so `who deleted my backup`
has one answer whoever did it.

Disk pressure is **shown and never acted on**. Pruning keyed to free space
fires at unpredictable moments, which for a recovery tool is the wrong
property.

**Where the rule is stored.** In the `app_settings` table, not the env file.
That is the only store that both survives a restart and is visible to the
background thread that applies the rule after a transfer — a value in the Flask
session would be invisible to it, and a value in the env file would need a
redeploy. `BACKUP_RETENTION_*` in the env file still works as the default when
nothing has been saved.

### 8. Keeping a file without copying it

When the backup area shares a filesystem with the media, a file can be kept by
giving it a **second name** rather than copying it — instant whatever its size,
and costing no extra space. `services/backups/preserve.py` does this, and falls
back to copying when the two are on different disks, so the behaviour is correct
either way.

The rule is about **how long the two names share bytes**, not about saving space:

| Where | What it does | Why |
| --- | --- | --- |
| Keeping a file before it is replaced or deleted | **Link** | The two names coexist for seconds and one is about to be destroyed. This is the frequent case — every transfer that replaces or deletes anything. |
| Writing a restored file into the library | **Copy** | It goes back to being ordinary library media and stays that way for months. |

Two names mean one file: writing through either changes both. Nothing here does
— rsync writes a temporary file and renames it, the rename service only changes
names, a restore replaces atomically — but the library is not only touched by
this application. A tool that rewrites a container's tags or strips an audio
track *in place* would rewrite a linked backup too, silently: still listed, still
apparently restorable, no longer what was backed up.

That is why a restored file is copied. It is the one that stays exposed, and a
restore is rare enough that a copy costs little. `tests/test_backup_preserve.py`
pins both halves, including that the restore write stays a copy.

**The backup area must not sit inside a library directory.** Explore walks those
to work out what is on this machine, so stored versions inside one would be read
as misplaced library files. Same disk is wanted; inside a library is not. The
right shape is a sibling of the media directories, and a misplacement is reported
at startup.

## Behaviour worth knowing

- **Failing closed on `BACKUP_PATH`.** Unset, transfers refuse to start, resume
  and restart. Previously writing fell back to `/tmp/backup` while restore
  refused anything but a configured path, so every sync quietly wrote displaced
  media somewhere the OS may clear and nothing could get it back. Both halves
  now agree, and they agree on refusing.

- **A restore takes its turn in the queue.** It reserves its destination like
  any transfer, so it can no longer write into a folder a sync is writing to.
  Since 2.3.0 that includes a folder around or inside it: a restore into a
  season folder is refused while a copy of the whole series is writing, and a
  whole-series copy waits while a restore runs in one of its seasons. If the
  destination is busy or every slot is full it says so rather than queueing
  silently — a restore is watched, and parking it invisibly is worse than
  refusing.

- **Restores are not announced, and are retried only from this page.** The
  run's Tell stage says so: the result is on this page, in Transfers and in the
  activity trail. A failed restore does open an alert on the Notifications
  page: titled "Restore failed: …", ending "Run it again from the Backups
  page.", and offering only **Dismiss**. **Retry** on a failed restore's row in
  Transfers is refused too: the restart endpoint answers "A restore is run again
  from the Backups page, where its preview shows what it will replace.", and
  since 2026-10-05 the page shows that sentence rather than "Could not restart
  the transfer". Fixed 2026-10-05
  — before, the alert was an ordinary *Failed* one: its **Retry** sent the
  restore's transfer row through the pipeline's generic restart (a dry run
  against the media server, then rsync) rather than the restore runner, and its
  **Mark as done** rewrote the transfer as completed.

- **A restore always rewrites the file.** The previous implementation compared
  by size only, so a same-size file at the destination was silently left alone
  while the log still reported it as copied.

- **Restoring a capture records `restored_at` and leaves `status` alone.** The
  files stay in the backup tree, so it stays in the slot's history, can be
  restored again, and is pruned by retention like any other version. A partial
  restore is not recorded as one — the run has to be repeated.

- **Deleting a version removes its files and its index entry together.** There
  is no longer a record to keep without files — the index is derived from the
  tree.

- **`_unsorted` is not restorable.** There is nowhere to put those files back,
  so the plan is blocked with an explanation rather than offering a guess.

- **Timestamps are UTC everywhere**, to millisecond precision. The milliseconds
  are not decoration: versions inside a slot are ordered by capture time, and a
  sync followed immediately by a restore of the same episode would otherwise
  produce two captures that could not be told apart — the pair whose order
  matters most.

- **Explore reads the same index.** Its actions panel lists a series' or
  season's stored versions by slot, so a title containing `" - "` finds its own
  backups. The previous implementation matched on a title parsed by splitting
  the filename at the first `" - "`, which stored "Alpha - Bravo, Charlie of the
  Delta" as "Alpha" and hid that series' backups from itself.

- **In-flight rsync fragments are skipped.** `--partial-dir` points inside
  staging, and anything under `.rsync-partial` is excluded from sorting rather
  than indexed as recoverable media.

## Data

Created in `models/database.py`, accessed through `models/backup_capture.py`.
Full column reference: [../../reference/database-schema.md](../../reference/database-schema.md).

`backup_capture` — one row per version:

| Column | Notes |
| --- | --- |
| `capture_id` | `<UTC timestamp>__<short source ref>`, matches the folder name, unique across the whole tree |
| `library` | `movies` / `shows` / `anime` |
| `title` | Library folder name, as on disk |
| `season_number`, `episode_number` | Integers; null for movies |
| `release_year` | Movies only |
| `slot_key` | `shows\|example_show\|S01E01`, indexed |
| `capture_path` | Relative to `BACKUP_PATH` |
| `captured_at` | Explicit UTC, millisecond precision |
| `source_transfer_id`, `source_ref` | Provenance; the transfer id is null after a rebuild |
| `reason` | `sync_replace`, `sync_delete`, `restore_swap`, `explore_prune`, `explore_repair`, `track_edit` (the original of a file Edit tracks rewrote; its capture id ends `__tracks`), `file_manager_delete` (deleted in Explore's Local view; its capture id ends `__fmremove`) |
| `kind` | `slot`, `extras`, `unsorted` |
| `file_count`, `total_size` | From the files inside |
| `pinned` | Retention skips it |
| `status` | Whether the files are still on disk: `present` or `files_removed` |
| `restored_at` | When it was last put back, or null. A restore does not make a version permanent — it stays restorable and stays subject to retention |

`backup_capture_file` — one row per file: path inside the capture, the library
path it came from, size, mtime, and whether it is media or a sidecar.

`backup_capture_key` — `(capture_id, slot_key)`. One row per capture, except a
multi-episode file which has one per episode.

The `backup` and `backup_file` tables from the previous implementation are
gone (2.4.3): the app no longer creates them, and they were dropped from both
databases.

A restore also writes a `sync_run` row (kind `restore`, its capture id in
`options`) with its stage rows, linked to the restore's transfer by
`transfer_id` — see [sync engine](../sync-engine/README.md).

## API

All endpoints require authentication. Full contracts:
[../../reference/api.md](../../reference/api.md).

| Endpoint | Purpose |
| --- | --- |
| `GET /api/backups/overview` | Totals, disk pressure, retention rule, libraries, legacy folder count |
| `GET /api/backups/titles?library=` | Titles holding versions |
| `GET /api/backups/seasons?library=&title=` | Seasons within a title |
| `GET /api/backups/slots?library=&title=&season=&search=&limit=&offset=&sort=` | Slot list with version counts. `sort=size` puts the biggest first |
| `GET /api/backups/slot?slot_key=` | One slot's versions and what the library holds now |
| `GET /api/backups/captures/<id>` | One version with its files |
| `GET /api/backups/unsorted` | Files that could not be identified |
| `POST /api/backups/captures/<id>/plan` | Preview. Omit `files` for all; `[]` is rejected |
| `POST /api/backups/captures/<id>/restore` | Run it. Returns once accepted. `ignore_playback: true` restores while a file it replaces is being watched |
| `POST /api/backups/captures/<id>/pin` | `{"pinned": true\|false}` |
| `POST /api/backups/captures/<id>/delete` | Remove one version — files and index entry together |
| `POST /api/backups/delete/preview` | What a deletion would remove, and the space it frees. Reads only |
| `POST /api/backups/delete` | Remove many at once: `capture_ids`, `slot_keys`, `keep_newest`, `include_pinned` |
| `POST /api/backups/unsorted/delete` | Clear the unidentified bucket in one call. `{"confirm": true}`. The UI does not use it — it routes that button through the preview and confirm path like every other deletion |
| `POST /api/backups/retention` | **Save** the rule to the database |
| `POST /api/backups/rebuild` | Regenerate the index from the tree |
| `GET /api/backups/retention` | The rule and disk usage |
| `POST /api/backups/retention/preview` | What keep-N would remove |
| `POST /api/backups/retention/apply` | Remove it |

Removed in 2.4.3: adopting the old `<safe title>_<transfer id>/` folders
(`/api/backups/migration/plan|apply`, the **Adopt old folders** button) and the
retired page's addresses (`/api/backups`, `/api/backups/<id>…`,
`/api/backups/reindex`). A folder in that old shape left at the top of
`BACKUP_PATH` is no longer seen by anything.

## The screen

`frontend/src/components/pages/backups.tsx`, shaped like Explore on purpose —
titles on the left, contents on the right, details in an inspector — because
the two are views of the same library.

- **Stat tiles and disk bar** — items with versions, versions stored, size held,
  pinned; and how full the backup disk is.
- **Library tabs** — Movies / TV Shows / Anime, with a title search.
- **Titles pane** — every title holding versions, with counts and size.
- **Slot list** — each movie or episode with versions, showing how many and how
  much. A pin marker appears when any of its versions is pinned.
- **Inspector** — the slot's history, read top to bottom as three questions:
  what the library holds now, what could go back in its place, and what each
  would cost. The current copy is stated first with its full path and set
  apart — listing it among the versions made the one file you cannot restore
  look like one you could. Under it each version carries its capture time, why
  it was displaced, its files with the path each was taken from, and three
  **labelled** actions. They were icon-only, which asked an operator to
  remember which unlabelled glyph was the permanent one.

  Versions are labelled by recency — *Most recent*, then *Older* with dates —
  rather than numbered. `v1` for the newest read backwards to everyone.
- **Restore preview** — one row per file, showing the two paths as a single
  statement. A restore swaps one file for another inside the same folder, so
  where both paths share a directory it is printed once, dimmed, with only the
  two filenames aligned under it: the thing that changes is the thing you read.
  Where the directories genuinely differ, both are shown in full, because the
  fold would hide the fact worth noticing.
- **Full paths everywhere.** Every modal and list on this page shows the
  complete path and filename, wrapped rather than clipped and copyable in one
  tap. A hover tooltip is no answer on a phone, and a friendly label
  ("Show · Season 1 · Episode 2") matches every copy of that episode on the
  disk. The delete confirmation is the case that mattered most: it used to show
  a label and a size and nothing else, which asked for authorisation of a
  permanent deletion without ever naming the file being removed.
- **Selection and bulk delete** — tick items in the list (meaning *every
  version of these*) or versions in the inspector (meaning *these specific
  ones*). The two stay apart all the way to the confirmation, each with its own
  bar in the place the ticking happens, naming what it will delete. They were
  summed into one bar reading "5 selected" over a permanent deletion, which said
  neither what would go nor how much. Every delete is still previewed with its
  count and total size first.
- **Newest / Largest** — the slot list sorts either way. Largest first is the
  order for reclaiming space.
- **Housekeeping** — retention settings that **save to the database** and take
  effect without a restart; the index rebuild; and the unidentified list.
- **History tab** — the page answers two questions and they need two views.
  *Library* is what is stored right now. *History* is what happened to
  everything that is not, which the first cannot answer: by the time anybody
  asks, the version and its index row are gone.

  It reads the activity trail rather than a store of its own, because the trail
  is already the record of who did what and a second one would immediately
  disagree with it. Filters are **Everything**, **Deleted**, **Kept** and
  **Restored**, sent to the server as a set of actions so the total and the
  paging describe the filtered set. Expanding an entry shows each version it
  touched with its full library path and its full backup path, both copyable.

  Versions being *created* are recorded too, once per sync or repair rather
  than once per file. Without that the trail could say where a backup went but
  not where it came from, which is the question asked by anyone looking at a
  version they do not remember making.
- **Every deletion is previewed, and the preview is binding.** Retention's
  *Remove them now* is disabled until the current numbers have been previewed,
  and editing them clears the preview — otherwise previewing "keep 10" and then
  typing 1 would delete the far larger keep-1 set unseen. Clearing the
  unidentified bucket goes through the same confirm dialog as any other delete,
  with its count and total size, rather than firing on one click.

Below `lg` the two panes become one at a time with a back control, and the
inspector is a sheet.

## Related

- [../explore/README.md](../explore/README.md) — the identity and inventory this reuses
- [../queue/README.md](../queue/README.md) — what a restore joins
- [../sync-engine/README.md](../sync-engine/README.md) — where a restore is recorded alongside every other sync
- [../../plans/backup-restore-rework.md](../../plans/backup-restore-rework.md) — the design, and the measurements behind it
- [../../reference/database-schema.md](../../reference/database-schema.md)
- [../../reference/api.md](../../reference/api.md)
- [../../reference/test-mode.md](../../reference/test-mode.md)
