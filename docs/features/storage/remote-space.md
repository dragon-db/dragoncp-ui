# Remote space

The page that shows what is taking room on the remote server and lets an admin
delete it from there (2.4.0). Sidebar: **Library → Remote space**. The
dashboard's storage strip links to it as **Free up remote space**.

The page has two tabs since 2.4.1. **Library** is this document: seasons and
films, deleted through Sonarr and Radarr. **Leftover downloads** is what
qBittorrent and SABnzbd still hold:
[`leftover-downloads.md`](leftover-downloads.md). Between them they are the
only places DragonCP removes anything from the remote server.

## What never happens

- **Nothing is deleted automatically.** Every delete is one an admin ticked,
  reviewed and confirmed with their password.
- **The media server's copy is never touched.** Only the remote copy goes.
- **DragonCP never removes a library file itself.** It asks Sonarr or Radarr
  to, so their own records stay right. There is no `rm` of a library file.
- **A download is removed only when asked.** A file a torrent still holds
  keeps its space until the torrent goes; the page says how much that is.
  Since 2.4.1 the review can remove that download in the same run, with a
  switch that is off until an admin turns it on. Private-tracker torrents are
  never removed.
- Only titles Sonarr or Radarr manage are listed. Anything else on the remote
  disk is out of reach from here.

## The list

One row per **season** (TV and anime) and per **film**, for everything Sonarr
or Radarr says has files. The poster is the one Sonarr or Radarr shows; the
service name on each row opens that title in Sonarr or Radarr.

Building the list asks Sonarr and Radarr only. Nothing goes over SSH. The
server keeps the answer for two minutes; **Refresh the list** asks again.

Each row carries what DragonCP suggests:

| State | Meaning |
| --- | --- |
| Clear to delete | On the media server, the season is over, nothing is running |
| Still airing | More episodes are expected, or there is no sign the season is over |
| Not on the media server | Some or all of it has no copy on the media server |
| Busy | A sync, download or import for it is running or waiting |

When more than one applies, the row shows the first of: busy, not on the media
server, still airing, clear.

A season counts as over when any of these holds: Sonarr marks its last episode
as a finale, the series has ended, a later season has aired, or the last
episode aired 30 or more days ago. Specials always count as over. Sonarr gives
no air dates for an unmonitored season on its list, so such a row says
"May still be airing. The review checks each episode." and the review settles
it from the episodes.

The states are **advice**. "Still airing" and "Not on the media server" can
still be deleted, after typing the title in the review. "Busy" cannot.

A season with episodes on the media server still named `TBA` says so on its
row ("3 still named TBA"). That count comes from the file records
(`media_file.placeholder`), so the list reads no disk for it. Whether Sonarr
has the real titles is asked in the review.

## Still seeding

A file a torrent still holds has more than one hard link on the remote disk.
Deleting the episode then frees nothing until the torrent is removed.

- **Read the remote server** (the third summary card) makes one walk of the
  remote library folders over the shared SSH session and stores, per season,
  how much is still held. The server refuses a second read within a minute.
- Until that has been done once, "Frees now" counts every file.
- The review reads the exact files that were ticked, whether or not the walk
  was ever run, so its figures are the precise ones.

## When deletes are off

| Banner | Why |
| --- | --- |
| Recycle bin is on | Sonarr or Radarr would move the files to a bin on the same disk. Nothing would be freed. Empty the Recycling Bin box under Settings → Media Management in that service |
| Settings could not be read | DragonCP could not ask whether the bin is on, so it cannot say a delete would free anything |
| The service did not answer | Nothing it manages is listed |

Each banner is per service: Radarr's bin being on does not stop Sonarr's rows.

## Review

**Review and delete** on the selection bar opens a pop-up. Opening it reads
every ticked title again from Sonarr or Radarr and compares it with the media
server file by file. The figures in the pop-up are that answer, not the list's.

- A run takes at most 60 seasons and films.
- A season is "on the media server" only when every file Sonarr lists for it
  belongs to an episode whose copy is here. The files are read before the
  episodes, so a file Sonarr imports in between is seen as unmatched rather
  than missed. A file no episode names gives "could not be matched to an
  episode on the media server" and the season is not clear.
- A file Sonarr or Radarr lists without an id cannot be deleted by id, so the
  item is left alone and says so.
- A read of the remote server that ends early does not count as a read.
- An item that turned busy, or is already gone, is shown as **Left alone** and
  is not part of the run.
- Each item that is not clear needs its title typed (case does not matter).
- A season with an episode still named `TBA` gets a title check, described
  below.
- The signed-in admin's password is asked again. A wrong one is counted by the
  same lock-out as the login page and does not end the session; a correct one
  clears the count.

### A delete is for what was reviewed

Pressing delete reads every item once more before anything starts. The run is
refused, with nothing deleted, when an item:

- was never reviewed,
- has files on the remote server that the review did not list, or
- has a warning the review did not show.

The pop-up then runs the review again and clears the typed titles, so a title
is always typed against the warnings on screen. A title typed for "Still
airing" does not confirm "Not on the media server" if that turns up later.

## Titles before a delete

An episode Sonarr imported before its title was known is named `TBA` on both
servers until someone renames it. The review looks at the names it already has
in hand, the ones Sonarr lists and the ones on the media server. When none of
them says `TBA`, which is nearly always, nothing more is asked.

When one does, the review builds the same plan as **Episode titles** in Browse media
for that one season (see [Renames](../renames/README.md)) and shows one of:

| The review says | Meaning | Delete |
| --- | --- | --- |
| **Titles waiting**, with each old name and new name | Sonarr has the real title now | Held, like the other advice: rename first, or type the title to delete anyway |
| "Still named TBA and Sonarr has no title yet" | Nothing to rename today | Not held. Browse media can rename the copy here later, after the delete too |
| "Sonarr could not be asked for the real titles" | The check itself failed | Held: type the title to delete anyway |

**Apply N titles first** renames the files on the media server, their subtitles and
info files, and asks Sonarr to rename its own copies. It is the rename Browse
media runs, for exactly the names shown, so it is recorded under Webhooks →
Renames with Undo, and in Activity. DragonCP waits up to 20 seconds for Sonarr
to finish, then runs the review again. Nothing is renamed without that click.

Only titles that come from Sonarr count here. A title only TMDB has is left to
Browse media: it does not depend on the remote copy. Films have no episode
titles, so they get no title check.

The run checks titles again right before each delete, like every other check.

## The run

One run at a time, in the background. Closing the pop-up does not stop it; a
banner on the page reopens the progress.

For each item, in order:

1. **Checking both disks again.** The same checks as the review. The item is
   skipped, and the rest carry on, if it turned busy, is gone, has a file that
   was not there when the run started, has a warning it did not have then, or
   could not be deleted when the run started. A run with many items reaches
   the last one well after the review, so this check, made right before each
   delete, is the one the delete rests on.
2. **Unmonitoring.** A season: that season is switched off in Sonarr and the
   series itself stays monitored. A film: unmonitored in Radarr. This comes
   first so nothing is downloaded again.
3. **Deleting.** Sonarr or Radarr deletes the files.
4. **Confirming it is gone.** The service is asked again and the files are
   looked for on the remote disk, up to three times.
5. **Removing its downloads** (2.4.1). Only when the review's **Also remove
   the downloads that hold it** switch was on, and only after step 4
   confirmed the delete. See
   [With a season or film](leftover-downloads.md#with-a-season-or-film-the-library-tab).

An item ends as deleted, skipped or failed, each with a sentence saying what
happened. If the unmonitor fails, nothing is deleted. If the delete fails, the
item stays unmonitored and its files stay; the message says so.

"Deleted" needs proof from at least one side:

| The service answers | The remote disk can be read | Result |
| --- | --- | --- |
| Yes, files gone | Yes, files gone | Deleted |
| Yes, files gone | No | Deleted, "Confirmed by Sonarr only: the remote server could not be read." |
| No | Yes, files gone | Deleted, "Confirmed on the remote server only: Sonarr did not answer." |
| No | No | **Failed**: the delete was accepted but is not confirmed. Check it by hand |
| Either still shows a file | | Failed, with how many are left |

A restart during a run closes it as "cut short". Nothing is resumed.

## Afterwards

- **Activity**: one line per item, under the admin who started the run
  (`storage.remote_delete`). Skips and wrong passwords are recorded too.
- **Media index → file history**: each matching file on the media server gets
  "Deleted from the remote server. This copy is untouched." The file's own
  state does not change.
- **Discord**: `REMOTE CLEANUP - FREED <size>` (`storage.cleanup`), routed on
  the Discord page like every other event. It does not ping unless told to.
- When the remote server could not be read during a delete, what that item
  freed is not known. The run then says `FREED AT LEAST <size>`, or
  `DELETED <count>` when no size was read at all, never "freed 0".
- The run keeps how full the remote server was right afterwards, so the
  finished run shows it when opened again later.
- The disks are read again, so the dashboard and any open storage alert are
  current.

## Test mode

On a test instance a run is a **rehearsal**. It makes every check and records
what it would do (`storage.remote_delete_rehearsal` in Activity), and it
changes nothing: no unmonitor, no delete, no Discord message. The page and the
pop-up both say so. **Apply titles first** is a rehearsal too: it reports what it
would rename and the season stays "Titles waiting".

## How Sonarr and Radarr are written to

Their adapters were read-only. They still refuse every write except a short
list checked by exact path:

| Service | Allowed |
| --- | --- |
| Sonarr | `PUT /series/{id}`, `PUT /episode/monitor`, `DELETE /episodefile/bulk` |
| Radarr | `PUT /movie/{id}`, `DELETE /moviefile/{id}` |

A write is never retried, and is refused in test mode whatever the caller
asks.

## API

All under `/api`, all need a signed-in admin. Details: `reference/api.md`.

| Call | Does |
| --- | --- |
| `GET /remote-space` | The list, counts, banners. `?refresh=1` asks the services again |
| `POST /remote-space/seeding` | One read of the remote server for what is still seeding |
| `POST /remote-space/review` | Checks the ticked items again. Deletes nothing |
| `POST /remote-space/rename` | Gives one season's `TBA` episodes the titles Sonarr has. Deletes nothing |
| `POST /remote-space/delete` | Starts a run. Needs the password. `downloads` names the downloads to remove with each item |
| `GET /remote-space/jobs/latest`, `/jobs/{id}` | A run and its items |

Socket event: `remote_space_job` carries the run after every step.

## Where the code is

| Part | File |
| --- | --- |
| The advice (pure) | `services/remote_space/checks.py` |
| Hard-link reading | `services/remote_space/links.py` |
| List, review, run | `services/remote_space/service.py` |
| Runs and the seeding figures | `models/remote_space.py` (`remote_cleanup_job`, `storage_state` key `remote_links`) |
| API | `routes/remote_space.py` |
| The narrow writes | `services/connectors/adapters/_arr.py`, `sonarr.py`, `radarr.py` |
| Page | `frontend/src/components/pages/remote-space.tsx`, `components/remote-space/` |
| Tests | `tests/test_remote_space.py` |

## Not built yet

- Deleting library titles Sonarr and Radarr do not manage.
- Removing a title from Sonarr or Radarr completely.
- A file manager for the media server (2.4.3).
