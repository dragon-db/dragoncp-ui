# Seerr and Prowlarr: what to know before changing it

## What it is for

**Seerr** (at home) is where people ask for titles and report problems. Here an
admin approves or declines a request, sees where an approved one has got to, and
answers issues. **Prowlarr** (on the remote server) knows the indexers. Here an
admin searches them, sees which ones work, and sends a release to a download
client. Making requests, Seerr's users and settings, and adding indexers stay in
those apps. The shared connector layer is in [integrations](integrations.md).

## How it flows

**Seerr**

- **Reading.** `SeerrService` reads lists and counts and keeps them for seconds.
  Seerr's rows carry only a TMDB id, so names are looked up once and kept in
  `seerr_title`.
- **Where a request is.** `services/seerr/views.py` puts three sources together:
  Seerr's status, Seerr's own copy of the Sonarr and Radarr queues, and
  DragonCP's arrivals and syncs (`services/seerr/arrivals.py`). They are matched
  by TVDB id for a series and TMDB id for a film.
- **Changing.** Each change reads the request or issue again, asks Seerr, and is
  written to the activity log. Edit-and-approve and reply-and-resolve are two
  requests to Seerr, so the first can work and the second fail. So are failures, and refusals on a test
  instance.
- **Staying current.** Seerr's webhook or the 5-minute job `seerr_updates` (off by
  default) tells open pages to reload with `seerr_changed`.

**Prowlarr**

- **Searching.** `ProwlarrService` works out which indexers fit, then asks
  Prowlarr once per indexer, 6 at a time in all (`SEARCH_WORKERS`). The page
  collects results as each answers. Searches live in memory only.
- **Before sending.** `ArrLink` reads where the release would land and whether
  Sonarr or Radarr watches that place and can read its name.
- **Sending.** Prowlarr's own download client gets the release, not Sonarr or
  Radarr. They import it only if it lands in a category they watch.

## Rules that must hold

1. A test instance refuses every change to Seerr and every send to a download
   client, until **Allow** is switched on for that instance (`can_change`,
   `can_grab`). The refusal comes before the service is asked. The beta talks to
   the real services, and approving or sending starts a real download. Searching,
   saving a file, copying a magnet and testing an indexer are allowed anywhere.
   (`test_a_test_instance_refuses_changes_and_asks_seerr_nothing`,
   `test_a_test_instance_refuses_to_send_and_asks_nothing`)
2. No call to either service is tried twice by itself. A second approval or search
   is a second real one. (`test_a_change_is_never_sent_twice`,
   `test_a_search_lists_ids_as_repeated_keys_and_is_never_retried`)

**Seerr**

3. A request is approved or declined only while it is waiting, and retried only
   when it has failed, by Seerr's answer at that moment. Replies, resolve and
   reopen do not check the issue's state.
   (`test_a_request_no_longer_waiting_is_not_approved`,
   `test_retry_is_only_for_a_failed_request`)
4. An edit sends every field, because Seerr replaces them all and would empty what
   is missing. An edit that changes nothing is not sent.
   (`test_an_edit_before_approving_sends_every_field`,
   `test_an_edit_that_changes_nothing_is_not_sent`)
5. Only the seasons asked for count, and only arrivals since the request was made.
   A sync or download that names no season counts for all of them.
   (`test_other_seasons_do_not_move_a_request`,
   `test_only_this_titles_real_arrivals_since_the_request_count`,
   `test_a_sync_that_names_no_season_still_counts`)
6. People leave the server as an id and a name. Seerr's rows also carry e-mail
   addresses and tokens. (`test_people_are_names_only`,
   `test_the_list_never_returns_secrets_or_emails`)
7. Seerr's webhook takes a password, not a sign-in, and refuses everything while
   none is set. Its body only picks which tab reloads. Unlike the Sonarr and
   Radarr receivers it does not check `WEBHOOK_ALLOWED_IPS`, so wrong passwords are
   counted per caller and then refused, apart from the sign-in lockout.
   (`test_the_webhook_needs_its_password`,
   `test_guesses_at_the_webhook_password_are_stopped`)

**Prowlarr**

8. Download addresses, magnet links and release ids stay on the server while
   searching: they can carry Prowlarr's key or a tracker's passkey. The page names
   a release by search and number. A magnet link is handed over only when the
   admin asks for it. (`test_a_release_view_carries_no_credential`,
   `test_no_credential_reaches_a_poll`)
9. A download is fetched only from the saved Prowlarr address, keeping just the
   path and query of the link. The key is not sent on when Prowlarr redirects to a tracker.
   (`test_downloads_only_go_to_the_saved_address`,
   `test_the_key_is_not_carried_to_a_tracker`)
10. Each indexer is asked once per search. Ones that are off, paused by Prowlarr or
    without the chosen categories are not asked, and there is no "test all". The
    same search within 5 minutes (`REUSE_SECONDS`) is answered from memory, unless
    the admin presses Again. This protects private trackers' limits.
    (`test_each_indexer_is_asked_once_and_paused_or_off_ones_not_at_all`,
    `test_the_same_search_is_answered_from_what_was_found`)
11. "Nothing found" is checked against Prowlarr's history, because Prowlarr answers
    a failed indexer with an empty list too. When the history cannot settle it,
    the page says it is unsure.
    (`test_nothing_found_is_checked_against_prowlarrs_history`,
    `test_an_unreadable_history_is_unsure_not_a_success`)
12. A search is good for 25 minutes (`KEEP_SECONDS`), because Prowlarr forgets a
    release after about 30. Sending, saving the file and copying the magnet then say
    "Search again". The import check still answers while the search is in memory.
    (`test_an_expired_search_says_search_again`)
13. The import check only reads from Sonarr and Radarr.
    (`test_nothing_but_reads_reach_sonarr_or_radarr`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| Seerr: waiting requests, progress and issues only (operator, 2026-11-02) | Admin work only | Discover, making requests, users, settings, deleting |
| Changes from a test instance need a switch (operator, 2026-11-02) | Approving starts a real download | Allowing them from anywhere |
| Download progress comes from Seerr's copy of the queue | It adds no calls to the remote server | Asking Sonarr and Radarr |
| Plain Approve does not load the choices; **Change, then approve** does | Loading them makes Seerr ask Sonarr or Radarr live | |
| DragonCP does not announce Seerr's events | Seerr already posts them itself | |
| One search per indexer | Prowlarr answers an all-indexer search only when the slowest has finished | A single search |
| Tokens typed by hand, such as `{ImdbId:…}`, are removed from the search words | Reason not recorded | |
| A client of the same kind at another address is shown as "check", not as a match | It may be the same server under another name, or a different one | |
| Sending goes through Prowlarr | Sonarr and Radarr take no new kind of change without the operator's yes | Handing the release to Sonarr or Radarr: open in DCP-4 |
| "Nothing found" is matched to Prowlarr's history by record number, read just before the search (2026-11-12) | A success a few seconds earlier hid a failed search | Matching by time |

## Traps

- Seerr's `/status` answers without a key. `check` also reads `/auth/me` to prove
  it.
- Seerr answers an edit it ignored with 202. That is an error here.
- The key acts as Seerr's owner, so a reply shows under the owner's name.
- **Change, then approve** is two calls. The edit can work and the approval fail.
- "Needs you" is shown before "synced". Because of DCP-76 a request can go on
  saying it although the file is here, until Seerr says it is available.
- If the arrivals cannot be read, the request looks as if nothing has arrived.
- Listing requests costs the remote server about one call an hour: Seerr refreshes
  quality profiles through its own cache.
- The episode counts ("6/10") come from [Jellyfin](jellyfin.md) and are missing
  while it is off here.
- A restart forgets every search, and when Seerr was last heard from.
- At most 8 searches are kept (`MAX_SEARCHES`). A ninth pushes out the oldest,
  even one still running.
- Sent releases are only marked. The server does not stop a second send, so after
  a timeout look in the download client first.
- After a send, the release is recognised in Sonarr or Radarr by its name.
- Prowlarr behind a proxy writes links with the address it thinks it has. Rule 9
  covers it.
- Not seen in real use when this was written: searching by id, season and episode
  through Prowlarr's tokens (DCP-4).

## Where to start

| To change | Read |
|---|---|
| Where a request is, in words | `services/seerr/views.py`: `_stage`, `_steps` |
| What counts as an arrival | `services/seerr/arrivals.py`: `arrivals_for` |
| Approve, decline, retry, issues, the webhook | `services/seerr/service.py`: `decide`, `_edit_body`, `webhook` |
| Calls to Seerr | `services/connectors/adapters/seerr.py` |
| Searching, sending, expiry | `services/prowlarr/service.py`: `grab`, `_why_empty`, `_prune` |
| What the page may see of a release | `services/prowlarr/views.py` |
| Will Sonarr or Radarr import it | `services/prowlarr/arr.py`: `ArrLink` |
| Calls to Prowlarr, link rewriting | `services/connectors/adapters/prowlarr.py`: `download_url` |

## Proof

`tests/test_seerr.py`, `tests/test_prowlarr.py`.
