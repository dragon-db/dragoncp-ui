# The download clients' own pages

The second round on qBittorrent and SABnzbd (2.4.4, DCP-44): what
**Integrations → SABnzbd** shows beyond the four figures of 2.4.1 and the few
changes it can ask for; **Integrations → qBittorrent → Torrents**, the list
of every torrent with its buttons; what a torrent's row and pop-up say about
its tracker and its seeding; Prowlarr as a second check on private or public;
a tick box per torrent in the reviews; and usenet jobs cleaned up with their
season.

Which downloads are leftovers, and removing their files, stays on
**Remote space → Leftover downloads**: `leftover-downloads.md`. These pages
link there and never measure anything themselves.

## What never happens

- **Nothing is changed automatically.** Every change is a button a person
  pressed. The pages only read on a clock.
- **Nothing here goes over SSH.** Everything is asked of the client's own
  API. The one exception: after a torrent was deleted with its files, the
  remote folders are measured again, once, five minutes later.
- **A private torrent is never removed, and neither are the files one
  seeds.** That rule is unchanged from 2.4.1.
- **On a test instance nothing is sent.** Every check is made, the answer
  starts with "Test mode", and the client is left as it was.

## SABnzbd

Tabs: **Downloads**, **Problems**, **Connection**.

### Downloads: status KPIs, disk summary, active queue, and history

Mirrors qBittorrent's layout and loads live status, disk measurements, and
history independently in parallel:

- four overview cards: **Status** (Idle, Paused, Unpacking, or live speed,
  with version and queue ETA), **Downloaded** (total, today, and this month),
  **Free space** (incomplete volume + any speed limit), and a clickable
  **Warnings** card that opens the **Problems** tab;
- the shared compact **Disk** bar loaded asynchronously from Leftover
  downloads (on disk, leftover, in library, busy, measurement age, and a
  direct link to Leftover downloads, plus any client health warnings);
- an **Active queue** card (shown only when jobs are downloading, queued, or
  unpacking) with progress bars, percentage, done/total, ETA, and unpacking
  progress;
- the **History** list right below, styled identically to qBittorrent's
  Torrents list (unified search + `All` / `Failed` toggle + Refresh header,
  structured desktop columns, and compact Retry / Remove-from-history actions).

The page asks again every 4 seconds while something is arriving, every 15
seconds while idle or paused, and not at all while the browser tab is hidden.
The server answers every open page from one read, kept 3 seconds. At most 50
queue jobs are listed; the rest are a count.

The card only shows. Pausing, reordering and deleting queue jobs stay in
SABnzbd.

### History

SABnzbd's history, newest first, 25, 50 or 100 to a page, with a search and a
**Failed** filter (both asked of SABnzbd). Above it: how much it downloaded
today, this month and in all, as SABnzbd counts it.

Each row: the name, **Completed**, **Failed** or what it is still doing, its
size, category, when, and how long the download took. A failed job shows
SABnzbd's reason.

When Leftover downloads has measured files for the job, the row says how much
is still on the remote server and links there. A finished job with no such
line was moved into the library by Sonarr or Radarr.

| Button | On | Does | Refused when |
| --- | --- | --- | --- |
| **Try again** | A failed job SABnzbd says it can retry | SABnzbd puts it back in its queue | It is no longer failed or no longer listed |
| **Take off history** | Any job SABnzbd is done with | The row leaves SABnzbd's history. No file is deleted, here or on the remote server | SABnzbd is still working on it; Sonarr or Radarr is still downloading or importing it; Sonarr or Radarr did not answer |

Taking a job off the history never deletes its files. A job that still holds
something is removed from Leftover downloads, where it is measured, reviewed
and confirmed with the password.

### Problems

**Orphaned jobs**: folders in SABnzbd's unfinished folder that are no longer
in its queue, as SABnzbd lists them. When Leftover downloads has measured the
folder, the row says how much it holds.

| Button | Does |
| --- | --- |
| **Put back in the queue** | SABnzbd takes the folder back as a job and carries on with it |
| **Delete**, **Delete all** | SABnzbd deletes the folder. Asks for the signed-in admin's password again, with the same lock-out as the Remote space delete |

Only a folder SABnzbd lists as orphaned at that moment is ever named to it,
and only by its name, never a path. **Delete all** sends the folders that
were on screen, one at a time. After a delete the remote folders are measured
again, as after a cleanup run.

**Warnings**: what SABnzbd itself reported, newest first, each with whether it
is a warning or an error and when. At most 100 are shown. **Clear** empties
the list in SABnzbd.

The Problems tab shows a count: orphaned jobs plus warnings.

### Afterwards

Each change is one line in Activity under the admin who pressed it:
`storage.sabnzbd_retry`, `storage.sabnzbd_forget`,
`storage.sabnzbd_orphan_retry`, `storage.sabnzbd_orphan_delete`,
`storage.sabnzbd_warnings_clear`, and `storage.sabnzbd_rehearsal` on a test
instance. A wrong password is recorded too.

## qBittorrent: the Torrents tab

Tabs: **Torrents**, **Connection**.

### The list

Every torrent qBittorrent has, newest first, 25, 50 or 100 to a page. The
whole list comes in one answer and is searched, filtered and sorted in the
browser.

Above the list:

- four summary cards (total torrents & size, private vs public tracker split
  with a Prowlarr verification indicator, cross-seed count that toggles the
  Cross-seeds filter, and live upload/download transfer speeds);
- a compact **Disk & cleanup** bar loaded independently in the background
  from Leftover downloads (measured disk footprint, reclaimable leftover/stuck
  size, library-shared size, private kept size, measurement age, and a direct
  link to Leftover downloads, plus any client health warnings). Whichever read
  finishes first renders immediately.

Each row (structured columns on desktop, compact cards on mobile):

- **Private** (amber lock) or **Public** (blue globe) badge.
  **Private · Prowlarr** when only Prowlarr's list says so; **Unknown** when
  qBittorrent has not said, which is treated as private;
- the name, and its status chip (Seeding, Seeding · idle, Downloading,
  Stalled, Stopped, Paused, Checking, Files missing, Error);
- a bar and a percentage while it is not complete;
- tracker name/site, category, size, ratio, uploaded bytes, live speed when
  transferring, and when it was added;
- **Cross-seed +N** on a cross-seed, **In library** when the library uses its
  files, and **Forced** when force-started;
- quick Start/Stop button and an actions menu (View details, Force start /
  Stop forcing, Reannounce, Delete or protection reason).

Filters: a search over name, tracker, category and hash; status chips
(**All**, **Seeding**, **Downloading**, **Stopped**, **Checking** when
active, **Problems**); type toggles (**Private**, **Public**,
**Cross-seeds**); a category; and a sort (newest, name, size, ratio,
uploaded, upload speed). Private counts unknown ones too.

The page asks again every 10 seconds while anything is moving, every 30
seconds while it is quiet, and not at all while the browser tab is hidden.
The server answers every open page from one read of qBittorrent, kept 5
seconds. **Refresh** asks now. A long answer is sent compressed.

### Cross-seeds

Two torrents are on the same files when either is true:

- qBittorrent has them in the same folder (or on the same single file). This
  is read from the list itself, so a torrent added a minute ago counts;
- Leftover downloads measured the same files under both. That also finds
  torrents in folders of their own that hold **hard links** to the same
  files.

Loose files saved straight into the main download folder prove nothing and
are not grouped by folder.

### The buttons

| Button | Does | Notes |
| --- | --- | --- |
| **Stop** / **Start** | Stops the torrent, or starts a stopped one within qBittorrent's own limits | Stopping a private torrent asks first: its tracker counts seeding time. Start also takes a force off |
| **Force start** / **Stop forcing** | Starts it whatever the queue and seeding limits say, or puts it back under them | |
| **Reannounce** | Asks its trackers again now | |
| **Delete** | Removes the torrent from qBittorrent, with its files only when the box is ticked | Public torrents only. Needs the password. See below |

The first three touch no file. None of them is refused for a private
torrent: they are what qBittorrent's own page offers.

### Delete

Delete is offered only on a torrent that is public by both qBittorrent's and
Prowlarr's word. Every other row says why in its place: **Private tracker —
protected**, **Tracker privacy unknown — protected**, **Active in Sonarr /
Radarr** (also said while Sonarr or Radarr did not answer), or **Pending
check** for a torrent added since DragonCP last read everything.

The dialog asks for the password and has one box, **Also delete its files**,
unticked. Left unticked, the torrent is taken off qBittorrent and its files
stay on the remote server.

When it is pressed, the server, in this order:

1. refuses while a remote cleanup is running;
2. reads both clients, Sonarr and Radarr again;
3. refuses a private torrent, one of unknown type, one Prowlarr lists as
   private, and one Sonarr or Radarr is still downloading or importing. A
   torrent is also refused while Sonarr or Radarr does not answer. This holds
   for a torrent DragonCP has not measured yet, too;
4. refuses deleting files that are inside the library folder;
5. asks qBittorrent about that one torrent's private flag once more, then
   reads its whole tracker list and looks every tracker up in Prowlarr's
   list: a stopped torrent's row may name no tracker, and a second tracker
   can be the private one. With Prowlarr's list in use, a torrent whose
   trackers cannot be read at all is not removed;
6. keeps the files when another torrent still seeds them, whatever was
   ticked. The torrent goes; the files stay for the other one. Where the
   torrent is comes from the last measurement and from qBittorrent's own row
   of that moment, so a torrent outside the measured folders, or added since
   the last measurement, is compared too. When neither says which files are
   its own (loose files qBittorrent cannot list), the files stay;
7. reads qBittorrent again to see the torrent is gone.

The dialog says beforehand when the files will stay: another torrent seeds
them, qBittorrent cannot find them, or they are inside the library folder.
A torrent tied to others only by hard links has file names of its own: its
files can go with it, and the space is freed when the last of them goes.

After a delete that removed files, the remote folders are measured again
five minutes after the last one, so ten deletes in a row are one measurement.

### Opening a torrent

Clicking a torrent opens a wide two-column centered pop-up on desktop (or a
bottom sheet on a phone) with a sticky header, unified metrics bar, and sticky
action footer:

- privacy badge, status, cross-seed / library / forced badges, and a one-line
  privacy summary;
- 4-tile KPI strip (Size, Ratio, Uploaded, Seed time), live speed and
  seeds/peers strip, and metadata grid (category, tags, added, completed,
  last active, and copyable info hash);
- **Cross-seeds**: every cross-seeded torrent, each with private or public,
  tracker, status, ratio, and **Same folder** or **Hard-linked**. Clicking
  one opens it;
- **Trackers**: first **DHT, PeX and LSD** peer discovery badges, which
  qBittorrent disables on a private torrent. Then every tracker (up to 150)
  by domain, never by announce URL: status (Working, Error, Updating, Not
  contacted, Disabled), its message, and Prowlarr listing;
- **Storage & cleanup**: copyable save path, Leftover downloads cleanup
  verdict, and a link to Leftover downloads;
- sticky footer with any protection / files-stay note and full action buttons.

It asks qBittorrent about that torrent again every ten seconds while open.

### Afterwards

Each change is one line in Activity under the admin who pressed it:
`storage.qbittorrent_stop`, `storage.qbittorrent_start`,
`storage.qbittorrent_force_start`, `storage.qbittorrent_reannounce`,
`storage.qbittorrent_delete`, and `storage.qbittorrent_rehearsal` on a test
instance. A refused delete and a wrong password are recorded too.

## qBittorrent: where a torrent comes from and what it is doing

On **Remote space → Leftover downloads**, every torrent's row has a second
line:

- **Private**, **Public** or **Tracker type not known**, and who says so
  (see the next section);
- its tracker, by the name Prowlarr gives it, or by its site when Prowlarr
  does not list it. Never the tracker's address: that carries a passkey;
- its ratio and how much it has uploaded;
- **Seeding now · speed** in green when it is uploading to someone,
  **Seeding, nobody downloading** when it is offered and idle, or
  **Stopped, not seeding**;
- how many other torrents seed the same files.

The speed on a row is as of the last time the list was read (kept two
minutes), not live.

**Details** on a row opens a pop-up for that one download. It only reads;
nothing is removed from it. For a torrent it asks qBittorrent two things,
about that torrent alone, and again every ten seconds while it is open:

- **Right now**: the upload speed, or idle or stopped; what it has uploaded
  and its ratio; how long it has seeded and when it was last active; how
  many others seed it and how many are downloading it.
- **Tracker**: its name and site, private or public with who says so, and
  how its trackers answer: it answers; it does not answer, with the
  tracker's own words; **the tracker no longer knows this torrent**
  (unregistered, deleted, trumped); or not asked yet, as on a stopped
  torrent. With several trackers, the first eight are listed, the named and
  the failing first.
- **The other torrents on the same files**, each with its tracker, private
  or public, ratio, uploaded and whether it seeds. **Tick all N on these
  files** ticks the group in one go when every one of them can be removed,
  and **Tick the N that can be removed** when only some can. It is offered
  as long as one that can be removed is still unticked.
- **Other downloads with hard links to the same files**, in folders of
  their own. The space is only freed once every one of them is removed.
- What in the library uses it, and where it is on the remote server.

A torrent whose row has no tracker (qBittorrent leaves it blank on some
stopped torrents) is asked for its tracker list once, at most 100 torrents
per 15-minute pass. The real qBittorrent here had none on 2026-12-21.

Tracker health is in the pop-up only. qBittorrent gives it one torrent at a
time, so it is not asked for every row of the list.

## Prowlarr as a second check on private or public

qBittorrent says whether a torrent is private. Prowlarr knows each tracker
site it has an indexer for, and whether that site is private, semi-private or
public. When Prowlarr is connected, DragonCP reads its indexers and matches
each torrent's tracker site against them by domain (`tracker.example.org`
and `example.org` are the same site).

**Prowlarr can only lock a torrent. It never unlocks one.**

| qBittorrent says | Prowlarr lists its tracker as | Result |
| --- | --- | --- |
| Private | Private or semi-private | Private, kept. Shown as "Prowlarr agrees" |
| Private | Public, or not listed | Private, kept. qBittorrent's word is enough |
| Public, or not known | Private or semi-private | **Kept as private**, "by Prowlarr" |
| Public | Public, or not listed | Public. Can be a leftover |
| Not known | Public, or not listed | Not known, treated as private |

A torrent kept by Prowlarr is treated as private everywhere: it cannot be
ticked, the public torrents on the same files are kept with it, a season's
review keeps it, and right before any torrent is removed its tracker is
looked up in Prowlarr's list once more.

Prowlarr's list is read at most every 6 hours (30 minutes after a failed
read) and kept in the database, so a restart or a silent Prowlarr changes
nothing: what it said last still locks. An empty answer never clears it.
Only torrent indexers count, and when two indexers share a site the stricter
word wins.

On 2026-12-21, read-only against the real clients: all 192 torrents
qBittorrent calls private were on a tracker Prowlarr also lists as private,
and none of the 437 public ones was on a tracker Prowlarr lists. Prowlarr
locked nothing new; it confirms what qBittorrent says.

## Torrents on the same files, in the reviews

**Leftover downloads review.** A torrent that shares its files frees nothing
by itself. Under such a torrent the review now lists every other torrent on
the same files: its tracker, private or public, ratio, uploaded, whether it
seeds, and whether it is in this review, could be, or is kept and why.
**Review all N too** adds the ones that can go and reads the review again, so
the whole group is decided at once; **Review it too** on a row adds that one
alone. A review holds at most 100 downloads: only as many as still fit are
added, and the notice says so. The space is freed by the last of them, and
**Shared, stays** counts the files of a group once.

**Library review.** The single switch became one tick box per download. Each
download that holds a ticked season or film is a row with the same details,
and is **unticked** each time the pop-up opens. A kept download shows a lock
and the reason instead of a box. The box under the list ticks or unticks all
of them.

- **Frees now** and **Still seeding** follow the ticks.
- A torrent whose files another torrent also seeds only takes the files with
  it when every torrent on them is ticked. Ticked alone, its row says it is
  taken off its client and the files stay, and it adds nothing to the total.
- Torrents in folders of their own with **hard links** to the same season
  (what a cross-seed tool makes) follow the same rule: the space is freed
  when every one of them is ticked, and it is counted on one row only. If
  one of them is kept (a private torrent), the others can still go and free
  only what is theirs alone. In the run each is removed with its own file
  names; a name no download accounts for, such as another season's, still
  holds a torrent back.
- Only the ticked downloads are sent with the delete.

Private torrents stay locked in 2.4.4: there is no way to tick one.

## Usenet: cleaned up with its season

Usenet does not seed. Once Sonarr or Radarr has imported a job, its files are
the library's, and what can stay behind is a line in SABnzbd's history and
sometimes a folder of leftovers. No file on the disk ties that job to its
season, so the Library review asks Sonarr or Radarr for the history of each
ticked series or film (one read each, only when SABnzbd is connected) and
takes the download ids recorded for that season.

A job SABnzbd still lists is then offered in the review like any other
download, unticked:

| What is left of the job | Ticked, the run |
| --- | --- |
| Only its line in SABnzbd's history | Takes it off the history. No file is touched |
| A folder of leftovers no library file uses | Deletes the folder, then takes it off the history |
| Files the library still shares | Offered as before 2.4.4, by its files |
| Still being handled, changed in the last 24 hours, or not judged | Kept, with the reason |

It is removed only after the season is confirmed gone, like a torrent. A job
Sonarr or Radarr still has in its queue stays, and so does every job when
either of them did not answer.

**A failed job that left nothing behind** used to be "not judged" for ever.
It is now **Stuck or failed** on Leftover downloads and can be ticked:
removing it takes it off SABnzbd and frees nothing.

## API

All under `/api`, all need a signed-in admin. Details: `reference/api.md`.

| Call | Does |
| --- | --- |
| `GET /downloads/details?key=` | One download: live seeding, tracker health, the other torrents on its files |
| `GET /qbittorrent/torrents` | Every torrent, with private or public and who shares its files. `fresh=1` asks qBittorrent now |
| `GET /qbittorrent/torrents/{hash}` | One torrent: its tracker list and the torrents on the same files |
| `POST /qbittorrent/torrents/{hash}/stop`, `/start`, `/force-start`, `/reannounce` | The four changes that touch no file |
| `POST /qbittorrent/torrents/{hash}/delete` | Remove a public torrent. `with_files`, and the password |
| `GET /sabnzbd/live` | The queue and what is being unpacked |
| `GET /sabnzbd/history` | One page of history. `start`, `limit`, `search`, `failed=1` |
| `GET /sabnzbd/problems` | Orphaned jobs and warnings. `fresh=1` asks again now |
| `POST /sabnzbd/history/{id}/retry` | Try a failed job again |
| `POST /sabnzbd/history/{id}/forget` | Take a job off the history |
| `POST /sabnzbd/orphans/retry` | Put an orphaned job back in the queue |
| `POST /sabnzbd/orphans/delete` | Delete orphaned jobs. Needs the password |
| `POST /sabnzbd/warnings/clear` | Clear the warnings |

## Where the code is

| Part | File |
| --- | --- |
| The connector's calls | `services/connectors/adapters/sabnzbd.py` (`history_page`, `job`, `orphans`, and the writes through `_write`) |
| The page's reads and changes | `services/downloads/sabnzbd_page.py` |
| API | `routes/sabnzbd.py` |
| Screens | `frontend/src/components/integrations/sabnzbd-live-panel.tsx`, `sabnzbd-history-panel.tsx`, `sabnzbd-problems-panel.tsx`, `sabnzbd-bits.tsx`, `sabnzbd-vocab.ts` |
| Hooks and shapes | `frontend/src/hooks/useSabnzbd.ts`, `frontend/src/lib/sabnzbd-types.ts` |
| Tests | `tests/test_sabnzbd_page.py` |
| qBittorrent's changes | `services/connectors/adapters/qbittorrent.py` (`stop`, `start`, `force_start`, `reannounce`, `remove`, all through `_write`) |
| The Torrents tab's reads, rules and changes | `services/downloads/qbittorrent_page.py` |
| Its API | `routes/qbittorrent.py` |
| Its screens | `frontend/src/components/integrations/qbittorrent-torrents-panel.tsx`, `qbittorrent-torrent-sheet.tsx`, `qbittorrent-delete-dialog.tsx`, `qbittorrent-bits.tsx`, `qbittorrent-vocab.ts` |
| Its hooks and shapes | `frontend/src/hooks/useQbittorrent.ts`, `frontend/src/lib/qbittorrent-types.ts` |
| Its tests | `tests/test_qbittorrent_page.py` |
| Tracker sites, names and health (pure) | `services/downloads/trackers.py` |
| The Prowlarr lock, on each entry | `services/downloads/entries.py` (`privacy_by`, `_prowlarr_lock`) |
| Prowlarr's list, the details read, usenet jobs of a season | `services/downloads/service.py` (`tracker_names`, `details`, `_usenet_jobs`, `_forget_job`) |
| Which downloads a season came from | `services/remote_space/service.py` (`_add_job_ids`) |
| Prowlarr's list, stored | `models/downloads.py` (`storage_state` key `download_trackers`) |
| The details pop-up and the row line | `frontend/src/components/remote-space/download-details.tsx`, `leftover-downloads.tsx`, `vocab.ts` |
| The ticks in the reviews | `frontend/src/components/remote-space/review-pop.tsx`, `downloads-review.tsx` |
| Tests | `tests/test_download_trackers.py` |

## Not verified yet

The reads have been run against the real SABnzbd (5.1.3) on the test instance
(2026-12-21). It was idle with no orphaned jobs, so a moving queue, the
unpacking rows and the orphan list were checked against a stand-in SABnzbd
only. No change has been sent to the real one: a test instance only
rehearses.

Tracker names, the Prowlarr check, seeding states and tracker health were
read against the real qBittorrent (5.1.2) and Prowlarr the same day, counts
only. The row line, the details pop-up and both reviews were looked at on a
throwaway copy with made-up downloads, at phone and desktop width. Not seen
live: a torrent uploading at that moment (none was), a tracker that dropped a
torrent, and a SABnzbd job offered with its season (SABnzbd's history held
three jobs).

The Torrents tab's reads were run against the real qBittorrent the same day
(629 torrents, 192 private, 437 public, 259 on shared files; the answer is
about half a megabyte before compression) and checked for tracker addresses,
passkeys and magnet links: none is sent. The screen was looked at on a
throwaway copy with made-up torrents, at phone and desktop width. No stop,
start, force start, reannounce or delete has been sent to the real
qBittorrent: a test instance only rehearses. Whether a plain start leaves a
forced torrent forced is not documented by qBittorrent, so Start always
takes the force off first.

Cross-seeds on hard links, the last-moment Prowlarr check on every tracker,
keeping files when nothing says which are a torrent's own, and deleting more
than 50 orphaned SABnzbd jobs in batches are covered by the test suite and
were looked at on a throwaway copy with made-up data only. None of them has
met a real hard-linked cross-seed yet.
