# Queue

Last updated: 2026-12-24 (2.4.6: a restore holds its folder; a cut-short restore goes ahead of queued syncs)

Every sync DragonCP runs waits its turn here before rsync starts. The queue
makes two promises: no two transfers it starts write into the same folder — or
into a folder and one inside it — at the same time, and no more than three
transfers run at once. Anything that cannot start yet waits with its reason on record: a
colliding folder is busy, or every slot is taken. When a transfer ends, pauses
or is cancelled, the queue starts the next one by itself, the one waiting on
that folder first. The queue is the Queue stage of the
[sync engine](../sync-engine/README.md): the engine decides when a transfer is
handed over, and nothing — a webhook, a press of Sync, a restart or a resume —
goes around it. A restore is not a transfer and takes no slot, but it holds
its folder while it works and refuses when a transfer is writing there.

## Where it lives

| Concern | File |
|---|---|
| Folder locks, the slot cap, promotion, rebuilding state at start-up | `services/queue_manager.py` |
| Admission (`start_transfer`), re-queueing a restarted row (`requeue_transfer`), starting a promoted transfer (`start_queued_transfer`), pause and resume, the completion watcher | `services/transfer_coordinator.py` |
| Handing a sync's transfer to the queue, and what each wait says on the sync | `services/sync_engine/engine.py` (`_queue_step`, `before_transfer_start`, `on_transfer_waiting`) |
| A sync's queued transfer after a DragonCP restart | `services/sync_engine/recovery.py` |
| A restore, undo or keep holding its folder, or refusing | `services/backup_engine/engine.py` (`_hold`, `_release`), through `QueueManager.hold_folder` |
| Starting rsync; reattaching to live rsync after a restart | `services/transfer_service.py` |
| Notification statuses that mirror the queue | `services/sync_engine/engine.py`, `models/webhook.py` |
| `transfers` rows and the `queue_reason` column | `models/transfer.py`, `models/database.py` |
| Cancelling a waiting transfer before its row is deleted | `routes/transfers.py` (`_cancel_before_delete`) |
| Folder-collision and start-up reservation tests | `tests/test_sync_engine.py` (`QueueOverlapTests`) |

## How it works

### 1. Two guarantees, held in memory

`QueueManager` keeps two process-local maps:
- `active_destinations`: `{normalized_dest_path: transfer_id}` — the folder locks
- `running_transfers`: `{transfer_id: normalized_dest_path}` — the running slots

These maps are the live authority used during admission and promotion. They
live in one process, which is one of the reasons DragonCP runs a single Gunicorn
worker (`AGENTS.md`).

Two destinations **collide** when they are the same folder or one is inside the
other (`QueueManager._overlaps`, decided 2026-10-02). A whole-series copy writes
every season folder, so it collides with a copy of any one season; two different
seasons of one show do not, and may copy side by side. Paths are compared whole
folder by whole folder, so `Example Show` does not collide with
`Example Show Two`.

**How many at once (2.4.5).** Three copies over SSH, two on the fast transfer
server (`QueueManager.slot_limit`, decided 2026-12-22). One copy on the fast
route already fills the link: measured on 2026-12-15, one stream ran at about
34 MB/s, and three at once shared the same 34 MB/s at 10 to 18 MB/s each, so
the first file was ready two to three times later and the disk wrote three
files in turns. One SSH stream runs at about 9 MB/s, so three of those do
bring three times as much. Until 2.4.5 the limit was three whatever the route.

The route of a copy is only known once it starts, so the limit goes by what is
running:

- fast transfers switched off, or not set up
  (`RemoteDaemonService.switched_on`, read from settings alone): **three**;
- fast transfers switched on: **two**;
- fast transfers switched on, two copies running and every one of them over
  SSH (`transfers.transport` is `ssh` or `ssh_fallback`): **three**. The fast
  route is plainly not carrying anything, because the server is down or those
  folders are not ones it publishes. A copy that has a slot and no route
  written down yet counts as a fast one.

Nothing running is ever stopped to get under the limit: three copies that
started over SSH finish, and the next one waits for two to end. When a copy
gives up on the fast route and carries on over SSH, the queue looks again
(`TransferCoordinator._on_route_fallback`), so a waiting copy starts as soon as
the last fast one has gone. The same look follows a copy that *starts* over SSH
with fast transfers switched on (`_after_started`, called after every start
that worked: first start, resume, retry, start from the queue). Without it,
three syncs arriving together while the transfer server was down left the third
queued with a slot free: the first two took their slots before either had a
route written, both then started over SSH, and nobody asked again until one of
them finished.

A retry or a resume keeps its row, and the row still said how the try before
it travelled. `transport` is now cleared when the transfer is put back
(`_requeue_transfer`, `_resume_transfer`), and when a copy about to start is
parked for a viewer instead (`_hold_for_playback`), so until rsync starts it counts as a
copy with no route yet, which is a fast one. `/api/transfers/active` reports the limit in force
as `queue_status.max_concurrent`, which is what the Transfers page and the
dashboard show.

### 2. Admission

Every transfer the sync engine hands over arrives through
`TransferCoordinator.start_transfer()`, called from the engine's Queue stage
once the sync has passed its safety check. A restart arrives through
`TransferCoordinator.requeue_transfer()` instead, which reuses the existing row
and applies the same two checks.

```mermaid
flowchart TD
    A[Sync engine Queue stage, after the safety check] --> B[TransferCoordinator.start_transfer]
    B --> C{Same folder, or one inside or around it, already reserved?}
    C -->|Yes| D[Create queued transfer]
    D --> E[queue_reason = path, no reservation taken]
    E --> F[Return QUEUED_PATH]
    C -->|No| G{Free running slot available?}
    G -->|No| H[Create queued transfer]
    H --> I[queue_reason = slot]
    I --> J[Reserve destination in active_destinations]
    J --> K[Return QUEUED_SLOT]
    G -->|Yes| L[Register in running_transfers and active_destinations]
    L --> M[Create pending transfer]
    M --> N[Engine: sync copying, notifications syncing]
    N --> O[Start rsync]
    O --> P[Transfer becomes running]
```

**Folder check.** `QueueManager.check_duplicate_destination()` asks whether
another transfer holds a colliding destination. If one does:
- the transfer row is created with `status='queued'` and `queue_reason='path'`
- its `progress` names the transfer it waits for: `Queued: Waiting for "<title> - <season>" to complete (same destination path)`
- the call returns `QUEUED_PATH`, and the engine moves every notification on the sync to `QUEUED_PATH`
- no reservation is taken: a folder wait holds no lock of its own

**Slot check.** If the folder is free, `QueueManager.register_transfer()` decides
whether the transfer can run now. If all slots are full:
- the transfer row is created with `status='queued'` and `queue_reason='slot'`
- the destination is still reserved in `active_destinations`
- the call returns `QUEUED_SLOT`, and the notifications move to `QUEUED_SLOT`

That reservation is intentional: it stops a later transfer for a colliding
folder from being admitted ahead of the one already waiting.

**Immediate start.** If both checks pass:
- the transfer is registered in `active_destinations` and `running_transfers`
- the transfer row is created with `status='pending'`
- the coordinator tells the engine the copy is starting (`before_transfer_start`: the sync moves to copying and its notifications to `syncing`)
- `TransferService.start_rsync_process()` starts rsync and updates the row to `running`, and a completion watcher thread starts

The sync's Queue stage records which of the three happened, in words: all slots
busy, another transfer writing to the same folder, or started straight away.

### 3. Promotion

```mermaid
flowchart TD
    A[Running transfer finishes, fails, is cancelled or paused] --> B[QueueManager.unregister_transfer]
    B --> C[Free running_transfers entry]
    C --> D[Free active_destinations folder lock]
    D --> E[Try folder promotion first]
    E --> F{Queued transfer colliding with the freed folder and no longer blocked?}
    F -->|Yes| G[Re-register promoted transfer in memory]
    G --> H[Hand off to start_queued_transfer]
    H --> I[queued -> pending]
    I --> J[Notifications -> syncing, sync -> copying]
    J --> K[Start rsync]
    F -->|No| L[Scan general queued transfers]
    L --> M{Folder still free and slot available?}
    M -->|Yes| N[Reserve queue state in memory]
    N --> H
    M -->|No, folder conflict| O[Re-file slot wait as folder wait, tell the engine]
    O --> P[Keep queued until a colliding folder frees]
    M -->|No, no slot| Q[Stay queued]
```

Promotion happens from `QueueManager.unregister_transfer()` after a running
transfer finishes, fails, is cancelled, or is paused. The order is always:
1. transfers waiting on the freed folder first
2. the general queue second

**Folder promotion — `_promote_same_path_queued(dest_path)`:**
- looks for queued transfer rows whose destination collides with the freed folder — the same folder, a season inside it, or the whole series it belongs to — skipping any already re-registered as running
- prefers transfers that are explicitly or implicitly folder waits, then oldest first
- walks that list and takes the first one that is no longer blocked: a whole-series copy may still be blocked by another season, while one later in the list may not be
- re-registers the promoted transfer in `active_destinations` and `running_transfers`
- hands it off to `TransferCoordinator.start_queued_transfer()`

`start_queued_transfer()` then performs the visible state transitions —
`queued` → `pending`, series notifications `QUEUED_*` → `syncing`, then the
engine's `before_transfer_start` for every notification on the sync — only after
queue ownership has been confirmed.

This re-registration step is the fix for issue `#40`: a promoted transfer must
reclaim in-memory queue ownership before rsync starts, otherwise a later
transfer can incorrectly see the folder as free.

**General promotion — `_promote_next_queued_transfer()`:**
- scans queued transfer rows oldest-first
- determines queue type from `queue_reason` first, then falls back to `progress` parsing for legacy rows
- skips a transfer already re-registered as running by a promotion still in flight, so the same queued transfer is never started twice
- re-checks the folder before promotion

**A transfer waiting for playback is passed over (2.4.5).** Just before a
promoted transfer starts rsync, the sync engine is asked whether a file it
replaces is being watched (`TransferCoordinator._hold_for_playback`,
`SyncEngine.hold_at_launch`). If one is, the transfer gives its slot and its
folder back, stays `queued` with `queue_reason='playback'` and the sentence
"Waiting for playback to end before the copy starts. …" as its `progress`, and
the next waiting transfer is promoted in its place. Both promotion scans and
the reservations restored at start-up skip such a row
(`QueueManager.waits_for_playback`), so it never blocks a slot or a folder.
The engine asks Jellyfin again once a minute and, when nobody is watching or
Go now is pressed, calls `release_playback_hold`: the reason goes back to
`slot` and the queue promotes it at its turn. See the
[sync engine](../sync-engine/README.md#6-queue--wait-for-a-turn).

If a slot wait now collides with a running transfer:
- it is re-filed from `queue_reason='slot'` to `queue_reason='path'`
- its `progress` text is updated
- linked series and anime notifications move from `QUEUED_SLOT` to `QUEUED_PATH` by transfer id, the older writer
- the engine is told (`on_transfer_waiting`): the sync's Queue stage now says it waits for a folder, and every notification on the sync — movies included — moves to `QUEUED_PATH`
- it stays queued until a folder promotion picks it up

If a queued transfer is promotable, its queue state is reserved before it is
started through `start_queued_transfer()`. Only one transfer is promoted per
pass.

**Defensive start guard.** `start_queued_transfer()` verifies that the promoted
transfer is already represented in the queue manager's running state
(`ensure_running_transfer_registered()`) before it starts rsync. This prevents
an untracked promotion from bypassing the folder rules.

### 4. Pause, resume, restart, restore

A pause is not an outcome, so it is handled differently from the rest. The slot
and the folder belong to the copy until its rsync has really gone: the watcher
of that run (`_post_transfer_completion`, woken by the run ending) releases
them then, and deliberately leaves notification status and the Backup Engine's settle alone
because the transfer is expected to resume. `pause_transfer()` waits for that,
normally under a second, so a transfer can read `paused` for a moment while it
still holds its slot. Until 2.4.5 the slot was released the moment rsync was
*asked* to stop, and a queued transfer could be promoted into the folder a
stopping copy was still writing. A cancelled copy keeps its slot the same way;
only a cancel of something that is not copying frees it at once.

`TransferCoordinator.resume_transfer()` goes back through
`QueueManager.register_transfer()`, so a resume respects the concurrency cap and
cannot collide with a transfer that claimed a colliding folder while it was
paused. When no slot is free the transfer becomes `queued` again, as a slot
wait, and is promoted normally; when the folder is taken, the resume is refused
and the transfer stays paused. A resume pressed while the previous copy is
still stopping is refused with "The copy is still stopping. Resume again in a
moment; nothing is lost."

A restart is a new sync in the engine: the safety check runs, then
`requeue_transfer()` puts the same row through the folder check and the slot
check exactly as a new transfer would — `queued` with `path` or `slot`, or
started with a fresh watcher. Until 2.3.0 a restart started rsync directly,
outside both checks. See [../transfers/README.md](../transfers/README.md).

A restore is a [Backup Engine](../backup-engine/README.md) run, not a transfer
(2.4.6). It takes no transfer slot. It holds the folders it changes
(`QueueManager.hold_folder`), so a sync for them waits and starts by itself
afterwards, and it never waits itself: when a transfer is writing to one of
them it refuses with a message naming it, and changes nothing. Undo, an
Explore repair and a file-manager delete hold their folders the same way.

One hold goes ahead of the queue (2.4.6): putting back a restore or an Undo
that a restart cut short part-way. A sync that is only **queued** for that
folder has written nothing, so its reservation is dropped
(`hold_folder(..., before_queued=True)`, `_drop_waiting_reservations`), the
files are put back, and the sync starts by itself when the hold is released,
like any sync behind a hold. A copy that is already running, or another hold,
is never jumped: then the put-back waits and is tried again at the next pickup.
No ordinary restore, undo or delete uses this.

### 5. Start-up and restart recovery

```mermaid
flowchart TD
    A[App start: coordinator construction] --> B[force_unregister_stale_transfers, promote=False]
    B --> C[Clear in-memory maps]
    C --> D[Restore running transfers from DB, collisions allowed]
    D --> E[Restore queued reservations from DB, oldest first, one per set of colliding folders]
    E --> G[resume_active_transfers]
    G --> H[Reattach to live rsync PIDs, mark dead ones failed: Result unknown]
    H --> I[Connector layer configured: start_background]
    I --> K[Sync engine recovery]
    K --> L[Pending transfers go back to the queue, maps rebuilt again, still promote=False]
    L --> J[Start post-completion watchers]
    J --> M[promote_waiting: start queued work into free slots]
```

Queue state is process-local, so start-up rebuilds it from the database — and
the rebuild starts nothing, leaving promotion until the sync engine has looked
at what the restart interrupted:
1. `QueueManager.force_unregister_stale_transfers(promote=False)`, during coordinator construction, clears both maps and re-registers every row still marked `running` as it is — even where one's folder is inside another's, because both are writing either way and refusing one would only hide it from the queue (`check_overlap=False`)
2. the same method then gives queued rows their reservations back, oldest first, with one owner per set of colliding folders: a row whose folder is the same as, inside or around one already reserved — by a running transfer or an older queued one — gets none, and waits as a folder wait (`_restore_queued_reservations_internal`). Folder waits are included, though they held no reservation before the restart. With `promote=False` it stops there
3. `TransferService.resume_active_transfers()` reattaches to rsync processes that are still alive and marks the rest `failed` with "Result unknown: …" (`UNKNOWN_RESULT_MESSAGE`)
4. once the connector layer is configured, `TransferCoordinator.start_background()` runs the sync engine's recovery first:
5. recovery leaves a sync whose transfer is still `queued` to carry on; a transfer left `pending` — promoted, and about to start when DragonCP stopped — is put back as a slot wait, whether its sync was still queued or already marked as copying, and `force_unregister_stale_transfers(promote=False)` runs again so the maps include it
6. then a completion watcher starts for each transfer step 3 found running, so queue release, notification updates, Discord announcements and backup sorting still happen
7. `QueueManager.promote_waiting()` then starts every queued transfer that has a free slot and a free folder — the same loop the rebuild used to run at step 2 (`_promote_while_room`)

This recovery closes the gap where a restarted app could have running rsync
processes but no in-memory folder reservations.

**Why promotion waits for recovery** (since 2026-10-05). Promotion hands each
transfer to `start_queued_transfer()` on a thread of its own, which marks the
row `pending` and tells the engine the copy is starting before rsync runs.
When the rebuild at step 2 promoted, those threads raced the engine's recovery:
a copy could still be `pending` when recovery looked, and recovery — which then
treated a copying sync with a `pending` transfer as one the restart had cut off
— marked it interrupted and opened a false "Some syncs might have been skipped"
alert. Now the rebuild starts nothing, `promote_waiting()` runs once recovery
is over, and recovery puts a `pending` transfer back in the queue whatever
state its sync was in. The completion watchers start after recovery as well: a
watcher whose transfer step 3 marked failed calls `unregister_transfer()`,
which promotes queued work, so starting them first would have promoted before
recovery had looked.
`tests/test_sync_engine.py` pins both halves:
`QueueOverlapTests::test_after_a_restart_a_series_and_its_season_do_not_block_each_other`
checks that the rebuild starts nothing and `promote_waiting()` starts the
oldest, and
`RecoveryTests::test_a_copy_starting_again_after_a_restart_is_not_called_interrupted`
that a `pending` copy goes back to the queue without an alert.

### 6. How notifications follow the queue

The engine writes these across every notification on the sync, movies included:
1. a batch waits in `pending` — held for a person, or in the ready check
2. a passing safety check moves it to `READY_FOR_TRANSFER`
3. admission returns `running`, `QUEUED_SLOT` or `QUEUED_PATH`, and the notifications follow
4. on promotion, they move to `syncing`
5. when the transfer ends, the sync's Finish stage marks them `completed`, `failed` or `cancelled`

The full table is in [../webhooks/README.md](../webhooks/README.md).

## Behaviour worth knowing

- **A folder wait holds no lock, so it can be overtaken.** A transfer queued for
  a folder conflict takes no reservation. A sync of another season of the same
  show can therefore start while a whole-series copy waits, and the whole-series
  copy starts only at a moment when no season of that show is copying.
- **After a restart, colliding queued transfers start one at a time.** Start-up
  gives the oldest of a set of colliding queued transfers the reservation and
  the others none, so a queued whole-series copy and a queued copy of one of its
  seasons cannot both hold one: the older starts, and the other waits behind it
  as a folder wait. Fixed 2026-10-05 — before, each got a reservation, each
  then found the other's in its way at promotion, and neither started until one
  was cancelled. Pinned by `tests/test_sync_engine.py`
  (`QueueOverlapTests::test_after_a_restart_a_series_and_its_season_do_not_block_each_other`).
- **Movie notifications name the right kind of wait.** When a slot wait is
  re-filed as a folder wait, the engine moves every notification on the sync to
  `QUEUED_PATH`, movies included. Fixed 2026-10-05; before, movie notifications
  kept `QUEUED_SLOT`.
- **Deleting a waiting transfer cancels it first.** A queued or paused transfer
  is cancelled before its row is deleted, so its reservation is freed, the queue
  promotes whatever was waiting on that folder, and its sync closes as
  cancelled. Fixed 2026-10-05 — before, the reservation stayed until a restart,
  and the sync stayed "In the queue", collecting later webhooks for that folder
  that never started. Details in [../transfers/README.md](../transfers/README.md).
- **Manual-sync-required is still `pending` plus a flag** (`requires_manual_sync`)
  rather than one explicit status.
- **Completion follows the sync, not the transfer id.** Every notification on a
  sync is closed by its Finish stage. The older transfer-id-based completion
  marking now runs only for transfers from before the engine, and still has the
  gaps described in [../webhooks/README.md](../webhooks/README.md).

## Data

`transfers` rows carry the queue's state:

| Column | Meaning |
|---|---|
| `status` | `pending` (admitted, about to start), `queued` (not allowed to start yet), `running` (rsync active), `paused` (stopped on purpose, partial files kept, expected to resume), `completed`, `failed`, `cancelled` |
| `queue_reason` | For `queued` rows: `path` (a colliding folder is being written), `slot` (the concurrency cap) or `playback` (2.4.5: a file it replaces is being watched). Stored at admission and rewritten when a slot wait is re-filed as a folder wait; added automatically to older databases at start-up |
| `progress` | The wait in words, e.g. `Waiting in queue...` or the `Queued: Waiting for …` line above |
| `sync_run_id` | The sync whose Queue stage handed the transfer over |

Promotion uses `queue_reason` as the primary classifier. Parsing the `progress`
text remains only as a fallback for rows from before the column existed —
without a persisted reason, queue logic has to infer intent from human-readable
text, which is fragile and can misclassify queued work.

Notification rows (`sonarr_webhook`, `radarr_webhook`) mirror the queue in their
`status`: `READY_FOR_TRANSFER`, `QUEUED_SLOT`, `QUEUED_PATH`, `syncing`.

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/transfers/active` | Running, pending, queued and paused transfers, plus the queue status |
| GET | `/api/transfers/queue/status` | The queue status only |

Queue status fields: `max_concurrent`, `running_count`, `queued_count`,
`available_slots`, `running_transfer_ids`, `queued_transfer_ids`,
`active_destinations`. `active_destinations` returns the transfer ids that own
reserved destinations, not the normalized paths themselves.

Socket events: `transfer_queued` (`transfer_coordinator.py`, on admission into
the queue) and `transfer_promoted` (`queue_manager.py`). What a sync's Queue
stage says while it waits is served by the
[sync engine](../sync-engine/README.md)'s endpoints.

## Related

- [../sync-engine/README.md](../sync-engine/README.md) — the pipeline whose Queue stage this is
- [../transfers/README.md](../transfers/README.md) — what happens once a transfer starts, restart and delete
- [../webhooks/README.md](../webhooks/README.md) — notification statuses
- [../../archive/auto-sync-flow-v3.md](../../archive/auto-sync-flow-v3.md) — the old scheduler and the queue fixes it records
- [../../reference/database-schema.md](../../reference/database-schema.md) — the `transfers` table
