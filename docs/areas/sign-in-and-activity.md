# Sign-in and activity: what to know before changing it

## What it is for

It decides who may use DragonCP and writes down who did what. Build it as the only
thing between a stranger and the library.
The gate for Sonarr and Radarr is on the [webhooks](webhooks.md) page. Where each
secret and limit is set is on the [settings](settings.md) page.

## How it flows

1. **Sign in.** `api_login` asks `login_guard` whether this caller is locked out,
   then `authenticate` checks the password. It returns an access token
   (`JWT_EXPIRY_HOURS`, 24) and a refresh token (7 days, fixed).
2. **Every request.** `require_auth` reads the token, then `resolve_identity`
   reads the account's row from the database. Nothing is cached. The person is put
   on `g.current_actor`.
3. **Live updates.** The first request must carry the token in its header, before
   anything is opened. The connect message carries it again. A sweep in
   `websocket.py` checks every open connection again each 5 seconds
   (`AUTH_SWEEP_SECONDS`).
4. **Refresh.** The browser asks for a new access token when less than 30 minutes
   are left. The refresh token is not renewed, so everybody signs in again after
   7 days, or 8 when the last access token was given out on day 7.
5. **Activity.** Code that changes something calls `activity_log.record`. Who did
   it comes from `current_actor`: the signed-in person, else what the thread
   declared with `acting_as`, else `system`. Pass `actor=` only where that answer is
   missing or wrong: at sign-in, and on a worker thread.

An actor is one of three kinds: a person, a named automation (`AUTO / retention`),
or `system`. `system` means nobody was identified, not that nobody did it.

## Rules that must hold

1. Every new endpoint carries `require_auth`, or a protection of its own. The
   decorator is put on each route by hand, so a forgotten one is public. The open
   ones are listed at the top of [the endpoint list](../generated/endpoints.md);
   look there after adding a route. (`test_the_lists_match_the_code` makes the new
   line visible, so read it)
2. Disabling, renaming or resetting an account, or changing a password, ends that
   account's sessions at the next request, and its live connections within about 5
   seconds. Each raises `token_version`, and every token carries that number.
   Enabling an account does not raise it. Signing out ends that one browser's
   session the same way: its id goes into `ended_session`.
   (`SessionRevocationTests`, `SignOutTests`)
3. An account whose password was chosen by somebody else can only see itself,
   change that password or sign out (`require_auth_pending_ok`). Exception: an
   account made with `--no-force-change`.
   (`test_an_account_owing_a_password_change_cannot_do_anything_else`)
4. The lockout is checked before the password, so a right password does not get
   through it. 5 failures in 15 minutes lock for 15, counted by address and by
   username (`LOGIN_MAX_ATTEMPTS`, `LOGIN_WINDOW_MINUTES`,
   `LOGIN_LOCKOUT_MINUTES`). `confirm_password`, which guards deletes, and changing
   a password use the same counters. (`LoginGuardTests`,
   `test_a_throttled_caller_cannot_get_in_with_the_right_password`,
   `test_guessing_through_change_password_locks_too`)
5. The username and password in the env file work only while no enabled account
   exists in the database. A session from an earlier such period never becomes
   valid again. (`EnvFallbackTests`)
6. An account is disabled, never deleted: the activity trail points at its id, and
   a rename keeps the id. (`test_disabling_does_not_remove_the_row`,
   `test_rename_keeps_the_id_so_history_survives`)
7. A username cannot start with `auto` or `system`.
   (`test_rejects_names_that_could_pass_for_automation`)
8. A token is never accepted in a web address, because proxies log addresses.
   (`test_a_token_in_the_address_is_refused`)
9. A failure to record never fails the work. It goes to the log.
   (`test_a_broken_store_does_not_break_the_action`)
10. Work on another thread loses the person. Read the actor in the request, and
    declare it again in the worker with `acting_as`. (`ThreadedWorkTests`)
11. The caller's address comes from `client_address` and nowhere else. It believes
    the header of a tunnel in front of the app, and only on a request from this
    machine. A visitor can write `X-Forwarded-For`, so it is never read.
    (`ClientAddressTests`, `test_a_made_up_address_does_not_dodge_the_limit`)
12. Nothing a stranger sends may pile up. Failed sign-ins write at most 40 activity
    entries an hour (`RECORDS_PER_HOUR`), and old counters are dropped.
    (`test_strangers_cannot_fill_the_activity_trail`,
    `test_strangers_cannot_fill_the_memory`)
13. A page runs only scripts this app serves (`security_headers.py`). An inline
    script or one from another site is refused by the browser, and only its console
    says so. (`HeaderTests`)
14. Nothing in the app edits or removes an activity entry, and none expire. (no
    direct test)
15. Send a name from a request or a webhook through `security.py` before it becomes
    a path: `validate_path_component` for one name, then `assert_path_within_bounds`
    on the finished path, which also catches a link that leads outside. With no
    allowed folder configured it refuses. (`test_real_traversal_is_still_refused`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| Named accounts in the database (2026-08-06) | The trail needs to name a person | One shared sign-in. The env file's one stays as the way back in after a lockout |
| Accounts are managed only by `scripts/manage_admins.py` on the server (2026-08-06) | Whoever may create admins can already reach the server. It happens a few times a year | An account screen, and a "super admin" role with all its edge cases |
| Every admin has the same powers (operator, 2026-12-27) | One to three trusted people. The `role` column exists and nothing reads it | Limited accounts |
| A token is refused by session id, kept in the database (2026-12-27) | Signing out in one browser must not sign out the phone, and must survive a restart | Raising `token_version`, which ends them all |
| Lock by username as well as by address (2026-08-06) | It catches guessing from many addresses | |
| The page and the API share one address (2026-08-10, confirmed by the operator 2026-12-27) | The browser is what calls the API, so a page in one place with its API hidden in another cannot work | A second web server on its own port. It kept an old copy of the page |
| A failed sign-in is recorded as `system`, with the name that was tried in the text | Nobody proved they are that person | |
| A sync keeps its first starter when the queue starts it, and a simulation belongs to whoever pressed the button | Neither begins anything by itself | An automatic actor for them: a filter that is always empty |
| Older transfers read "not recorded" | An invented owner is worse than none | Filling in the past |
| `ACTIONS` is a closed list | A typo shows up in a test instead of making a category nobody finds | |
| Reads, previews and token refreshes are not recorded | They change nothing and would bury what matters. A rehearsal somebody pressed can be recorded: uploads and SABnzbd are | |

## Traps

- Before you change anything on this page, read what `AGENTS.local.md` says about
  security. Without that file, ask the operator.
- A wrong password typed while signed in answers 403, never 401:
  `frontend/src/lib/api.ts` treats every 401 as an ended session and signs out.
  (`test_the_current_password_must_be_right`)
- `CORS_ORIGINS`, once set, must also list the app's own address: exact scheme
  and host, no slash at the end. Without it the page loads, but live updates
  connect and drop for ever with a bare 400, and no CORS error shows.
- Account changes need no restart. A changed env password, `JWT_SECRET_KEY` or
  `LOGIN_*` value does. A restart also clears every lockout.
- `manage_admins.py --db` starts from the project folder, not from where you stand,
  and creates a new database when the name is wrong. Any command also brings that
  database's tables up to date.
- A password sent to somebody can be used by whoever sees it first. Create the
  account with `--random --disabled`, and `enable` it when they are ready.
- `AUTO_SYNC_SCHEDULER` and `AUTO_LIBRARY_SWEEP` in `actor.py` are left over. No
  code uses them to record anything.
- Activity times are stored as UTC without a zone mark. Answers of the API already
  carry the `Z`; see [time and dates](time-and-dates.md).

## Where to start

| To change | Read |
|---|---|
| Passwords, tokens, the check on each request | `auth.py`: `authenticate`, `generate_token`, `resolve_identity`, `require_auth` |
| Sign-in, refresh, changing a password | `routes/auth.py`: `api_login`, `api_refresh`, `api_change_password` |
| The lockout | `login_guard.py`: `retry_after`, `record_failure` |
| Who is calling; what a browser may run | `client_address.py`, `security_headers.py` |
| Asking for the password again before a delete | `routes/remote_space.py`: `confirm_password` |
| Accounts | `models/admin_account.py`, `scripts/manage_admins.py` |
| Who may open a live connection, and ending one | `websocket.py`: `require_token_to_open`, `reap_stale_connections` |
| The browser's side | `frontend/src/lib/api.ts`, `frontend/src/stores/auth.ts` |
| Who did it | `actor.py`: `current_actor`, `acting_as`, `webhook_actor` |
| Recording, and the list of actions | `activity_log.py`; `models/activity.py`: `ACTIONS` |
| Which addresses a browser may call from | `app.py`: `get_cors_origins` |

## Proof

`tests/test_admin_accounts.py`, `tests/test_auth_routes.py`,
`tests/test_public_safety.py`,
`tests/test_activity.py`. The password check before deletes is tested with each
feature that uses it, for example `tests/test_remote_space.py`.
