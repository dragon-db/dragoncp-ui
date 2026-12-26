# DragonCP Frontend Reference

Last updated: 2026-11-02
Primary files: `frontend/src/`, `frontend/package.json`, `frontend/components.json`, `frontend/vite.config.ts`, `frontend_serving.py`, `app.py`, `start.py`

## Purpose

A map of the browser app: what is built with, where things live, which hooks
talk to the backend, and which state is held outside React Query. Everything
below was read from the files it names.

For the visual conventions the app follows, see
[design-system.md](./design-system.md). For the endpoints these hooks call, see
[api.md](./api.md). For how the app fits with the Python backend, see
[system-overview.md](../architecture/system-overview.md).

## Tech Stack

Versions are the ranges declared in `frontend/package.json`.

| Category | Package | Range |
|---|---|---|
| Framework | `react` / `react-dom` | ^19.2.0 |
| Build tool | `vite` | ^7.2.4 |
| Language | `typescript` | ~5.9.3 |
| Styling | `tailwindcss` + `@tailwindcss/vite` | ^4.1.17 |
| Component primitives | `@base-ui/react` | ^1.0.0 |
| Component CLI | `shadcn` | ^3.6.2 |
| Routing | `@tanstack/react-router` | ^1.144.0 |
| Client state | `zustand` | ^5.0.9 |
| Server state | `@tanstack/react-query` | ^5.90.16 |
| HTTP client | `axios` | ^1.13.2 |
| WebSocket | `socket.io-client` | ^4.8.3 |
| Icons | `@tabler/icons-react` | ^3.36.0 |
| Toasts | `sonner` | ^2.0.7 |
| Fonts | `@fontsource-variable/` nunito-sans, space-grotesk, jetbrains-mono | ^5.x |
| Animation utilities | `tw-animate-css` | ^1.4.0 |

The app is dark-only. `frontend/index.html` pins `<html lang="en" class="dark">`
and there is no theme switcher. `next-themes` is still listed as a dependency
but nothing in `src/` imports it; `components/ui/sonner.tsx` hard-codes
`theme="dark"` with a comment saying it does so because the app pins the class.

### Dev server

`npm run dev` sets `DRAGONCP_BACKEND=dev` and serves on port 5173.
`vite.config.ts` proxies `/api` and `/socket.io` (with `ws: true`) to a named
backend: `dev` is `http://localhost:5050`, `prod` is `http://localhost:5000`
(the live gunicorn service — writes hit real data). `DRAGONCP_BACKEND_URL`
overrides both. The chosen target is printed at startup. `npm run dev:prod`
picks `prod` and pins port 5181.

### Production serving

`npm run build` writes the production application to `frontend/dist/`. Flask
serves that directory same-origin with `/api` and `/socket.io`; extensionless
client routes fall back to `index.html`, while API paths and missing assets
retain real HTTP errors. Hashed `/assets/*` files are immutable for one year and
the shell is not cached. `./start.sh` rebuilds when the output is absent or
older than the source; the example systemd unit requires a build before start.
See [Legacy UI retirement](../operations/legacy-ui-retirement.md) for the
cutover, validation and rollback contract.

## Base UI, not Radix

The shadcn components in this project wrap `@base-ui/react` primitives. The two
libraries differ in how a component hands its rendering to a child element:
Radix uses an `asChild` prop, Base UI uses a `render` prop.

Three triggers accept `asChild` as a compatibility shim and convert it to Base
UI's `render` internally — `DialogTrigger` (`components/ui/dialog.tsx`),
`AlertDialogTrigger` (`alert-dialog.tsx`) and `DropdownMenuTrigger`
(`dropdown-menu.tsx`). Nothing else in `components/ui/` accepts `asChild`;
everywhere else, including router links inside sidebar buttons, uses `render`
directly (`render={<Link to={...} />}`).

## Project Structure

```
frontend/
├── src/
│   ├── components/
│   │   ├── activity/       # person-versus-automation badge
│   │   ├── auth/           # login, password change and forced-change gate
│   │   ├── backups/        # shared version card and side-by-side file compare
│   │   │                   #   (version-card, version-compare), unified Backups
│   │   │                   #   browser (index-view, index-bits, version-facts,
│   │   │                   #   index-check), Review tab (review-view,
│   │   │                   #   leftovers-dialog), runs and the run pop-up,
│   │   │                   #   storage breakdown, auto-delete and upcoming
│   │   │                   #   auto-delete preview (auto-delete,
│   │   │                   #   upcoming-deletes), restore, delete and
│   │   │                   #   keep-newest pop-ups (keep-newest),
│   │   │                   #   and Backups panel/pop-up in Explore
│   │   ├── dashboard/      # system-ticker, storage-strip, transfers-panel,
│   │   │                   #   webhook-rail, disk-utils, storage-dialog,
│   │   │                   #   remote-breakdown
│   │   ├── dry-run/        # dry-run-report (view, summary, dialog)
│   │   ├── explore/        # library-tree, contents-table, explore-bits, plan
│   │   │                   #   and repair dialogs
│   │   ├── integrations/   # connector form and icon, destinations, routing,
│   │   │                   #   delivery log, library/queue/history panels,
│   │   │                   #   scanner-status
│   │   ├── layout/         # app-layout, app-navbar, app-sidebar, mobile-nav,
│   │   │                   #   page-header, page-tabs, section-card,
│   │   │                   #   stat-tiles, list-controls, realtime-status,
│   │   │                   #   backend-unavailable-overlay
│   │   ├── pages/          # dashboard, transfers, webhooks, pipeline,
│   │   │                   #   pipeline-run, notifications, explore, backups,
│   │   │                   #   activity, integrations, settings
│   │   ├── pipeline/       # pipeline-bits, stage-flow, stage-detail, run-stages, sync-row, sync-sheet, alert-card
│   │   ├── settings/       # the five Settings tabs, their shared rows, fast transfers, WebSocket diagnostics, backend log
│   │   ├── transfers/      # transfer-bits, transfer-detail, transfer-logs,
│   │   │                   #   simulation-panel, confirm-dialog
│   │   ├── webhooks/       # webhook-bits, episode-details, auto-sync-panel,
│   │   │                   #   filename-diff, rename-verify-report
│   │   └── ui/             # shadcn components over Base UI primitives
│   ├── hooks/              # data hooks + runtime controller
│   ├── lib/                # api client, api types, formatting, grouping, utils
│   ├── routes/             # TanStack Router file-based routes
│   ├── services/           # socket.ts (Socket.IO client)
│   ├── stores/             # auth.ts, runtime.ts, socket-diagnostics.ts (Zustand)
│   ├── index.css           # brand tokens, theme variables, toast styling
│   └── main.tsx            # app entry point
├── components.json         # shadcn configuration
├── index.html              # pins class="dark"
├── package.json
└── vite.config.ts
```

Two files are left-over scaffolding rather than part of the running app:
`src/App.tsx` and `src/components/component-example.tsx` (which imports
`src/components/example.tsx`). `main.tsx` renders the router directly and never
imports `App.tsx`, and no route references `ComponentExample`.

## Routes

```
routes/
├── __root.tsx              # QueryClientProvider, Toaster, devtools (not on mobile)
├── index.tsx               # redirects to /dashboard or /login
├── login.tsx               # login page, redirects away when authenticated
├── _authenticated.tsx      # auth guard + AppLayout + useRuntimeConnection()
└── _authenticated/
    ├── dashboard.tsx       → components/pages/dashboard.tsx
    ├── transfers.tsx       → components/pages/transfers.tsx
    ├── webhooks.tsx        → components/pages/webhooks.tsx
    ├── notifications.tsx   → components/pages/notifications.tsx
    ├── backups.tsx         → components/pages/backups.tsx
    ├── activity.tsx        → components/pages/activity.tsx
    ├── settings.tsx        → components/pages/settings.tsx (`?tab=index` redirects to /media-index)
    ├── media-index/
    │   └── index.tsx       → components/pages/media-index.tsx (`?tab=titles|files`, `?title=`, `?q=`)
    ├── remote-space/
    │   └── index.tsx       → components/pages/remote-space.tsx
    ├── pipeline/
    │   ├── index.tsx       # redirects to /transfers (the page was retired 2026-10-06)
    │   └── $runId.tsx      # redirects to /transfers?sync=<run id>
    ├── integrations/
    │   ├── index.tsx       # redirects to /integrations/discord
    │   └── $connector.tsx  → components/pages/integrations.tsx
    └── media/
        ├── index.tsx       # redirects to /media/movies
        └── $type.tsx       → components/pages/explore.tsx (movies, tvshows, anime); with `?view=local` → components/explore/local-view.tsx (`?path=`)
```

`media-index/index.tsx` is a folder index, not `media-index.tsx`: the route
generator names a `media-index.tsx` file and `media/index.tsx` the same
(`AuthenticatedMediaIndexRoute`) and the build fails on the duplicate.

`pipeline/$runId.tsx` and `integrations/$connector.tsx` key their page on the
parameter, so moving to a related sync starts from that sync's own stages, and
moving to another connector does not carry a half-typed form across.

`_authenticated.tsx` reads the auth store in `beforeLoad` and redirects to
`/login` when there is no token. It is also the single place
`useRuntimeConnection()` is mounted, so the socket lifecycle and backend-health
tracking run once for the whole signed-in app rather than per page.

`routeTree.gen.ts` is generated by `@tanstack/router-vite-plugin`; do not edit
it by hand.

## Custom Hooks

All hooks live in `src/hooks/`. Everything except `use-media-query`,
`use-mobile`, `useDebouncedValue` and the runtime pair wraps TanStack Query
around the Axios client in `lib/api.ts`.

| File | Exported hooks |
|---|---|
| `useActivity.ts` | `useActivity`, `useActivityFilters`, `useActivityForTarget` |
| `useAuth.ts` | `useLogin`, `useLogout`, `useChangePassword`, `useVerifyAuth`, `useAuthStatus` |
| `useBackups.ts` | `useBackupsOverview`, `useBackupTitles`, `useBackupSeasons`, `useBackupSlots`, `useBackupSlot`, `useNewestVersions`, `useUnsortedBackups`, `useBackupCapture`, `useCompareVersion`, `useBackupsForMedia` (kept versions of one title, for Explore), `useRestore`, `useUndoRestore`, `useBackupRuns`, `useBackupRun`, `useBackupRunEvents` (the `backup_run` and `backup_run_event` socket events), `useBackupCatalogue`, `useBackupCoverage`, `usePinCapture`, `useDeletePreview`, `useDeleteBackups`, `useRetentionRule`, `useSaveRetention`, `useRetentionPreview`, `useRetentionApply` (sends the previewed ids as `approved`), `useAutoDeleteQueue` (what auto-delete removes next, from the server), `useRebuildIndex`, `useBackupIndex` (every version with its files and restore link: an infinite query, 60 titles a page, filtered and sorted on the server; `hasMore`, `fetchMore`), `useSameSlotVersions` (the other kept versions of one version's movie or episode), `useKeepNewestPreview` and `useKeepNewestApply` (keep the newest N of the ticked versions; the preview is never served from an old answer), `useBackupReview` (what needs a look, and leftovers), `useCheckBackupIndex` ("Check now"), `useRemoveLeftovers`, `useBackupHistory`, `useUnseenRetention` (plus the `markRetentionSeen` helper). A restore is a Backup Engine run, not a transfer |
| `useConfig.ts` | `useSettings`, `useUpdateSettings`, SSH/runtime/disk diagnostic hooks, `useWebSocketStatus`, `useBackendLogs`, `useDownloadBackendLogs` |
| `useConnectors.ts` | `useConnectors`, `useConnector`, `useSaveConnector`, `useCheckConnector`, `useNotificationCatalogue`, `useSaveRoutes`, `useAddTarget`, `useUpdateTarget`, `useDeleteTarget`, `useTestTarget`, `useDeliveries` |
| `useExplore.ts` | `useExploreTree`, `useExploreRefresh`, `useExploreSeason`, `useExploreHistory`, `useExploreRepairPlan`, `useExploreRepair`, `useExplorePlan`, `useExploreDryRun`, `useExploreExecute`, `useExploreLibraries` |
| `useLiveTransferActivity.ts` | `useLiveTransferActivity` — unified view of every active/pending/waiting transfer and sync across all nine stages (`useActiveTransfers` + `useSyncRuns({ state: "live" })` + `useSyncCatalogue`, pure aggregator in `lib/live-transfer-activity.ts`) |
| `useMediaLibrary.ts` | `useLibrary`, `useLibraryTitle`, `useLibraryHistory`, `useRefreshLibrary`, `useLibraryQueue`, `useSyncLibraryItem` — the Sonarr and Radarr Library, Queue and History tabs, `useLibraryTitle` for the series pop-up behind a card (`/library/<source>/<external_id>`), and `useLibraryTitleHistory` for its History tab |
| `use-media-query.ts` | `useMediaQuery` — follows any CSS media query, no network |
| `use-mobile.ts` | `useIsMobile` — viewport breakpoint check, no network |
| `useRemoteTransfer.ts` | `useRemoteTransferStatus`, `useRemoteTransferAction`, `useDetectAddress` — the fast-transfers panel |
| `useRuntime.ts` | `useRuntimeController`, `useRuntimeConnection` |
| `useSimulation.ts` | `useSimulationStatus`, `useStartSimulation`, `useStopSimulation`, `useCleanupSimulation` (plus the `busyConflictFrom` helper) |
| `useSync.ts` | `useSyncCatalogue`, `useSyncRuns`, `useSyncRun`, `useSyncRunAction`, `useAlerts`, `useAlertSummary`, `useAlertAction`, `useSchedulerJobs`, `useRunJob` (plus the `isLiveState` helper) — the sync engine, the Notifications page and the scheduler |
| `useTransferPosters.ts` | `useTransferPosters` |
| `useDebouncedValue.ts` | `useDebouncedValue` — holds a value back until typing settles, no network |
| `useTransfers.ts` | `useActiveTransfers`, `useAllTransfers`, `useTransferStatus`, `useTransferLogs`, `useQueueStatus`, `useStartTransfer`, `useCancelTransfer`, `usePauseTransfer`, `useResumeTransfer`, `useRestartTransfer`, `useDeleteTransfer`, `useBulkDeleteTransfers`, `useCleanupTransfers` |
| `useWebhooks.ts` | `useWebhookNotifications`, `useBulkDeleteNotifications`, `useRenameNotifications`, `useRenameNotificationDetails`, `useDeleteRenameNotification`, `useVerifyRenameNotification`, `useWebhookNotificationDetails`, `useWebhookNotificationJson`, `useTriggerWebhookGroupSync`, `useTriggerWebhookSync`, `useMarkWebhookComplete`, `useDeleteWebhookNotification`, `useWebhookDryRun`, `useWebhookSettings`, `useUpdateWebhookSettings`. The Discord hooks left with the Discord endpoints in 2.3.0 |

Three of these are worth knowing about before changing anything:

- **`useRuntimeConnection`** is the app's realtime engine, mounted once in
  `_authenticated.tsx`. It mirrors backend reachability and SSH state into the
  runtime store, reads the idle timeout from `WEBSOCKET_TIMEOUT_MINUTES` in app
  config, opens the socket when realtime has been requested, binds the
  transfer, webhook and rename events to a toast and a query invalidation and
  the sync engine's three events to throttled refreshes (see
  [Socket Service](#socket-service)), tracks user activity (click, keydown,
  submit, touchstart, throttled to once per 1.5 s), and every 15 s
  checks the idle clock. On timeout it first asks `/transfers/active`: if
  transfers are running it keeps the session alive and says so, otherwise it
  disconnects and tells the user polling continues.
- **`useRuntimeController`** is the read/act side used by the header status
  popover: current connection state, minutes remaining, and
  `enableRealtime` / `disableRealtime` / `reconnectRealtime` / `extendSession`.
- **`useTransferPosters`** builds a transfer-id → poster-URL map by joining the
  webhook notification list (transfers carry no artwork of their own). It reuses
  the notifications query, so it costs no extra request, but it only sees the 50
  most recent notifications — an older transfer falls back to the placeholder,
  and a hand-started transfer has no artwork anywhere.

Polling intervals set in `useTransfers.ts`: active transfers every 5 s while
any transfer is active or realtime is disconnected, otherwise every 15 s
(`activeTransfersPollMs` in `lib/poll-interval.ts`; the list is mounted on
every page, and while realtime is connected a new transfer refreshes it at
once, so the poll is only a floor), queue status every 5 s, a single
transfer's status every 2 s, and a transfer's logs every 2 s
but only when the caller passes `live` (rows poll their own log only while open
and running).

Polling intervals set in `useSync.ts`: one run every 2.5 s while its state can
still change (`held`, `waiting`, `checking`, `queued`, `transferring`, `paused`,
`finishing` — `isLiveState`) and not at all once it has finished; a page of runs
every 4 s while any run on it is live, otherwise every 15 s; the alert lists and
the open-alert summary every 30 s; scheduler jobs every 3 s while one is running,
otherwise every 30 s. The catalogue is fetched once (`staleTime: Infinity`).
A run or alert action invalidates the `sync`, `alerts`, `transfers` and
`webhooks` queries when it settles; running a job invalidates `scheduler`,
`sync` and `alerts`.

## Stores (Zustand)

Three stores, all in `src/stores/`.

| Store | File | Holds |
|---|---|---|
| `useAuthStore` | `stores/auth.ts` | `token`, `refreshToken`, `user`, `isAuthenticated`, `expiresAt`; actions `login`, `logout`, `updateToken` |
| `useRuntimeStore` | `stores/runtime.ts` | backend reachability, SSH state, and the whole realtime/socket session |
| `useSocketDiagnostics` | `stores/socket-diagnostics.ts` | this browser's live connection as the Logs tab shows it: current transport, connection id, reconnect count, and the last 12 connection events, written by `services/socket.ts` |

`auth.ts` persists through Zustand's `persist` middleware under the localStorage
key `dragoncp-auth`, and all five fields are persisted. It also exports two
helpers used outside React: `isTokenExpired()` (true when under five minutes
remain, or when there is no expiry at all) and `shouldRefreshToken()` (true when
under thirty minutes remain).

`runtime.ts` is not persisted — it is rebuilt each load. It holds
`backendReachable` / `backendError`, `sshConnected`, the socket session
(`realtimeRequested`, `socketConnected`, `socketError`, `lastActivityAt`,
`timeoutMinutes`, `wasAutoDisconnected`, `configChanged`) and the "what just
happened" ticker (`liveActivityType`, `liveActivityMessage`, `liveActivityAt`,
where the type is one of `transfer`, `webhook`, `rename`, `info`).

Its important piece is `connectionState`, a single derived value the UI reads
instead of combining flags itself. Every setter recomputes it, in this order:

| State | When |
|---|---|
| `config-changed` | settings changed since the session started (checked first, even while connected) |
| `connected` | socket is connected |
| `auto-disconnected` | the session was dropped for inactivity |
| `idle` | realtime has never been requested — the app is in polling mode |
| `disconnected` | requested, not connected, and a socket error is recorded |
| `connecting` | requested, not connected, no error yet |

`components/layout/realtime-status.tsx` maps these six states to the label, dot
colour and wording shown in the header pill and its popover.

## Socket Service

`services/socket.ts` owns one lazily created Socket.IO client. It does not
autoconnect; `connectSocket()` refuses to run without an auth token and attaches
the token as `auth`. The URL comes from `VITE_WS_URL` or the page origin.
Transports are `polling` then `websocket` with upgrade enabled, and reconnection
is unlimited with a 1–15 s backoff.

Typed subscription helpers, each returning an unsubscribe function:

| Helper | Socket event |
|---|---|
| `onTransferUpdate` | `transfer_progress` |
| `onTransferComplete` | `transfer_complete` |
| `onTransferQueued` | `transfer_queued` |
| `onTransferPromoted` | `transfer_promoted` |
| `onWebhookReceived` | `test_webhook_received` |
| `onWebhookCaptured` | `webhook_received` |
| `onRenameWebhookReceived` | `rename_webhook_received` |
| `onRenameCompleted` | `rename_completed` |
| `onTransferLogs` | `transfer_logs` (room-scoped; see below) |
| `onSyncRunUpdated` | `sync_run_updated` |
| `onSyncRunEvent` | `sync_run_event` |
| `onAlertsChanged` | `alerts_changed` |

Also exported: `disconnectSocket`, `destroySocket`, `getSocket`,
`reAuthenticateSocket`, `subscribeTransferLogs` / `unsubscribeTransferLogs`
(join and leave a transfer's log room, replayed on reconnect),
`sendActivityPing` (emits `activity`) and `isSocketConnected`.

`useRuntime.ts` binds eleven of these; `onTransferLogs` and the log-room
subscriptions belong to the Transfers page, which patches an open row's log
from them. There is no `onTransferError`: a failure arrives as
`transfer_complete` with `status: "failed"`.

The sync engine's three events are bound as refresh hints, never as data:

- `sync_run_updated` invalidates the run lists (`["sync", "runs"]`) and that
  run (`["sync", "run", run_id]`); `sync_run_event` invalidates the run. Each of
  those keys refreshes at most once every 1.5 s, because one step of a run emits
  several events; the polling in `useSync.ts` catches anything a skipped event
  carried.
- `alerts_changed` writes its counts straight into the `["alerts", "summary"]`
  cache — the bell and the sidebar update at once — and invalidates the alert
  lists. When the open count rises above what the cache held, it raises a
  warning toast, "Something needs a person — see Notifications.", and stores the
  same sentence as the runtime store's latest live activity.

## Layout Shell

`components/layout/app-layout.tsx` wraps every signed-in page: a
`SidebarProvider` carrying the ambient background, the sidebar, then an inset
containing the navbar, the scrolling `<main>` (capped at 1920px except on Media index), and the mobile
bottom nav as a flex sibling rather than a fixed overlay. It also mounts
`BackendUnavailableOverlay`, shown when the runtime-status query errors or the
store says the backend is unreachable, with a retry that refetches.

| Component | What it is |
|---|---|
| `app-sidebar.tsx` | Four groups — Workspace (Dashboard, Transfers, Webhooks, Notifications), Library (Browse Media → Movies, TV Shows, Anime; Media index, flat beside it since 2026-11-29; Backups, moved here from System in 2.4.6; Remote space since 2.4.0), Integrations (one entry per connector the server lists, hidden until that list arrives, with a dot on each one switched on, and on Seerr an amber count of waiting requests plus open issues instead of the dot), System (Activity, Settings) — plus the desktop-only frosted-glass `SidebarTransferDock` above the user footer when any transfer or sync is live. On desktop, Transfers carries a live count pill; Notifications carries an amber count of open alerts (`useAlertSummary`, capped at "99+"). Workspace had a Pipeline entry from 2026-10-05 to 2026-10-06; syncs now live on Transfers |
| `app-navbar.tsx` | Breadcrumb from a prefix path table, the live metrics pill (realtime status, Active, Queued), `NavbarTransferTrigger` + `NavbarTransferSheet` (progress-ring pill shown on both desktop and mobile and attached live-transfers sheet anchored flush to the navbar's bottom hairline — full-width on mobile, docked top-right on desktop), the bell and settings links, and a version badge. The bell links to Notifications and shows a dot while any alert is open; until 2026-10-05 it linked to Webhooks and lit for pending webhooks |
| `live-transfer-indicator.tsx` | `NavbarTransferTrigger` (SVG progress ring + transfer icon + live progress readout pill on desktop and mobile), `NavbarTransferSheet` (elevated neutral graphite sheet flush with the navbar bottom border listing every live transfer/sync across all stages with inline Pause/Resume), and `SidebarTransferDock` (desktop-only frosted-glass progress card pinned in `SidebarFooter`) |
| `mobile-nav.tsx` | Bottom bar below `md`: Home, Transfers, Webhooks and a Menu button that opens the sidebar sheet, which is where Notifications lives on a phone; counts come from all live transfers/syncs (`useLiveTransferActivity`) and pending webhook notifications |
| `realtime-status.tsx` | The connection popover — state, session minutes, active WebSocket count, and enable/extend/disable/reconnect |
| `page-header.tsx` | Page title, optional description, optional controls. The controls sit on the title's row at every width, phone included; the description goes under both. `PageHeaderMenu` is the phone-only "⋯" for a header's less frequent actions, in words (since 2.3.2: on a phone, Transfers' Remove duplicates and Backups' Retention and Rebuild index live there, Refresh and Webhooks' Auto-sync show as icons) |
| `page-tabs.tsx` | `PageTabsList` — the in-page section switcher |
| `section-card.tsx` | `SectionCard` (bordered card with a label row, optional toolbar) and `SectionEmpty` |
| `stat-tiles.tsx` | `StatTiles` — the four-numbers row a page opens with |
| `backend-unavailable-overlay.tsx` | Full-screen "backend is down" state with retry |

## Explore Page

`components/pages/explore.tsx`, served at `/media/$type`. It replaced the old
`media-browser.tsx`, which is gone; the endpoints it used still exist but
nothing in the app calls them.

Unlike every other page it is **full-bleed**: `AppLayout` detects a `/media/`
route and drops the page padding and the max-width cap, because the layout is a
library browser that uses the full window. It starts with one list. Opening a title makes room for its contents and actions.

| Pane | Component | Holds |
|---|---|---|
| Library | `explore/library-tree.tsx` | Remote titles and expandable seasons. The narrow list puts counts below titles and keeps the season status beside the name |
| Contents | `explore/contents-table.tsx` | `SeasonRows` when a series is open, `EpisodeRows` when a season is |
| Actions | `Inspector` (in `explore.tsx`) | What is selected, what can be done to it, History and Backups |

Below `lg` (64rem) the title list and contents take turns. The path wraps,
and the back arrow returns to the list. At `2xl` (96rem) the actions sit
beside the contents. Below that, **Actions** opens a dialog that sits at
the bottom on phones. A selection bar reserves its own space below the
files. The Remote view uses `useMediaQuery` to open the dialog when a
movie file is picked and the panel is off screen.

Supporting modules:

| File | Purpose |
|---|---|
| `explore/view-switch.tsx` | Shared toolbar for library, server, search, filters, sort and refresh. Filter buttons become a menu when space runs out. Also provides Expand all for both trees |
| `explore/inspector-bits.tsx` | Shared summary fields and action buttons for both views, including disabled reasons and destructive actions |
| `explore/row-menu.tsx` | Right-click menus for both views. `RowMenus` wraps a view and draws its one menu; `MenuTarget` makes an element answer a right click with a `MenuSpec` read at that moment; `MenuItems` draws a spec in that menu or in a row's ⋯; `MenuScrollArea` is a list whose empty space has a menu too. `Row` and `TableShell` in `contents-table.tsx` take a `menu` |
| `explore/use-explore-viewport.ts` | Tracks the visible area while Explore is open. Shared CSS variables size the library and its portaled dialogs above phone keyboards. After a resize, the active field scrolls into view inside its pane. |
| `explore/explore.css` | Container queries for the toolbar, title rows and file list. Narrow file lists stack row details below names even on a wide screen. Phone dialog layout. Below `lg` the path is one line (`.ex-crumb`: the open folder whole, its parent shortened, the library hidden) and Local shows its folder search (`.ex-find`) |
| `explore/explore-bits.tsx` | `StatusBadge`, `EpisodeLabel`, `CountChips` |
| `explore/file-details-dialog.tsx`, `explore/file-details.css` | What’s inside. Local reads a single file. Remote lines up the two copies by language and occurrence, with sticky server headings and a shared bitrate scale. |
| `explore/plan-dialog.tsx` | The review step, the dry-run card, the typed override |
| `lib/explore-types.ts` | Every shape the endpoints return |
| `lib/explore-format.ts` | `formatBytes`, `formatWhen`, `formatAge` |
| `index.css` | `.explore-*` lines connecting Remote seasons and Local folders to their parents |

The page is keyed on the media type in `routes/_authenticated/media/$type.tsx`,
so switching library discards the open series, season, expanded rows and ticks
rather than carrying a TV series into Anime.

Behaviour and endpoints: [`../features/explore/README.md`](../features/explore/README.md).

## Remote Space Page

`components/pages/remote-space.tsx` (2.4.0): summary cards, the list of
seasons and films on the remote server, a selection bar that rises when
something is ticked, and one pop-up. What the page does and why is in
`../features/storage/remote-space.md`.

Since 2.4.1 the page has two tabs, **Library** and **Leftover downloads**. The
tab is in the address (`/remote-space?tab=downloads`, validated by the
route's `validateSearch`), so the dashboard and the Integrations pages link
straight to it. Leftover downloads is
`../features/storage/leftover-downloads.md`.

| File | What it is |
| --- | --- |
| `components/remote-space/review-pop.tsx` | The one pop-up (Base UI Dialog; a bottom sheet under 760 px): the review, then the live run, then the result. Since 2.4.1 the Library review lists, under each item, the downloads that hold it and whether each would be removed or kept, each with its own tick box since 2.4.4 (unticked each time the pop-up opens; the box under the list ticks all), its tracker, private or public, ratio, uploaded and whether it seeds; the run view then shows a fifth step. It keeps the password and typed titles in its own state and drops them when it closes. A season in the `titles` state lists each old and new name with **Apply N titles first** (`useSpaceRename`), which runs the review again when it has renamed |
| `components/remote-space/leftover-downloads.tsx` | The Leftover downloads tab: notes (no client, not measured, a client's problem, folders left out), three summary cards (what can be freed, the one-tap pick of leftovers over 90 days old, the measurement with **Measure now**), a client switch, state chips, the list and its own selection bar. A private torrent's row is greyed and has no tick box |
| `components/remote-space/downloads-review.tsx` | The review for downloads, rendered inside `review-pop.tsx` when the pop-up is opened with `{kind: "downloads"}`: each download read again, what is left alone and why, the password, then the same live run view |
| `hooks/useDownloads.ts` | The list (`["downloads"]`, refetched on the `downloads_changed` socket event), refresh, measure, review and remove, and `["downloads", "details", key]` for the pop-up (asked again every 10 s while a torrent's is open, never in a hidden tab) |
| `components/remote-space/download-details.tsx` | The details pop-up of one download (2.4.4): right now, uploaded, seeded for, others on it; tracker name, health and who says it is private; the other torrents on the same files with **Tick all N on these files**. Reads only. Also `PrivacyMark`, the private or public mark the rows and reviews share |
| `lib/units.ts` | `formatSize`, `formatBytes`, `formatSpeed`, `formatDuration`: binary units, as the clients count. `formatDuration` is empty for no time at all. Imports nothing, so Node can test it (`lib/units.test.ts`); `dashboard/disk-utils.ts` re-exports `formatSize` from here |
| `lib/downloads-types.ts` | The shapes for the list, the review, a holder row and the dashboard's breakdown |
| `components/remote-space/vocab.ts` | State labels, list order, and `smallPoster`, which swaps Sonarr's and Radarr's full-size poster address for the image host's small one (the row falls back to the full one, then to a plain tile). Also the words the Leftover downloads tab and its pop-ups share: `seedingWords`, `uploadingNow`, `privacyWords`, `trackerLabel`, `torrentFacts` and `torrentRecord` (the facts without what it is doing now). Imports nothing that needs a browser; tested by `vocab.test.ts` |
| `components/remote-space/remote-space.css` | Scoped to `.rs`, `.rs-pick` and `.rs-pop`, tokens `--rs-*`, same sizes as Media index |
| `hooks/useRemoteSpace.ts` | The list (`["remote-space"]`), the seeding read, review, rename, delete, and `useSpaceJob`, which follows a run on the `remote_space_job` socket event with a 3-second poll behind it |

## Explore: Local View

`components/explore/local-view.tsx` (2.4.3): managing the files on the media
server, inside Explore. What it does and why is in
`../features/storage/file-manager.md`.

There is no page or sidebar entry for it. `components/explore/view-switch.tsx`
draws a **Remote | Local** switch beside the library switch in both views, and
`routes/_authenticated/media/$type.tsx` picks the component: `?view=local`
renders `ExploreLocal`, anything else renders `ExplorePage`.
`?view=local&filter=titles` opens the Local view on Needs titles.

The two views split by purpose (operator, 2026-12-17). `ExplorePage` (Remote)
lists only titles the remote server has: it filters `NO_INFO` titles out of the
tree, has no Not on remote filter, and redirects a `?series=` link to a
`NO_INFO` title into the Local view. Repair and Edit tracks are no longer in
it; a nested-files strip or warning there says **Repair in Local** and
navigates to `?view=local&path=`. `ExploreLocal` lists every folder and holds
everything that reads or changes a local file.
The open folder is `?path=`, so the back button walks back up the folders and
a folder can be linked to. `ExploreLocal` is keyed on the library only, so
opening a folder keeps the tree as it was.

It is a separate component rather than a mode inside `explore.tsx` so that the
Local view runs none of Explore's remote queries: it works with the remote
server unreachable and never causes an SSH login.

At the library root, `LocalTree` handles both opening and picking titles.
Search and filters apply to the same rows as Select all. In an open folder,
`TableShell` holds the tool notices and file list. A new folder path resets
the scroll position so notices appear before the first file. The title list
stays mounted. A file inspection in Local shows only the media server's
copy and makes no claim about the remote copy.

| File | What it is |
| --- | --- |
| `components/explore/local-view.tsx` | The view: tree of titles (a title opens out to its folders with one listing request each), the open folder's table with tick boxes and a ⋯ menu per row, the actions panel, the clipboard bar, and the keys (`Ctrl+X`, `Ctrl+C`, `Ctrl+V`, `F2`, `Delete`, `Esc`). Ticks belong to one folder and are dropped when another opens |
| `components/explore/view-switch.tsx` | Shared library and server switches, search, filters, sort, refresh and actions dialog |
| `components/explore/use-local-tools.tsx` | `useLocalTools(library, onChanged)`: Repair, Edit tracks and What's inside for the Local view, with their pop-ups (`dialogs`), state and the follow-up of a track edit job. It builds the `ExploreEpisode` and `TrackEditScope` those pop-ups read from Local view rows (`local_path` is the row's path inside the library). `busy` is true while one is open, so the page's keys stand down |
| `components/explore/track-edit-dialog.tsx`, `track-edit.css` | Edit tracks keeps the options and preview mounted together. On narrow screens the switch shows one at a time, with Apply on the preview. Each pane scrolls independently. |
| `components/explore/use-title-renames.tsx` | `useTitleRenames(mediaType, onRenamed?)`: episode titles for TBA files, used by both views. The last title check, the review of one series or season folder, the TMDB link, Apply all ready, and their three pop-ups |
| `components/explore/tool-banners.tsx` | `NestedBanner`, `TitlesBanner`, `TitlesLibraryStrip`: the strips above a file list, drawn by both views. `NestedBanner` takes the button's words (`action`), which the Remote view sets to "Repair in Local" |
| `stores/file-clipboard.ts` | What was cut or copied (zustand, in memory). It survives a change of folder, library or view, and is gone on reload. Nothing on the disk changes until a paste is reviewed and run |
| `components/local-files/files-pop.tsx` | The one pop-up (Base UI Dialog; a bottom sheet under 760 px), in three steps: type a name (rename, new folder), the review, the live run and its result. A paste opens straight on the review. The review is a query keyed by the request, never cached; a `REVIEW_CHANGED` refusal reads it again. It keeps the typed name and the password in its own state and drops them when it closes. A delete's review has a two-way choice, **Move to Backups** (the default) or **Delete for good**; choosing one changes the request (`for_good`), which is a new review. Warnings come in two blocks by `level`: `warn` in an amber block above the steps (red, with the typed-name box, for a delete for good), `note` in a plain "Good to know" block under them |
| `components/local-files/upload-pop.tsx` | The upload pop-up (same shell and classes as `files-pop.tsx`): choose files (a hidden file input with no `accept`, so a phone's picker greys nothing out; files dropped on the page or the pop-up), the server's verdict on each (a debounced review query keyed by names, never cached), then one `PUT` per file with progress and **Stop** (an `AbortController`). While a file is on its way the pop-up cannot be dismissed and the page warns before unloading. Review rows keep warnings visible and expand for editing. A single companion opens automatically. Subtitle and audio rows get **Goes with**, **Language**, **Forced** and **Hard of hearing**, which build the **Saved as** name until it is typed by hand. Names wrap in a multiline field and are sent as a single NFC-normalised line |
| `components/local-files/picture-pop.tsx` | The picture preview (same shell as `files-pop.tsx`, classes `.pic-*`): one picture of the open folder with its pixel size, type and file size, and Previous / Next (or the arrow keys, heard in the capture phase because the dialog keeps arrow keys) through the folder's other pictures. The file comes as a blob through the API client, because an image address cannot carry the sign-in; the object URL is made when the blob arrives and revoked when the picture leaves. Swipe to browse when fitted, pan when zoomed. Opened from `local-view.tsx` using the picture button beside the filename, **Preview** in the row menus, a double click, or the space bar on the one ticked row |
| `lib/upload-names.ts` | Pure naming rules for the above: `companionName`, `readTags` (language and marks already in a file's name), `matchVideo` (pair a file with the episode of the same number), `langProblem` (`hi` is "hard of hearing" to Jellyfin, not Hindi). Tested by `lib/upload-names.test.ts` |
| `components/local-files/vocab.ts` | `sizeText`, which shows small files too (B, KiB) |
| `components/local-files/local-files.css` | Only what the pop-up adds, scoped to `.fm-pop` on top of `remote-space.css` |
| `hooks/useLocalFiles.ts` | `useLocalPicture` (one picture as a blob, key `["local-files", "picture", library, path]`, so a change on the disk refreshes an open picture; a refusal's sentence is read out of the blob). Uploads: `useUploadTypes` (the allowed kinds, cached for the session), `reviewUpload`, `sendUpload` (the file itself as the body, `application/octet-stream`). One folder (`["local-files", library, path]`, the previous folder kept on screen while the next loads), run, stop, and `useFilesJob`, which follows a run on the `local_files_job` socket event with a 2-second poll behind it. When a run ends the Local view also invalidates `["explore"]`, `["library"]`, `["backups"]` and `["storage"]` |
| `lib/local-files-types.ts` | The shapes for a folder, a plan, a run, the request, and `FileFacts` |

**What the Local view knows about a title.** `useLocalFacts(library)`
(`["local-files", "facts", library]`, so every invalidation of `["local-files"]`
refreshes it) reads `GET /file-manager/facts`: per title folder whether the
remote server has it (`true`, `false`, `null` for not known), nested files and
TBA episodes, each also per season folder. `marksAt(title, season)` in
`local-view.tsx` turns that, the title check (`useTitleStatus`) and the file
records' TBA counts into the markers on a row (`LocationIcon`, `NestedTag`,
`TitlesTag`), the filter counts, the strips above the file list and the
**Media tools** block of the panel. The cloud and disk icons appear on title
rows and filter buttons. Titles with unknown locations have no icon. The compact filter
menu keeps the text labels. The **On remote** and **Only here** filters
are offered only while the saved comparison can answer (`remote.known`,
`remote.fresh`). A rename of TBA episodes (`rename_completed`,
`rename_library_finished`), a repair and a finished track edit invalidate
`["local-files"]`. Keys added: `i` (What's inside, one video ticked) and `t`
(Edit tracks).

Remote and Local share the `ViewModes` control. Local offers it in folders
containing files. Only file rows in Compare use `CopyLocations` in the Copies
column. Remote offers **Quality from filenames** on demand for pairs with
different names or sizes. Remote has
both filenames on each comparison row. Local reads successful, non-invalidated
season queries already in memory for the title. It checks the local path, size
and modification time before reusing a result. A known local-only title also
establishes that its videos are local only. Otherwise a question mark on the
cloud means the remote location is unknown. This lookup makes no requests.

Paste after Cut sends `action: "move"`, paste after Copy sends `"copy"`, and
**Merge into this folder** sends `"merge"`, each with the clipboard's library
and paths as the source and the open folder as the target. When a run starts on
the open folder itself, the view steps out to the folder above. A wrong
password answers 403, because the API client signs the admin out on any 401.

## Media Index Page

`components/pages/media-index.tsx` (2.3.6 layout): three parts on one page
and one pop-up, all under `components/media-index/`.

| File | Holds |
| --- | --- |
| `needs-you.tsx` | The Needs you cards: one per task from `buildTasks` (`lib/media-index-tasks.ts`: check findings per library, split shows, titles to pick). CSS subgrid keeps each row's cards the same height with the button at the bottom right; `useBalancedColumns` evens out the columns (at least 21rem each) |
| `glance.tsx` | Shows and films (Scan folders), Video files (Index/Check files, Stop) and Space used |
| `library.tsx` | Titles (List table with sortable Name/Files/Size, or Posters with a sort menu) and Files, each through `useTitlePages` / `useFilePages` (100 at a time, Show more) with search, library and state chips |
| `task-pop.tsx` | A task's pop-up: the side-by-side rows and its one action; Record asks in the footer, posts through `useFileFix` and shows progress, then a done view with the next task |
| `pop.tsx` | `MediaIndexPop` (one Base UI dialog for every pop-up), the title and file pop-ups, and the TMDB pick |
| `context.ts`, `task-hooks.ts`, `bits.tsx` | The page's shared calls (open a pop-up, show titles, open files), task title lookup, posters and the TMDB link |
| `media-index.css` | The page's own styles, scoped under `.mi` and `.mi-pop` with `--mi-*` tokens so nothing touches the shadcn theme |

Focus returns to whatever opened a pop-up, or to the Needs you heading when
that card is gone after Record. The list view and sort live in
`localStorage` (`dragoncp.media-index.view` / `.sort`), read in try/catch.
The page lifts the app shell's 1920px cap (`app-layout.tsx`) so the cards use
a 4K screen. Lists poll every 3 s only while the scan or the index runs.
Labels and small helpers live in `lib/media-index-format.ts`. Behaviour:
[features/media-index](../features/media-index/README.md).

## Transfers Page

`components/pages/transfers.tsx`, built on the layout primitives above:
`PageHeader` → `PageTabsList` → `StatTiles` → `SectionCard` with rows that
expand in place. There are no detail dialogs; opening a row is the only way in.

| Tab | Shows |
|---|---|
| Activity | **Waiting to start** — syncs not at the queue yet (held, waiting with live next-check countdown and viewer-watching cue, checking), when there are any — then running, queued and paused copies with route-aware slot labels (`2 fast` / `3 SSH`) and `Pause all` / `Resume all` actions |
| History | Finished runs (each collapsed row showing duration and any failure or upgrade summary) — status filters (All, Completed, Failed, Stopped), search, paging and bulk delete — then **Closed without copying**: syncs that finished with nothing to copy or stopped before transferring (filterable by All, Stopped, Nothing to copy), 10 to a page |
| Simulate | Scenario launcher for the simulation tool |

A queued copy whose turn came while a file it replaces was being watched
(`queue_reason` `playback`, 2.4.5) shows the sentence that names the viewer on
its row and a **Go now** button beside it (`TransferActions.onGoNow`, which
sends the sync's go-now). The sync panel offers the same from the run's
`actions`.

The page also owns the **sync panel**: `?sync=<run id>` (the route's
`validateSearch`) opens `SyncSheet` over it, and closing it clears the
parameter. Rows on both sync lists, a transfer's **Webhooks, alerts and related
syncs**, an alert's **Open the sync**, an episode's **Open its sync** and the
auto-scanner card all link there. See
[syncs on the Transfers page](#syncs-on-the-transfers-page-and-notifications).

Supporting components in `components/transfers/`:

| File | Purpose |
|---|---|
| `transfer-bits.tsx` | `TransferStatusBadge`, `ProgressMeter`, `TransportBadge` (the route badge — **Fast**, **SSH** or **SSH fallback**; nothing while queued or for runs before routes were recorded; also on the dashboard's Active Transfers rows), `Chip`, `Fact`, `PathBlock` — the stage list's Transfer stage reuses several |
| `transfer-detail.tsx` | `TransferDetailPanel` and its `TransferActions` interface. Where a queued / started / completed `Timeline` used to be, **Pipeline** draws the transfer's sync with `RunStages` (Transfer stage facts off — the row already shows them) and any open alert as an `AlertCard`, fetched by `useSyncRun` only while the row is open |
| `transfer-logs.tsx` | `TransferLogConsole` — live rsync output; only lines that break rsync's repetitive rhythm are tinted. Also embedded in the sync panel's Transfer stage |
| `simulation-panel.tsx` | `SimulationPanel` scenario launcher and `SimulationBadge` |
| `confirm-dialog.tsx` | State-driven `AlertDialog` for stop/delete/cleanup/bulk delete |

`lib/transfer-progress.ts` holds the formatting and derivation: `formatBytes`,
`formatSpeed`, `formatEta`, `formatSizePair`, `formatDuration`,
`parseTimestamp`, `transferElapsed`, `parseProgressText`, `transferPercent`,
`isActiveStatus`.

Worth knowing when changing this page:

- **Realtime is opt-in.** The socket only connects when the user enables it, so
  a socket-only log would be frozen for anyone who has not. Open rows poll their
  own log while the transfer runs (`useTransferLogs` with `live`), and socket
  events patch the same query cache when realtime is on.
- **Progress events patch the cache rather than triggering a refetch.** They
  arrive several times a second per transfer; refetching per event meant one API
  round trip per rsync output line.
- **History is filtered, searched and paged on the server.** The tab requests
  `statuses=completed,failed,cancelled` so live rows never reach it, and the
  filter buttons pass a `status` rather than narrowing what arrived. Filtering in
  the browser could only ever find what the fetched slice contained, which is why
  "Failed" showed nothing while failures existed further back.
- **Who started it, the route and the sync come from the listing.** A row's
  "by …" fact, the detail's *Started by* badge, the route badge, the
  detail's *Route* fact and its **Pipeline** read `started_by_kind`,
  `started_by_name`, `transport` and `sync_run_id` from `/transfers/all` and
  `/transfers/active`. Until 2026-10-05 neither listing returned them, so every
  transfer said "not recorded" and the fast route never showed.
- **Restart shows the server's answer.** The toast is the endpoint's own
  message — "Restart requested: the safety check runs first, then the queue."
  — or its refusal. It used to say "Transfer restarted" or "Could not restart
  the transfer" whatever happened. (A restore made before 2.4.6 is listed here
  and refuses a restart; from 2.4.6 a restore is a Backup Engine run and is on
  the Backups page.)

## List Controls

`components/layout/list-controls.tsx` holds what the long lists need, so the
Transfers History tab and the Media sync tab are driven identically; the
Pipeline list uses its search, filter chips and pager too, and Notifications
its pager:

| Export | Purpose |
|---|---|
| `ListSearch` | Search box with a clear button; pair with `useDebouncedValue` |
| `FilterChips` | Status filters, each showing its own server-counted total |
| `ListPagination` | Position stated in records ("51–100 of 519"), page sizes 25/50/100, previous/next |
| `SelectionBar` | Appears once rows are picked: select page, select every match, clear, delete |
| `RowCheckbox` | Row tick that does not open the row it sits on |

Two distinctions these encode are worth keeping:

- **Select page and select-all-matching are separate actions.** The first takes
  the rows in view; the second means every record the filter finds, which the
  server re-evaluates at delete time rather than the browser shipping thousands
  of ids. Touching any single row cancels the broader claim.
- **Counts describe the record, not the page.** Filter chips and stat tiles read
  `status_counts` from the listing; tab badges read `unfiltered_total`, which
  ignores the search so a badge does not count down as someone types.

See [transfers](../features/transfers/README.md), [queue](../features/queue/README.md)
and [simulation](../features/simulation/README.md) for the backend side.

## Webhooks Page

`components/pages/webhooks.tsx` has two tabs, `Media sync` and `Renames`, each
with its own stat tiles. The media-sync tab filters by All, Completed, Pending,
Syncing, Manual (`MANUAL_SYNC_REQUIRED`) and Failed, each chip carrying its own
count, and uses the shared [list controls](#list-controls) for search, paging and
bulk delete.

Rows are grouped by season after paging, so a season split across a page
boundary appears on both pages; selecting a season row selects every arrival
inside it.

Supporting components in `components/webhooks/`:

| File | Purpose |
|---|---|
| `webhook-bits.tsx` | `MediaIcon`, `WebhookPoster`, `StatusDot`, `StatusBadge`, `MediaBadge` — shared by the page and the dashboard rail |
| `episode-details.tsx` | `EpisodeDetailPanel`, `EpisodeList` and the `EpisodeActions` interface |
| `auto-sync-panel.tsx` | `AutoSyncControl` |
| `filename-diff.tsx` | Old name over new name with only changed tokens tinted, plus a `−`/`+` gutter so the diff reads without colour |
| `rename-verify-report.tsx` | `RenameVerifyReport` and `RenameVerifyDialog` |

`lib/webhook-grouping.ts` is the shared logic: grouping notifications into
items (`groupNotifications`, `releaseGroups`, `episodeEntries`), status
vocabulary (`statusInfo`, `effectiveStatus`, `groupStatus`, `isSyncable`), sizing
(`fileBytes`, `seasonBytes`, `effectiveSize`, `formatSize`) and labels
(`mediaLabel`, `itemTitle`, `itemDetail`, `formatEpisodeRange`, `timeAgo`).
`lib/rename-diff.ts` holds `diffFilenames` and `episodeTagOf`.

**Manual, not Pending.** The backend never stores `MANUAL_SYNC_REQUIRED`: a
sync the safety check stopped, or a restart interrupted, leaves its
notifications `pending` with `requires_manual_sync` raised.
`effectiveStatus()` turns that pair into `MANUAL_SYNC_REQUIRED`, which
`statusInfo` labels **Manual**. Episode rows use it, and so does `groupStatus`,
so a movie row, a season row and the dashboard's webhook rail read Manual too —
unless another episode in the season is plainly `pending`, which ranks above it.
`EpisodeDetailPanel` opens with "Waiting for a person: <reason>" for such a
notification and with **Open its sync** for any notification carrying a
`sync_run_id`.

See [webhooks](../features/webhooks/README.md), [renames](../features/renames/README.md)
and [auto-sync](../features/auto-sync/README.md).

## Syncs on the Transfers Page, and Notifications

The sync engine's screens, all through `hooks/useSync.ts`. Syncs have no page
of their own: they are read on Transfers (see [Transfers Page](#transfers-page))
— inside a transfer's row, in the two sync lists, and in the sync panel. What
an operator sees is described in
[the sync engine](../features/sync-engine/README.md#screens). A Pipeline page
(`pages/pipeline.tsx`, `pages/pipeline-run.tsx`) existed from 2026-10-05 to
2026-10-06; its routes now redirect.

| Page | File | Route |
|---|---|---|
| Notifications — open and closed alerts | `pages/notifications.tsx` | `/notifications` |

Supporting components in `components/pipeline/`:

| File | Purpose |
|---|---|
| `pipeline-bits.tsx` | `StageNode` (a stage's round marker), `StageStatusBadge`, `StageStrip` (nine segments, each titled with its stage and outcome, the whole labelled for screen readers), `RunStateBadge`, `KindBadge`, `FactLine` |
| `run-stages.tsx` | `RunStages` — `StageFlow` and, under it, the `StagePanel` of the one stage picked; used in a transfer's row and in the sync panel. Until someone picks, the stage that is failed, refused, waiting or running is open (none for a clean run); picking the open stage again closes it |
| `stage-flow.tsx` | `StageFlow` — the nine stage cards, sized by a container query (`@container`: three across, five from `@lg`, nine from `@4xl`) because the same flow sits in a page-wide row and in a 42rem panel. Each card is a toggle (`aria-expanded`, `aria-controls` the panel); the picked one has a brand outline, the live one a tint and a pulsing dot, and from `@4xl` a rule joins each card to the next, green after a passed stage |
| `stage-detail.tsx` | `StagePanel` — one stage: its sentence, time and duration, its kind's note, its facts (Receive the linked webhooks; Identify, Ready check, Safety check and Transfer draw theirs) and its log lines (the last 200). The Transfer stage embeds `TransferLogConsole` from `components/transfers/transfer-logs.tsx`, polled every 2 s while rsync runs; `showTransferFacts={false}` leaves that out inside a transfer's row. Its anchor is `stage-<run id>-<stage>` (`stageAnchor`), since several runs can be open at once. Replaced `stage-list.tsx`, an accordion of all nine, on 2026-10-07 |
| `sync-row.tsx` | `SyncRow` — one run without a transfer row, for **Waiting to start** and **Stopped before copying**: title, kind, state, `StageStrip`, the sentence, facts, and **Sync now** / **Go now** for a held or waiting run |
| `sync-sheet.tsx` | `SyncSheet` — the sync panel: header with the run's actions, the state callout, its alerts, `RunStages`, webhooks linked, its transfer and related runs (each opens in the panel) |
| `alert-card.tsx` | `AlertCard` — one alert with the buttons its `action_buttons` name, a confirm before `sync_anyway`, and **Open the sync**, which opens the sync panel on Transfers (left out inside the panel) |

`lib/pipeline.ts` holds the pipeline vocabulary that is not a component, so
`pipeline-bits.tsx` exports components only, as fast refresh needs: the tone
classes (`TONE_BADGE`, `TONE_TEXT`), the stage-status and run-state maps
(`STAGE_STATUS`, `stageStatusInfo`, `RUN_STATE`, `runStateTone`) and the words
for time (`formatSpan`, `sinceText`, `clockText`). `lib/sync-types.ts` mirrors
what `routes/sync_engine.py` returns (`SyncCatalogue`, `RunSummary`,
`RunDetail`, `StageDetail`, `RunEvent`, `RunWebhook`, `RunTransfer`,
`RelatedRun`, `RunActionResult`, `Alert`, `AlertList`, `AlertSummary`,
`SchedulerJob`). Neither repeats the stage or kind vocabulary: labels,
taglines and each kind's notes come from `GET /api/sync/catalogue`, so the
screen cannot describe a different pipeline from the one that ran.

Worth knowing when changing these pages:

- **A row's sentence depends on the state.** A live run shows
  `current_summary` — what its current stage last wrote — and falls back to
  `outcome_message`; a finished one shows `outcome_message` first. The panel's
  one-line callout does the same, without the fallback for a live run.
- **The open stages follow the run until someone chooses.** Until a stage is
  opened or closed by hand, the open set is recomputed from the run: its current
  stage while it is live, plus every stage `running`, `waiting`, `failed` or
  `refused`. The panel's body is keyed on the run, so a related sync starts
  from its own set.
- **The two sync lists ask for `copied=0`.** Waiting to start is
  `state=held,waiting,checking`, Stopped before copying
  `state=failed,cancelled,refused,interrupted` (fetched only while History is
  showing). A run's `transfer_id` cannot answer "did it copy": a retry carries
  the id of the copy it retries.
- **The Closed tab is one request** (`state=done,wrong,dismissed`).
- **Retry in the panel is the transfer restart** (`useRestartTransfer`); on
  success the panel refreshes the sync queries and switches to the new retry.
  Go now, Sync anyway and Cancel go through `useSyncRunAction`.
- **Only a 404 reads "No such sync".** Any other failed fetch reads "Could not
  load this sync" with the server's reason and a Try again button.

## Integrations Page

`components/pages/integrations.tsx`, at `/integrations/$connector`, draws a
connector's tabs from what it declares rather than from its name: a connector
that can notify (Discord) gets its destinations, **Routing**, Activity and its
settings tab; one that answers queries (Sonarr, Radarr) gets Library,
Queue, History and its settings tab. A connector that lists `views` gets those
tabs instead, then its settings tab: Jellyfin's are **Now playing** and
**Plays** (`VIEW_TABS` in the page; panels `integrations/now-playing-panel.tsx`
and `integrations/plays-panel.tsx`, words in `integrations/jellyfin-vocab.ts`,
data from `hooks/useJellyfin.ts`, types in `lib/jellyfin-types.ts`). Now
playing asks every 5 seconds while it is on screen; Plays every 30. Seerr's
are **Requests** and **Issues**, with the waiting and open counts on the tabs
from `useSeerrSummary` (panels `integrations/seerr-requests-panel.tsx`,
`integrations/seerr-issues-panel.tsx`, the "Change, then approve" dialog
`integrations/seerr-approve-dialog.tsx`, the webhook card on its Connection
tab `integrations/seerr-webhook-card.tsx`, words in
`integrations/seerr-vocab.ts`, data from `hooks/useSeerr.ts`, types in
`lib/seerr-types.ts`). `useSeerrLive` invalidates every `["seerr", …]` query
on the socket event `seerr_changed`; otherwise In progress refetches every 20
seconds and the rest every minute. Every change goes through a confirm.
**Routing** was named Notifications until 2026-10-05; that name now belongs to
the alerts page.

The tabs are `PageTabsList`, the same underlined bar as Transfers and Webhooks
(a segmented pill until 2026-10-07), with an icon each and the settings tab at
the far end. Destinations count their webhooks; Library counts its titles and
Queue its downloads, read through `useLibrary` and `useLibraryQueue` — the same
queries the panels make, so the Library count costs nothing extra. The queue is
only asked for once the library has answered. A connector with its own
`views` is never asked for a library or a queue.

On the Library tab each card is `group/card`, and `TitlePoster` takes
`interactive`: on hover or keyboard focus the picture eases in within its
frame, dims, a brand ring draws round it and an "Episodes" (or "Details") veil
fades in. The card itself does not move; until 2026-10-07 it lifted on hover,
which made the grid jump as the pointer crossed it.

The tab in view and an open title live in the address: the route's
`validateSearch` reads `?tab=` and `?title=` (a TVDB or TMDB id, kept a number
so the address has no quotes), and the tabs are controlled from it. A Library,
Queue or History row calls the page's `onOpenTitle`, which sets `?title=`;
`integrations/title-dialog.tsx` (`TitleDialog`, rendered once by the page)
opens over the list and clears it on close, so the list keeps its filters,
search, page and scroll. The dialog is the whole screen below `sm` and a
`max-w-3xl` panel above, with its own 44px close button. Inside, two tabs:

- **Episodes** reads `useLibraryTitle`, draws its header from the cached library
  list while that loads, and offers **Get** and **Replace** through Explore's
  own plan and execute hooks (`useExplorePlan`, `useExploreExecute`): one plan
  per season with the episode codes, a one-line confirmation built from the
  plan's counts, then the plan ids executed. A 409 "no browse session" from
  the plan is answered by `useSSHAutoConnect` and one retry.
- **History** reads `useLibraryTitleHistory` once the tab is opened. Each
  entry's mark is worked out on screen (`marksFor`): an import from the
  episode comparison already loaded (Not here yet, Different here, Here; only
  an episode's newest import), a failed download of an episode that is here
  anyway as Here anyway, and a failed or stopped sync that a newer finished
  sync of the same season covers as Done later. Everything / Not done is a
  local filter.

`title-sheet.tsx`, the side panel it replaced, and the episode strip and legend
in `library-bits.tsx` were removed on 2026-10-12. `PageTabsList` tabs are 44px
tall below `sm` and never shrink in a flex column (in the dialog, a long
History list squeezed the tab bar to 8px).

### The download clients' pages

qBittorrent lists the view `qbit_torrents` (**Torrents**); SABnzbd lists
`downloads` (**Downloads**, with its history on the same tab) and
`sab_problems` (**Problems**). Behaviour:
`../features/storage/download-clients.md`.

| File | What it is |
| --- | --- |
| `components/integrations/download-client-panel.tsx` | What both clients' pages share: `ClientDiskStrip`, the one-line **Disk** bar read from the `["downloads"]` list (on disk, leftover, in library, private or busy, when it was measured, a link to Leftover downloads), and `ClientHealthWarnings` |
| `components/integrations/qbittorrent-torrents-panel.tsx` | qBittorrent's **Torrents** tab (2.4.4): four summary cards, the Disk bar, then every torrent with private or public, state, category, ratio, tracker and its cross-seed mark; search, status and tracker-type filters, category, sort and paging, all done in the browser on the one list. The list and the Disk bar load apart, whichever answers first. A category filter whose category has gone resets itself |
| `components/integrations/qbittorrent-torrent-sheet.tsx` | One torrent's pop-up (centered on a desktop, from below on a phone): its figures, the other torrents on its files, how its trackers answer in words, DHT/PeX/LSD and every tracker by site with what Prowlarr lists it as, where it is, and the row's buttons. What the list row already knows (why it is locked, how many cross-seeds) shows before the details arrive |
| `components/integrations/qbittorrent-delete-dialog.tsx` | Delete one public torrent: the password, **Also delete its files** (unticked), and why the files will stay when they will. For a torrent tied to others only by hard links the box reads **Also delete this torrent's copies of the files**. Cannot be closed while the delete is on its way |
| `components/integrations/qbittorrent-bits.tsx`, `qbittorrent-vocab.ts` | `PrivacyBadge` (amber lock, blue globe, dashed not-known), `StatusChip`, the cross-seed badge, `TorrentActions` (Start/Stop and a ⋯ menu in a row, full buttons in the pop-up; the spinner sits on the control that was pressed) and their wording: `LOCK_WORDS`, `FILES_STAY_WORDS`, `crossWords`, `crossHint`, `linkedOnly` |
| `hooks/useQbittorrent.ts`, `lib/qbittorrent-types.ts` | `["qbittorrent", "torrents"]` (asked every 10 s while anything moves, 30 s when quiet, never in a hidden tab), `["qbittorrent", "torrent", hash]` while a pop-up is open (it stops asking once qBittorrent says the torrent is gone, and a delete drops it before anything is asked again), and the changes. A change that was only rehearsed refetches nothing |
| `components/integrations/sabnzbd-live-panel.tsx` | SABnzbd's **Downloads** tab (2.4.4): four cards (status, downloaded, free space, warnings), the Disk bar, the active queue while something is arriving or being unpacked, and the history below, which stays mounted whatever the live read does. Shows only |
| `components/integrations/sabnzbd-history-panel.tsx` | The history on that tab: a page of it with search and a Failed filter, **Try again** and **Take off history**, and what each job still holds on the remote server (joined to the `["downloads"]` list by key). A read that failed shows why with **Retry**; the page steps back when its last row goes |
| `components/integrations/sabnzbd-problems-panel.tsx` | SABnzbd's Problems tab: orphaned jobs (**Put back in the queue**, **Delete** behind the password) and its warnings with **Clear**. Says so on a test instance. The delete cannot be closed while it runs |
| `components/integrations/sabnzbd-bits.tsx`, `sabnzbd-vocab.ts` | The off or not-answering notice, the "still on the remote server" link, SABnzbd's own size words and the toast after a change: a warning that names what could not be deleted when only some went |
| `hooks/useSabnzbd.ts`, `lib/sabnzbd-types.ts` | `["sabnzbd", "live"]` (asked every 4 s while something arrives, 15 s idle, never in a hidden tab), `["sabnzbd", "history", query]`, `["sabnzbd", "problems"]`, and the five changes. **Delete all** goes in calls of fifty with the one password and comes back as one answer. A change that was only rehearsed refetches nothing |

On a query connector's settings tab, `integrations/scanner-status.tsx`
(`ScannerStatus`) sits under the form. It looks for the scheduler job named
`<connector>_auto_scanner` in `useSchedulerJobs()` and renders nothing when
there is none — so Jellyfin has no card — otherwise the schedule, the last
scan's summary, up to eight of that scan's decisions (a started sync opens in
the sync panel on Transfers) and **Scan now** (`useRunJob`) while the job is enabled.
Behaviour: [integrations](../features/integrations/README.md).

## Dashboard

`components/pages/dashboard.tsx` is a thin composition of four pieces from
`components/dashboard/`: `SystemTicker` (status dot, peak disk, queue, queued,
webhook count, refresh stamp), `StorageStrip`, `TransfersPanel` and
`WebhookRail`. `StorageStrip` and its pop-up (`storage-dialog.tsx`) read
`GET /api/storage` through `hooks/useStorage.ts`, which refetches every minute
and on the socket event `storage_changed`. `remote-breakdown.tsx` (2.4.1)
draws "Where the remote space went" under the strip and, with each part
explained, in the pop-up: one thin segmented bar and a list with a swatch,
size and share per part, from `remote_breakdown` in the same answer. `disk-utils.ts` holds the size and
age formatting and the bar's severity, which follows the two alert lines the
server sends (90% and 95% unless changed). See
`../features/storage/README.md`.

## Page Tab Bar

`components/layout/page-tabs.tsx` — the section switcher used by the transfers,
webhooks, backups and notifications pages. It is shadcn's `Tabs`
`variant="line"` re-tinted to the brand, so a page marks its active section the
same way the mobile bottom nav does rather than introducing a second idiom.

`PageTabItem` fields: `value`, `label`, `icon`, `count` (badge, omit when there
is nothing to count), `atEnd` (pushes a segment to the far end from `sm` up,
marking a tool rather than another view).

Sizing notes, since both have bitten before: segments use `flex-none` to beat
the base trigger's `flex-1`, whose `0%` basis would give every segment the same
width regardless of content; and count badges are hidden below `sm` so three
segments fit on a phone without one scrolling out of sight.

## UI Components

`src/components/ui/` — 27 files, all installed through shadcn and wrapping Base
UI where a primitive exists.

| Component | Base UI primitive |
|---|---|
| `accordion` | `@base-ui/react/accordion` |
| `alert-dialog` | `@base-ui/react/alert-dialog` |
| `badge` | `@base-ui/react/use-render` |
| `button` | `@base-ui/react/button` |
| `card` | native elements |
| `checkbox` | `@base-ui/react/checkbox` |
| `combobox` | `@base-ui/react` (`Combobox`) |
| `context-menu` | `@base-ui/react/context-menu`. Trimmed to the parts in use; its trigger adds no `select-none` and no `data-slot` |
| `dialog` | `@base-ui/react/dialog` |
| `dropdown-menu` | `@base-ui/react/menu` |
| `field` | native elements |
| `input` | `@base-ui/react/input` |
| `input-group` | native elements |
| `label` | native elements |
| `popover` | `@base-ui/react/popover` |
| `progress` | `@base-ui/react/progress` |
| `scroll-area` | `@base-ui/react/scroll-area` |
| `select` | `@base-ui/react/select` |
| `separator` | `@base-ui/react/separator` |
| `sheet` | `@base-ui/react/dialog` |
| `sidebar` | `@base-ui/react/use-render` |
| `skeleton` | native elements |
| `sonner` | the `sonner` library |
| `switch` | `@base-ui/react/switch` |
| `tabs` | `@base-ui/react/tabs` |
| `textarea` | native elements |
| `tooltip` | `@base-ui/react/tooltip` |

### Sub-exports worth knowing

- **Button** — `Button`, `buttonVariants`. Variants `default`, `outline`,
  `secondary`, `ghost`, `destructive`, `link`; sizes `default`, `xs`, `sm`,
  `lg`, `icon`, `icon-xs`, `icon-sm`, `icon-lg`.
- **Badge** — `Badge`, `badgeVariants`. Variants `default`, `secondary`,
  `destructive`, `outline`, `ghost`, `link`.
- **Card** — `Card`, `CardHeader`, `CardTitle`, `CardDescription`, `CardAction`,
  `CardContent`, `CardFooter`.
- **Dialog** — `Dialog`, `DialogTrigger`, `DialogContent`, `DialogHeader`,
  `DialogTitle`, `DialogDescription`, `DialogFooter`, `DialogClose`,
  `DialogOverlay`, `DialogPortal`.
- **AlertDialog** — `AlertDialog`, `AlertDialogTrigger`, `AlertDialogContent`,
  `AlertDialogHeader`, `AlertDialogTitle`, `AlertDialogDescription`,
  `AlertDialogFooter`, `AlertDialogAction`, `AlertDialogCancel`,
  `AlertDialogMedia`, `AlertDialogOverlay`, `AlertDialogPortal`. There is no
  `AlertDialogClose` — use `AlertDialogCancel`.
- **Tabs** — `Tabs`, `TabsList`, `TabsTrigger`, `TabsContent`, `tabsListVariants`.

## Library Modules

| File | Contents |
|---|---|
| `lib/api.ts` | The Axios instance (default export `api`, also named `api`), `authApi`, and the `ApiResponse` / `LoginResponse` / `VerifyResponse` types |
| `lib/api-error.ts` | `errorText(error, fallback)` — the server's own `message` from a failed request, else the fallback |
| `lib/api-types.ts` | Shared backend shapes: `Transfer`, `QueueStatus`, `WebhookNotification`, `RenameNotification`, `AppConfig`, `SSHConfig`, `DiskUsage`, `DryRunResult`, and the `TransferStatus` / `WebhookStatus` / `SyncStatusType` unions. `Transfer` and `WebhookNotification` carry `sync_run_id`; `WebhookNotification` also `requires_manual_sync` and `manual_sync_reason` |
| `lib/backup-types.ts` | Every shape the Backups endpoints return, plus the history and reason label maps |
| `lib/backup-runs.ts` | The Backup Engine's runs as the screen shows them: state and kind labels, the seven-stage strip, per-file lines |
| `lib/backup-upcoming.ts` | Wording for the auto-delete queue the server sends (`primaryFileName`, `msUntilEligible`, `formatTimeUntil`). It predicts nothing: which version goes when is the rule's answer |
| `lib/kept-versions.ts` | Backups grouped by episode for Explore's marker and its pop-up. `keptKeyForFile` matches a Local file by the episode list the server sent with it (no name parsing here); `backupsLink` builds the address that opens Backups on a title, season or episode |
| `lib/dry-run.ts` | `parseDryRun` plus `DryRunReport` and friends, and its own `formatBytes` / `formatNumber` / `formatDuration` |
| `lib/explore-types.ts`, `lib/explore-format.ts` | Explore's shapes and formatting (see [Explore Page](#explore-page)) |
| `lib/media-filename.ts` | `parseFilename`, `containerOf`, `EPISODE_CODE` — reading a Sonarr/Radarr-shaped file name |
| `lib/pipeline.ts` | Pipeline tones, stage-status and run-state maps, `formatSpan` and `stageAnchor` (see [Syncs on the Transfers Page, and Notifications](#syncs-on-the-transfers-page-and-notifications)) |
| `lib/query-client.ts` | The shared `queryClient` |
| `lib/rename-diff.ts` | `diffFilenames`, `episodeTagOf`, `isSeparatorToken` |
| `lib/sync-types.ts` | The sync engine's, alerts' and scheduler's response shapes |
| `lib/transfer-progress.ts` | Transfer formatting and derivation (listed above) |
| `lib/time.ts` | The only place a time is read or put into words: `toMs`, `clock`, `day`, `dateTime`, `stamp`, `ago`, `isToday`, `isFutureDay`, `nowIso`, and `ensureTimeRule`, which `main.tsx` waits on before the first render. Formats by the rule the backend declares (IST, 12-hour). See [time.md](time.md) |
| `lib/utils.ts` | `cn()` — clsx + tailwind-merge |
| `lib/version.ts` | `isOutdated` — whether this tab's build differs from the server's; an unknown version on either side never counts |
| `lib/webhook-grouping.ts` | Webhook grouping, status and sizing (listed above) |

No file but `lib/time.ts` may build a `Date`, call `Date.parse`, or format one;
`npm run lint` fails on it. The old helpers are gone: `sinceText`, `clockText`,
`stampText`, `timeAgo`, `parseTimestamp` and `formatWhen`. `npm test` runs
`lib/time.test.ts` under Node in two non-IST zones, then
`lib/upload-names.test.ts`, `lib/units.test.ts` and
`components/remote-space/vocab.test.ts`.

`lib/dry-run.ts` and `lib/transfer-progress.ts` each export their own
`formatBytes` and `formatDuration` with different signatures. Import from the
one that matches the data you are formatting.

## shadcn Configuration

From `frontend/components.json`:

| Setting | Value |
|---|---|
| Style | `base-nova` |
| RSC | `false` |
| TSX | `true` |
| Base colour | `neutral` |
| CSS variables | `true` |
| Tailwind CSS entry | `src/index.css` |
| Icon library | `tabler` |
| Menu colour / accent | `default` / `subtle` |

Aliases: `@/components`, `@/components/ui`, `@/lib`, `@/lib/utils`, `@/hooks`.
The `@` → `./src` resolution itself is set in `vite.config.ts`.

## Icons

All icons come from `@tabler/icons-react`:

```tsx
import { IconTransfer } from '@tabler/icons-react';
```

Navigation icons in use: `IconLayoutDashboard`, `IconTransfer`, `IconWebhook`,
`IconRoute` (every "Open its sync" link), `IconBell`
(Notifications and the header bell), `IconCategory2` (Browse Media),
`IconMovie`, `IconDeviceTv`, `IconBrandNetflix`, `IconArchive`, `IconHistory`,
`IconSettings`, `IconHome`, `IconMenu2`, `IconLogout`, `IconChevronRight`.

## Toasts

`sonner`, mounted once in `routes/__root.tsx` as `<Toaster position="top-right"
richColors />`. Toast placement and styling are customised in the
`@layer components` block of `index.css` so the toaster clears the 3.5rem
header and, from `lg` up, the sidebar.

```tsx
import { toast } from 'sonner';

toast.success('Message');
toast.error('Error message');
```

## Not verified

- Whether `next-themes` is pulled in transitively by a shadcn component rather
  than being pure leftover. It is only confirmed unused in `src/`.
- Whether the leftover `App.tsx` / `component-example.tsx` files are
  deliberately kept as a component gallery. They are confirmed unreferenced by
  the router.
- The Pipeline, sync, Notifications and Integrations pages as rendered in a
  browser. Everything said about them here was read from the source on
  2026-10-05; none of it was clicked through, and the frontend has no tests.
