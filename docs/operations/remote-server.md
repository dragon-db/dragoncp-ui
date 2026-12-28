# Work on the remote server

Read this before you install, update, switch off or remove the fast transfer server,
restart the disk API, or run any command on the remote server. The rules behind it:
[remote connection](../areas/remote-connection.md), [fast route](../areas/fast-route.md),
[storage](../areas/storage.md).

**Every step here is real.** The beta refuses Install, Stop, Restart, New password,
Remove and "Restart disk API", but Start works there and starts the shared server.
Reading is yours to do. All of these need the operator's word. On production an admin
presses them: you have no sign-in there.

Not verified: nothing on this page was run. Buttons, texts and commands were compared
with the code on 2026-12-27.

## Going easy on it

A ban stops every sync, and production and the beta come from the same address.

1. Look in the app or its log first. Often you need no login.
2. Put all your questions in one command, so it is one login.
3. No loops, no quick second try, no walk through a whole library.
4. For disk space ask `quota`, never `df`: `df` shows the disk of all customers.
5. **A refused login, or a changed host key: stop.** Do not try again, tell the operator.
6. A remote `systemctl --user` needs `export XDG_RUNTIME_DIR=/run/user/$(id -u)` first.

## Install or update the fast transfer server

One install serves both instances, and it belongs to production. Reinstall after a change
to a remote media path, the port, the allowed address, or a setting that says "Reinstall
to apply".

1. The production env file has `RSYNC_DAEMON_PORT`, a port the provider gave us, and `RSYNC_DAEMON_ALLOWED_IP`, the address we connect from.
   After a change, restart production ([deploy](deploy.md)).
2. Wait until nothing is copying: installing restarts the server, and a running fast copy
   then finishes over SSH.
3. Settings, Remote server, **Fast transfers**: press **Install** or **Reinstall**.

   | Answer | Do |
   |---|---|
   | "…installed and working. It is stopped again until a transfer needs it", or "…installed and answering" | Good |
   | "Installed, but it refused this address" | Press **Which address do we connect from?**, then see "Our address changed" |
   | "…could not be stopped again afterwards" | Its port is still open. Press **Stop** |
   | "These media directories do not exist on the remote host" | Nothing was installed. Correct `MOVIE_PATH`, `TVSHOW_PATH` or `ANIME_PATH` in the env file and restart |

4. Switch on **Use it for transfers**.
5. Watch one normal copy **and** one Explore copy. Good: a green **Fast** badge and about
   30 MB/s. Blue **SSH**: the server was not available at the start. Amber **SSH
   fallback**: it failed in the middle; the alert says why.
6. After a first install or a new password the beta says "not accepting our password". With `$PROD` as the
   production checkout (`AGENTS.local.md`), from the beta's checkout:
   `install -m 600 "$PROD/dragoncp_rsyncd.secret" dragoncp_rsyncd.secret`. No restart.

**New password** also installs again, so steps 2 and 6 apply.

## Our address changed

Copies go over SSH by themselves meanwhile, so there is no hurry.

1. Press **Which address do we connect from?**. The panel says if it differs.
2. Put it in `RSYNC_DAEMON_ALLOWED_IP` in the env file, restart, press **Reinstall**.
3. If the address keeps changing, the operator can choose **Who may connect: Any address,
   password only**, then **Reinstall**. Go back as soon as the address is fixed.

## Switch it off, or remove it

1. Switch off **Use it for transfers**. New copies go over SSH at once. This is the way
   back whenever the fast route misbehaves; nothing else is needed.
2. If a copy was running, wait for it, then press **Stop**. Otherwise the server can keep
   listening.
3. To remove it, when nothing is copying: **Remove**, then **Press again to remove**.
   Good: "The transfer server was removed from the remote host". It deletes
   `~/.dragoncp/` and `~/.config/systemd/user/dragoncp-rsyncd.service` there.
4. "The start-at-boot registration could not be cancelled" means one link is left. In one
   login: remove
   `~/.config/systemd/user/default.target.wants/dragoncp-rsyncd.service`, then
   `systemctl --user daemon-reload`.

## It does not work

1. Press **Check** in the panel. That is one login. "Stopped between transfers" is
   healthy.
2. If the panel does not explain it, ask once, on the remote server:

   ```bash
   export XDG_RUNTIME_DIR=/run/user/$(id -u)
   systemctl --user status dragoncp-rsyncd.service --no-pager
   tail -n 40 ~/.dragoncp/rsyncd.log
   ```
3. Explore copies fail but normal copies work: the provider probably upgraded its rsync.
   Test here against that version. Download its Debian package, then:

   ```bash
   dpkg-deb -x <package>.deb <new folder>
   DRAGONCP_TEST_RSYNC_SERVER=<new folder>/usr/bin/rsync \
     venv/bin/python -m pytest tests/test_transfer_routing.py -k RealServer
   ```

## The disk API

The provider's small service that says how full our account is. Its name, and that of
the file below, are in `AGENTS.local.md`. It starts at boot and restarts itself. While
it is down the app asks over SSH, and an alert comes after 30 minutes. Nothing stops.

1. Dashboard, Storage, Remote server: **Restart disk API**. Good: "Disk API restarted. It
   is read again in about 20 seconds", and then it answers.
2. "The restart failed": the text behind it is the remote server's own. Check that
   `DISK_API_RESTART_COMMAND` in the env file names the right service.
3. The token changed: put it in `DISK_API_TOKEN` in both env files, and restart both.

**Do not run the provider's own script for it.** Its Install brings back the file that
crashes when the disk is over its limit, and may change the token. Its Restart weakens
the restart setting. Our corrected file is in the service's folder, with the provider's
version beside it.
