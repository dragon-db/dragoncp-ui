# Remote connection: what to know before changing it

## What it is for

This is how DragonCP logs in to the remote server, how it avoids being locked
out by it, and how a folder there becomes a folder here. A ban by the remote
server stops every sync, so going easy on it matters more than being quick. The
copy itself is in [transfers](transfers.md), the faster way to copy in
[fast route](fast-route.md).

## How it flows

There are three separate ways in:

1. **The shared session.** One SSH session for the whole app, owned by
   `RemoteSession`. Explore, track reading, storage quota, remote space and the
   downloads page all ask `ensure` for it, and run their commands as channels on
   it, so a question costs no new login. It is opened when something asks, not at
   start-up.
2. **rsync's own SSH.** Every copy and dry run on the SSH route logs in by itself
   (`_ssh_args`).
3. **Control of the fast route.** Each start, stop, install or status read makes a
   short login of its own (`_ssh` in `services/remote_daemon/service.py`), because
   it runs with nobody watching and must not depend on the shared session.

One refused login, on any of the three, puts all of them on hold until a person
presses Connect (`logins_on_hold`, `login_refused`). Meanwhile a new sync waits
before its dry run, the queue has no free slot, a resume is refused, and one alert is
open. After Connect (`logins_changed`) or a restart they go on by themselves.

For a folder: `PathService` takes the last folder name of the remote path (for TV and
anime, the show and its "Season NN" folder) and puts it under the library's root
here. Then `settle_destination` may choose the folder this disk
already keeps the title in; that rule is in [sync engine](sync-engine.md).

## Rules that must hold

1. One connect at a time on the shared session. Everyone who asks meanwhile waits
   and shares the result. (`test_many_requests_at_once_make_one_attempt`)
2. After a failed automatic attempt the next waits 30 seconds, then 1, 2, 4 and 5
   minutes, and 5 from then on (`RETRY_DELAYS`).
   (`test_a_failure_waits_before_the_next_automatic_try`,
   `test_the_wait_never_grows_past_five_minutes`)
3. A refused login or a changed host key stops every login, on all three ways in,
   until a person connects. Anything new that logs in asks `logins_on_hold` first and
   reports to `login_refused`. (`test_a_refused_login_stops_automatic_attempts`,
   `test_a_host_key_mismatch_stops_automatic_attempts`,
   `test_the_sync_that_meets_the_refusal_waits_and_the_next_one_does_not_try`)
4. A person's own attempts are spaced too: 60 seconds after one of those two, 10
   seconds after any other failure.
   (`test_a_person_is_spaced_too_after_a_refused_login`)
5. With `SSH_AUTO_CONNECT` off, only a person opens the shared session.
   (`test_auto_connect_off_never_tries`)
6. Only rule 3 covers the logins of a sync. Rules 1, 2 and 5 are for the shared
   session: while the remote server does not answer, each new sync still tries by
   itself, and Auto-connect off does not stop it. (no direct test)
7. The shared session and rsync trust the same host-key file
   (`SSH_KNOWN_HOSTS_FILE`), not the one of the Linux user, or one would accept a
   server the other rejects. The default, `accept-new`, records a server the first
   time and refuses it if its key changes. `SSH_HOST_KEY_CHECKING=no` turns the
   check off for both.
8. Every path in a remote command goes through `_quote_remote_path`. A secret goes
   over SFTP (`write_file`), not on a command line, where other accounts on that
   machine could read it. (`test_remote_paths_are_quoted_and_reads_bounded`)
9. A folder here is named after the real remote folder, not after the title. Only
   when a webhook carries no season folder is "Season NN" worked out
   (`series_source_path`). (`test_a_new_title_gets_the_remote_name`; no direct
   test for the fallback)
10. A name from outside is checked twice: its shape (`validate_path_component`
    for one name, `validate_relative_path` for a path inside a library), then where
    it really lands with links followed (`assert_path_within_bounds`). With no
    allowed folder given, the answer is no.
    (`test_real_traversal_is_still_refused`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| Never hammer the remote server (operator, 2026-10-20) | Failed logins are what get an address banned, and a ban stops every sync | Retrying a wrong password |
| The app connects by itself when something needs it (operator, 2026-10-20) | The session was gone after each restart and believed open after the server had reset it. The fix was a trip to Settings | Connecting only by hand |
| New syncs wait for Connect after a refused login (operator, 2026-12-29) | Each sync tried 2 to 4 more logins, was stopped, and needed a person to release it | Trying again after a while: a wrong key stays wrong |
| After a restart those syncs try again by themselves (operator, 2026-12-30) | A new key in the environment file works only after a restart | Closing each with an alert, as for other waiting syncs |
| Ask the connection whether it lives, with a keepalive every 30 seconds (`KEEPALIVE_SECONDS`) | A flag stayed "connected" after a reset | |
| Explore shares one reading of a library (`FRESH_FOR` 120 seconds, `MIN_WALK_GAP` 15) | Every reload walked the whole remote library again | |
| Paths come from the real folder | Titles hold characters that Sonarr and Radarr leave out of folder names, such as a colon. The dry run checked one folder while the copy wrote to another (GitHub #30, 2025-11-12) | Building the folder name from title and year |
| Dots inside a name are allowed; only a whole `..` or `.` is refused (2.4.6) | "Example Show... Again" is a real kind of name | Refusing any name with two dots |
| No connection check with a speed test yet (DCP-18) | It waited for the fast route. If it is built, let it read a file | A check that uploads a probe file: writing and deleting there risks touching media |

## Traps

- A season folder can have any name. Inside the configured library the depth says
  which folder is the season; a path under another root is judged by its name
  (`_series_and_season`). Until 2.4.7 only "Season …" counted, and a `Specials`
  folder was copied to the top of the library, without its show.
- Never wait for a command's exit code before reading its output: past about 2 MB
  both sides wait for ever. `run_command` reads as it goes and has a deadline (60
  seconds); `execute_command` is the same with 10 minutes, for a library listing.
- The last output and the end can arrive together, just after a read that found
  nothing. So `run_command` asks whether the end came before it reads, never after:
  otherwise a listing loses its last lines and still looks complete.
  (`test_the_last_output_can_arrive_together_with_the_end`)
- The key file set in `SSH_KEY_PATH` must be RSA for the shared session and the fast
  route's logins. Another kind, such as ed25519, fails there as "Could not reach the remote server" and
  keeps being retried, while rsync would accept the same key.
- `REMOTE_PASSWORD` does nothing for a copy: rsync over SSH works only with a
  key, the one in `SSH_KEY_PATH` or else one of the Linux user.
- So Connect can succeed while rsync's login is still refused: without a key file
  the shared session uses the password. The next sync then puts everything on
  hold again, and the alert says that it was the login of a sync.
- rsync's refused login is known only by three whole lines of ssh's own output
  (`login_failure`). Other words mean no hold: each sync tries, and stops by itself.
- A refusal is ignored when that login began before the last good Connect. Who
  reports one (`login_refused`) must pass the time it began.
- A shared session that was already open keeps answering during a hold: Explore works
  while Settings says that the login was refused.
- The logins of syncs already past the look when the first one is refused still
  happen, at most one each. A copy whose turn came just then fails; Retry then waits.
- After Connect the syncs that waited go on 5 seconds apart, the last ones together after
  30 (`LOGIN_SPREAD_SECONDS`), so the first one finds out whether a sync's login works. Queued copies start together, as
  many as there are slots.
- "Authentication timeout." from paramiko is a server that did not answer in time,
  not a refusal. Filed as one, a slow minute would stop every sync until Connect.
- The hold is in memory. After a restart the first login is a new try, so restart during
  a hold only when the login was changed. Queued copies try at once. Syncs that waited
  try after 30 seconds (`RESTART_LOGIN_SECONDS`), as after Connect, because an app that
  crashes at start is started again every 10 seconds. After three restarts
  (`LOGIN_RESTARTS`) the next one closes them with an alert.
- One attempt on the shared session may offer the server several keys: the
  configured one, then any the Linux user has. Some servers count each as a
  failure.
- The path of the host-key file must not contain a space. rsync gets its SSH
  options as one string and splits it on spaces.
- Disconnect in Settings closes the session for every admin. With auto-connect on
  it opens again when something needs it.
- Production and the beta use the same remote server from the same address, and
  neither knows about the other's failed logins.
- Two servers, one word: some messages and comments still say "media server" or
  "remote host" for the remote server. Check which machine the code talks to.

## Where to start

| To change | Read |
|---|---|
| When a session is opened, waits, pauses | `services/remote_session.py`: `ensure`, `_try` |
| What a refused login holds and releases | `services/transfer_coordinator.py`: `set_remote_logins`, `logins_changed`; `services/sync_engine/engine.py`: `_hold_for_login`; `services/transfer_service.py`: `login_failure` |
| Login, host keys, running a command, sending a file | `ssh.py`: `connect`, `_apply_host_key_policy`, `run_command`, `write_file` |
| rsync's SSH options | `services/transfer_service.py`: `_ssh_args`, `_build_ssh_host_key_options` |
| Logins for the fast route | `services/remote_daemon/service.py`: `_ssh` |
| How often Explore reads the remote library | `services/explore/service.py` |
| Remote path to local path | `services/path_service.py`: `get_destination_path`; `services/sync_engine/units.py`: `settle_destination`, `series_source_path` |
| Checking a name or path from outside | `security.py` |

## Proof

`tests/test_remote_session.py`, `tests/test_login_hold.py`, `RunCommandTests` in `tests/test_media_tools.py`,
`LocalFolderTests` in `tests/test_sync_no_mirror.py`, and
`test_real_traversal_is_still_refused` in `tests/test_backup_engine.py`.
