# Sync engine

Last updated: 2026-12-24 (2.4.6: the Backup Engine moves every old file; six changes on the copy side; one stricter reader of episode numbers)

Every sync DragonCP performs — a Sonarr or Radarr webhook, the auto-scanner, a
press of Sync, an Explore plan, a restart, a restore, a simulation — goes
through the same nine stages, in the same order, and leaves the same record:
what asked for it, which folders it was about, what each stage decided and
why, the log lines each stage wrote, the transfer it became and how it ended.
A kind of sync may run a stage differently or skip it, but a skipped stage
always says why in a sentence an admin can read, and no sync skips the queue.
The record is kept in the database as it happens, so a restart forgets nothing
and an admin can read back exactly what happened to any webhook or transfer —
on the **Transfers** page, one sync at a time, or through the [API](#api).

## Where it lives

| Concern | File |
|---|---|
| The nine stages, the kinds of sync, every skip reason | `services/sync_engine/stages.py` |
| Identify: what a request is about and its folders, and the folder this disk already keeps a title in | `services/sync_engine/units.py` (`settle_destination`) |
| Which files a folder sync replaces, and replacing them after the copy | `services/sync_engine/replacements.py` |
| The engine: batching, ready check, safety check, queue hand-off, finish, tell | `services/sync_engine/engine.py` |
| What happens to unfinished syncs at start-up | `services/sync_engine/recovery.py` |
| Runs, stages, log lines and webhook links in the database | `models/sync_run.py` |
| Alerts (the Notifications page) | `services/alert_service.py`, `models/alert.py` |
| The scheduler that runs background jobs | `services/scheduler.py` |
| The scheduled auto-scanner | `services/auto_scanner.py` |
| Sonarr's "is anything for this season still downloading" answer | `services/connectors/adapters/_arr.py` (`InFlight`, `classify_row`) |
| Where the engine plugs into transfers (start, pause, resume, finish), and the start-up order | `services/transfer_coordinator.py` (`start_background`) |
| Folder conflicts in the queue | `services/queue_manager.py` |
| HTTP | `routes/sync_engine.py` |
| Syncs on the Transfers page, the sync panel, and the Notifications page | `frontend/src/components/pages/transfers.tsx`, `frontend/src/components/transfers/transfer-detail.tsx`, `frontend/src/components/pipeline/` (`run-stages.tsx`, `sync-sheet.tsx`, `sync-row.tsx`), `frontend/src/components/pages/notifications.tsx`, `frontend/src/hooks/useSync.ts` |
| The auto-scanner card on the Sonarr and Radarr pages | `frontend/src/components/integrations/scanner-status.tsx` |

## Screens

Everything below is drawn by the React app; [the frontend
reference](../../reference/frontend.md#syncs-on-the-transfers-page-and-notifications)
has the components. There is no Pipeline page of its own: there was one until
2026-10-06, and `/pipeline` and `/pipeline/<run_id>` now redirect to
Transfers.

**Transfers** (`/transfers`) is where a sync is read:

- **A transfer's detail** — open any row — shows its sync under **Pipeline**,
  where a queued / started / completed timeline used to be: what started it,
  then [the stages](#the-stages-wherever-they-are-drawn). The copy's progress,
  facts and rsync output stay where they were in the row, so the Transfer stage
  leaves them out here; the webhooks that asked are under Receive, and an alert
  still waiting on a person shows above the stages with its buttons. A
  transfer from before 2.3.0 says it ran before syncs recorded their stages.
  Until 2026-10-07 the row also linked to the sync panel ("Webhooks, alerts and
  related syncs"), which repeated what the row shows; it was taken out.
- **Waiting to start**, on the Activity tab above the copies in flight, lists
  the syncs that have not reached the queue: held for a person (automatic sync
  off), waiting for the download, or in their safety check. Each row shows the
  title, the kind, the state, a nine-segment strip — one segment per stage,
  coloured by how it ended — the stage it is on, one sentence, who asked, how
  long ago and how many webhooks are linked to it. A held or waiting one has
  **Sync now** / **Go now** on the row. The card appears only while something
  is waiting, and the Activity tab's count includes it.
- **Stopped before copying**, on the History tab under the transfers, lists the
  syncs that ended without a transfer — stopped by the safety check,
  cancelled, failed, or cut off by a restart — 10 to a page, each row's
  sentence saying how it ended.
- **The sync panel** (`/transfers?sync=<run_id>`) opens from any of those rows,
  and it is where an alert, an episode on the Webhooks page and the
  auto-scanner card lead. It has:
  - a header with the state, the kind and who asked, and the actions that fit:
    **Sync now** on a held batch, **Go now** on one in its ready check, **Sync
    anyway** (asks to confirm) on one the safety check stopped, **Retry** on a
    failed or cancelled one with a transfer — the panel then follows the
    retry — and **Cancel** (asks to confirm) on one that has not finished;
  - one sentence on where it stands, in the state's colour — for a batch waiting
    on Sonarr or the fallback wait, with the time of its next step;
  - its alerts, with their buttons;
  - the stages, with the Transfer stage's own progress and rsync output;
  - the webhooks linked to it (**Manual** when one is waiting for a person), its
    transfer, and related syncs — the one it follows or retries, and any
    follow-up or retry of it, each opening in the panel.

  An id the server does not know — a rehearsal since cleaned up, say — shows
  "No such sync".

#### The stages, wherever they are drawn

Nine cards — three across when narrow, then five, then all nine once each
card can hold its label, sized by the space they are given rather than by the
screen — each saying in a word how its stage ended, with the stage a moving
sync is on marked live and, in the single row, a short rule joining each card
to the next. Picking a card opens that one stage below; picking it again, or
its close button, closes it. Nothing is open for a sync that went through
cleanly; one working, waiting, stopped or failed opens that stage by itself
until someone picks another. Until 2026-10-07 every stage was listed below the
cards with its sentence and log, which made a finished transfer's row a page
long.

An open stage shows its sentence, when it ran and for how long, the kind's note
when this kind runs it differently or skips it, the facts it decided on, and
its own log lines. Receive lists the webhooks that asked. Identify shows both
folders. Ready check shows how it decided (asking Sonarr or the fallback wait),
how many times it asked, how many are still downloading, Sonarr's time left,
when the fallback wait ends, when it gives up waiting, and the downloading and
stuck lists. Safety check shows what it would copy and delete and the files on
each side, with the file lists. Transfer shows progress, the route (fast or
SSH), how much moved, speed, time left, rsync's closing figures and the rsync
output, refreshed every 2 seconds while it copies.

The sentences are written for whoever pressed the button, not for the code: an
Explore sync says which button was pressed ("pressed Download in Explore") and
what Explore's review checked ("1 file to download, nothing moved to
backups"), and a sync with no webhook says "No webhook is linked to this
sync". Until 2026-10-06 they said "approved an Explore plan" and "no webhooks
rode on this sync".

**Notifications** (sidebar → Workspace → Notifications, or the bell in the
header, `/notifications`) lists the alerts: **Open** and **Closed** tabs, 25 to
a page. Each alert shows its title, what happened, how many times it was raised
while open, its buttons — **Sync anyway** asks to confirm — and **Open the
sync**, which opens the sync panel on Transfers; a closed one says who closed
it and how. The sidebar item carries the
open count, and the bell a dot, while anything is open.

**From other pages:** an episode's detail on Webhooks has **Open its sync**,
which opens the sync panel on Transfers. An episode a safety check stopped, or a
restart interrupted, shows **Manual** instead of Pending, and its detail says
"Waiting for a person: <reason>". The Sonarr and Radarr Connection tabs under
Integrations carry an **Auto-scanner** card — see
[below](#the-scheduled-auto-scanner).

The pages poll: every 2.5 seconds for a sync still moving, every 4 seconds for
a list holding one, and every 15 seconds (list) or not at all (a finished sync)
otherwise; alerts every 30 seconds. With realtime on, the socket events below
make them refresh sooner, and a toast says so when something new needs a
person.

## How it works

A sync is a **run**. A run moves through **stages**; each stage ends
`passed`, `skipped`, `failed` or `refused`, and while it works it is `running`
or `waiting` (on a timer, on Sonarr, on the queue, or on a person). Every stage
keeps a one-line summary, optional detail, and its own log lines.

### 1. Receive — write down what asked

The request is recorded with who or what made it: the Sonarr or Radarr
receiver, the auto-scanner, or the signed-in admin. A Sonarr webhook's summary
names the episodes ("Sonarr webhook for Example Show — Season 01 — S01E03").

### 2. Identify — what, and which folders

Works out what is being synced — a season, a whole series or a movie — and the
source and destination folders, using the same path rules as every other copy
(`services/path_service.py`). A destination outside the configured library
folders is refused here; the run is recorded as failed with the reason, so a
request that names nothing syncable is still visible.

The destination folder is what identifies the work. Two requests that would
write the same folder are the same piece of work.

**A webhook copies into the folder this disk already keeps the title in**
(2.4.2). A webhook names the folder as the remote server spells it; this disk
may keep the same title under another spelling ("Example Show" here, "Example
Show (2019)" there). The destination is settled in this order:

1. the folder the [title index](../media-index/README.md) has for the title,
   found by its Sonarr id (TVDB) or Radarr id (TMDB), never by name, when that
   folder is on disk;
2. a folder with exactly the remote name;
3. the one folder whose name is the same once case, punctuation and a trailing
   year are set aside, when the years do not disagree and no other Sonarr or
   Radarr title holds it. Two candidates means no guess;
4. otherwise a new folder, named as on the remote server.

The season folder is settled the same way: an existing folder for that season
number ("Season 1") is used rather than a second one ("Season 01"), and the
sync is labelled and stored under that local name. The source path is never
changed. When a destination was settled, the stage says so
("This disk already keeps this title in …"). The auto-scanner and the Library
tabs already copied into the local folder; until 2.4.2 a webhook used the
remote name, so one show could end up in two folders and its webhook and its
auto-scanner find were two batches. The dry-run previews on the Webhooks page
name the same folder (`SyncEngine.unit_for_webhook`). Two folders that already
exist for one show are not merged: see "One show in two folders" in the title
index.

### 3. Batch — join one or open one

- **A batch is already open for this folder** (waiting, checking or queued —
  not copying yet): the request joins it. Six episode webhooks for one season
  become one transfer.
- **This folder is being copied right now:** the request goes into one
  **follow-up batch** behind the copy, which runs straight after it. Never a
  third: later requests join the follow-up.
- **Nothing for this folder:** a new batch opens.
- **A single file, or an Explore list of files, stands alone.** A copy of named
  files never joins a batch and no webhook joins it, whatever kind of sync it
  is: joined to a batch it would be widened into a whole-folder copy, with
  deletions nobody approved; joined by a webhook, it would mark that episode
  synced without ever looking for it. The queue holds it behind anything
  writing to the same folder. Until 2026-10-13 (branch only) a single-file
  sync, or a Retry of one or of an Explore list, joined a batch waiting for
  the folder and lost what it was meant to copy.

Joining and the queued→copying switch happen under one lock per folder, so a
webhook cannot slip between "the batch is open" and "the copy started". As a
last net, a webhook that joined after rsync started is moved to a follow-up
when the copy finishes, because the copy may already have listed the folder.

The stage's sentence follows the batch as it grows. It opens as "Opened a new
batch for Example Show — Season 01 with 1 webhook."; each webhook, press of Sync
or restart that joins rewrites it to "One batch for Example Show — Season 01: 3
webhooks in it.", and the join itself is a log line on the stage ("Joined this
batch (3 webhooks in it now)."). An auto-scanner find that lands on an open
batch only adds a log line. A follow-up batch keeps saying it is one: "Follow-up
batch for Example Show — Season 01, behind run run_…: 2 webhooks in it."

### 4. Ready check — still downloading?

Only Sonarr syncs wait. Radarr webhooks, manual syncs, restarts, Explore,
restores and simulations skip this stage, each with its reason.

1. **Is Sonarr reachable?** The connector is asked. If it is not connected, does
   not answer, or the series has no TVDB id to ask about, the **fallback
   wait** decides (below), and an unreachable Sonarr opens an *Integration* alert that
   closes itself when Sonarr answers again. Sonarr alone is asked
   (`check_service()`). Until 2.4.5 this ran the connector's full `check()`,
   the one behind the Test button, which also tests the TMDB key: every batch
   paid 1 to 8 seconds for a second service on the internet, and a slow or
   unreachable TMDB was reported as "Sonarr did not answer", opened the alert
   and sent the sync to the fallback wait. Measured on 2026-12-22 with TMDB
   unreachable from this machine: Sonarr alone answered in 0.6 s; the full
   check took 1 to 8 s and said no.
2. **Settle.** Wait 10 seconds after the batch opened, so the rest of a burst of
   webhooks can join.
3. **Ask.** "Is anything for this series and season still downloading?" Nothing
   → go. Something → ask again after Sonarr's own time-left estimate, never
   sooner than 10 seconds or later than 5 minutes (30 seconds when Sonarr gives
   no estimate).
4. **Stuck downloads do not hold the season.** A download Sonarr reports as
   stalled, blocked from importing, or failed-pending is listed in the stage and
   in a *Stuck download* alert, and the season syncs without it.
5. **At most 30 minutes.** A season still downloading after 30 minutes syncs
   what is there; the rest arrives through its own webhook or the auto-scanner.
   A *Waited 30 minutes* alert says what was still downloading.

**The fallback wait** (when Sonarr cannot be asked): the *Fallback wait* setting
— 60 seconds unless changed — after the first webhook, plus the same again for
each later webhook, never more than 15 minutes after the first. The stage's
sentence quotes the configured wait. The timer's end is stored on the run and
re-read at every step, so a later webhook really does extend it.

An admin can skip the wait at any point with **Go now**.

### 5. Safety check — dry run first

Before anything is written, rsync is asked what the sync would do (a dry run).
The dry run is the one command that still carries `--delete`, and only to
learn which files are here and not on the remote server; it writes nothing.
Each of those files is then sorted (`replacements.plan`):

- **replaced**: a new file is arriving **in the same folder** for the same
  episode (every episode the old file holds is covered by an arriving file)
  or, in a film's folder, a new main file. It will be moved to Backups after
  the copy, with the subtitles, `.nfo` and thumbnail named after it.
- **kept**: nothing arrives for it. It stays where it is.

Always kept, and never a reason to replace something else:

- a file with no episode code;
- an extra, for a film or a show: a name ending in a Jellyfin extra suffix
  (`-trailer`, `-featurette`, `-deleted`, …) or a file inside an extras folder
  (`Extras`, `Trailers`, `Behind The Scenes`, …), whatever episode code its
  name carries;
- anything in a subfolder of a film;
- a file in another folder than the arriving one (an episode arriving in
  `Season 01` says nothing about `Season 1` or `Extras`).

One double episode replaces both single files; one single file does not
replace a double. A subtitle or `.nfo` stays when a video that stays or
arrives has the very same name apart from its extension (`.mp4` replaced by
`.mkv`): it is as much the new file's. Video files are the ones in
`services/explore/identity.MEDIA_EXTENSIONS` (including `.m2ts`), the same
list for the dry run's counts and for the plan. The stage shows the counts and the lists: files to copy, old versions
to replace, files only here and kept, and the media files on each side. The
plan is stored on the run (`options.replace_plan`).

#### Which episodes a file holds

Read from the name by one reader, `services/explore/identity.parse_episode_keys`,
which the replace plan, Explore, repair, the rename webhook, the media file
index and the Backup Engine all use. The first `SxxEyy` code leads. A further
episode counts only when it touches the code:

| Name | Holds |
|---|---|
| `S01E01E02`, `S01E01.S01E02`, `S01E01-02` | 1 and 2 |
| `S01E01-E03`, `S01E01-03` (a dash right between two numbers means "up to") | 1, 2 and 3 |
| `S01E01 - 12 Examples` (a title that starts with a number) | 1 |
| `S02E01 - 025 - A Title` (the anime absolute number) | 1 |
| `S01E01-02v2` (a release version behind a double) | 1 and 2 |
| `S01E01 - S01E02 - Title` (a code after " - " that is the very next episode) | 1 and 2 |
| `S01E05 - S01E12 Commentary`, `S01E01 - E10 Things` (a code the title quotes) | the first one only |
| `S01E01-1080p`, `S01E05-03`, `S01E01-22`, `S01E01-7 Examples`, `S01E05-10-bit` | the first one only |

A bare number behind the dash counts only when it is higher than the one
before, at most 20 further, written at least as wide (`-07`, not `-7`), and
not followed by a dash and a word.

A retry that takes over the replacements an earlier try planned reads their
names again (`replacements.inherit`): a line whose new files no longer hold
every episode of the old one is dropped, so a plan written before a change of
this rule is never carried out as it was.

**Changed in 2.4.6 (DCP-69).** Until then a number after " - " was read as a
second episode, so `S01E01 - 12 Examples` counted as episodes 1 and 12. A sync
bringing that file would move the library's episode 12 to Backups as
"replaced", and an old file with such a name was never replaced by a new
episode 1, which left two files of one episode. A range was read as its two
ends only (`S01E01-E03` as 1 and 3), so the episode in the middle stayed
beside the new file. Six of the library's 5,522 series files were read wrongly;
none is a range today. Rows of the media file index written with the old
reading are put right at start-up (`DatabaseManager._align_episode_reading`),
and so is a kept version that counted for an episode it does not hold.

**What the check no longer does (2.4.2).** Until 2.4.2 the real copy mirrored
the remote folder, and the check stopped a sync that would delete more files
than it brought in, or when the remote server held fewer files than this disk.
The remote server is a staging box and is cleaned up as a matter of course, so
the second rule stopped ordinary syncs, and **Sync anyway** then moved every
file that was only here into Backups; and when the counts happened to balance
(one episode dropped, one added) the check passed and the dropped episode was
moved without anyone being asked. Neither rule exists now: nothing but a
planned replacement can leave the folder.

**Nothing to copy ends the sync here (2.4.5).** When the dry run lists nothing
to bring, the sync is closed as done without a copy: the Safety check reads
"Nothing to copy: everything on the remote server is already here", Queue and
Transfer are skipped with that reason, every webhook in the batch is marked
synced, and nothing is announced on Discord, because nothing new arrived. Until
2.4.5 such a sync still waited for a slot and ran rsync over the whole folder a
second time to copy nothing, then announced "Nothing new". It happens often: a
webhook for an episode the auto-scanner already brought in, or a follow-up
batch whose files went with the copy before it.

The copy is skipped only when all of this holds
(`SyncEngine._nothing_to_copy`); anything unsure means the copy runs as before:

- rsync finished with exit 0. Exit 24 (files vanished mid-scan) is a good
  enough answer for the safety check, not for skipping the copy;
- it listed nothing to bring or create **of any kind** (`change_count`, every
  `>f`, `cf` and `cd` line). The "files to copy" figure on the stage counts
  videos only; a lone subtitle or `.nfo` is still copied. The real copy uses
  the same excludes and `--size-only`, and adds `--update`, so it can never
  bring a file the dry run did not list. One kind of line is taken off the
  count: a file whose tracks were edited here and which the copy keeps
  (`edited_files`, see "Edited files" below). The dry run lists it because its
  size differs, and the copy leaves it alone. A folder that differs only by
  such files closes with "Nothing to copy: the only difference is 1 file(s)
  edited here, and the copy leaves those as they are". Before this it ran a
  copy that copied nothing, took a slot and was announced. Only files rsync
  itself said the copy keeps are taken off: one a newer remote file writes
  over (`edited_replaced_files`) counts, and when rsync could not say, none is
  counted as kept and the copy runs;
- no old version is waiting to be moved to Backups. A retry can have one with
  nothing arriving, because the new file came in on the first try;
- the sync has no transfer yet. A restart of a transfer goes through the copy
  so that the transfer's row is closed;
- nothing joined the batch while rsync was listing the folder. A webhook that
  arrives after the listing may name a file the listing never saw, so a join
  during the check (`options.joined_during_check`) sends the batch through the
  copy, which lists the folder again.

It is stopped when the dry run itself does not finish. rsync's exit
status is read before its output: anything but 0, or 24 (files vanished
mid-scan, as when Sonarr moves an import), stops the sync with "The dry run did
not finish (rsync exit N): …", so an unreachable media server or a missing
folder is never read as "nothing to change". Until 2026-10-05 it was read that
way: such a dry run listed nothing, and an empty list passed.

The "…" is the first error line that names a cause — "ssh: Could not resolve
hostname …", "rsync: change_dir … No such file or directory". rsync's closing
`rsync error: … (code N)` line, which only restates the exit code, and ssh's
`Warning:` host-key notices are passed over; when nothing else is there, the
first line is used, and with no error output at all, "rsync gave no error
output". The first build of this check quoted the last line, which is usually
that closing summary.

A sync that goes ahead after a failed dry run (**Sync anyway**) has no plan,
so it only adds files.

A stopped sync is **refused**: nothing is written, its webhooks — movies and
series alike — are flagged as needing a person, and a *Safety check* alert
opens with **Sync anyway**. Only a sync that started by itself is also
announced on Discord (as "auto-sync blocked"). An admin who pressed Sync is
already looking at it, and so is one who released a waiting batch — with Sync
or Go now, or a restart that joined it — which counts as a manual sync from
then on.

Explore plans and restores do not run a second dry run: their own review did
this before they were approved, and the stage says so. Simulations skip it:
the dry run checks the media server, and a simulation copies sandbox files on
this machine. Three more skips are decided per run rather than per kind, each
with its reason on the stage: a restart of a simulated transfer, which carries
the simulation flag and is skipped for the simulation's reason; a single-file
sync, because nothing else in the folder is touched; and a restart of
an Explore plan's transfer, which copies the plan's own file list with no
`--delete` — a dry run of the whole folder would judge a different copy. Until
2026-10-05 each of these ran the folder dry run.

**Edited here, kept (2.4.5).** The dry run compares sizes, so it lists a
file whose tracks were edited on the media server as a file to copy. The real
copy runs with `--update` and leaves that file alone, because the edited copy
is the newer one. The report now says what will happen: such a file is counted
and listed as **edited here, kept** ("1 file(s) to copy, 1 edited here and
kept, …"), not among the files to copy. Only what a person reads changes. The
sync still runs its copy even when an edited file is all the dry run listed,
so a remote copy of that name that really is newer is still fetched.

**Edited here, written over (2.4.5).** `--update` keeps a file only when the
copy here is the newer one. When the remote server has a file of the same name
that is newer than the edit (the same name downloaded again), the copy writes
over the edited file. The size-only dry run cannot tell the two cases apart,
and only rsync knows the remote file's date. So when the first dry run lists
an edited file, the same dry run is run once more with `--update`
(`TransferService._sort_edited`): an edited file it still lists is one the copy
writes over. One more rsync connection, and only for a sync that lists an
edited file.

"Kept" is only what rsync says outright. For a file it skips because the one
here is newer, rsync prints `<name> is newer` (the dry run is `-avv`), and only
a file with that line is reported as kept. A file that is simply missing from
the second listing is not: the remote file can be absent for that moment and be
back, and newer, when the copy runs. So the second listing has to end with exit
0 (exit 24, files vanished mid-scan, is good enough for the first dry run and
not for this), and a file it neither lists as arriving nor calls newer is
reported as possibly written over. This matters more since a sync closes
without a copy, and a viewer is not asked about a file, on the strength of
"kept".

| Which is newer | The report says | The copy does |
| --- | --- | --- |
| The file edited here | "1 edited here and kept", listed under "Tracks edited here, kept" | Leaves it alone |
| The remote file, or both the same second | "2 file(s) to copy, 1 of them over a file edited here (the remote file is newer; the edited one is kept in Backups)", listed as a warning | Writes over it; the edited file goes to Backups |
| rsync could not say (the second dry run failed, ended with exit 24, or did not name the file) | "1 of them possibly over a file edited here (rsync could not say which side is newer; …)" | Whichever applies. That file is not promised as kept |

A file written over is counted as a file to copy and is one of the files
Jellyfin is asked about below. The sync is not held. After the copy, the same
alert as for a replaced old version offers to re-apply the edit (see
[media tools](../media-tools/README.md#when-a-sync-replaces-an-edited-file-245)).
Until this fix every edited file the dry run listed was reported as kept.

**An old version that was edited is named before the copy (2.4.5).** When a
file the plan replaces is exactly what a track edit left, the report says so
("2 old version(s) to replace (kept in Backups; 1 of them edited here)") and
lists it under "Old versions with tracks edited here". The sync is not held:
the edited copy goes to Backups like any old version, and the alert after the
copy offers to re-apply the edit to the new file (see
[media tools](../media-tools/README.md#when-a-sync-replaces-an-edited-file-245)).

**Nobody is watching what it replaces (2.4.5).** Between the dry run and the
queue, a sync that replaces files asks Jellyfin whether one of them is being
watched (see [Jellyfin](../jellyfin/README.md#6-not-replacing-a-file-someone-is-watching-245)).
Each answer is a line on this stage:

| Jellyfin says | What the sync does |
| --- | --- |
| Nobody is watching them | Goes to the queue ("Jellyfin: nobody is watching the 1 file(s) this sync replaces.") |
| One is being watched, paused included | **Waits here**, with the file, the person and the device named. No transfer exists yet, so no slot is taken and other folders carry on |
| Not asked: Jellyfin is off, not set up, or the switch is off | Goes to the queue, and says which ("Not asked who is watching: …") |
| No answer | Asks again every 30 seconds; after 3 tries it goes ahead and says so, with a warning |

A sync that only adds files asks nothing and has no line. A file edited here
that the copy keeps is not one it replaces (`SyncEngine._files_replaced` leaves
out `edited_files`): someone watching it does not hold the sync, so a new
episode in the same folder does not wait for them. An edited file a newer
remote file writes over still counts, and so does every edited file when rsync
could not say which side is newer. An Explore plan
brings its own list: the files it moves to Backups and each arriving file
whose name is already here (see [Explore](../explore/README.md)). A single-file
sync asks about that one file. A restore is not a sync: the
[Backup Engine](../backup-engine/README.md) asks the same question before it
moves anything.
A sync that knows none of this counts anything playing from its destination.

While it waits (`ready_mode` `playback`, state Waiting, stage Safety check):

- Jellyfin is asked again once a minute. The remote server and Sonarr are not
  asked anything. The stage's sentence follows who is watching; the log gets a
  line when the wait starts and ends, not one a minute.
- A webhook for the same folder joins it, as with any waiting sync.
- **Go now** skips the wait for that sync only, and the log says who pressed
  it. **Cancel** ends it.
- When nobody is watching any more, **the dry run runs again** before the
  copy: the folder may have changed during a two-hour film, and the plan must
  be the current one. If someone has pressed play again by then, it waits
  again.
- A restart interrupts it like any waiting sync (see [After a restart](#after-a-restart)).

Simulations and test-mode rehearsals of the last step ask nobody.

### 6. Queue — wait for a turn

The run becomes one transfer and is handed to the queue, which starts it when:

- **nothing else is writing to the same folder, or to a folder inside or
  around it.** Two different seasons of one series may copy together; the same
  season never; a whole-series copy waits for any season copy of that series,
  and the other way round;
- **a slot is free**: three transfers at once over SSH, two on the fast
  transfer server (2.4.5, see [queue](../queue/README.md)).

While it waits, the stage says which of the two it is waiting for.

**Asked once more when the copy is about to start (2.4.5).** A sync can sit in
the queue, or be paused, for hours after Jellyfin said nobody was watching. So
the files written down at the safety check (`options.playback_files`) are asked
about again at the two moments a copy that has waited starts: when the queue
gives it its turn, and when a paused copy is resumed
(`SyncEngine.hold_at_launch`, called from `TransferCoordinator.start_queued_transfer`
and `_resume_transfer`). A copy that starts the moment it is queued is not
asked twice.

- **Being watched:** the copy does not start. The sync stays In the queue with
  the sentence "Waiting for playback to end before the copy starts. Being
  watched: …", holding **no slot and no folder**: its transfer is queued with
  the reason `playback`, and the queue passes over it. Other syncs carry on.
- Jellyfin is asked again once a minute (`_launch_step`). When nobody is
  watching, the transfer goes back in line with the reason `slot` and the queue
  starts it at its turn, where it is asked one last time.
- **Go now** on the sync skips the wait (its transfer's row on the Transfers
  page and the sync's pop-up both offer it), and the log says who pressed it.
  **Cancel** ends it.
- Jellyfin not answering at that moment does not hold a copy that has already
  waited its turn; the log says so. During a wait, three unanswered tries in a
  row let it go.
- A sync that only adds files, a simulation, a restore, and a sync Go now was
  already pressed for are not asked.
- After a restart it is still queued with no folder held, and is asked again
  within a minute.

### 7. Transfer — copy the files

rsync copies the folder **without `--delete`** (2.4.2): it adds files and
overwrites a file of the same name (the overwritten copy goes to the backup
area, see [backups](../backups/README.md)), and removes nothing.

**Then the old versions are replaced, by the Backup Engine (2.4.6).** The Sync
Engine only decides *which* old file each new file replaces
(`replacements.plan`, at the safety check). It moves no file. Once the copy
has ended, in any way, and before the folder is given to the next transfer,
the coordinator hands the plan and the transfer's final status to the
[Backup Engine](../backup-engine/README.md) (`TransferCoordinator._settle_backups`,
`BackupEngine.settle_transfer`). Each planned replacement is checked against
the disk: the old file is moved only when every file that replaces it is at
its final name and got there after the plan was made (rsync renames a finished
file into place, so a file at its final name is whole). The old file becomes a
kept version that knows its library, its path and its episode, and the file
history records the upgrade. Each move is a line in the transfer's log ("Old
version moved to Backups: …") and on the stage, and the Discord message marks
the episode as an upgrade. The transfer's last message, which becomes the
sync's result on the Transfers page, is then set to the result: "Transfer
completed. 2 old versions moved to Backups." (`TransferCoordinator._result_line`;
it also counts versions left in place or that could not be moved). From 2.4.2
until 2.4.5 the last file line stood there instead, so an upgrade sync ended
with "Old version moved to Backups: <file>" as its result. Nothing is moved when the copy failed or was
cancelled, in test mode (the copy is itself a dry run there, so each line
says what would move without looking for the new file), when there is no
backup folder, or when the sync had no plan: a simulation, an Explore list, a
single file, a sync released past a failed dry run.

**A retry finishes what the first try planned** (`replacements.inherit`). A
retry is a new sync with its own check and its own plan. A copy can bring the
new file of an episode in and then fail on a later file; the retry's dry run
no longer sees that new file as arriving, so on its own it would keep the old
version for good and the episode would end up with two files. The retry's plan
therefore also takes each replacement the try before it planned, when the old
file is still here and still only here, and asks for the same proof with that
earlier try's time: the replacement arrived since the first try began. Only a
retry inherits (a restart, or Sync now on a failed sync), and only for the same
folder. A later, unrelated sync of the folder does not: it leaves both files,
which Explore can tidy.

**A file someone started watching during the copy stays (2.4.5).** The copy
can take long enough for someone to press play on an old version after the
sync was let through. So the Backup Engine asks Jellyfin once more just before
old versions are moved, about exactly those files. One being watched is left where it is
("Left in place, it is being watched: …"), the others are moved, and the copy
ends "Transfer completed. 1 old version moved to Backups, 1 old version left
in place." The sync writes down what it left (`options.left_watched`) and,
once it has closed, starts a follow-up sync of the same folder. That one finds
nothing to copy, takes the left file into its own plan with the first sync's
time as proof the new file arrived, waits at its safety check while the file
is still being watched, and then moves it. Any other sync of the folder that
comes first does the same, and the note is dropped once the file has gone. No
answer from Jellyfin at this moment counts as nobody watching: the copy is
done and is not held up.

**An Explore plan downloads first and keeps after (2.4.6).** Just before its
transfer is handed to the queue, after the playback question, the engine gives
the plan's list to the Backup Engine (`SyncEngine.explore_moves`, set by the
Explore executor, which calls `BackupEngine.expect`). Nothing is moved then:
the files the plan supersedes stay in the library until the copy has ended and
their replacements are proven on disk, exactly like a folder sync. The one
exception is a file sitting where a folder of the new name has to be created;
it is set aside first and put back if the copy does not finish. A plan the
queue refuses changes nothing. When a plan fetches a file again under the name
it already has here, the copy runs with `--ignore-times`, so that file is
copied even when its size and time match (the executor writes `refetch.txt`
beside the plan's file list to say so), because the old file is still in the
library when the copy starts.

**What changed on the copy side for the Backup Engine (2.4.6).** The Sync
Engine's stages, order and decisions are the same. Six things around the copy
changed so that no old file can be lost between the two engines:

| Change | Where | Why |
|---|---|---|
| A second rsync pass never writes over an old file the first pass set aside. Before every pass starts, each file whose original is already in the transfer's tray and whose new copy is in the library is left out of that pass (`--exclude` for exactly that path). | `services/transfer_resume.py` (`guard_tray`), called from `TransferService.start_rsync_process`, `_start_explore_rsync`, `_fall_back_to_ssh` and `_start_the_rest` | One transfer is often several passes into the same tray: the half-copied files and then the rest, the fast route and then SSH, a run before a pause and one after. In a second pass rsync would move the *new* file into the tray on top of the only copy of the original. A dry run is never changed. |
| A copy refused because the Backups folder is offline says so. | `TransferCoordinator._why_no_staging` | It used to say `BACKUP_PATH` was not set, which was wrong and sent the admin to Settings. |
| A copy that finished while DragonCP was stopping still has its old files kept. Startup recovery asks the Backup Engine to settle it before it closes the sync. | `services/sync_engine/recovery.py` (`_keep_what_it_replaced`), `TransferCoordinator.settle_backups_again` | Once the sync was closed, nothing would ever have filed what that copy replaced. |
| A retried Explore copy sets the blocking file aside again. | `SyncEngine._queue_step` (calls `BackupEngine.expect_again`) | When the first try failed, the file standing where a folder had to be made was put back. The retry needs it out of the way again, or it fails the same way. If it cannot be set aside the sync fails at the queue stage with the reason. |
| A cancel of a queued or paused copy, and a copy the queue never started, are handed to the Backup Engine like any other ending. | `TransferCoordinator` (cancel and "could not start" paths call `_settle_backups`) | A paused copy has a tray and an Explore download waits with files set aside. Nothing else would ever settle them: a file set aside goes back to the library, and what a pass already replaced is filed as a kept version. |
| Putting back a restore that a restart cut short goes ahead of syncs that are only queued for that folder. | `QueueManager.hold_folder(before_queued=True)`, `_drop_waiting_reservations` | The half-moved files must be put right before a sync copies into the folder. The queued sync has written nothing; it loses only its reservation and starts by itself when the folder is free. A running copy is never jumped. See the [queue](../queue/README.md). |

None of these changes what a sync copies or what it decides to replace. The
last row can make a queued sync start a few seconds later after a restart.

The stage records how the copy reaches
the media server — over SSH or over the fast transfer server — and the rsync
process id. Pause and resume are recorded here. The live rsync output stays in
the transfer's own log.

### 8. Finish — close the batch

Every webhook in the batch is marked synced, or failed with the reason, or
cancelled. Webhooks that arrived after the copy began move to the follow-up
batch instead (step 3). A failed transfer opens a *Failed* alert with
**Retry** — except a simulation's, which opens none, and a restore's, titled
"Restore failed" and offering only **Dismiss**: a restore is run again from the
Backups page.

**Jellyfin is asked to scan the library (2.4.5).** After a sync that
completed, Jellyfin is asked to scan the library the files went into, so they
show up within a minute (`SyncEngine._scan_jellyfin`, see
[Jellyfin](../jellyfin/README.md)). What was decided is a line on this stage
("Jellyfin will be asked to scan "Shows" in a moment."), and what Jellyfin
answered arrives a few seconds later as another ("Jellyfin is scanning "Shows"
for new files."). Not asked for a failed or cancelled sync, a simulation, a
sync with nothing to copy, or in test mode. It cannot fail or delay the sync.

### 9. Tell — Discord and Notifications

The outcome is announced on Discord with a headline naming how the sync
started and where from ("AUTO SYNC - SONARR", "AUTO SYNC - SCANNER", "MANUAL
SYNC - EXPLORE", …; see [notifications](../notifications/README.md)). A Sonarr,
Radarr or auto-scanner batch that a person released — Sync or Go now while it
was held or waiting, or a restart that joined it — is a MANUAL SYNC.
Cancelled syncs, restores and simulations — restarted simulations included —
are not announced, and the stage says why. Anything that needs a person opens
an alert on the Notifications page.

**The stage says what really happened to the message (2.4.5).** Before
writing its sentence the stage asks where the announcement would go
(`connectors.announcement`, a read of the routing rules that sends nothing).
When a connection will carry it: "Announced "Sync finished" on Discord.
Delivery is listed under Integrations → Discord → Activity." When none will,
the stage is skipped and names the reason: "Not announced: the Discord
connection is switched off", "Discord is not set up", ""Sync finished" is
switched off for Discord", "Discord has no default destination", or its chosen
destination is out of service. A refused sync says the same after "Opened an
alert in Notifications". Until 2.4.5 both said Discord had been told whatever
the connection's state.

**A sync that replaced an edited file (2.4.5)** announces "Sync finished" as a
warning with the files listed, and opens an *Edited file replaced* alert with
**Re-apply last edit**. The stage says so ("Announced "Sync finished" on
Discord as a warning: it replaced 1 edited file …"). See
[media tools](../media-tools/README.md#when-a-sync-replaces-an-edited-file-245).

## Kinds of sync

> **Restores are not syncs any more (2.4.6).** A restore is a run of the
> [Backup Engine](../backup-engine/README.md): it is a swap on the media
> server, it copies nothing from the remote server, and it is listed on the
> Backups page and in Explore, not in Transfers. The `restore` kind below is
> kept only so that restores made before 2.4.6 still read correctly in the
> history.

`run` = the standard stage; `diff` = runs differently (reason in the stage);
`skip` = skipped (reason in the stage). `GET /api/sync/catalogue` serves this
table with every reason, so the interface draws the pipeline the engine runs.

| Kind | Receive | Identify | Batch | Ready | Safety | Queue | Transfer | Finish | Tell |
|---|---|---|---|---|---|---|---|---|---|
| Sonarr webhook | run | run | run | run | run | run | run | run | run |
| Radarr webhook | run | run | run | skip | run | run | run | run | run |
| Auto-scanner | diff | run | run | diff | run | run | run | run | diff |
| Manual sync | run | run | diff | skip | diff | run | run | run | run |
| Explore | run | diff | skip | skip | diff | run | run | run | run |
| Restart | run | diff | diff | skip | run | run | diff | run | run |
| Restore | run | diff | skip | skip | diff | diff | diff | diff | run* |
| Simulation | diff | diff | skip | skip | skip | run | diff | run | diff |

\* A restore's Tell stage records that restores are not announced.

The table is the kinds' standing rules, and it is what the catalogue serves.
Three Safety skips are decided per run instead, so it does not show them: a
restart of a simulated transfer, a single-file sync and a restart of an Explore
plan's transfer (step 5). A restart of a simulated transfer also skips Tell.

What the differences are:

- **Manual sync** — a press of Sync on the Webhooks page, a Library tab, or an
  alert. A batch already waiting for the folder is told to go now instead of a
  second transfer starting. The ready check is skipped. When the safety check
  stops it, the admin may choose **Sync anyway**; automatic syncs never go
  ahead without a person.
- **Restart** — retries a failed, cancelled or finished transfer, but never a
  restore's: "A restore is run again from the Backups page, where its preview
  shows what it will replace." It goes through the safety check (bar the
  per-run skips above) and the queue like any other sync; if a batch for the
  folder is already waiting, the restart joins it rather than copying twice —
  and a batch still held or in its ready check is released by it, and counts
  as a manual sync from then on. A transfer of one file or an Explore list is
  the exception: its retry stands alone (see Batch). Retry pressed twice before
  the first reaches the queue goes with the first. A sync still showing Queued
  or Copying for a transfer that has already ended is closed first, as its
  transfer ended, so Retry gets past it. rsync picks up its partial files.
- **Explore, restore and simulation** stand alone: they never take in
  webhooks, because each is an exact plan. The queue still holds them behind
  anything writing to the same folder — except a **restore, which refuses
  rather than waits** when its folder is busy: someone is watching it.
- **Auto-scanner** — see [below](#the-scheduled-auto-scanner).

## Automatic sync switched off

A webhook is always recorded and always opens or joins a batch. With automatic
sync off for that library, the batch is **held** — "Automatic sync is off, so
this waits for someone to press Sync" — until an admin presses Sync on any of
its webhooks or Go now on the batch. If automatic sync has been switched on by
the time another webhook for the same folder arrives, that webhook sets the
held batch going.

## After a restart

Batches live in the database, so a restart forgets nothing — but nothing
restarts behind anyone's back either.

| What was happening | What happens at start-up |
|---|---|
| Waiting in the ready check, in the safety check, or for someone to stop watching | Marked **interrupted**; an *After a restart* alert offers **Sync now**, **Mark as done**, **Mark as wrong**, **Dismiss** |
| Held for a person | Still held |
| In the queue | Carries on by itself. A transfer that was just starting goes back into the queue |
| Marked as copying, but its transfer had not started — still `queued`, or `pending` (about to start) | Back in the queue, and the sync says so; a `pending` transfer is put back as a slot wait. Until 2026-10-05 such a sync was marked interrupted |
| Copying, and rsync survived | DragonCP watches it again and finishes the run when it ends |
| Copying, and rsync was already gone at start-up, or its result cannot be read once it ends | The transfer is marked failed with "Result unknown: …"; a *Result unknown* alert opens instead of a "Sync failed" message, with **Retry** and **Mark as done** |
| The copy had ended, but DragonCP stopped before closing the sync | Finished normally |

Webhooks the old in-memory scheduler had taken and a restart dropped (from
before this engine, up to 7 days back) are found once and raise one alert per
folder.

**Sync now on an *After a restart* alert redoes that sync from its own
record**, so it copies what the interrupted sync would have: the same folder,
the same single file, or the same Explore list of files, with its webhooks
carried along so the new sync marks them synced. An exact list is never widened
into a whole-folder copy: if an Explore list's file is gone, Sync now refuses
("Make the plan again in Explore") and copies nothing. A sync whose transfer
was already written down is retried as a Restart instead; a restore is redone
from Backups, and a simulation from Transfers → Simulate. Each interrupted sync
gets its own alert, so two for one folder each keep their own Sync now. A sync
with no webhooks — the auto-scanner's, Explore's, a manual one — says what it
was doing rather than "0 webhooks". Until 2026-10-12 (branch only) Sync now on
such an alert failed with "This alert does not say what to sync".

**The queue waits for recovery.** At start-up the queue rebuilds
its state from the database without starting anything
(`force_unregister_stale_transfers(promote=False)`, while the coordinator is
built); rsync processes that survived are reattached, and a `running` transfer
whose rsync is gone is recorded as "Result unknown: …"; then, once the
connector layer is up, the sync engine's recovery runs, and only after it does
the queue start whatever has a free slot and a free folder
(`QueueManager.promote_waiting()`, in `TransferCoordinator.start_background`).
A copy started from the queue at that point goes through the engine's hooks
like any other. The completion watchers for transfers found running start after
recovery too, because a watcher whose transfer already ended releases its slot,
and releasing a slot promotes what is waiting.

Until 2026-10-05 the queue started queued work while the coordinator was being
built, before recovery ran. A copy promoted then could still be `pending` when
recovery looked; recovery took it for a copy the restart had cut off, marked
its sync interrupted and opened a false "Some syncs might have been skipped"
alert. And a `running` transfer whose rsync was gone at start-up was recorded as
"Transfer process was interrupted", which the engine treated as an ordinary
failure — "Sync failed" on Discord and a *Failed* alert — rather than as a
result nobody saw.

## The scheduled auto-scanner

A webhook is the only thing that starts an automatic sync, so a lost one is a
silent failure. The auto-scanner asks Sonarr and Radarr instead, on a schedule.
One switch per service, on the Sonarr and Radarr integration settings, **off by
default**, with an interval in minutes, and a mode: **Alert only** (the
default) tells you about a find and copies nothing; **Sync it** syncs it.

Each scan:

1. checks the service answers (a scan that cannot reach it counts as failed).
   The service alone since 2.4.5: Sonarr's TMDB key is not part of the question;
2. reads the service's **import history** — since the last scan in Sync it
   (the first scan looks back 24 hours); in Alert only, on every scan, the
   service's **Look back (days)**, 1 to 30, default 7. New episodes, new
   titles, upgrades: it keeps each import nothing has synced since. "Synced since" means a finished copy
   of that folder that **started** after the import: rsync lists the folder
   when a copy starts, so one that began earlier may have missed the episode
   however late it ended. A copy that was paused and resumed counts from its
   latest start. Single-file copies, restores and simulations never count; a
   transfer from before the engine counts from its own start, and one the
   engine ran only through its sync. The Library tabs read the same rule
   (`services/sync_engine/coverage.py`). Until 2026-10-12 (branch only) a
   copy that began before the import but ended after it counted, through its
   transfer row's end time, and the import was never synced;
3. for Sonarr, also finds **seasons this disk keeps but is short of** — fewer
   episodes here than Sonarr has files for, counted as episodes on both
   sides, so one double-episode file is two (until 2026-10-13, branch only, it
   counted files here and called such a season short);
4. leaves a find whose folder already has a sync on its way to that sync. In
   **Alert only** it opens one *Missed auto-sync* alert per folder, with **Open
   in Explore**, and sends one `scanner.missed` Discord message per scan for
   what it newly alerted; nothing is copied. In **Sync it** it hands every find
   to the engine as an *Auto-scanner* sync, so batching, the ready check and
   the safety check all apply. A season is copied from its real folder on
   the media server (asked of Sonarr) into the folder this disk already keeps
   it in, so a library with `Season 1` folders is neither read from a rebuilt
   `Season 01` nor given a second folder beside its own. Until 2026-10-13
   (branch only) a short season was copied between rebuilt `Season 01` names.

It deliberately does **not** fetch the service's whole backlog: a season this
disk holds nothing of, or a title it never held, is fetched only when the
service imports something for it.

Alert only, because the look-back read finds the same import every scan:

- an open alert is left alone unless a newer import arrives (or Sonarr holds
  more episodes of a short season); then it is updated, with no new message;
- a dismissed one comes back only on an import newer than the one it showed
  (even one that landed before the dismiss), not after 24 hours;
- a folder with an open alert of another kind (safety check, failed, restart)
  gets no second alert;
- the alert closes itself once a copy of the folder that started after the
  import finishes — from Explore or anywhere else; every scan checks, in either
  mode;
- a sync that was waiting during one scan and was then cancelled, refused or
  failed is alerted by a later one — the "skipped" case.

Limits (Sync it):

- at most **5 new syncs per scan** per service; the rest wait for the next scan,
  and the history window does not move past them;
- a gap the scanner has tried to close **twice** is not retried by itself: a
  *Auto-scanner* alert offers **Sync now**;
- an import that landed while its season was mid-copy is checked again on the
  next scan, because the copy may have missed it.

Each scan's result is in the activity trail (`scanner.run`) and, when it
started anything, on Discord (`scanner.found`); when it alerted anything, on
Discord as `scanner.missed`.

**On screen**, below the settings on each service's Connection tab, an
**Auto-scanner** card shows the scanner's job: "Switched off" with a pointer to
the switch above it, or "Every 15 min · Alert only, looks back 7 days, copies
nothing · next scan at …"; the last scan's result
("Last scan 5 min ago: …", in red when it failed, with how many times in a row
when more than once); up to eight of that scan's finds, each with what became of
it — a started one links to its sync — and **Scan now** while the scanner is
on. The card says "Switched off" whenever the job does not run: the switch is
off, or the connector itself is off or has no address or API key — though its
sentence mentions only the switch.

## The scheduler

One service runs everything DragonCP does on a clock. Its jobs: the Sonarr
and Radarr auto-scanners, the title check (renames), Jellyfin's play
recorder, `jellyfin_plays` (see [Jellyfin](../jellyfin/README.md)), and
Seerr's 5-minute check, `seerr_updates` (see [Seerr](../seerr/README.md)). For every
job:

- its switch and interval are read on every tick, so turning it on or off
  takes effect without a restart;
- the first run comes shortly (60 seconds) after start-up;
- it never overlaps itself;
- its last run and result survive a restart;
- three failures in a row open a *Scheduler* alert with **Run now**; the next
  success closes it.

## Alerts

The Notifications page lists what needs a person (see [Screens](#screens)).
Each alert has a kind, a title, what happened, links to the run, and the
actions that make sense for it. An alert for the same thing is not opened
twice: a repeat bumps the open one's count. Alerts that need a person are also
announced on Discord once, when they open.

*Missed auto-sync* has its own rule, above: dismissed, it stays closed until
something new is imported.

Three kinds watch a condition rather than report an event — *Auto-scanner*,
*Integration* and *Scheduler*. Once a person dismisses one, or marks it wrong,
the same subject does not open — or announce — a new alert for 24 hours; after
that, if the condition is still there at the next check, it opens again. The
other kinds each report one event and are not affected. Until 2026-10-05 a
dismissed one came back at the very next check, every 15 minutes at the
scanner's default interval.

| Kind | Opens when | Actions |
|---|---|---|
| After a restart | A sync was waiting when DragonCP stopped | Sync now · Mark as done · Mark as wrong · Dismiss |
| Result unknown | A copy's result was lost in a restart: its rsync was gone at start-up, or ended where DragonCP could not read how | Retry · Mark as done · Dismiss |
| Stuck download | A season synced without a download stuck in Sonarr | Dismiss |
| Waited 30 minutes | A season synced while Sonarr was still downloading | Dismiss |
| Safety check | The dry run stopped a sync | Sync anyway · Dismiss |
| Failed | A transfer failed, or the queue would not start it. A restore's is titled "Restore failed" | Retry · Mark as done · Dismiss; a restore's, Dismiss only |
| Auto-scanner | The scanner tried a gap twice | Sync now · Dismiss |
| Missed auto-sync | The scanner, set to Alert only, found an import nothing has synced (closes itself once synced) | Open in Explore (a link) · Dismiss |
| Integration | Sonarr stopped answering (closes itself when it answers) | Dismiss |
| Scheduler | A background job failed three times in a row (closes itself on success) | Run now · Dismiss |
| Edited file replaced | A sync replaced a file whose tracks were edited here. Not announced: the sync's own message carries it | Re-apply last edit (a link) · Dismiss |

**Mark as done** on a *Failed*, *Result unknown* or *After a restart* alert
closes its run as completed and marks its webhooks synced. The transfer keeps
its own status: a failed transfer stays `failed` in the history, and the run's
Finish stage says "The transfer itself stays recorded as failed."

Closing an alert records who closed it and how, in the alert and in the
activity trail (`alert.resolve`).

## Behaviour worth knowing

- **Every webhook is visible as part of a run.** An episode's or a movie's
  detail on the Webhooks page links to its sync (**Open its sync**), and a
  transfer's detail on Transfers draws its sync's stages, both from the
  `sync_run_id` on the row; any other client can ask
  `GET /api/sync/lookup?notification_id=…` or `?transfer_id=…`.
- **A batch belongs to a folder, not a series.** A whole-series sync and a
  season webhook for the same series are different batches; the queue keeps
  them from copying at the same time.
- **Sync on a webhook that is being copied right now does nothing to it**, and
  says so: moving it would leave the running copy unable to mark it synced.
  Webhooks already synced are skipped the same way.
- **Deleting a waiting transfer closes its sync.** The transfer list cancels a
  queued or paused transfer before deleting it, which frees its place in the
  queue and closes the run as cancelled. Should a queued run's transfer row be
  gone all the same, the next request for that folder closes the run as
  cancelled ("Its transfer was deleted from the transfer list before it
  started.") and opens a new batch, and **Cancel** closes it directly. Until
  2026-10-05 the run stayed "In the queue", and later webhooks for the folder
  joined it and never started.
- **The ready check asks Sonarr one question at a time per batch**, however
  many webhooks join while it waits.
- **A transfer the queue cannot start fails its sync.** The queue starts a
  waiting transfer by itself once a slot or its folder frees up. When that
  start fails (no backup folder to put displaced files in, or rsync refusing
  to start) the transfer is marked failed, and its sync ends failed: at the
  Queue stage when it never left the queue, at Transfer when rsync refused.
  Discord says "Sync failed" and a *Failed* alert offers Retry. A resume that
  cannot start rsync puts the transfer back to paused, and its sync with it.
  Until 2026-10-13 (branch only) the sync stayed Queued or Copying for good,
  with no alert, and Retry either did nothing or said the folder was busy.
- **A cancel holds while Sonarr or the dry run is still answering.** Both take
  seconds, and nothing is locked while they do. Their answer is written under
  the folder's lock and only if the sync is still waiting for it, so a sync
  cancelled (or marked done) in the meantime stays that way and no copy
  starts; a dry run that answers late is logged as not used. Cancel itself
  decides under the same lock, so it can never miss a copy the queue is
  starting at that moment. Until 2026-10-12 (branch only) Sonarr's late answer
  could undo a cancel and start the copy anyway.
- **Test mode:** the transfer runs rsync with `--dry-run`; the Transfer stage
  says it was a rehearsal and nothing was written. No old version is moved.
- **A duplicate is the safe failure.** Whenever the engine cannot prove an old
  file was replaced (no episode code, the new file missing, no plan) it keeps
  the old file, so an episode can end up with two files but never with none.
  Explore shows such an episode and can tidy it.
- **Files that were only here before 2.4.2 and were moved by a sync** are in
  Backups, restorable from the Backups page for as long as retention keeps
  them.
- **Log lines per run are capped at 2,000**; the oldest go first.
- **A finished transfer is recorded in the master media table** (Media
  index → Files). One hook in the transfer's completion watcher
  (`TransferCoordinator._post_transfer_completion`), after Backups has filed
  what the transfer displaced: `MediaFilesService.transfer_finished` lists
  the destination folder on the media server and records each file rsync's
  log says it copied or deleted as arrived, replaced, upgraded or removed,
  linked to the transfer and to its Backups copy. A copied file must also
  have changed on disk after the transfer began, and a removed one must be
  gone and named by rsync or kept by Backups; anything else is left for the
  index check. Only a completed, real transfer counts; it reads only the
  local folder and never fails the transfer. In test mode the hook records
  nothing: a dry run's log names what rsync would have written.
- **Fast transfers:** the Transfer stage records which route a copy took. The
  next piece of work on fast transfers builds on this record.

## Data

| Table | What it holds | Written by |
|---|---|---|
| `sync_run` | One row per run: kind, folders, state, current stage, outcome, transfer, parent run (follow-up or retry), who asked, ready-check timing | `models/sync_run.py` |
| `sync_run_stage` | Nine rows per run: status, summary, detail, start and finish | `models/sync_run.py` |
| `sync_run_event` | The log lines, each tagged with its stage | `models/sync_run.py` |
| `alert` | The Notifications page | `models/alert.py` |
| `scheduled_job` | Each job's last run and result | `services/scheduler.py` |

Links from existing tables: `sonarr_webhook.sync_run_id` and
`radarr_webhook.sync_run_id` (with `sync_attached_at`), and
`transfers.sync_run_id`. The auto-scanner keeps its last-scan time in
`app_settings` and its attempt counts in `sweep_finding`. Full column lists are
in [the schema reference](../../reference/database-schema.md).

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/sync/catalogue` | The stages, the kinds of sync and every skip reason |
| GET | `/api/sync/runs` | Runs, newest first, with their stage strip and `current_summary` — the sentence the stage a run is on last wrote. Filters: `state` (a state, several comma separated, or `open`, `active`, `live`, `finished`, `all`), `kind`, `search`, `limit`, `offset`, `simulations`, and `copied` — `0` for runs whose Transfer stage never started (what the Transfers page lists as waiting to start or stopped before copying), `1` for the rest |
| GET | `/api/sync/runs/<run_id>` | One run: every stage with its summary, detail and log lines; its webhooks, transfer, related runs, alerts, and the actions available. Carries `current_summary` too |
| GET | `/api/sync/runs/<run_id>/events` | Log lines after `after`, optionally for one `stage` |
| GET | `/api/sync/lookup` | The run behind a `transfer_id` or a `notification_id` |
| POST | `/api/sync/runs/<run_id>/go-now` | Skip the wait. `409` "This sync already ended." once the run has finished |
| POST | `/api/sync/runs/<run_id>/cancel` | Cancel |
| POST | `/api/sync/runs/<run_id>/sync-anyway` | Go ahead despite the safety check. `409`, with the run `failed`, when the queue will not take it |
| GET | `/api/alerts` | Alerts; `state` = `open` (default), `done`, `wrong`, `dismissed`, several of them comma separated (the Closed tab asks for `done,wrong,dismissed`), or `all`; `kind` filters, and `total` counts what the filters match |
| GET | `/api/alerts/summary` | Open counts, for the bell and the sidebar count |
| POST | `/api/alerts/<alert_id>/action` | Act on an alert: `{"action": "sync_now"}` etc. |
| GET | `/api/scheduler/jobs` | Jobs with their switch, interval, last and next run |
| POST | `/api/scheduler/jobs/<name>/run` | Run a job now |

Socket events: `sync_run_updated` (a run's list row changed), `sync_run_event`
(a new log line) and `alerts_changed` (the open counts). With realtime on, the
app refreshes the run lists and that run on `sync_run_updated`, and the run on
`sync_run_event` — each at most once every 1.5 seconds — and takes the open
counts straight from `alerts_changed`, refreshing the alert lists and showing a
toast when the count rises. Pages poll either way; see
[realtime](../../reference/realtime.md).

## Related

- [Webhooks](../webhooks/README.md) — the receivers that start most syncs
- [Queue](../queue/README.md) — slots and folder locks
- [Transfers](../transfers/README.md) — the rsync side of the Transfer stage
- [Integrations](../integrations/README.md) — Sonarr, Radarr and Discord
- [Notifications](../notifications/README.md) — what each Discord message says
- [Auto-sync](../auto-sync/README.md) — the automatic-sync switches
- [Frontend reference](../../reference/frontend.md#syncs-on-the-transfers-page-and-notifications) — the components behind the screens
