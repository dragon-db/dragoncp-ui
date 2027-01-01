# DragonCP Documentation

The map of every page. They are written for coding agents: short, and checked against
the code.

## Start here

1. [`architecture/purpose.md`](architecture/purpose.md): what the app is for and
   the rules for all of it.
2. The page for the part you are changing, below. It has the rules, the reasons,
   what was tried and dropped, and where to start reading.
3. [`STANDARD.md`](STANDARD.md): what to update when you change something.

**Moving media**

| Part of the app | Page |
|---|---|
| Any sync: webhook to finished copy, waiting for downloads, the safety check | [`areas/sync-engine.md`](areas/sync-engine.md) |
| What arrives from Sonarr and Radarr, arrival statuses, the Webhooks page | [`areas/webhooks.md`](areas/webhooks.md) |
| Why a copy waits, how many run at once, folder locks | [`areas/queue.md`](areas/queue.md) |
| The copy itself: rsync, progress, pause, resume, cancel, restart | [`areas/transfers.md`](areas/transfers.md) |
| The fast transfer server on the remote server | [`areas/fast-route.md`](areas/fast-route.md) |
| SSH, going easy on the remote server, paths and path safety | [`areas/remote-connection.md`](areas/remote-connection.md) |
| Keeping an old version, backing up by hand, restoring, undoing, auto-delete, deleting kept versions | [`areas/backup-engine.md`](areas/backup-engine.md) |

**The library on the media server**

| Part of the app | Page |
|---|---|
| Comparing the two servers, reviewing and running a plan, Repair | [`areas/explore.md`](areas/explore.md) |
| Cut, copy, paste, rename, merge, delete and upload | [`areas/file-manager.md`](areas/file-manager.md) |
| Renames from Sonarr, and episode titles applied from Explore | [`areas/renames.md`](areas/renames.md) |
| Reading and editing a file's tracks | [`areas/media-tools.md`](areas/media-tools.md) |
| Which show or film a folder is, and the Library tab | [`areas/media-index.md`](areas/media-index.md) |
| The history of every video file | [`areas/file-history.md`](areas/file-history.md) |

**Disk space**

| Part of the app | Page |
|---|---|
| How full each disk is, and deleting from the remote server | [`areas/storage.md`](areas/storage.md) |
| qBittorrent, SABnzbd, leftover downloads, private torrents | [`areas/downloads.md`](areas/downloads.md) |

**Outside services**

| Part of the app | Page |
|---|---|
| The shared connector layer, Sonarr, Radarr, the auto-scanner | [`areas/integrations.md`](areas/integrations.md) |
| Who is watching, library scans, play history, posters | [`areas/jellyfin.md`](areas/jellyfin.md) |
| Requests and issues, searching indexers | [`areas/seerr-and-prowlarr.md`](areas/seerr-and-prowlarr.md) |
| Alerts and Discord messages | [`areas/notifications.md`](areas/notifications.md) |

**The app itself**

| Part of the app | Page |
|---|---|
| The React app, the Dashboard, live updates, how to add an endpoint and its button | [`areas/frontend.md`](areas/frontend.md) |
| Accounts, sign-in, limits, who did what | [`areas/sign-in-and-activity.md`](areas/sign-in-and-activity.md) |
| Where a setting is kept and what wins | [`areas/settings.md`](areas/settings.md) |
| Start-up, scheduled jobs, the database, one worker | [`areas/runtime.md`](areas/runtime.md) |
| Log lines, records, numbers over time, the report | [`areas/logs-and-records.md`](areas/logs-and-records.md) |
| Test mode, the simulation, the tests, everything that can write | [`areas/testing.md`](areas/testing.md) |
| Storing, sending and showing dates and times | [`areas/time-and-dates.md`](areas/time-and-dates.md) |

**Running it**

| Work | Page |
|---|---|
| Release a version, deploy, roll back, run the beta, make a throwaway copy | [`operations/deploy.md`](operations/deploy.md) |
| Check that the pages are still true, before each release | [`operations/check-docs.md`](operations/check-docs.md) |
| Add, reset or switch off an admin; nobody can sign in | [`operations/accounts.md`](operations/accounts.md) |
| A public address, and checking what a stranger can reach | [`operations/public-address.md`](operations/public-address.md) |
| Install, update or remove anything on the remote server | [`operations/remote-server.md`](operations/remote-server.md) |

Looked up, never edited by hand:
[endpoints](generated/endpoints.md), [database tables](generated/tables.md),
[live events](generated/events.md), [records](generated/records.md).

## Which page owns a file

The longest match wins. `F/` stands for `frontend/src/`, and a start of a name covers every
file that begins with it. Ask with `venv/bin/python scripts/doc_pages.py <file>`. A new file
that no line covers fails the tests, so add it here.

| Page | Code |
|---|---|
| `areas/sync-engine.md` | `services/sync_engine/` `models/sync_run.py` `routes/sync_engine.py` `F/components/pipeline/` `F/components/dry-run/` `F/routes/_authenticated/pipeline/` `F/hooks/useSync.ts` `F/lib/pipeline.ts` `F/lib/sync-types.ts` `F/lib/dry-run.ts` |
| `areas/webhooks.md` | `services/webhook_service.py` `models/webhook.py` `routes/webhooks.py` `webhook_auth.py` `F/components/webhooks/` `F/components/pages/webhooks.tsx` `F/hooks/useWebhooks.ts` `F/lib/webhook-grouping` |
| `areas/queue.md` | `services/queue_manager.py` |
| `areas/transfers.md` | `services/transfer_` `models/transfer.py` `routes/transfers.py` `F/components/transfers/` `F/components/pages/transfers.tsx` `F/hooks/useTransfer` `F/hooks/useLiveTransferActivity.ts` `F/lib/live-transfer-activity` `F/lib/transfer-progress.ts` |
| `areas/fast-route.md` | `services/remote_daemon/` `routes/remote_daemon.py` `F/components/settings/remote-transfer-panel.tsx` `F/hooks/useRemoteTransfer.ts` |
| `areas/remote-connection.md` | `ssh.py` `security.py` `services/path_service.py` `services/remote_session.py` `F/components/settings/remote-server-tab.tsx` |
| `areas/backup-engine.md` | `services/backup_engine/` `services/backups/` `models/backup_` `routes/backups.py` `F/components/backups/` `F/components/pages/backups.tsx` `F/hooks/useBackups.ts` `F/lib/backup-` `F/lib/kept-versions` |
| `areas/explore.md` | `services/explore/` `services/title_folders.py` `routes/explore.py` `F/components/explore/` `F/components/pages/explore.tsx` `F/routes/_authenticated/media/` `F/hooks/useExplore.ts` `F/lib/explore-` |
| `areas/file-manager.md` | `services/local_files/` `models/local_files.py` `routes/local_files.py` `F/components/local-files/` `F/components/explore/local-view.tsx` `F/hooks/useLocalFiles.ts` `F/lib/local-files-types.ts` `F/lib/upload-names` `F/stores/file-clipboard.ts` |
| `areas/renames.md` | `services/renames/` `services/rename_service.py` `models/title_store.py` `routes/renames.py` `F/components/explore/rename-` `F/components/webhooks/rename-verify-report.tsx` `F/components/webhooks/filename-diff.tsx` `F/components/explore/tmdb-link-dialog.tsx` `F/components/explore/use-title-renames.tsx` `F/hooks/useRenames.ts` `F/lib/rename-` |
| `areas/media-tools.md` | `services/media_tools/` `routes/media_tools.py` `F/components/settings/media-tools-tab.tsx` `F/components/explore/track-edit` `F/components/explore/file-details` `F/components/explore/use-local-tools.tsx` `F/hooks/useMediaTools.ts` `F/lib/media-tools-types.ts` `F/lib/media-details.ts` |
| `areas/media-index.md` | `services/media_index.py` `services/media_titles.py` `services/library_compare.py` `services/local_library.py` `services/edited_ledger.py` `models/media_title.py` `routes/media_library.py` `routes/media_titles.py` `F/components/media-index/` `F/components/pages/media-index.tsx` `F/components/integrations/library-` `F/components/integrations/title-dialog.tsx` `F/hooks/useMediaLibrary.ts` `F/hooks/useMediaTitles.ts` `F/lib/media-index-` `F/lib/media-title-types.ts` |
| `areas/file-history.md` | `services/media_files/` `models/media_file.py` `routes/media_files.py` `F/components/media-index/glance.tsx` `F/hooks/useMediaFiles.ts` `F/lib/media-file-types.ts` |
| `areas/storage.md` | `services/storage/` `services/remote_space/` `models/storage.py` `models/remote_space.py` `routes/storage.py` `routes/remote_space.py` `F/components/remote-space/` `F/components/pages/remote-space.tsx` `F/components/dashboard/storage-` `F/components/dashboard/remote-breakdown.tsx` `F/components/dashboard/disk-utils.ts` `F/hooks/useStorage.ts` `F/hooks/useRemoteSpace.ts` `F/lib/storage-types.ts` `F/lib/remote-space-types.ts` |
| `areas/downloads.md` | `services/downloads/` `services/connectors/adapters/qbittorrent.py` `services/connectors/adapters/sabnzbd.py` `models/downloads.py` `routes/downloads.py` `routes/qbittorrent.py` `routes/sabnzbd.py` `F/components/remote-space/download` `F/components/remote-space/leftover-downloads.tsx` `F/components/integrations/qbittorrent-` `F/components/integrations/sabnzbd-` `F/components/integrations/download-client-panel.tsx` `F/hooks/useDownloads.ts` `F/hooks/useQbittorrent.ts` `F/hooks/useSabnzbd.ts` `F/lib/downloads-types.ts` `F/lib/qbittorrent-types.ts` `F/lib/sabnzbd-types.ts` |
| `areas/integrations.md` | `services/connectors/` `services/auto_scanner.py` `models/connector.py` `routes/connectors.py` `F/components/integrations/` `F/components/pages/integrations.tsx` `F/hooks/useConnectors.ts` |
| `areas/jellyfin.md` | `services/jellyfin/` `services/connectors/adapters/jellyfin.py` `routes/jellyfin.py` `F/components/integrations/jellyfin-` `F/components/integrations/now-playing-panel.tsx` `F/components/integrations/plays-panel.tsx` `F/hooks/useJellyfin.ts` `F/lib/jellyfin-types.ts` |
| `areas/seerr-and-prowlarr.md` | `services/seerr/` `services/prowlarr/` `services/connectors/adapters/seerr.py` `services/connectors/adapters/prowlarr.py` `routes/seerr.py` `routes/prowlarr.py` `F/components/integrations/seerr-` `F/components/integrations/prowlarr-` `F/hooks/useSeerr.ts` `F/hooks/useProwlarr.ts` `F/lib/seerr-types.ts` `F/lib/prowlarr-types.ts` `F/stores/prowlarr-search.ts` |
| `areas/notifications.md` | `services/alert_service.py` `services/notification_service.py` `services/connectors/adapters/discord.py` `services/connectors/dispatch.py` `services/connectors/events.py` `services/connectors/routing.py` `models/alert.py` `F/components/pages/notifications.tsx` `F/components/pipeline/alert-card.tsx` `F/components/integrations/routing-panel.tsx` `F/components/integrations/targets-panel.tsx` `F/components/integrations/mention` `F/components/integrations/delivery-log.tsx` |
| `areas/frontend.md` | `F/main.tsx` `F/components/ui/` `F/components/layout/` `F/components/dashboard/` `F/components/pages/dashboard.tsx` `F/components/settings/websocket-panel.tsx` `F/routes/` `F/services/` `F/hooks/use-` `F/hooks/useDebouncedValue.ts` `F/hooks/useRuntime.ts` `F/hooks/useSocket.ts` `F/lib/api` `F/lib/media-filename.ts` `F/lib/poll-interval.ts` `F/lib/query-client.ts` `F/lib/units.ts` `F/lib/utils.ts` `F/lib/version.ts` `F/stores/runtime.ts` `F/stores/socket-diagnostics.ts` `frontend_serving.py` `websocket.py` `services/sizes.py` |
| `areas/sign-in-and-activity.md` | `auth.py` `login_guard.py` `client_address.py` `security_headers.py` `actor.py` `activity_log.py` `models/admin_account.py` `models/activity.py` `routes/auth.py` `routes/activity.py` `scripts/manage_admins.py` `F/components/auth/` `F/components/settings/account-tab.tsx` `F/components/activity/` `F/components/pages/activity.tsx` `F/hooks/useAuth.ts` `F/hooks/useActivity.ts` `F/stores/auth.ts` `F/routes/login.tsx` |
| `areas/settings.md` | `config.py` `env_file.py` `settings_registry.py` `services/settings_service.py` `models/settings.py` `F/components/settings/` `F/components/pages/settings.tsx` `F/hooks/useConfig.ts` |
| `areas/runtime.md` | `app.py` `start.py` `deploy/` `models/database.py` `routes/debug.py` `services/scheduler.py` `scripts/compact_transfer_logs.py` |
| `areas/logs-and-records.md` | `telemetry/` `logging_setup.py` `models/telemetry.py` `services/records.py` `routes/logs.py` `F/components/settings/logs-tab.tsx` `F/components/settings/backend-log-panel.tsx` `F/components/settings/log-` `F/services/browser-errors.ts` `F/components/layout/screen-broke.tsx` `scripts/app_report.py` |
| `areas/testing.md` | `env_flags.py` `services/simulation_service.py` `routes/simulation.py` `scripts/check.py` `F/components/transfers/simulation-panel.tsx` `F/hooks/useSimulation.ts` |
| `areas/time-and-dates.md` | `timeutil.py` `F/lib/time` |
| `STANDARD.md` | `scripts/build_docs.py` `scripts/doc_pages.py` |
