# Webhooks: what to know before changing them

## What it is for

Sonarr and Radarr on the remote server send a message when they import a file.
This area checks who sent it, stores it as an arrival, and hands it to the
[sync engine](sync-engine.md). The Webhooks page shows each arrival, where its
sync stands, and the buttons to act on it. Sonarr's rename messages arrive at the
same address and belong to [renames](renames.md). Seerr has a receiver of its own.

## How it flows

1. `require_webhook_auth` in `webhook_auth.py` lets the sender in or refuses it.
   Movies, TV and anime have one receiver each in `routes/webhooks.py`.
2. A test message shows a pop-up and stores nothing. A rename from Sonarr goes to
   the rename service. Any other event that is not an import is written to the
   activity trail and answered 200 (`_not_a_download`). A rename from Radarr is
   answered 200 and leaves no trace.
3. An import is read by `WebhookService`, stored with the raw message, and handed
   to `SyncEngine.submit` by `_submit_webhook`. The receiver answers at once. The
   waiting, the dry run and the copy happen in the engine.
4. The library's switch (`AUTO_SYNC_MOVIES`, `AUTO_SYNC_SERIES`,
   `AUTO_SYNC_ANIME`) decides one thing: whether the batch goes on by itself or is
   held until someone presses Sync.
5. The engine sets the status of every arrival on a run together, matched by
   `sync_run_id`, through `update_webhooks`.

| Status | What it means |
|---|---|
| `pending` | Stored: held for a person, or waiting for its season |
| `pending` with `requires_manual_sync` | "Manual" on screen: the safety check stopped the sync, or a restart cut it short. The reason is in `manual_sync_reason` |
| `READY_FOR_TRANSFER`, `QUEUED_SLOT`, `QUEUED_PATH` | Checked, and with the [queue](queue.md) |
| `syncing` | Copying |
| `completed`, `failed`, `cancelled` | How its sync ended |

The buttons:

| Button | What it does |
|---|---|
| Sync, Retry, Sync all | `sync_notifications`, not the Retry of [transfers](transfers.md). Joins the batch already open for the folder and tells it to go now. It skips the wait for downloads, not the safety check |
| Mark complete | Writes `completed` on that arrival. Its batch, transfer and alert are not touched |
| Dry-run | Runs one now and shows it. The stored result comes only from the safety check, and only TV and anime keep one |
| Delete | Removes the arrival. A copy already running goes on |

## Rules that must hold

1. Every import is stored and joins a batch, also with automatic sync off.
   (`test_automatic_sync_off_holds_the_batch_for_a_person`)
2. Only `Download` starts a sync (`SYNC_EVENT_TYPES`). On Import and On Upgrade
   both arrive under that name. (`WebhookAllowlistTests`)
3. Sonarr and Radarr are accepted from the private network only: the addresses in
   `WEBHOOK_ALLOWED_IPS`, which must be set. A settings file that cannot be read
   refuses everyone. With `WEBHOOK_SECRET` set too, either one is enough.
4. Seerr's receiver needs the webhook password and refuses everyone when none is
   set. The address list does not cover it. Its message is only a hint about
   which tab to refresh: it stores no arrival and starts no sync.
   (`test_the_webhook_needs_its_password`,
   `test_the_webhook_takes_a_password_not_a_sign_in`)
5. The server decides which folder each arrival belongs to, and makes one sync per
   folder. The page's grouping is for display. (`GroupSyncTests`)
6. The engine never changes an arrival that is already `completed`. Exception: a
   queued TV or anime transfer that starts sets every arrival carrying its id to
   `syncing`, one marked complete by hand included (`start_queued_transfer`), and one
   that then waits for a folder sets them to `QUEUED_PATH`.
   (`test_a_completed_episode_is_left_alone_while_the_rest_sync`; no direct test
   for the exception)
7. "Manual" needs both the flag and the status `pending`. The flag alone is not
   enough: it stays raised after a later sync.
   (`test_the_manual_filter_finds_movies_too`)
8. "Select all" followed by Delete runs the filter again on the server, so it
   deletes what matches now, on pages nobody opened too.
   (`test_delete_matching_re_evaluates_the_filter`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| Only imports start a sync; the rest are noted and answered 200 (2.4.2) | A grab comes before the file exists, and a delete would sync a folder that just lost one. Sonarr retries, then switches off, a connection that answers with an error | Treating every event as an import |
| Arrivals are batched even with the switch off (2.3.0) | One press of Sync then sends the whole batch | Storing them and doing nothing more |
| The server groups by folder (2026-07-30) | The page sent one sync per episode, so one folder was copied many times and all but the first copied nothing | Trusting the page's groups |
| The address list protects Sonarr and Radarr | They cannot sign a message. The signature check works only for a sender that can | `WEBHOOK_SECRET` as the main protection |
| "Manual" is a flag beside `pending` | Reason not recorded | A stored `MANUAL_SYNC_REQUIRED` status. The name lives on only as the filter's value |
| One message per file from Sonarr | The engine already makes one batch per season. Sonarr's grouped "On Import Complete" is DCP-49, low, not built | |

## Traps

- **Do not switch Sonarr to On Import Complete.** `parse_series_webhook_data` reads
  the one-file message, so a grouped one would be stored with no files (DCP-49).
- **Do not add the machine's own address to the allowed list.** Whatever a
  proxy or tunnel hands over arrives as that address, so this would let strangers in.
  Never add `ProxyFix` for the same reason: it would believe an address the sender can
  write.
- The protection settings are read once per process. A change needs a restart. An
  entry that is not an address is skipped with a warning.
- **Known gap** (DCP-76): an arrival does not close itself when another sync brings
  its episode. "Manual" ends only with Sync anyway (on the alert, and in the sync's
  own panel), Mark as done (on the restart alert), Mark complete (on this page), or a
  new sync of that arrival.
- A status the screen does not know reads Completed for a season
  (`STATUS_PRIORITY` in `frontend/src/lib/webhook-grouping.ts`). A new status goes
  in that list, or it hides.
- An arrival held because automatic sync is off reads Pending, not Manual.
- **Known gap** (DCP-76): Sonarr sending the same file twice gets a server error,
  because the arrival's id comes from the file's id. Radarr sending twice makes a
  second arrival, unless both came in the same second.
- `completed_at` is also written when the copy starts (DCP-76). For the
  last change read `updated_at`.
- Sync on one episode copies its whole season folder, but closes only that arrival
  and those on the same open batch.
- Switching automatic sync on releases nothing already held. The next arrival for
  that folder does, or a person. Switching it off stops nothing already waiting.
- A new status must be added in three places: `models/webhook.py`,
  `frontend/src/lib/webhook-grouping.ts`, and `SYNCING` in
  `services/seerr/arrivals.py`, which tells Seerr's page a request is on its way.
- `release_size` is the size of the whole download, repeated on every episode of a
  pack. Never add it up; `seasonBytes` counts files, but counts a file with
  two episodes twice, and falls back to `release_size` when the file's own is missing.
- Grouping happens inside one page of the list, so a season can appear on two pages.
- A path with `testpath` in it is taken for a test and dropped.
- Movies, TV and anime have near-identical copies of the receiver, Sync, Mark
  complete and Delete. Change all three (DCP-76 proposes one).
- Arrivals are never removed automatically. The clean-up functions have no callers.
- `update_webhook_transfer_status` and what it calls serve only transfers with no
  sync run, from before 2.3.0. That path closes arrivals by show title and season,
  not by folder.

## Where to start

| To change | Read |
|---|---|
| Who may send | `webhook_auth.py`: `require_webhook_auth`; for Seerr `services/seerr/service.py`: `webhook` |
| Which events count, what a receiver does | `routes/webhooks.py`: `_not_a_download`, `api_webhook_series_receiver`, `_submit_webhook` |
| What is read from the message | `services/webhook_service.py`: `parse_webhook_data`, `parse_series_webhook_data` |
| Pressing Sync | `services/sync_engine/engine.py`: `sync_notifications`, `unit_for_webhook` |
| Raising and clearing Manual | `services/sync_engine/engine.py`: `_refuse`, `sync_anyway`, `mark_done`; `services/sync_engine/recovery.py`: `_interrupt` |
| The list, its filters, counts and bulk delete | `models/webhook.py`: `NotificationCatalog` |
| What a row reads, and which buttons it gets | `frontend/src/lib/webhook-grouping.ts`: `effectiveStatus`, `groupStatus`, `isSyncable` |

## Proof

`tests/test_webhook_group_sync.py`, `tests/test_listing_pagination.py`,
`tests/test_sync_engine.py`, `tests/test_seerr.py`, and `WebhookAllowlistTests` in
`tests/test_sync_no_mirror.py`.
