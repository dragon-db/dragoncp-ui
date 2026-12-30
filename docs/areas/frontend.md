# Web app: what to know before changing it

## What it is for

The React app in `frontend/` is the only screen DragonCP has. Flask serves the
built files from the same address as `/api` and `/socket.io`. Rules
belong on the server, and a screen shows the server's answer. What each
screen's feature does is on that feature's page.

## How it flows

**Layout of `frontend/src/`.** `routes/` holds thin route files; `_authenticated`
is the signed-in part. A route shows one file of `components/pages/`, built from
`components/<area>/`. `hooks/` has one file per area with all its reads and
changes. `lib/` holds the shared client, the answer types and plain logic.
`stores/` keeps only what the server does not know: the sign-in, the live
connection, the cut-and-paste list, the Prowlarr search. What is open (a tab, a
folder, a sync) goes in the address where the route has a `validateSearch`, so Back
and links work.

**Server data.** Components call hooks, hooks call `api` in
`frontend/src/lib/api.ts`, and TanStack Query keeps the answers. An answer counts
as fresh for a minute, and returning to the tab does not ask again
(`frontend/src/lib/query-client.ts`). A hook that must stay current sets its own
`refetchInterval`. The active transfers are asked for on every page: every 5
seconds, or 15 when nothing is active and live updates are connected
(`activeTransfersPollMs`).

**Live updates.** Socket.IO is off until the admin switches it on in the header,
and off again after a reload. `useRuntimeConnection` runs once for the signed-in
app. It turns general events into a refetch, some with a toast, and drops the
connection after 30 idle minutes (`WEBSOCKET_TIMEOUT_MINUTES`) unless a copy is
running, queued or paused. The server checks the sign-in when a connection opens and again every 5
seconds, so a disabled account drops within seconds (`reap_stale_connections`).
[Every event](../generated/events.md).

**A change after a preview sends back what the preview showed.** The server then
refuses it, or leaves out what changed since. Remote space, Leftover downloads and
the file manager send `seen`; Backups `seen_links` or `approved`; track edits
`stamps`; Check files `token` and `expect`; renames `picks`; Explore the plan id. Give
a new delete the same guard.

**Example: the "Clear" button for SABnzbd's warnings.** Copy this path.

1. Route: `api_sabnzbd_warnings_clear` in `routes/sabnzbd.py`. It has
   `require_auth`, and `_answer` turns a `Refused` into its status and message. A
   new route file is also registered in `app.py`.
2. Work: `clear_warnings` in `services/downloads/sabnzbd_page.py`. It stops at
   `rehearsing` (test mode), asks SABnzbd, drops the kept answers with `_changed`,
   then calls `record`, only after success. The answer carries a `message`.
3. Activity: the action's name and words go in `ACTIONS` in `models/activity.py`.
4. Type: `SabDone` in `frontend/src/lib/sabnzbd-types.ts`.
5. Hook: `useSabClearWarnings` in `frontend/src/hooks/useSabnzbd.ts`. On success it
   invalidates every key the change touched, here `["sabnzbd"]` and
   `["downloads"]`. A rehearsal changed nothing, so it refreshes nothing.
6. Button: `runClear` in
   `frontend/src/components/integrations/sabnzbd-problems-panel.tsx`. Disabled
   while it runs. `sayDone` shows the server's sentence, and a rehearsal is not
   shown as a success. `errorText` shows the server's reason for a refusal.
7. Tests in `tests/test_sabnzbd_page.py`: what is sent
   (`test_each_change_is_the_call_sabnzbd_documents`), test mode
   (`test_a_rehearsal_checks_everything_and_sends_nothing`), no sign-in
   (`test_nothing_answers_without_a_sign_in`).
8. Then run `scripts/build_docs.py`, add the writer to the table in
   [testing](testing.md), and look at the button on the beta.

For work that takes long, answer with a job and follow it as `useFilesJob` does. A
delete that cannot be undone asks for the password again (`confirm_password` in
`routes/remote_space.py`).

## Rules that must hold

1. Every screen works with live updates off. An event only makes a refetch come
   sooner, so give the query a poll as well. (no direct test)
2. Events go to every signed-in browser, except `transfer_logs`, which goes only
   to those with that transfer open. The log was about 93% of the traffic. Every
   way a connection ends must call `_drop_subscriber`, or the server goes on
   building logs for nobody. (no direct test)
3. Answer 401 only when the sign-in is bad: the app signs the admin out on any
   401. A wrong password in a pop-up answers 403.
   (`test_orphans_are_not_deleted_without_the_right_password`)
4. Files under `/assets/` are kept by the browser for a year and `index.html` is
   checked on every load, so a reload always gets the new build. Do not add the
   version to addresses. (`test_built_assets_are_not_revalidated_on_every_load`,
   `test_the_shell_is_still_revalidated_so_new_builds_are_picked_up`)
5. Times go through [one file](time-and-dates.md). (`OneLayerOnlyTests` covers
   Python; the lint rule covers the web app)

**Design rules** (no test can see them)

6. Dark only (operator, 2026-07-20).
7. The page shows short cards; the detail opens in a pop-up, which rises from the
   bottom on a phone. No side panels (operator, 2026-12-06). Two are still there:
   `frontend/src/components/pipeline/sync-sheet.tsx` and
   `frontend/src/components/integrations/seerr-issues-panel.tsx`.
8. Nothing smaller than 13 px, body text about 15 px, but keep the old scale: a
   20 px root on the 4K screen was "too big" (operator, 2026-12-05). Older screens
   still use 10 and 11 px; fix them when you change them.
9. Say first whether anything needs a person. A problem gets one plain sentence,
   the reason, and one button. A crowded screen hides what matters.
10. Use the admin's words, never code names. The servers are the "media server"
    and the "remote server".
11. Purple means in progress, green finished, amber needs a look, red failed or
    full. Always add a word or an icon. Colours come from
    `frontend/src/index.css`.
12. On a phone every new button, field and tick box is at least 44 px high (`h-11`).
13. Anything that acts on library files belongs in Explore, not on a new page
    (operator, 2026-12-17).

Sizes count in 1024s everywhere. A sentence written by the server uses `size_words`
in `services/sizes.py`, or its number differs from the one on the page.

The local notes DESIGN.md and PRODUCT.md in the repository root (not in git) have
the sizes and colours. Where they differ, this page is newer: DESIGN.md still
describes a side drawer and confirming without a pop-up, and PRODUCT.md is out of date
on who can open the app.

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| React is the only client (2026-08-06) | It covered every old screen | The Jinja pages. Do not bring them back |
| Live updates are off by default | Reason not recorded | |
| Progress is written into the kept answer; no refetch per event | Events come several times a second | One request per line of rsync output |
| Installing it on a phone will be a PWA (operator, 2026-08-01, DCP-14, not built) | The server does the work, and the web app already fits a phone. Never cache `/api` in it: an old queue is worse than none | Capacitor; React Native, which would mean rewriting every screen |
| A tab older than the server shows a Reload banner (`isOutdated`) | A long-open tab runs old code against a new server | Reloading by itself: it could throw away a half-made choice |
| A sync has no page of its own: it opens on Transfers (operator, 2026-10-06) | Reason not recorded | The Pipeline page. `/pipeline` only redirects, for old links |

## Traps

- After a reconnect the page must ask again for the log it had open (`ensureSocket`), or
  the log stands still.
- After the sign-in is renewed, the open live connection must be given the new
  token, for now and for its next reconnect. If the server refuses it, connect again.
  `reAuthenticateSocket` does both, and never opens a connection an admin switched off:
  it runs on every renewal.
- A tick box in a row that can be clicked needs a wrapper that stops the click, as in
  `TickCell` in `frontend/src/components/explore/contents-table.tsx`. Base UI sends
  the click on to a hidden input beside the box.
- In a dialog with only a `max-height`, scroll with a plain `overflow-y-auto`:
  `ScrollArea` needs a parent with a set height. In a dialog with `p-0`, give
  `DialogFooter` `mx-0 mb-0`.
- A route file named "media-index" gets the same generated name as the index inside
  the "media" folder, and the build fails. Use a folder with an index file in it.
- **Take the socket from `useSocket`, not from `getSocket` in an effect.** There is
  no socket until live updates are first switched on. An effect that ran once
  before that never bound its listeners, so the open page got no events.
- DCP-15: the Transfers page binds its listeners again on every draw. A fix that
  bound them once was undone, because it hid running copies. The trap above may be
  why (not proven); `onTransferUpdate` and its siblings still bind nothing without a
  socket.
- Transfer endpoints can answer 200 with `status: "error"`. Pass the answer
  through `assertSuccess` in `frontend/src/hooks/useTransfers.ts`, or a failure
  shows as done.
- "Success" on starting a sync means accepted, not copying. The answer names a
  `run_id`; `transfer_id` is mostly empty and `transfers_started` counts accepted
  syncs. Follow `/api/sync/runs/<run_id>`.
- Answers come in two shapes. Older routes say `status: "success"` or `"error"` with a
  `message`; newer ones say `success: true` or `false`, with a refusal in both `error`
  and `message`. Copy the shape of the file you work in.
- A 200 can also mean "could not ask": Seerr, Prowlarr, Jellyfin, SABnzbd and
  qBittorrent answers carry a `state` and a `message`, and the Library, Queue and
  History tabs `live: false`. Read these before you show an empty list as "nothing
  there".
- There is no failed-transfer event. A failure is `transfer_complete` with
  `status: "failed"`.
- Lists that grow (transfers, webhooks, activity, backups) are searched, filtered,
  counted and paged by the server. Filtering in the browser once showed no failures
  while older ones existed.
- A failed read must not look like nothing happening. The Dashboard once said "No
  active transfers" and "Operational" while its requests failed. Show `isError` in
  anything new.
- A sync that waits at the safety check waits for a viewer or for a login. Test
  `login_wait` first, then show the viewer.
- The parts in `frontend/src/components/ui/` wrap Base UI, not Radix: use `render`,
  not `asChild`. A plain `max-w-*` on a dialog loses to its own `sm:max-w-sm`;
  write `sm:max-w-*`.
- Do not edit `frontend/src/routeTree.gen.ts`; the build writes it.

## Where to start

| To change | Read |
|---|---|
| Sign-in on requests, sign-out | `frontend/src/lib/api.ts`; `frontend/src/stores/auth.ts` |
| Live events in the browser | `frontend/src/services/socket.ts`; `frontend/src/hooks/useRuntime.ts`: `useRuntimeConnection` |
| Live events on the server | `websocket.py`: `handle_connect`, `reap_stale_connections`, `transfer_log_room` |
| Frame, menu, header | `frontend/src/components/layout/app-layout.tsx`, `frontend/src/components/layout/app-sidebar.tsx`, `frontend/src/components/layout/app-navbar.tsx` |
| The Dashboard | `frontend/src/components/pages/dashboard.tsx`, `frontend/src/components/dashboard/` |
| How the app is served | `frontend_serving.py` |

## Proof

`tests/test_frontend_serving.py`, `tests/test_websocket_diagnostics.py`,
`WebsocketTimeoutTests` in `tests/test_settings_boundary.py`, the connection tests
in `tests/test_admin_accounts.py`, and `npm test`, `npm run lint` and
`npm run build` in `frontend/`. No test draws a screen: look at it on the beta, at
computer and phone width.
