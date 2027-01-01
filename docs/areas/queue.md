# Queue: what to know before changing it

## What it is for

It decides when a copy may start. Two copies never write into the same folder,
and only a few run at once. Whatever cannot start yet waits with its reason on
screen and starts by itself. One exception: a resume into a folder that is in use is
refused, and the transfer stays paused. It is the Queue stage of the
[sync engine](sync-engine.md): no copy starts without passing through it. Dry runs
do not.

## How it flows

1. The sync engine hands over a run that passed its safety check:
   `TransferCoordinator.start_transfer`, or `requeue_transfer` for a retry.
2. `QueueManager` checks the folder, then the slots. The copy starts, or its row
   becomes `queued` with a `queue_reason`: `path`, `slot` or `playback`.
3. When rsync has gone, the coordinator's watcher settles the old files, then
   calls `unregister_transfer`. That starts the next copy: one waiting for that
   folder first, then the oldest.
4. Just before a waiting copy starts, the sync engine asks Jellyfin once more
   (`hold_at_launch`).

Folder locks and running slots are in memory, in one process. The rows in
`transfers` let a restart rebuild them.

## Rules that must hold

1. Two folders collide when they are the same or one is inside the other. Two
   seasons of one show may copy together; a whole-series copy waits for any
   season of it. (`QueueOverlapTests`)
2. Every start goes through the folder check and the slot check: first start,
   retry, resume, and a start from the queue. (`EveryStartLooksAtTheQueueTests`)
3. A slot and a folder are given back when rsync has really gone, not when it was
   asked to stop. (`test_a_paused_copy_keeps_its_slot_until_rsync_has_gone`)
4. After a restart, nothing is started until the sync engine's recovery is done.
   (`test_a_copy_starting_again_after_a_restart_is_not_called_interrupted`)
5. A promoted transfer takes its folder and slot back in memory before rsync
   starts. Without that, a later copy sees the folder as free (GitHub #40).
   (no direct test named for it)
6. Nothing already running is stopped to get under a lower limit.
   (`test_switching_fast_transfers_on_stops_nothing_that_is_running`)
7. After a restart one waiting copy per set of overlapping folders gets the folder:
   the oldest, even if it was only waiting for a folder. When each of them got it, a
   series and one of its seasons blocked each other for ever (2026-10-05).
   (`test_after_a_restart_a_series_and_its_season_do_not_block_each_other`)
8. A copy the queue lets through but that cannot start closes its own sync before
   the folder is freed. No watcher runs for it, so the sync once stayed "Queued" for
   good. (`test_the_sync_is_told_before_its_folder_is_freed`)
9. While the remote server refuses our login there is no slot at all: each start
   would be one more refused login. A simulation waits too, though it never logs in.
   Connect starts what waits.
   (`test_a_queued_copy_does_not_start_until_someone_connects`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| Three copies at once over SSH (`MAX_CONCURRENT_TRANSFERS`), two on the fast route (`FAST_ROUTE_CONCURRENT_TRANSFERS`) (operator, 2026-12-22) | Measured: one fast copy fills the link at about 34 MB/s, and three only shared it. One SSH copy runs at about 9 MB/s, so three do add up | Three whatever the route |
| With the fast route on, a third may start if both running copies are on SSH | The fast route is plainly not carrying anything | |
| The queue lives in memory, rebuilt from the database at start | One server process runs this app, so there is nothing to share | More than one Gunicorn worker: each would have its own queue |
| Waiting for a slot reserves the folder. Waiting for a folder does not | A reservation keeps a later copy from jumping ahead for the same folder. After a restart rule 7 decides | |
| Waiting for a viewer holds neither (2.4.5) | A two-hour film must not block other copies | |
| Restore, Undo, Repair, track edits and file-manager jobs hold a folder but take no slot, and refuse when a copy is using it | They are not copies from the remote server, and a person is there to read the refusal | Queueing them |
| Finishing a restore that a restart cut short goes ahead of queued syncs (2.4.6) | Half-moved files must be put right first. A queued sync has written nothing | Letting any other job jump the queue |

## Traps

- **A paused copy gives its slot away.** The next one in the queue starts at once, so
  pausing every running copy one by one only starts others.
- A queued transfer can be deleted from the list. The engine notices at the next request
  for that folder, closes the old sync as cancelled and opens a new one
  (`_transfer_vanished` in `services/sync_engine/engine.py`).
- A folder wait can be overtaken: another season of the same show may start while
  a whole-series copy waits.
- A copy with no route written down yet counts as a fast one. Clear `transport`
  when you put a transfer back, or the limit is worked out from its last try.
- Look at the queue again after anything that can free a slot or raise the limit,
  a fall back to SSH included. Forgetting it left copies queued beside a free
  slot.
- Cancel a queued transfer before deleting its row, or its folder stays reserved
  until a restart.
- Never call `force_unregister_stale_transfers` on a running app. It rebuilds from
  the database, and `hold_folder` writes nothing there: a restore or an edit at work
  would lose its folder.
- Use one hold id per folder and give it back with the same id and folder. Never hold
  a folder inside one you hold: you block yourself.
- `queue_reason` says why a copy waits; the words in `progress` are read only for old
  rows. A new reason must be handled in `_is_path_queue_transfer`,
  `waits_for_playback`, `_promote_same_path_queued`, `_promote_next_queued_transfer`,
  `_restore_queued_reservations_internal` and the engine's `on_transfer_waiting`.
- A slot wait becomes a folder wait when another copy takes its folder first. Tell
  the engine through `on_transfer_waiting`, or the sync shows the wrong reason.
- `unit_key` and `overlaps` in `services/sync_engine/units.py` are copies of
  `_normalize_path` and `_overlaps`. Change both: "same batch" and "same lock" must
  agree.
- `queued_at` is when the copy joined the queue. Another reason to wait does not change
  it, a resume that has to wait sets it again
  (`test_a_queued_copy_waits_from_when_it_joined`).
- A `pending` row is between the queue and rsync, and the rebuild at start does not
  see it. Recovery puts it back and rebuilds once more.
- `QueueManager` cannot read a setting: it only has the callables `fast_route_on` and
  `logins_on_hold`, which the coordinator gives it. And saving a setting (`api_config` in `app.py`)
  runs nothing afterwards. If a setting can raise the limit, pass it in the same way
  and call `promote_waiting` when it is saved, or queued copies wait for the next
  one to end.
- The Transfers page reads a limit of 0 slots as "login refused". Another reason for
  0 needs its own words there.
- An arrival that reads "waiting" on the Webhooks page is usually not in this
  queue. That is the webhook's own status; see the sync engine's traps.

## Where to start

| To change | Read |
|---|---|
| Collisions, limits, who starts next | `services/queue_manager.py`: `_overlaps`, `slot_limit`, `unregister_transfer`, `promote_waiting` |
| Letting another feature keep a folder | `services/queue_manager.py`: `hold_folder` |
| Starting, retrying, pausing, resuming | `services/transfer_coordinator.py`: `start_transfer`, `requeue_transfer`, `start_queued_transfer`, `resume_transfer` |
| Rebuilding after a restart | `services/queue_manager.py`: `force_unregister_stale_transfers`; `services/transfer_coordinator.py`: `start_background` |

## Proof

`tests/test_route_aware_slots.py`, `tests/test_pause_resume.py`,
`tests/test_queued_start_failures.py`, `tests/test_login_hold.py`, and `QueueOverlapTests` in
`tests/test_sync_engine.py`.
