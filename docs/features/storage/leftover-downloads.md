# Leftover downloads

What qBittorrent and SABnzbd still hold on the remote server, which of it no
library file uses any more, and the remove run an admin starts from it
(2.4.1, TASK-037). Page: **Library → Remote space → Leftover downloads**.

Deleting a season in 2.4.0 often freed nothing, because the torrent it came
from still held the same bytes. This is the other half: the download itself.

## What never happens

- **Nothing is removed automatically.** Every removal is one an admin ticked,
  reviewed and confirmed with their password. The scheduler only reads.
- **A private-tracker torrent is never removed.** It is listed, greyed, with
  no tick box. There is no seed-time rule and no ratio rule.
- **A torrent whose tracker type is not known is treated as private.** It
  cannot be ticked until qBittorrent has clearly said it is public.
- **Files a private torrent seeds are never deleted**, whichever torrent is
  removed. A public torrent on the same files (a cross-seed) cannot be ticked.
- **A torrent's files are never deleted while another torrent seeds them.**
- **A download the library still uses is not removed from this tab.** It goes
  with its season on the Library tab, and only when nothing else uses it.
- **The media server is never touched.**
- **The sync engine is not involved.** No transfer, queue or safety-check code
  changed for this.

## Connecting the clients

**Integrations → qBittorrent** (tabs **Torrents** and **Connection**) and
**Integrations → SABnzbd** (tabs **Downloads**, **Problems** and
**Connection**). Each Connection tab has a Test button.

| Client | Needs | Notes |
| --- | --- | --- |
| qBittorrent | Address, user name, password | A refused sign-in is not tried again for 6 hours, or until the details are saved again or Test is pressed. qBittorrent blocks an address after a few wrong passwords |
| SABnzbd | Address, API key | The full API key, not the NZB key |

Both are optional and independent. With neither connected the page explains
that and nothing is measured on a clock.

qBittorrent's **Torrents** tab and SABnzbd's **Downloads** tab each carry a
**Disk** bar with four figures (on the remote server, leftover or stuck, used
by the library, and private or busy), any problem the client reports, and a
link to the list.

Since 2.4.4 the clients' pages show more than these figures: qBittorrent's
has every torrent with its own buttons, SABnzbd's its live queue, history,
orphaned jobs and warnings. See `download-clients.md`.

## The measurement

The clients know what they downloaded. They do not know whether the library
still uses it, or how much removing it would free. The remote disk does: a
library file and a download file that are the same bytes are one file with two
names (hard links).

One command, over the shared SSH session Explore uses, lists every file under
the remote library folders and the clients' download folders with its size,
how many names it has and an id that is the same for every name of one file.

- **When.** Every 6 hours by the scheduler (job **Downloads check**), only
  while a client is connected. By hand with **Measure now**, at most once in
  10 minutes. Thirty seconds after a cleanup run that changed something.
- **Cost.** One command on the session that is already open, with no new
  login, at low CPU and disk priority (`nice`, `ionice`). Never a call per file, never
  a retry. A failed measurement is tried again an hour later, not sooner.
- **All or nothing.** A measurement that did not finish, or was taken while a
  connected client did not answer, is thrown away and the last good one stays.
  Half a list would make files look like nobody uses them.
- **Which folders.** The remote library folders from Settings, plus what each
  client reports: qBittorrent's default save path, its incomplete folder and
  every category and torrent save path; SABnzbd's complete and incomplete
  folders and every category folder.
- **Folders left out.** A client folder that is a library folder, holds one,
  or is nearer than three levels from the top of the disk (the whole account)
  is not measured as downloads. The page lists each with the reason.

Opening the page reads the clients, Sonarr and Radarr. It never starts an SSH
command. The list is kept for two minutes; **Refresh the list** asks again.

## The list

One row per torrent, per usenet job, and per folder in a download folder that
no client lists.

| State | Meaning | Can be ticked |
| --- | --- | --- |
| Leftover | Finished, more than a day old, no library file uses it | Yes |
| Stuck or failed | In error, its files are missing, failed in SABnzbd, not finished with nothing arriving for 7 days, or Sonarr or Radarr could not import it | Yes |
| Library uses it | At least one of its files is a library file under another name. The row names up to three seasons or films | No. Remove it with them on the Library tab |
| Private | A private-tracker torrent, or a public torrent whose files a private torrent also seeds | Never |
| Not checked yet | A torrent whose tracker type is not known yet | No |
| Busy | Still arriving, being unpacked, finished or changed in the last 24 hours, or Sonarr or Radarr is still downloading or importing it | No |
| Not judged | Something needed to judge it could not be read. The row says what | No |

When more than one applies, the first of these wins: not judged (files could
not be told apart), private, not checked, busy, library, stuck, leftover.

Each row shows the client, its size, **what removing it frees** (only the
files with no other name), its age, and for a torrent its tracker.

"Sonarr or Radarr did not answer" makes every client download **busy**: with
their queues unread, DragonCP cannot tell an import in progress from a
leftover.

A finished usenet job with nothing left on the remote server is not listed.
Sonarr or Radarr moved it into the library, so there is nothing to free. The
job stays in SABnzbd's history.

A torrent qBittorrent has lost the files of (`missingFiles`) is **stuck**,
with nothing to free. Removing it only takes it off qBittorrent.

### Torrents that seed the same files

Two torrents can seed one set of files: the same release added from two
trackers (a cross-seed), or a single episode that also sits inside a season
pack. qBittorrent would delete the files with whichever torrent is removed
first, and break the other.

- Every such torrent is shown with the files, and its row says how many
  others seed them.
- **If any of them is private, or its tracker type is not known, none of the
  others can be ticked.** They show as **Private** with "A private torrent
  seeds the same files, so they are kept."
- If all of them are public, each can be ticked. The space is counted on one
  row only, so the totals are not doubled. The review says when removing one
  frees nothing because another still seeds the files.
- In a run, a torrent is taken off qBittorrent **without** its files while
  another torrent still seeds them. Only the last one takes the files. This
  is asked of qBittorrent again right before each removal.

### Private or public

qBittorrent 5 says it on each torrent. Older versions say it on the torrent's
properties, and before that only through the tracker list. DragonCP asks at
most 150 torrents per 15-minute pass and remembers each answer
(`download_privacy`), because a torrent's tracker type does not change.

Anything short of a clear "public" keeps the torrent unticked. Right before a
torrent is removed, qBittorrent is asked about that one torrent again, whatever
the list said.

Since 2.4.4 Prowlarr is a second check: a torrent on a tracker Prowlarr lists
as private or semi-private is kept even when qBittorrent calls it public.
Prowlarr can only add a lock, never lift one. See `download-clients.md`.

### Old public leftovers

The first summary card offers **Pick the ones over 90 days old**. It ticks
every row that can be ticked and is 90 or more days old. It only ticks: the
review and the password still follow. Private torrents are never among them.

## Review and remove

**Review and remove** opens a pop-up (a bottom sheet on a phone). Opening it
reads every ticked download's files again on the remote server, in one
command.

- A run takes at most 100 downloads.
- A download whose files are gone, that the library uses now, or that changed
  in the last 24 hours is shown as **Left alone** and is not part of the run.
  This holds for torrents as much as for folders.
- A folder DragonCP would refuse to delete itself (see the guards below) is
  shown as **Left alone** with the reason, so a run never finds it out
  halfway.
- "Part of it has another name somewhere on the remote server and stays until
  that goes too" is a warning: the download is removed, that part is not
  freed.
- The signed-in admin's password is asked again, with the same lock-out as
  the Remote space delete.
- Pressing remove reads everything once more. The run is refused, with
  nothing removed, when a download is not as it was reviewed.

### The run

One cleanup run at a time, shared with the Library tab's delete. In the
background; closing the pop-up does not stop it.

For each download:

1. **Checking it again.** The same reads as the review. Skipped, and the rest
   carry on, if anything changed.
2. **Removing.** By kind, below.
3. **Confirming it is gone.** The files are looked for on the remote server,
   up to six times two seconds apart. A removal that was accepted but cannot
   be confirmed ends as **failed**, never as removed.

| Kind | How it is removed |
| --- | --- |
| Torrent | qBittorrent removes the torrent and its data. Asked first, again, whether it is private: only qBittorrent's answer of that moment counts, and without a clear "public" nothing is removed. Asked too whether another torrent seeds the same files; if one does, or one that sits loose in the same folder cannot be listed, the torrent goes and the files stay |
| Torrent with no files | Taken off qBittorrent. Nothing is deleted |
| Failed usenet job | The folder is checked against the guards below first; then SABnzbd removes the job and its files. Anything of the job's own that is left is deleted as below |
| Finished usenet job | SABnzbd has no call that deletes a finished job's files. The folder is deleted on the remote server, then the job is taken off SABnzbd's history |
| Folder no client lists | Deleted on the remote server |

### Deleting a folder on the remote server

This is the one place DragonCP deletes on the remote server without a service
doing it. It is one `rm` of one exact path, and every guard below must hold:

- the path is one the last measurement listed, whole: never built from parts,
  never a pattern. It is passed quoted, so `[` and `?` in a release name are
  plain characters; a name with `*` or a line break is refused;
- it is strictly inside a measured download folder, and is never a library
  folder, inside one, or above one;
- no connected client lists a download there or is working in it, asked just
  now; a client that does not answer counts as using it;
- the same command first checks that the path is still there, is not a link
  to somewhere else, and that nothing in it changed in the last 24 hours;
- `rm` stays on the one disk and never follows a link.

Removing a download folder cannot remove a library file. A library file that
shares its bytes is another name for them, and keeps them.

## With a season or film (the Library tab)

The Library tab's review lists the downloads that hold each ticked season or
film, each with its own tick box (2.4.4; one switch for all of them before).
Every box is **unticked** each time the pop-up opens. What each row shows, how
torrents on the same files count, and SABnzbd jobs found through Sonarr or
Radarr's history: `download-clients.md`.

The review finds, for every ticked season and film, the downloads that hold
the same files, and says for each whether it would be removed or kept:

| The download | Result |
| --- | --- |
| Public torrent, usenet job or unlisted folder, used by nothing outside this cleanup | Removed with it |
| Private torrent, or tracker type not known | Kept. The season is still deleted; its space stays held |
| Busy or not judged | Kept, with the reason |
| Also used by a season or film that is not in this cleanup | Kept: "Also used by …, which is not in this cleanup" |
| Public torrent with hard links to files another download also holds | Removed with it. The space is freed when every download holding those files has gone (2.4.4) |

With a download ticked, the run gains a fifth step after "Confirming it is gone":
**Removing its downloads**. It starts only once Sonarr or Radarr has deleted
the season and that is confirmed. A download two ticked seasons share is
removed after the second of them, or at the end of the run. If something
outside the cleanup still uses it by then, it is kept and says so.

If no client is connected, or the remote server has not been measured yet, no
download is offered and the review says why.

## On the dashboard: where the remote space went

Under the Storage strip, and in the Storage pop-up, one bar and a list split
the measured space:

| Part | Meaning |
| --- | --- |
| Library, the only copy | Seasons and films no download holds. Deleting one frees it at once |
| Library, still seeding | Library files a download still holds. Freed when both go |
| Leftover downloads | What the Leftover downloads tab can remove |
| Private torrents | Kept seeding. Never removed by DragonCP |
| Other downloads | Still arriving, recent, or extra files of downloads the library uses |
| Everything else | The remote server's used space that is in none of the measured folders |

Each file is counted once, by its size on disk. With no client answering, the
three download parts are shown as one, "Downloads not in the library". The
figures are the last measurement's, and the panel says how old that is. A
link opens Leftover downloads.

## In the storage reminder

When the remote disk is at or over its warning line, the Discord alert and
each reminder carry one more line: **Can be freed**, for example "38.2 GiB in
14 leftover downloads. Remote space → Leftover downloads." It is shown only
when the figure is under 24 hours old and at least 1 GiB.

## Client health alerts

The **Downloads check** job runs every 15 minutes and asks each connected
client how it is. Nothing is said until a condition has lasted 30 minutes.

| Message | When |
| --- | --- |
| Client is not answering (`downloads.client_down`) | A connected client has not answered for 30 minutes |
| Client has a problem (`downloads.client_problem`) | SABnzbd is paused with jobs waiting (it pauses itself when the disk is nearly full; its last warning is quoted). qBittorrent reports torrents in the `error` state, or says it is disconnected while it has torrents. Torrents with missing files are old clutter, not an alert: they are listed as stuck |
| Client is well again (`downloads.client_recovered`) | Either cleared. Never pings by default |

Each also opens an entry under Notifications → Alerts that closes by itself.
The messages follow **Send storage alerts** in the Storage pop-up: off there,
off here. Which channel they go to is set under Discord → Routing.

## Afterwards

- **Activity**: one line per download (`storage.download_remove`), under the
  admin who started the run. Skips and wrong passwords are recorded too.
- **Discord**: the same `REMOTE CLEANUP - FREED <size>` message as a Library
  delete (`storage.cleanup`). A Library run that also removed downloads adds
  a **Downloads removed** line.
- The disks are read again and the remote folders measured again, so the
  dashboard and any open storage alert are current.

## Test mode

On a test instance a run is a **rehearsal**: every check and every read is
made, nothing is removed, nothing is sent to Discord
(`storage.download_remove_rehearsal` in Activity). The two connectors also
refuse their one write in test mode, whatever asks.

## API

All under `/api`, all need a signed-in admin. Details: `reference/api.md`.

| Call | Does |
| --- | --- |
| `GET /downloads` | The list, counts, client state, when it was measured. `?refresh=1` asks the clients again |
| `GET /downloads/details?key=` | One download, with what is only asked for one at a time (2.4.4) |
| `POST /downloads/measure` | Measure the remote folders now |
| `POST /downloads/review` | Reads the ticked downloads again. Removes nothing |
| `POST /downloads/remove` | Starts a run. Needs the password |
| `GET /remote-space/jobs/latest`, `/jobs/{id}` | The run (`kind: "downloads"`) and its items |

Socket events: `downloads_changed` after each check, `remote_space_job` after
every step of a run.

## Where the code is

| Part | File |
| --- | --- |
| The two connectors | `services/connectors/adapters/qbittorrent.py`, `sabnzbd.py` |
| The measurement command and its reading | `services/downloads/measure.py` |
| What the clients say, in one shape | `services/downloads/clients.py` |
| The states (pure) | `services/downloads/entries.py` |
| The guarded folder delete | `services/downloads/remove.py` |
| Check, health, review, run, holders | `services/downloads/service.py` |
| Stored state | `models/downloads.py` (`storage_state` keys `remote_measure`, `downloads_summary`, `download_clients`, `download_trackers`; table `download_privacy`) |
| API | `routes/downloads.py` |
| Page | `frontend/src/components/remote-space/leftover-downloads.tsx`, `downloads-review.tsx` |
| Dashboard panel | `frontend/src/components/dashboard/remote-breakdown.tsx` |
| Tests | `tests/test_downloads.py`, `tests/test_remote_space.py` (`HolderTests`) |

## Not verified yet

The list has been read against the real qBittorrent (5.x) and SABnzbd on the
test instance (2026-12-12), which is where torrents seeding the same files,
missing-file torrents and emptied usenet jobs were found and handled. No real
removal has been made yet: a test instance only rehearses. The first one
should be a single small leftover on production, watched.

## Not built yet

- Deleting library titles Sonarr and Radarr do not manage.
- Removing a title from Sonarr or Radarr completely.
