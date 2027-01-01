# Integrations: what to know before changing it

## What it is for

One way to talk to an outside service: its address, its key, whether it answers,
and the few things DragonCP may change there. A service that is off or down costs
a message, never a sync. This page covers that shared layer, Sonarr and Radarr,
and the auto-scanner, which finds imports nothing has synced. Elsewhere: Discord
([notifications](notifications.md)), qBittorrent and SABnzbd
([downloads](downloads.md)), [Jellyfin](jellyfin.md),
[Seerr and Prowlarr](seerr-and-prowlarr.md).

## How it flows

- **A connector.** One file in `services/connectors/adapters/` declares the form
  fields, which of them are secret, the page's tabs and a `check`. The API, the
  sidebar and the form are built from that.
- **A call.** `ConnectorService.adapter` builds a fresh adapter from the database
  each time, so a changed setting works at once. Requests go out through
  `services/connectors/transport.py`, which returns a result and never raises.
  A call passes its `service`; a new one needs a tag in `telemetry/services.py`.
- **Asking Sonarr.** The sync engine asks what is still downloading for a season.
  The connector says which downloads count; the engine owns the waiting
  ([sync engine](sync-engine.md)). Radarr is not asked: its webhook means one
  finished film.
- **The auto-scanner** is one job per service on `services/scheduler.py`, off by
  default. Each scan checks the service answers, reads its library and import
  history, and looks for imports no copy has covered. For Sonarr it also looks for
  seasons kept here with fewer episodes than Sonarr has. Then it raises an alert
  (**Alert only**, the default) or hands the find to the sync engine (**Sync
  it**), where the normal checks apply.

### What may be changed outside

| Service | Changes | In test mode |
|---|---|---|
| Sonarr | Rename its files, refresh a series, unmonitor a season, delete episode files | Refused |
| Radarr | Unmonitor a film, delete its file | Refused |
| Jellyfin | Scan one library | Refused, and says what it would ask |
| Seerr | Approve, edit, decline, retry, reply, resolve, reopen | Refused unless allowed for this instance |
| Prowlarr | Send a release to a download client. Test one indexer | Send refused unless allowed for this instance. Test allowed |
| qBittorrent, SABnzbd | See [downloads](downloads.md) | Refused |
| Discord | Post a message | Sent |

## Rules that must hold

1. No answer to the browser contains a secret, and no error or log line does.
   The page is told only whether one is saved. A saved key goes only to its own
   host: an address on another one needs the key typed again, to test or to save.
   (`test_no_endpoint_hands_back_a_credential`,
   `test_no_error_message_anywhere_contains_the_credential`,
   `test_a_saved_key_is_never_sent_to_a_new_host`)
2. HTTP requests go out through `transport`, nowhere else. It shortens every
   address before it can be logged. It follows a redirect only on the same host, and
   for a change only one that keeps the method (307, 308). `fetch_download` is the
   exception: it goes on to a tracker, without our key. (`RedirectTests`)
3. A service that cannot answer is "unknown", never "nothing there".
   `InFlight` with `known` false sends the sync to its fallback timer.
   (`GateFallbackTests`)
4. Sonarr and Radarr are changed only through `command` and `write` in
   `services/connectors/adapters/_arr.py`, each with a short list per service
   (`allowed_commands`, `allowed_writes`). Both refuse in test mode and never try
   twice. `_request` refuses anything but a read. Renames and refreshes come from
   Explore, deletes from a Remote space run an admin reviewed and confirmed.
   (`test_only_the_two_allowed_commands_are_ever_sent`,
   `test_only_listed_changes_may_be_sent`, `ReadOnlyTests`)
5. `classify_row` is the only judge of a download queue row. The ready check, the
   Queue tab, Remote space, leftover downloads and Prowlarr all call it, so the
   screen and the decision agree. (`test_the_queue_and_the_gate_agree`)
6. A season waits for downloads that are downloading, waiting to import or
   importing. It does not wait for one already imported (the client goes on
   seeding for days), one waiting to import whose episode already has a file, one
   that is stuck (stalled, blocked, failed), or a state this version does not
   know. Stalled is what Sonarr says, not 0%: every download starts there. While
   it downloads, a file the episode already has is the old one, so an upgrade is
   waited for. (`GateDecisionTests`)
7. Test connection tries the form as typed and saves nothing. Only a test of the
   saved values is recorded, and a new address or key clears that record.
   (`test_testing_unsaved_values_saves_nothing`,
   `test_saving_a_new_address_forgets_the_last_check`)
8. The auto-scanner copies nothing unless set to Sync it. Any other value means
   Alert only. (`test_alert_only_is_the_default`)
9. It does not fetch the backlog. A title or season with nothing here comes only
   when the service imports something for it. Exceptions: a season kept here that
   is short is filled in, and **Sync** on a title in the Library tab, pressed by a
   person, fetches every short season. Specials, and folders outside the
   configured libraries, are ignored by both. (`test_the_backlog_is_not_a_gap`,
   `test_a_short_season_this_disk_keeps_is_filled_in`,
   `test_sync_one_fetches_every_short_season_on_request`,
   `test_a_path_outside_the_configured_root_is_refused`)
10. An import counts as synced only when a copy that began after it has finished.
    A copy lists the folder when it starts, so an earlier one may have missed it.
    A single-file copy does not cover a season.
    (`test_a_copy_that_began_before_the_import_does_not_cover_it`,
    `test_a_single_file_copy_does_not_cover_the_season`)
11. In Sync it, one scan starts at most 5 syncs per service
    (`MAX_NEW_RUNS_PER_SCAN`), and the history it reads does not move past what it
    held back. A gap still there after two tries becomes an alert
    (`MAX_ATTEMPTS`). (`test_at_most_five_new_syncs_per_scan_and_the_rest_wait`,
    `test_a_gap_tried_twice_waits_for_a_person`)
12. In Alert only, a folder has one alert. It stays dismissed until something
    newer is imported or the service has more files, and closes itself once the folder is synced.
    (`AlertOnlyTests`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| Connectors have their own tables, not the settings registry (2026-08-13) | They are a list the admin edits; the registry holds fixed single values | |
| Secrets sit in a table of their own, with no read that reaches an answer | One rule is easier to keep than remembering which keys to hide | Masking keys inside a config blob |
| Discord has no Test connection button | A test that cannot fail leaves a green mark on something nobody checked | |
| The webhook starts a sync; the API only says when | A webhook is instant and free. Asking about every series on a clock is worse | Replacing webhooks with polling |
| Wait until nothing is on its way, not until the season is complete | A weekly show is never complete, and unmonitored or unaired episodes never arrive | A strict whole-season mode; "the queue is empty", which waits out seeding; an on/off switch with a 6-hour limit (never released) |
| Stuck downloads do not hold a season (2026-10-02) | They will not finish alone, so the season would never sync | |
| An unknown queue state does not hold | Holding stalls with no sign. Not holding only starts early | |
| Radarr is never waited for | One webhook is one finished film | The per-film question |
| Alert only is the default (operator, 2026-10-19) | The admin cancels downloads that are not ready. A scanner that synced them would undo that | Syncing every find |
| Alert only rereads the last 7 days each scan, adjustable (operator, 2026-10-20) | A sync cancelled after one scan saw it is found by a later one | Reading only since the last scan. Sync it still does |
| Scanner settings live on the connector | Each service can have its own schedule | |
| Finds go through the sync engine | The older missed-import check went round batching and the safety check | That check, and its two switches |
| The TMDB key is on Sonarr (operator, 2026-10-23) | Renaming is a Sonarr feature | A TMDB connector |
| An Explore copy counts as a sync of its folder, even when it fetched only some files (2026-10-12) | The admin compared both sides just before; the scanner must not fetch what they left out | |
| A gap is tried twice, then left to a person | A scanner that did not remember its tries started syncs all night on the beta | Trying at every scan |
| No "do not sync" switch for one title (operator, 2026-10-19) | Alert only is enough; cancel its waiting sync | A Hold switch |

## Traps

- The auto-scanner counts only files Jellyfin can see. An episode in a nested folder
  reads as missing. Repair it in Explore first. Left as it is (operator, 2026-10-21).
- `ConnectorService.adapter` returns an adapter even when the connector is
  switched off. The caller checks the switch. `MediaIndex._adapter` and the
  Jellyfin, Seerr and Prowlarr services do it for you.
- `send` tries once more after a 429, a 5xx, a timeout or a refused connection.
  For anything that changes something, pass `max_retries=0`: after a timeout the
  first try may have worked.
- Read `parsed`, not `body`. `body` is cut at 500 characters, and reading that
  once made every Sonarr answer look like the wrong service.
- Radarr's queue filter is `movieId`. `movieIds` is accepted, ignored, and
  answers with the whole queue. Filter with `queue/details`; plain `queue`
  cannot.
- History event numbers differ: "deleted" is 5 in Sonarr and 6 in Radarr.
- Sonarr's `check` also tests the TMDB key. Use `check_service` to ask whether
  Sonarr is up.
- In a save, the masked placeholder means "unchanged" and an empty secret means
  "delete it".
- A connector that can be queried and lists no `views` gets the Library, Queue
  and History tabs, which only Sonarr and Radarr can fill.
- Radarr's scan reads history only. It never compares libraries.
- Scanner numbers out of range are clamped when read, not refused when saved.
- Switching from Alert only to Sync it reads history from the last scan, so an old
  alert is not synced from there. A season that is short of files is found again.

## Where to start

| To change | Read |
|---|---|
| Add a service | `services/connectors/base.py`, one file in `services/connectors/adapters/`, and its import line in `services/connectors/adapters/__init__.py`. Icon: `frontend/src/components/integrations/connector-icon.tsx` |
| Retries, limits, what an error says | `services/connectors/transport.py`: `send`, `redact_url`, `fetch_download` |
| Saving, testing, what the page is told | `routes/connectors.py`; `services/connectors/service.py`: `describe`, `draft_adapter`, `check` |
| Storage of settings and secrets | `models/connector.py`: `ConnectorStore` |
| Which downloads hold a season | `services/connectors/adapters/_arr.py`: `classify_row`, `_is_stalled`, `_assess` |
| What may be sent to Sonarr or Radarr | `services/connectors/adapters/_arr.py`: `command`, `write`; `services/connectors/adapters/sonarr.py`, `services/connectors/adapters/radarr.py` |
| What the scanner finds | `services/auto_scanner.py`: `_from_history`, `_from_library`, `_find_for` |
| What it does with a find | `services/auto_scanner.py`: `_act`, `_alert` |

## Proof

`tests/test_connectors.py`, `tests/test_connector_routes.py`,
`tests/test_autosync_gate.py`, `tests/test_auto_scanner.py`,
`tests/test_scheduler.py`, `tests/test_media_library_routes.py`,
`tests/test_remote_space.py` (`WriteTests`), `tests/test_renames.py`
(`SonarrCommandTests`).
