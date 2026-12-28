# What DragonCP is for

Last updated: 2026-12-28

Read this before you plan or change anything. It says what the app does for
the people who run it, what the two servers are, and which rules must hold
whatever the code around them looks like. The operator confirmed the facts here
on 2026-12-27.

If code and this page disagree, do not quietly follow either one. Say so and
ask the operator: parts of the code are older than the rules.

## In one paragraph

New films and episodes are downloaded on a rented remote server. DragonCP
copies them to the media server at home, where Jellyfin plays them, and keeps a
record of what it brought, replaced or changed. It should work with nobody
watching, and when something does need a person it says what and offers a way to
fix it.

## The two servers

| | Remote server | Media server |
|---|---|---|
| What it is | Where media arrives | Where media is kept |
| Runs | Sonarr, Radarr, Prowlarr, qBittorrent, SABnzbd | DragonCP, Jellyfin, Seerr |
| Its library is | Working space. Old files are deleted to make room | The permanent collection |
| A missing file means | Usually nothing: it was cleared to free space | Something to look into |

**They are not mirrors, and are never meant to match.** The media server
normally holds far more than the remote server. A season can be complete here
and have one new episode there.

## The life of a file

1. Sonarr or Radarr finds a release and a download client fetches it, all on
   the remote server.
2. Sonarr or Radarr imports it into its library there and sends DragonCP a
   webhook.
3. DragonCP waits until the season has nothing more on the way (30 minutes at
   most; films do not wait), checks what the copy would change, and copies the
   new files here ([sync engine](../areas/sync-engine.md)). Automatic sync is
   switched on for all three libraries, so nobody has to approve it unless the
   check stops it. In code the switches (`AUTO_SYNC_*`) are off by default.
4. If the new file is another version of one already here, the old one moves to
   Backups, after the new one has arrived
   ([Backup Engine](../areas/backup-engine.md)).
5. Jellyfin is asked to scan, and people watch it.
6. If Sonarr renames the file on the remote server, the copy here is renamed to
   match ([renames](../areas/renames.md)). Film renames are not copied
   yet (DCP-78).
7. Later an admin may delete the remote copy to make room
   ([storage](../areas/storage.md)). The copy here stays.

Media only ever travels one way, from the remote server to the media server.

## Rules that must hold

1. **A file missing on the remote server never removes one here.** A sync adds
   files and replaces old versions. It never deletes to match
   ([sync engine](../areas/sync-engine.md)).
2. **A partial season is normal.** One episode arriving is synced on its own;
   the rest of the season is left alone.
3. **New file first, old file after.** A copy that fails never costs the library
   a file. An old version leaves only when its replacement is proven to be on
   disk. Two cases work differently and keep the promise: a new file with the
   same name swaps places with the old one as it lands, and a file standing where
   a folder must be made is set aside first and put back if the copy fails.
4. **Nothing on the remote server is deleted without an admin choosing it,**
   and a private-tracker torrent is never removed
   ([downloads](../areas/downloads.md)).
5. **Go easy on the remote server.** It is rented and can block us. Reuse the
   open session, space out retries, and do not scan it in loops.
6. **Being only on the media server is never a reason to remove a file,** even
   for a title Sonarr and Radarr have never heard of. An admin can still edit,
   move, rename or delete files by hand from Explore, also for good, without a
   copy in Backups.

`rsync --delete` appears once in the code, in the safety check's dry run. It is
there to list the files that are only here. The real copy never has it.

## Who uses it

One to three trusted admins, on one installation. The people who watch
Jellyfin or ask for titles in Seerr never open DragonCP. There are no other
installations and no end users, so do not build for them.

Two copies run on this one machine: production, and a beta to try changes on. The
beta works on the **same** libraries, Backups and remote server. Only test mode keeps
it from changing them, and a few things stay real there: Discord, starting the fast
transfer server, and Seerr or Prowlarr when allowed ([testing](../areas/testing.md)).

Every admin has the same powers. There are no limited accounts for now.

**Treat every address of the app as one a stranger can call.** It has its own sign-in
([public address](../operations/public-address.md)). What works without signing in is
listed at the top of [the endpoint list](../generated/endpoints.md): the page itself,
signing in and its three helpers, the time rule, posters behind a signed link, and the
webhook receivers. Sonarr and Radarr reach those over the private network, and a setting
(`WEBHOOK_ALLOWED_IPS`) refuses everyone else. Seerr's receiver asks for a password
instead.

## Choices that look like mistakes

| What happens | Why it is right |
|---|---|
| Old versions in Backups are deleted automatically: the 2 newest are kept, others go once they are 7 days old (`BACKUP_RETENTION_KEEP`, `BACKUP_RETENTION_GRACE_HOURS`) | Storage is short. Pin a version to keep it |
| Backups are on the same disk as the libraries, with no other copy | There is no room for a second one. Backups undo mistakes; they do not survive the disk failing |
| An upgrade replaces a file an admin edited (tracks removed, say) | The newer version wins. A warning names the file and offers to redo the edit |
| An upgrade waits while someone watches the file, but goes ahead if Jellyfin does not answer three times | A silent Jellyfin must not hold up syncing for ever |

The last two are built and tested, but nobody has seen them happen in real use
yet.

## Words

| Word | Means |
|---|---|
| Media server | The machine at home that DragonCP and Jellyfin run on. "Local" in code |
| Remote server | The rented machine where downloads happen. Older code and docs also say "remote host" and "media host" for it; do not use "media host" in new work, it reads like the media server |
| Library | Movies, TV shows or anime. One Sonarr looks after both TV and anime. The three are written out by name in dozens of files (search `ANIME_DEST_PATH` and `'anime'`), so a fourth is a big change |
| Sync | One piece of work, from the request to the result. It may not need a copy |
| Run | A sync as the code stores it (`sync_run`), with its stages |
| Batch | An open run that still takes in new arrivals for its folder |
| Unit | The one library folder a run fills: a season, a film, or a whole show |
| Transfer | The copy itself (rsync) |
| Tray | A folder in Backups where a running copy puts the old files it replaces, until the Backup Engine settles them |
| Settle | The Backup Engine deciding, after a copy, what in the tray is kept |
| Capture | One kept version in Backups, in the code and the tables |
| Held | Waiting on purpose, for a person or because automatic sync is off |
| Upgrade | A new file for an episode or film already here. Sonarr and Radarr judged it better; DragonCP does not compare quality |
| Backups | Where old versions of library files are kept, with their history |
| Kept here | On the media server and not on the remote server. Normal |
| Names of a library in the data | TV is `tvshows` in settings, transfers, media files, track edits and Explore, but `shows` in Backups and in every `slot_key`. Seerr and TMDB say `tv`, old arrivals `series`. A film is `movies`, but `movie` in the webhook list and for Seerr. A query with the wrong word finds nothing and raises no error. Translate with `library_for_media_type` and `media_type_for_library` in `services/backups/identity.py`; they do not know `tv` or `movie` |

## Why it is built this way

| Choice | Reason |
|---|---|
| Syncs never mirror | The remote server is emptied to make room; the collection here is not |
| Everything that syncs goes through one engine | So each one gets the checks its kind needs, and leaves the same kind of record |
| Everything put into, taken from or removed from Backups goes through the Backup Engine | So a kept file cannot be lost by a side door. Deleting for good in Explore and deleting on the remote server are separate flows, each with its own review |
| One server process | Folder locks, background workers and live connections are held in memory. The records are in the database. See [runtime](../areas/runtime.md) |
| No support for other installations | There is one, and there will only be one |

## Next

[The map](../README.md) says which page to read for which part of the app.
