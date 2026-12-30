# Fast route: what to know before changing it

## What it is for

A copy over SSH reaches about 10 MB/s on this link. The fast route is a small
rsync server that DragonCP installs on the remote server, and the same copy
through it runs at about 34 MB/s. It only makes copies faster: when it is off,
broken or missing, they run over SSH and nothing stops. The copy itself is in
[transfers](transfers.md), the two-or-three-at-once limit in [queue](queue.md),
and the logins it is managed with in [remote connection](remote-connection.md).

## How it flows

1. **Install** (Settings, Remote server). `RemoteDaemonService.install` writes the
   configuration, password and systemd user service here and pushes them over
   SSH. On the remote server they live in `~/.dragoncp/` and one file in
   `~/.config/systemd/user/`, and nowhere else.
2. **Choosing.** Just before rsync starts, `resolve_route` asks `route_for`. The
   path must be inside a published library, and the server must answer or start
   in one try. Then rsync gets a library address and a password file in place of
   its SSH options. The route is written on the row as `transport`.
3. **Failing in the middle.** The copy runs again once over SSH, as the same
   transfer with the same tray, so finished files are skipped. One alert says so
   and later failures add to it.
4. **Stopping.** After the last copy or dry run the server waits two minutes
   (`IDLE_GRACE_SECONDS`), asks whether anything still needs it, and is stopped.

`FAST_TRANSPORT_ENABLED` is the on/off switch and works on the next copy. The
access mode and `FAST_TRANSPORT_LIFECYCLE` change nothing on the remote server
until Install is pressed. `RSYNC_DAEMON_PORT` and `RSYNC_DAEMON_ALLOWED_IP` are in
the env file, so they need a restart and then Install.

## Rules that must hold

1. Any doubt means SSH: switched off, no password, a path outside every library, a
   server that refuses, an unexpected error. A sync is never refused because of
   this route. (`RouteChoiceTests`,
   `test_a_path_outside_every_library_never_gets_a_fast_route`)
2. The route is chosen when rsync starts, not when a transfer is queued, and for
   every start. A simulation never asks. (`RouteRecordingTests`,
   `test_a_simulation_never_asks_the_remote_host`)
3. Both routes run the same command with a different address. The one exception is
   how a file list is read; see Traps. (`CommandShapeTests`)
4. A copy falls back once. It does not when a person stopped it or rsync was
   killed (exit 19, 20 or a signal), nor while the remote server refuses our login
   ([remote connection](remote-connection.md)), and a failure over SSH is final. A safety
   check or an Explore dry run that fails or hangs is asked again over SSH.
   (`MonitorFallbackTests`, `DryRunFallbackTests`,
   `test_which_exit_codes_count_as_the_route_failing`)
5. A fallback in the middle of a copy is told: on the row, in the log and
   in an alert. Starting on SSH is told only by the row's SSH badge.
   (`test_every_fallback_lands_on_one_alert`)
6. The server never stops by itself while this instance has a copy running,
   queued or still stopping. "Not sure" counts as needed. A person's Stop,
   Restart or Install does not ask: see Traps.
   (`test_it_is_left_alone_while_a_transfer_still_needs_it`, `IdleGraceTests`)
7. The server also serves the other instance. One that never used it never stops
   it. The stop after the last copy first looks for open connections: if there are
   any, the other instance is copying and stops it afterwards. Switching the route
   off during a copy still ends in a stop. That a stop is owed is written down when
   the server is used (`IDLE_MARKER_FILENAME`), so a restart does not lose it.
   (`test_an_instance_not_using_the_fast_route_never_stops_it`,
   `test_the_other_instances_copy_is_not_cut_off`,
   `test_switched_off_during_a_copy_it_is_still_stopped_afterwards`,
   `test_switched_off_and_restarted_during_the_wait_it_is_still_stopped`,
   `test_restarted_during_the_copy_itself_it_is_stopped_after_it`)
8. Libraries are published read only and unlisted. The whole disk (`/`) or a
   relative path is never published.
   (`test_every_library_is_read_only_and_unlisted`,
   `test_a_root_library_is_not_published`)
9. The allowed address is private. It stays in the env file and the configuration
   on the remote server, out of the database, logs and status. One exception: the
   Detect button shows an admin the address we arrive from.
   (`test_the_allowed_address_is_never_in_what_the_panel_is_sent`)
10. The password is generated, readable by its owner only, and never on a command
    line, where every account on that shared machine could read it.
    (`test_the_password_is_generated_owner_only_and_reused`)
11. It never weakens itself. Going to password-only is a person's choice, and
    restricted mode without an address refuses to install.
    (`test_restricted_access_without_an_address_refuses_to_install`)
12. Uninstall removes exactly what `installed_paths` lists, and refuses while the
    server still runs or answers.
    (`test_uninstall_refuses_when_the_service_will_not_stop`)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| Leave SSH for large copies (measured 2026-08-10) | SSH lets about 2 MB travel before it waits for an answer. On a long link of about 150 ms that is 13 MB/s at best, whatever the line can do. It is not the provider, the cipher, the processor or rsync: each was measured | Tuning ciphers. Leaving TCP |
| Use rsync's own server | Same command, output and safety; only the address changes | Our own agent on the remote server: not needed for speed. rclone: not offered there. Syncthing and Resilio: two-way mirrors that decide for themselves |
| One connection per copy, however many files | Eight parts at once gained about 1 MB/s (2026-08-10), and 0 to 3% when measured again (2026-12-15) | Splitting files |
| systemd keeps it running | It is there, and the other programs on that machine run the same way | Our own supervisor |
| Ask with rsync itself whether it answers | It proves what a copy needs | A hand-written check: the server logged each one as a failed login |
| One fallback in the middle of a copy (2026-10-14) | An upgrade on the remote server broke Explore copies, and they simply failed | Failing the transfer and leaving the retry to SSH |
| Run on demand, stop after two minutes (2.4.5) | The port is open only while copies run | Stopping at once: a season is many syncs seconds apart, and each start cost 12 to 16 seconds. Listening all day is still a setting |
| Address limit plus password | Password-only is for a lost fixed address, not for good | |
| Production owns the installed server (DCP-R4, 2026-12-21) | There is one install location, so the last instance to install wins | An install per instance |

## Traps

- **File lists.** An rsync server with the fix for CVE-2026-29518 fails every file of a list read from a folder
  inside a library: "file has vanished", exit 24. So the list is read from the
  library's root, each line written as `folder/./name`. Explore copies and the
  first pass of a resumed folder copy both do this.
- A dry run opens no file, so it passed while every Explore copy failed. After a
  change here, watch one normal copy **and** one Explore copy. To test against
  such a server, set `DRAGONCP_TEST_RSYNC_SERVER` to its rsync binary and run
  `tests/test_transfer_routing.py` with `-k RealServer`.
- The provider upgrades that rsync, not us. The fallback alert is how you hear.
- Two instances: each has its own password file (`dragoncp_rsyncd.secret`). After
  the other one installs, this one reads "not accepting our password" and copies
  over SSH. Copy the file across and both work.
- That look uses `ss` on the remote server. Without it there, the server is
  stopped as if nobody were connected, and the other copy finishes over SSH.
- Install restarts the server and, on demand, stops it again without asking
  whether a copy is using it. A running fast copy then finishes over SSH.
- rsync says "unknown module" for a library it hides from us and for one that does
  not exist. The panel works out which from what it knows here.
- The check before a copy asks only for the first library. One that is broken for
  another library shows up as a fallback.
- `blocked` and `auth_failed` mean the server runs and refuses us. Do not restart
  it for those.
- "Stopped" is healthy when it runs on demand. A status read opens an SSH login,
  so the panel must not refresh by itself.
- After a refused login nothing can manage this server. A stop that falls due then
  waits its two minutes again after Connect (`logins_changed`).
- Remote `systemctl --user` commands need `XDG_RUNTIME_DIR` set (`_USER_ENV`).
- The configuration carries a fingerprint, so the panel can say it is out of date.
  The password is not in it: a changed password shows as refused, not as old.
- Two fast copies at once, and three over SSH, are tested but had not been seen in
  production on 2026-12-26 (DCP-67).

## Where to start

| To change | Read |
|---|---|
| Which route a copy takes | `services/transfer_service.py`: `resolve_route`; `services/remote_daemon/service.py`: `route_for` |
| Falling back | `services/transfer_service.py`: `_fall_back_to_ssh`, `route_failed`, `_dry_run_with_fallback`; `services/transfer_coordinator.py`: `_on_route_fallback` |
| Starting and stopping on demand | `services/remote_daemon/service.py`: `ensure_running`, `release`, `_idle_stop`, `resume_idle_stop` |
| Whether anything still needs it | `services/transfer_coordinator.py`: `_transfers_still_active` |
| Install, uninstall, password | `services/remote_daemon/service.py`: `install`, `uninstall`, `rotate_password` |
| What is written on the remote server | `services/remote_daemon/render.py`; `services/remote_daemon/layout.py`: `installed_paths`, `module_roots`, `split_daemon_source` |
| Whether it answers, and what a refusal means | `services/remote_daemon/probe.py`: `classify` |
| The panel's endpoints | `routes/remote_daemon.py` |

## Proof

`tests/test_remote_daemon.py`, `tests/test_transfer_routing.py`,
`tests/test_fast_route_fallback.py`, `tests/test_route_aware_slots.py`, and
`test_a_folder_copy_on_the_fast_route_reads_its_list_from_the_root` in
`tests/test_pause_resume.py`.
