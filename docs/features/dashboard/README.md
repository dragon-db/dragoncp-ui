# Dashboard

Last updated: 2026-07-28
Primary files: `frontend/src/components/pages/dashboard.tsx`, `frontend/src/components/dashboard/system-ticker.tsx`, `frontend/src/components/dashboard/storage-strip.tsx`, `frontend/src/components/dashboard/transfers-panel.tsx`, `frontend/src/components/dashboard/webhook-rail.tsx`, `frontend/src/components/dashboard/disk-utils.ts`, `routes/debug.py`

## Purpose

The Dashboard is the landing page. Signing in sends you here: the root route
redirects an authenticated visitor to `/dashboard` and everyone else to
`/login` (`frontend/src/routes/index.tsx`).

It is a read-and-react screen. It answers "is anything wrong, is anything
moving, is anything waiting" in one glance, and gives you the small set of
controls you would reach for immediately: pause, resume, stop, refresh.
Anything deeper - full history, logs per transfer, the whole webhook backlog -
lives on its own page and is linked from here.

The page stacks four panels top to bottom (`dashboard.tsx`):

1. the system ticker (one line)
2. the storage strip
3. active transfers and the webhook rail, side by side on wide screens and
   stacked on narrow ones

## How the page stays current

Every panel polls. Only the storage strip also listens to the websocket: it
refetches when the server finishes a storage check.

| Data | Endpoint | Poll interval |
| --- | --- | --- |
| Active transfers + queue counts | `GET /api/transfers/active` | 5 seconds |
| Webhook notifications | `GET /api/webhook/notifications` | 10 seconds |
| Storage (every disk, traffic, alert lines) | `GET /api/storage` | 60 seconds |

Intervals are set on the hooks: `useActiveTransfers` and
`useWebhookNotifications` in `frontend/src/hooks/useTransfers.ts` and
`useWebhooks.ts`, `useStorage` in `useStorage.ts`. Failed requests are retried once and results are considered
fresh for a minute (`frontend/src/lib/query-client.ts`); the page does not
refetch when you switch back to the browser tab, so on returning to a tab that
has been in the background you may briefly see figures up to one poll interval
old.

The webhook endpoint is called three times over with different limits, because
three consumers want different windows: the ticker asks for 10, the rail asks
for 30, and poster art resolution asks for the default 50
(`frontend/src/hooks/useTransferPosters.ts`). Each is a separate cached query,
so the browser issues three requests per cycle.

### One thing to know about errors

**The transfer and webhook panels show no error.** If a backend call fails,
the panel falls back to its empty state - "No active transfers", "No webhook
activity". The storage strip is the exception since 2.4.0: a disk that cannot
be read stays on screen and says so. There is no toast and no error banner: the
only global response to a failed request is a 401, which logs you out and sends
you to the login page (`frontend/src/lib/api.ts`).

The practical consequence: a dead backend, a broken disk API or a database
problem looks exactly like a quiet, idle system. If the dashboard suddenly
reads as completely empty when you expect activity, suspect the connection
before you conclude nothing is running.

## Panel 1 - System ticker

A single line across the top. Left to right:

- **Status light and word.** Green pulse and "Operational / All systems
  nominal" normally. Amber pulse and "Attention / N disks need a look" as soon
  as any one disk - local or remote - is at or above the storage warning line
  (90% unless changed) or cannot be read. Disks are the only thing that flips
  this indicator; failed transfers, a backed-up queue
  and an unreachable server do not.
- **Peak disk.** The highest usage percentage across every disk the storage
  strip knows about, coloured by the same severity thresholds. Shows `—` when
  no disk data is available.
- **Queue.** Running transfers against the concurrency cap, for example `2/3`.
  Both numbers come from `queue_status` on `/api/transfers/active`; the cap is
  `QueueManager.slot_limit()` in `services/queue_manager.py`: 3 over SSH, 2
  while fast transfers are on (see [queue](../queue/README.md)). While
  the first request is in flight, or if it fails, this reads `0/3` - the `3` is
  a hardcoded frontend fallback, not a value from the server.
- **Queued.** Count of transfers in `queued` state, from the same response.
- **Webhooks.** The `total` from the webhook notifications query. Because the
  ticker requests a limit of 10 and the endpoint returns `total` as the length
  of the list it just returned (`routes/webhooks.py`), **this number stops at
  10.** It is "10 or more recent webhook records", not a backlog count.
- **updated HH:MM:SS.** The time this line was last drawn, not the time the
  data was fetched. It is recomputed on every re-render, so it tracks the
  fastest poll on the page (5 seconds) rather than the age of the disk figures
  beside it, which can be up to a minute old.

## Panel 2 - Storage strip

One cell per disk the storage monitor reads, plus remote traffic. Each cell
shows the usage percentage, a bar, used and free, how and when it was read, a
line for the last 7 days and, when the disk is filling, "full in about N
days". Any cell opens the Storage pop-up.

The figures come from stored readings (`GET /api/storage`); the server reads
the disks every 15 minutes. A disk that cannot be read keeps its cell: amber
with its last known figure, then red after 24 hours. The bar turns amber and
red at the same two lines the Discord alerts use.

Under the cells, since 2.4.1, **Where the remote space went**: one thin bar
and a list splitting the remote server's used space into library (only copy),
library still seeding, leftover downloads, private torrents, other downloads
and everything else, with how old the measurement is and a link to Remote
space → Leftover downloads. It shows once the remote folders have been
measured, which needs qBittorrent or SABnzbd connected. The same panel, with
each part explained, is in the Storage pop-up. It comes with `GET
/api/storage` (`remote_breakdown`), so it costs no extra request. What each
part means: [Leftover downloads](../storage/leftover-downloads.md#on-the-dashboard-where-the-remote-space-went).

Everything else - how the remote server is read, the alerts, the reminder
times, the settings - is in [Storage monitor](../storage/README.md).

While the first request is outstanding the strip shows four grey placeholder
blocks. With no disk configured at all it shows "No disk information
available".

## Panel 3 - Active transfers

The wide panel on the left. It lists transfers the backend considers active -
`running`, `pending`, `queued` and `paused` (`ACTIVE_STATUSES` in
`services/transfer_coordinator.py`). Completed, failed and cancelled transfers
never appear here; they are on the [Transfers page](../transfers/README.md).

Header: a "N running" badge and an "N queued" badge, both taken from
`queue_status` on the same response, plus "Pause all", a refresh button and a
"New transfer" button that opens the movies media browser.

Body: the **first 8** transfers in the response. Non-queued rows are listed
first; queued rows are collected below a "Queued · N" divider, because a queued
transfer is waiting rather than progressing.

Note the asymmetry: the header badges count everything the backend has, while
the list is capped at 8. If the header says 12 queued and you count 3 rows,
nothing is broken - the rest are off the bottom of the list, and the divider's
own count only ever describes the visible rows.

Each row shows:

- poster art, a title (the parsed title, falling back to the folder name) and
  the season name where there is one
- a progress bar and percentage; queued rows show `—` and an empty bar rather
  than 0%
- speed and ETA for running rows, "Paused" for paused rows, a "Queued" badge
  for queued rows
- bytes transferred against the total
- source path to destination path, in small monospace

Sizes and speeds are formatted in powers of 1000, deliberately, so they agree
with the raw rsync log lines shown elsewhere in the app
(`frontend/src/lib/transfer-progress.ts`).

Poster art is borrowed from webhooks. Transfers store no artwork of their own;
each Radarr/Sonarr notification records the transfer it was synced under, and
that join is what supplies the image (`useTransferPosters`). Transfers you
started by hand from the media browser have no webhook and therefore always
show the placeholder, and so does any transfer older than the 50 most recent
notifications.

### Controls

- **Pause** (running rows) and **Resume** (paused rows) call
  `POST /api/transfer/<id>/pause` and `/resume`. Both raise a toast on success
  or failure; resume echoes the server's own message, which is how a resume
  that had to re-queue tells you so.
- **Pause all** pauses only the running rows currently visible in the panel -
  that is, within the first 8. If some fail, the toast reports how many of the
  attempted set succeeded.
- The **⋯ menu** offers "View logs", which navigates to the Transfers page (the
  whole page, not that transfer's log), and "Stop transfer".
- **Stop** opens a confirmation dialog first. Its wording is the operative
  documentation: the transfer stops mid-flight and is marked cancelled, files
  already copied stay in place, remaining files are not transferred, and you
  should use Pause instead if you intend to continue later.
- While any of these requests is in flight, the pause and resume buttons on
  every row are disabled.

Several transfer endpoints report failure as HTTP 200 with an `error` status;
the hooks detect that and treat it as a failure, so a red toast here is
trustworthy and a green one is not merely "the request completed"
(`assertSuccess` in `useTransfers.ts`).

### Empty and loading states

Three grey placeholder rows while loading. When there is genuinely nothing
active - or when the request failed, as described above - the panel shows "No
active transfers" with a button through to the media browser.

## Panel 4 - Webhook rail

The narrow panel on the right: the five most recent items of Radarr/Sonarr
activity, newest first, with a "View all webhooks →" link to the
[Webhooks page](../webhooks/README.md).

The header badge is `total` from the query, which requests a limit of 30 - so
like the ticker's figure, it saturates, at 30 here.

The rail pulls 30 notifications and groups them before trimming to five
(`frontend/src/lib/webhook-grouping.ts`). Series and anime collapse into one
row per show and season so a season pack cannot flood the rail; movies stay
standalone. This is why the badge and the row count are unrelated numbers: 30
notifications may be five rows.

Each row shows poster art, title and year, a status badge, a media-type badge,
a detail line ("Season 2 · 6 episodes" for a group, quality or year for a
movie), and a footer with who requested it, the total size, and how long ago it
arrived.

A grouped row takes the most urgent status among its episodes, in this order:
syncing, failed, queued (path), queued (slot), ready, pending, manual sync
required - and shows "Completed" only when none of those are present. So a
season showing "Failed" means at least one episode failed, not that the whole
season did. Since 2026-10-05 an episode or movie that is `pending` with the
manual-sync flag raised - stopped by the safety check, or interrupted by a
restart - counts as manual sync required and reads "Manual" (`effectiveStatus`);
before, nothing produced that status, and such a row read "Pending".

Sizes count the imported file per episode rather than the release size, which
would otherwise be counted once per episode of a season pack, and an episode
that was upgraded is counted once at its newest size.

Loading shows four placeholder rows; otherwise "No webhook activity" - which,
again, is also what a failed request looks like.

## Related

- [Queue behaviour](../queue/README.md) - what running, queued and the
  `queue_reason` values actually mean
- [Transfers](../transfers/README.md) - the full history and per-transfer logs
- [Webhooks](../webhooks/README.md) - the full notification list and its actions
- [Storage monitor](../storage/README.md) - disk readings, alerts and reminders
- [API reference](../../reference/api.md) - the endpoints listed above
- [Frontend reference](../../reference/frontend.md) - hooks and component layout

## Known gaps

- The transfer and webhook panels surface no error: every failure renders as
  an empty panel.
- The ticker's "Webhooks" figure and the rail's badge are both capped by their
  own request limits (10 and 30), so neither is a true total.
- The ticker's "updated" stamp is a render time, not a data timestamp, and is
  therefore optimistic for the disk figures next to it.
