# Notifications: what to know before changing them

## What it is for

How DragonCP tells the admin something. The Notifications page holds alerts: things
that need a look, with the buttons that settle them. Discord gets messages about what
finished, failed or is waiting. Most work here runs with nobody watching, so these two
are how a problem is found. The shared connector layer is in
[integrations](integrations.md).

## How it flows

**Alerts.** Code that finds a problem calls a method of `AlertService` for it, such as
`sync_refused`. That method holds the wording, the severity, the buttons and the
Discord event together. Titles ready is the exception: it is raised in
`services/renames/service.py`. `raise_alert` finds an open alert with the same
`dedupe_key` and adds to its count, or opens a new one.

**Messages.** Code calls `notify` with an `Event`: a key from `CATALOGUE`, what
happened, and the numbers. A thread of its own then works out where it goes
(`resolve`), who is pinged, and sends it. `NotificationService` builds the events for
syncs, renames and backups from the transfer and rsync's log. A click on a message
opens the address in the Discord connector's App URL, and nothing when that is empty. A
message about an alert opens the Notifications page there (`ALERTS_PAGE`); an alert has
no page of its own. (`test_a_message_about_an_alert_opens_the_notifications_page`)

**After a sync.** The Tell stage (`_tell` in the [sync engine](sync-engine.md)) runs
last. It writes on the sync itself where the message was meant to go, or why none was
sent. Whether it arrived is in the delivery history.

Which alerts send a message, and how they end:

| Alert | Message | Ends |
|---|---|---|
| Sonarr is down | When it opens | By itself, when Sonarr answers a batch |
| Remote server refused the login | When it opens | By itself, once someone connects or the app restarts |
| A scheduled job keeps failing | When it opens | By itself, at the next success |
| Missed sync | One per scan | By itself, once the folder is synced |
| Disk or remote space, traffic | The storage monitor sends its own, with reminders | By itself, when the condition ends |
| Safety check stopped a sync | Only if nobody pressed Sync for it | By a person |
| Sync failed | The Tell stage's "Sync failed"; none when the queue refused to start it | By a person |
| Edited file replaced | The sync's own finished message, as a warning when the sync was automatic | By a person |
| Titles ready | One per check | By a person |
| Stuck download, wait limit reached, cut short by a restart, result unknown, fast route fell back, scanner gap | When it opens | By a person |

## Rules that must hold

1. One open alert per problem. The same problem again raises its count, and the alert
   sends no second message. (`test_every_fallback_lands_on_one_alert`)
2. An alert button does its work first and closes the alert only if that worked.
   (`test_acting_on_an_alert_closes_it`,
   `test_a_closed_or_unknown_alert_or_action_is_refused`)
3. A problem that keeps coming back stays quiet for `QUIET_AFTER_DISMISS` (24 hours)
   after Dismiss: Sonarr down, fast route, scanner gap, failing job, storage. A missed
   sync stays quiet until something newer is imported or the service has more files.
   (`test_a_dismissed_failing_job_stays_quiet_for_a_day`,
   `test_a_dismissed_alert_comes_back_only_on_a_new_import`)
4. Telling never stops the work. `notify` returns at once and never raises; alerts
   that cannot be written are logged.
   (`test_notify_survives_the_service_being_down`)
5. No message for a cancelled sync, a sync that found nothing to copy, a simulation,
   or a restore. (`test_a_cancel_is_not_announced`,
   `test_nothing_is_announced_and_no_alert_opens`,
   `test_a_restarted_simulation_is_not_announced`; no direct test for restores)
6. A result lost in a restart is never called a failure. It gets its own alert and
   message. (`test_an_unknown_result_becomes_its_own_alert`)
7. A message with no route goes to the default destination. A route to a destination
   that is out of service is skipped, never sent somewhere else.
   (`test_no_route_means_the_default`,
   `test_a_destination_out_of_service_is_not_quietly_redirected`)
8. A message that is not sent is recorded with the reason. Exception: with the Discord
   connector switched off, nothing is recorded.
   (`test_a_skipped_announcement_says_why`,
   `test_a_turned_off_connector_does_not_fill_the_log`)
9. The four storage alarms marked `ping_locked` always ping (operator, 2026-12-06).
   With nobody chosen, everyone saved is pinged. (`CompulsoryPingTests`)
10. A title can never ping anyone. Every Discord message lists exactly who may be
    pinged. (`test_a_message_with_no_ping_still_forbids_every_ping`)
11. A Discord webhook address is a password. It is never logged or sent to the
    browser. (`test_no_error_message_anywhere_contains_the_credential`,
    `test_no_endpoint_hands_back_a_credential`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| No route means the default destination | A new kind of message arrives without setup | Silence until it is routed |
| An out-of-service destination is skipped | Switching one off must not move its messages into another channel | Falling back to the default |
| Sending happens on its own thread | Sonarr's webhook used to wait up to 10 seconds for Discord | Sending inside the request |
| Senders describe what happened; the adapter draws it | Four senders each built Discord messages and had drifted apart | |
| One headline form, `TOPIC - DETAIL` in capitals (2.3.2) | Every message reads the same way | |
| A missed sync sends one message per scan, the fast route one alert in all | A burst would bury the rest | One each |
| A stopped sync that a person started sends no message | They are already looking at it | |
| A sync with nothing to copy sends no message (2.4.5) | It changed nothing | |
| An edited file replaced by an automatic sync turns "Sync finished" into a warning (2.4.5) | That message then pings by the normal rule, and there is still one message | A second message |
| A dismissed problem that recurs is quiet for a day (2026-10-05) | It came back every 15 minutes | |
| Not so for a refused login: the next sync that waits opens it again (2.4.7) | Every sync waits for it, and a day of silence would hide that | |
| Reports of finished work never ping by default; the rest ping on a warning or a failure | Reason not recorded | |
| Automatic deletes in Backups send a message | It is a deletion nobody asked for at that moment | |
| One destination per kind of message (operator, 2026-10-19) | Sending one to several places is noted for later | |

## Traps

- A webhook address is refused unless its host is one of Discord's own
  (`_WEBHOOK_HOSTS` in `services/connectors/adapters/discord.py`).
- **Alerts about a failed, stopped or cut-short sync never close by themselves.** A
  later sync that fixed the folder, or a Retry on the Transfers page, leaves the alert
  open. Nobody has decided whether they should.
- Dismiss and Mark as wrong close only the alert. The arrival behind it still reads
  Manual on the [Webhooks page](webhooks.md). Mark as done does settle its arrivals.
- Dismissing a storage alert does not stop its messages. `STORAGE_ALERTS_ENABLED` and
  the muted disks do.
- After a Retry or a resume, the size and speed in the message are the last try's
  alone, not the whole folder's.
- Messages wait in memory. A restart loses them, and a full queue (500) drops the
  oldest.
- A message that Discord did not confirm in time is not sent again, because it may
  have arrived. So a slow Discord can cost a message; the delivery log says so.
  (`test_a_message_is_not_sent_again_when_it_may_have_arrived`)
- The delivery log keeps the last `DELIVERY_HISTORY_LIMIT` rows per connector. It is
  not a history.
- Building an `Event` with an unknown key raises an error where it is built, so a new
  message needs a `CATALOGUE` line first. `connector.test` is outside it and ignores routes.
- Severity decides the colour, and with it the ping: "attention" means a warning or a
  failure. Raising a message to a warning makes it ping.
- A ping to a Discord role that arrives as plain text is a Discord setting: "Allow
  anyone to @mention this role".
- An empty list of people on a route means nobody. No list means the destination's own
  people.
- `NotificationService` reads rsync's log to list the copied files, up to
  `LISTED_FILES`. A log line of ours that ends in a file name must start with one of
  `_MESSAGE_PREFIXES`, or it is listed as a copied file.
- Dismiss is offered on every alert. Any other button must be in that alert's own
  `actions`, or the server refuses it.
- The page asks for alerts every 30 seconds. The socket event only makes it faster.
- `sync.held` sends a message and opens no alert: the batch waits on the Webhooks
  page.

## Where to start

| To change | Read |
|---|---|
| What an alert says, its buttons, whether it sends a message | `services/alert_service.py`: `AlertService`, one method per alert |
| Repeats, quiet time, closing | `services/alert_service.py`: `raise_alert`, `act`; `models/alert.py` |
| Add a message | `services/connectors/events.py`: `CATALOGUE`, `headline`; then `notify` where it happens |
| Where it goes, who is pinged | `services/connectors/routing.py`: `resolve`, `ping_rule`, `mentions_for` |
| Sending, waiting, the delivery log | `services/connectors/dispatch.py`; `services/connectors/transport.py`: `send` |
| How it looks in Discord | `services/connectors/adapters/discord.py` |
| Sync, rename and backup messages | `services/notification_service.py`: `parse_transfer_logs`, `copied_files` |
| Whether a sync is announced | `services/sync_engine/engine.py`: `_tell`, `_announced` |
| The alert card | `frontend/src/components/pipeline/alert-card.tsx` |

## Proof

`tests/test_connectors.py`, `tests/test_connector_routes.py`,
`tests/test_edit_replaced.py`, `tests/test_sync_engine_routes.py`,
`tests/test_storage.py` (`CompulsoryPingTests`), `tests/test_scheduler.py`,
`tests/test_auto_scanner.py`, `tests/test_fast_route_fallback.py`, and the Tell stage
in `tests/test_sync_engine.py`.
