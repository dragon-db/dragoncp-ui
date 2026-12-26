# Test mode

Last updated: 2026-11-15

What `TEST_MODE` guarantees, path by path. This is the lookup you check before
trusting a test installation with a real media library — or before deciding
whether an incident on a test box could have touched real files.

For how to turn it on and what it is for day to day, see
[../getting-started/running.md](../getting-started/running.md). For the key
itself alongside every other setting, see
[configuration.md](configuration.md).

## The one-line answer

With test mode on, nothing in this application writes to, renames or deletes a
media file. Simulations are the single deliberate exception, and they are
confined to their own directory — see [Simulations](#simulations) below.

## How the flag is read

One function, `env_flags.test_mode_enabled()`, used by every gate. It accepts
`1`, `true`, `yes` and `on`, in any case, with surrounding whitespace ignored.
Anything else — including unset — is off.

The permissive reading is deliberate. Of the two ways to misread the flag, only
one loses data: treating a truthy value as *off* runs real copies and deletes
while the interface says otherwise, whereas treating it as *on* runs a dry run
when someone wanted a real copy.

`app.py` loads `dragoncp_env.env` early and pushes each key into the process
environment with `setdefault`, so a real environment variable wins over the
file, but a file value still reaches every reader.

> Until 2026-07-29 there were two readers that disagreed, and `TEST_MODE=true`
> produced an installation that announced test mode and copied for real. That
> defect and its history are recorded in
> [../operations/known-issues.md](../operations/known-issues.md).
> `tests/test_test_mode_and_compaction.py` fails the build if any module
> compares `TEST_MODE` against a literal again.

## Every path that can write to a media library

**Every sync goes through one launch.** Since the sync engine (2026-10-05) a
Sonarr or Radarr webhook, the auto-scanner, a press of Sync, a restart and an
Explore plan are all runs of the same pipeline, and every one
that copies reaches rsync through `TransferService.start_rsync_process` — by
way of `TransferCoordinator.start_transfer`, `start_queued_transfer`,
`requeue_transfer` (restarts) or `resume_transfer`. The sync engine itself, the
auto-scanner, the scheduler and the alerts write only database rows; they
create, move and delete no files and start no processes. The safety check's dry
run is `--dry-run` in every mode. `tests/test_test_mode_sync_paths.py` builds
the real coordinator with test mode on, starts each kind of sync through the
engine, and fails if any rsync it launches lacks `--dry-run` or any destination
folder appears — simulations excepted, below.

Re-audited 2026-11-15 for Edit tracks, 2026-10-23 for renames from Explore, 2026-10-06 before that; first audited 2026-07-31 by reading every `os.rename`, `os.remove`, `os.unlink`,
`shutil.rmtree`, `shutil.move`, `os.makedirs` and `subprocess` call under
`services/`, `routes/` and `config.py`. Nothing outside this table touches
media.

| What it does | Where | With test mode on |
|---|---|---|
| Transfer rsync — copies from the remote (no `--delete` since 2.4.2) | `services/transfer_service.py:599` | `--dry-run` appended; no bytes move |
| Destination directory creation | `services/transfer_service.py:497` | Printed, not created |
| Backup staging directory and its `.rsync-partial` | `services/transfer_service.py:555` | Printed, not created |
| Rename webhook — `os.rename` on a local media file, and on the subtitles and info files beside it | `services/rename_service.py` (`_execute_renames`) | Skipped; reported as `Renamed successfully (dry run)` with `dry_run` set |
| Explore **Episode titles** (Apply titles) — a TBA episode and its subtitles and info files renamed to the real title | `services/renames/service.py` (`_rename_one`) | Rehearsed (added 2026-10-23): the same plan and report, `dry_run: true`, nothing renamed, no title recorded, no Discord message |
| Explore **Episode titles** — asking Sonarr to rename its copies (`RenameFiles`) or fetch fresh titles (`RefreshSeries`) | `services/connectors/adapters/_arr.py` (`command`) | Not sent; answered `Test mode: Sonarr was not asked`. Sonarr's library is a real one even on a test instance |
| Rename **Undo** — putting the old names back | `services/renames/service.py` (`undo`) | Rehearsed: the same checks, the message says what would have been put back, nothing renamed |
| Backup Engine — keeping the old version of each file a sync or an Explore download replaced, once the copy has ended | `services/backup_engine/intake.py` (`settle_transfer`) | Rehearsed: the run ends `rehearsed`, the transfer's log says which old version would move (`🧪 Would move the old version to Backups: …`), and nothing is moved. The new file is not looked for, because the copy was itself a dry run |
| Backup Engine — Explore handing over its approved list, and setting aside a file that blocks a download | `services/backup_engine/intake.py` (`expect`) | The list is recorded on a waiting run; nothing is set aside |
| Backup Engine — keeping a file for Explore repair, Edit tracks or a file-manager delete | `services/backup_engine/intake.py` (`keeping`, `displace`, `replace_file`) | Rehearsed: answers ok with `rehearsed` set and nothing kept. The caller must not remove the file itself, and none does |
| Backup Engine — **Restore** and **Undo**: swapping a kept version with the file the library holds | `services/backup_engine/swap.py` (`restore`, `undo`) | Rehearsed: the whole plan is recorded on the run, the answer carries `rehearsed: true`, and no file moves in the library or in Backups |
| Backup Engine — deleting kept versions by hand, and clearing the unidentified files | `services/backup_engine/housekeeping.py` (`delete`) | Rehearsed: the run lists what would go, nothing is deleted. The Backups folder is shared with the live server |
| Backup Engine — **auto-delete**, after a keep, on the daily run, or by Run now | `services/backup_engine/housekeeping.py` (`auto_delete`) | Never runs. The preview still works |
| Backup Engine — pickup after a restart: filing what an ended copy left in its tray, closing waiting runs | `services/backup_engine/housekeeping.py` (`pickup`) | Never runs: the trays in a shared Backups folder belong to the other instance |
| Backup Engine — writing a version's manifest (`.dragoncp-version.json`), on a pin or when the index check fills in old versions | `services/backup_engine/housekeeping.py` (`set_pinned`), `services/backup_engine/index.py` (`check`) | Not written. A pin is saved in this instance's index only, and the screen says the live server does not see it |
| Backup Engine — the index check and "Rebuild index" | `services/backup_engine/index.py` (`check`), `housekeeping.py` (`rebuild_index`) | Run for real: they read the shared folder and write only this instance's index. They rename no folder and write no manifest |
| Backup Engine — removing leftovers from the Backups folder | `services/backup_engine/index.py` (`remove_leftovers`) | Rehearsed. The run lists what would be removed; nothing is |
| Explore transfer rsync | `services/transfer_service.py:838` | `--dry-run` inserted into the same command the real run uses |
| Explore **Repair** — moving stranded files back into place, deleting a redundant copy, replacing one | `services/explore/repair.py` (`apply_repair`) | Rehearsed since 2026-10-06: the same checks and the same report of what it would move, delete or replace, `dry_run: true` in the answer, and no file kept, moved, renamed or removed. Until then it ran for real in test mode — the one media-writing path the gate missed |
| Explore **Edit tracks** — `mkvpropedit` renaming tracks in place; `mkvmerge` rewriting a file without some subtitles, keeping the original in Backups and renaming the new file over it | `services/media_tools/track_edits.py` (`_edit_one`) | Rehearsed (added 2026-11-15): the same reads, checks and per-file report (*Would rename 3 tracks, …*), `dry_run: true`; no tool run, no copy kept, no folder held, no per-file record |
| Edit tracks **Undo** — `mkvpropedit` putting old names back; a kept original swapped back with the edited file, as a Backup Engine restore | `services/media_tools/track_edits.py` (`_undo_one`) | Rehearsed the same way. A rehearsed edit has nothing to undo |
| Master media table — the history line every sync, Explore run, rename, Edit tracks and Restore writes for a file it changed | `services/media_files/service.py` (`MediaFilesService`) | Not written (added 2026-11-29): no line, no "last synced" time. A dry run's rsync log names what it would have written, so it is not read. Index files, Check files and What's inside's cache only read the disks and run as normal |
| Edit tracks work folder — leftovers of a rewrite cut short, removed at start-up | `services/media_tools/track_edits.py` (`purge_work_dir`) | Skipped (since 2026-12-07): a rehearsal writes nothing into `BACKUP_PATH/.track-edits`, and a test instance may share `BACKUP_PATH` with the instance doing real edits, whose rewrite in progress would be deleted under it. Until then it ran in test mode too |
| Remote space **delete** — unmonitoring a season or film and having Sonarr or Radarr delete its files on the remote server | `services/remote_space/service.py` (`_run_item`), `services/connectors/adapters/_arr.py` (`write`) | Rehearsed: every check is made, nothing is unmonitored or deleted, no Discord message. The adapter also refuses the write itself |
| Leftover downloads **remove** — removing a torrent through qBittorrent, a job through SABnzbd, or deleting a download folder on the remote server over SSH (added in 2.4.1) | `services/downloads/service.py` (`_run_item`, `remove_holder`), `services/connectors/adapters/qbittorrent.py` (`remove`), `sabnzbd.py` (`forget`) | Rehearsed: every read and check is made, nothing is removed, no Discord message. Both adapters also refuse their one write, answering `Test mode: … was not changed`. The measurement and the health check only read, so they run as normal |
| Config file write | `config.py:124` | Printed; in-memory config still updates |
| React production build | `start.py:build_frontend` | Unchanged by test mode; writes production assets under `frontend/dist/` and may regenerate `frontend/src/routeTree.gen.ts`; neither location is a media path |

Two paths need no gate because they are never destructive:

| What it does | Where | Why it is safe in every mode |
|---|---|---|
| Media validation rsync, behind `POST /api/media/dry-run` | `services/transfer_service.py:299` | `--dry-run` is hardcoded into the command, not conditional |
| Explore dry run, behind `POST /api/explore/dry-run` | `services/transfer_service.py` (`run_explore_dry_run`) | `--dry-run` is inserted unconditionally; the plan is read without being consumed |
| Explore plan and dry-run file lists | `services/explore/executor.py` (`_work_dir`), `services/explore/service.py` (`_files_from`) | Writes only a list of filenames under `BACKUP_PATH/.explore-plans/`; never touches a media directory |
| Disk and tooling probes — `df -h`, `which rsync`, `rsync --version` | `routes/debug.py:134`, `:135`, `:288` | Read-only commands |
| Media tools — finding MKVToolNix, ffprobe and MediaInfo, and reading files with them (`mkvmerge -J`, `ffprobe`, `mediainfo --Output=JSON`) on the media server and the remote server | `services/media_tools/service.py` | Read only. `ffmpeg` is only asked for its version |
| Edit tracks preview — reading the picked files with `mkvmerge -J` | `services/media_tools/track_edits.py` (`preview`) | Read only in every mode |

Nothing deletes media on the remote server. Remote access is paramiko for
browsing (`ssh.py`), rsync pulling *from* the remote, and — since fast transfers
— controlling the transfer server on the media host (`services/remote_daemon/`):
install and uninstall are buttons a person presses, and after each dry run and
each finished transfer an instance stops the server if it runs on demand.
Since 2026-10-06 an instance with the fast route switched off never stops it.
Before that, a test instance beside production stopped the shared server after
every dry run, which would cut off production's copy if production used the
route. Test mode itself does not gate the transfer server.

## Simulations

Simulations are **exempt from the dry run by design** and stay exempt with test
mode on: they have to move real bytes for the speed, size and ETA figures to
mean anything.

They are safe regardless of the flag because of containment, not gating. Every
path a simulation writes to or deletes is passed through
`SimulationService._assert_inside_root()`
(`services/simulation_service.py:142`), which resolves the real path and refuses
outright if it falls outside `<app_dir>/.simulations`. It guards the run
directory, both ends of the copy, the deliberate mid-run source deletion used by
the failure scenario, and the cleanup that removes the whole tree
(`:259`, `:300`, `:301`, `:419`, `:462`).

So a simulation cannot reach a real media path even though it is not running
dry. This is why simulations are safe to run against production — see
[../features/simulation/README.md](../features/simulation/README.md).

## A test instance beside production

The development checkout on this machine reads the same library folders, the
same `BACKUP_PATH` and the same remote host as production; only `TEST_MODE`
differs. Test mode keeps the library safe, because every copy is a dry run,
and it keeps the Backups folder safe, because the Backup Engine only
rehearses there:

- **Nothing is kept.** A dry copy replaces nothing, and the engine's run after
  it says what it would move and moves nothing.
- **Restore and Undo are rehearsals**, so they are safe to try. The run shows
  the whole plan.
- **Deleting is a rehearsal too.** Deleting a version, clearing the
  unidentified files and running the auto-delete rule by hand remove nothing on
  the test instance. Auto-delete and the pickup after a restart never run
  there at all.

Every rehearsed run is listed with the state `rehearsed`.

## What test mode does not do

- **It does not gate the simulation endpoints.** `/api/simulation/status`,
  `/start`, `/stop` and `/cleanup` are registered unconditionally and protected
  by `@require_auth`. Nothing in `routes/simulation.py` or
  `services/simulation_service.py` reads `TEST_MODE`.
- **It does not bypass authentication.** Neither `auth.py` nor
  `webhook_auth.py` mentions it.
- **Restore IS a usable rehearsal.** A restore under test mode answers with
  its plan and records it on a run: which file would be swapped out and which
  would be put back, without touching anything. See
  [../features/backup-engine/README.md](../features/backup-engine/README.md#test-mode).
- **It does not stop the database being written.** Transfers, notifications and
  logs are recorded exactly as normal. Test mode protects files, not rows. An
  Explore run in test mode still creates its transfer row, its per-file records
  and its history entry — they will say the run completed, because it did; it
  simply moved no bytes.
- **It does not stop Discord notifications.** `services/notification_service.py`
  never reads the flag, so a completed test-mode transfer sends a real "transfer
  finished" embed to the configured webhook. Repeated rehearsals will post
  repeatedly. Turn the Discord webhook off in Settings while testing if that
  matters.

## Confirming it from a running instance

The runtime profile reports the flag as it was actually read, so an operator can
check rather than assume:

- the startup log line `Runtime profile initialized: ... test_mode=...`, and a
  `WARNING` line when it is on;
- `GET /api/runtime/status`, under `runtime_status.websocket.runtime`, readable
  from the in-app log viewer.

A transfer running dry also says so in its own log:
`🧪 TEST_MODE enabled - rsync will run in dry-run mode (no actual file transfers)`.

## Related

- [../getting-started/running.md](../getting-started/running.md) — turning it on, and what it is for
- [configuration.md](configuration.md) — the key alongside every other setting
- [../features/simulation/README.md](../features/simulation/README.md) — the deliberate exception
- [../features/backup-engine/README.md](../features/backup-engine/README.md) — what the Backup Engine does in test mode
- [../features/renames/README.md](../features/renames/README.md) — the rename path this gates
- [../operations/known-issues.md](../operations/known-issues.md) — the two defects behind this page
