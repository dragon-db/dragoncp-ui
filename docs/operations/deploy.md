# Deploy, roll back, run the beta

Read this when you release a version, put code on production or the beta, or need a
copy to test on. How the app starts and stops is in [runtime](../areas/runtime.md).

| Who decides | What |
|---|---|
| You | Checks, the beta, a throwaway copy, the patch number, saving copies |
| The operator asked for it | Commit, push, merge, a minor or major number, putting a release on production. Then do every step yourself; hand over no commands |
| Ask, also in the middle of a deploy | Going back to the old database, the service file (it needs their password), an account on production, changes on the [remote server](remote-server.md) |

## Release a version

1. Raise the last figure, also for a new feature: 2.4.6 becomes 2.4.7. A minor
   number is for a big feature, when the operator says so (operator, 2026-10-24).
2. Write it in `VERSION`, then copy it:
   `(cd frontend && npm version "$(cat ../VERSION)" --no-git-tag-version)`. This
   changes `package.json` and two lines of `package-lock.json`.
3. Add a section on top of `CHANGELOG.md`: what an admin would notice.
4. `venv/bin/python scripts/check.py` must end with "Nothing failed." When
   `tests/test_version.py` fails, it names the copy that fell behind.
5. Look for known holes in the libraries; how is under Traps in
   [runtime](../areas/runtime.md).
6. [Check the pages](check-docs.md) whose code changed.
7. Put it on the beta (below) and look at the changed screens there.
8. If older code cannot read what this version writes, add it to "No way back".

## Put it on production

Work in the production checkout, from a shell that has `npm`.
`systemctl show dragoncp-ui -p WorkingDirectory --value` prints where it is.

1. **Save copies.** They hold secrets and real titles, so they stay on this machine. In a
   new shell, set `B` and `TAG` again.

   ```bash
   umask 077
   B=<folder for copies, see AGENTS.local.md>; TAG=pre_v<new version>_$(date +%Y%m%d_%H%M%S)
   venv/bin/python - "$B/dragoncp.db.$TAG" <<'PY'
   import sqlite3, sys
   src = sqlite3.connect('file:dragoncp.db?mode=ro', uri=True)
   dst = sqlite3.connect(sys.argv[1])
   src.backup(dst)
   print(dst.execute('pragma integrity_check').fetchone()[0])
   PY
   install -m 600 dragoncp_env.env "$B/dragoncp_env.env.$TAG"
   cp -a frontend/dist "$B/frontend_dist.$TAG"
   git rev-parse HEAD > "$B/code_commit.$TAG"
   BP=$(sed -n 's/^BACKUP_PATH=//p' dragoncp_env.env | tr -d "\"'")
   find "$BP" -printf '%y\t%s\t%T@\t%p\n' | sort -t$'\t' -k4 > "$B/backups_folder_listing.$TAG.tsv"
   umask 022; ls -l "$B" | grep "$TAG"
   ```

   Good: `ok` and five new entries, none empty. Otherwise stop.
2. **Nothing may be working,** because a restart kills running copies.

   ```bash
   venv/bin/python - <<'PY'
   import sqlite3
   db = sqlite3.connect('file:dragoncp.db?mode=ro', uri=True)
   for table, column in (('transfers', 'status'), ('local_file_job', 'status'),
                         ('media_edit_job', 'status'), ('remote_cleanup_job', 'status'),
                         ('backup_run', 'state'), ('sync_run', 'state')):
       print(table, db.execute(f"select {column}, count(*) from {table} where {column} "
                               "in ('running', 'pending', 'transferring', 'finishing') "
                               "group by 1").fetchall())
   PY
   ```

   Good: `[]` on each line. Otherwise wait and ask again. Queued and paused copies
   survive a restart. An upload from a phone is in no table, and a restart ends it: ask
   the operator whether one is running.
3. `git fetch origin && git merge --ff-only origin/main`. If it is refused, somebody
   changed this checkout: look at `git status` and force nothing.
4. `git diff --stat ORIG_HEAD HEAD -- requirements.txt`. If it prints a line:
   `venv/bin/python -m pip install -r requirements.txt`.
5. `(cd frontend && npm ci && npm run build)`. If it fails, the old server may already
   be serving a new or missing page: put `frontend_dist.$TAG` back and stop.
6. Do step 2 again, then at once `sudo -n /usr/bin/systemctl restart dragoncp-ui`. Use
   exactly this form, for `stop`, `start` and `status` too.

`./deploy.sh` is shorter, but it saves only the database, does not look for running
copies, installs no Python packages, and builds before it tests.

Not verified: a whole deploy and a whole rollback. The copies, the check for running work
and the rollback commands were tried on made-up files on 2026-12-27.

## Check it

1. `curl -sS -o /dev/null -w '%{http_code}\n' http://localhost:5000/` says 200. If the
   connection is refused, try again for 30 seconds. 503: the build is missing.
2. `systemctl show dragoncp-ui -p ActiveState,ExecMainStartTimestamp`: active, and the
   start time stays the same. An app that crashes starts again every 10 seconds; read
   `journalctl -u dragoncp-ui -n 50 --no-pager`.
3. `grep -aE 'Runtime profile|Scheduler started|\| (ERROR|CRITICAL)' logs/dragoncp_backend.log | tail -30`.
   Good, after that start time: `test_mode=False`, and the scheduler names its jobs.
   The level is guessed from words, so read each error.
4. If the release touches Backups, make the listing again and compare the two.
5. You have no sign-in on production. Ask the operator to look at the changed
   screens. The release on the board stays `in_review` until they say it is good.

## Roll back

A fix in a new version is better. If you must go back, look at "No way back" first, make
sure nothing is working (step 2 above), and set `B` and `TAG` to those of the copies.

1. `sudo -n /usr/bin/systemctl stop dragoncp-ui`
2. Only if the release changed the database, and the operator agrees. Everything
   recorded since the copy is lost: syncs, restores, settings, accounts. Files on disk
   stay as they are.

   ```bash
   OLD=dragoncp.db.from_$(cat VERSION); mv dragoncp.db "$OLD"
   [ ! -e dragoncp.db-journal ] || mv dragoncp.db-journal "$OLD-journal"
   cp -p "$B/dragoncp.db.$TAG" dragoncp.db
   ```
3. `git switch --detach "$(cat "$B/code_commit.$TAG")"`, then
   `rm -rf frontend/dist && cp -a "$B/frontend_dist.$TAG" frontend/dist`. Install
   `requirements.txt` again if it differs.
4. `sudo -n /usr/bin/systemctl start dragoncp-ui`, and check as above. Before the
   next deploy: `git switch main`.

**No way back**

| From | To | Why |
|---|---|---|
| 2.4.6 or later | 2.4.5 or older | Each version folder in Backups now has a `.dragoncp-version.json`. Old code takes it for a kept file |
| 2.4.2 or later | Before 2.4.2 | Old syncs move files that are only here to Backups |

## The beta

Same machine, own checkout, port 5050, `TEST_MODE` on. Run it as a user service: what
you start with `nohup` dies with your session. `BIND` is its address on the private
network, see `AGENTS.local.md`. From its checkout:

```bash
export XDG_RUNTIME_DIR=/run/user/$(id -u)
export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus
(cd frontend && npm run build)      # npm ci first if package-lock.json changed
systemctl --user stop dragoncp-beta
systemd-run --user --unit=dragoncp-beta --collect --working-directory="$PWD" \
  --setenv=PORT=5050 \
  --property=StandardOutput=append:"$PWD/logs/beta-gunicorn.log" \
  --property=StandardError=append:"$PWD/logs/beta-gunicorn.log" \
  "$PWD/venv/bin/python" -m gunicorn --config deploy/gunicorn.conf.py \
  --bind "${BIND:?}:5050" app:app
```

Good: `systemctl --user is-active dragoncp-beta` says `active`, that address answers 200
(`localhost` does not), and the log says `test_mode=True`. If the port is taken,
`ss -ltnp | grep :5050` shows the process; stop that one, never `pkill -f`. After a
reboot, start it again. Always start it as `venv/bin/python -m gunicorn`: `venv/bin/gunicorn` and
`venv/bin/pip` in that checkout point at a folder that is gone. Do not
use `python app.py` or `./start.sh`: both run the development server, and the second
installs packages without asking when nobody can answer.

`AGENTS.local.md` says where its test account and browser script are. Look at a changed
screen yourself before you report.

## A throwaway copy

The beta only rehearses changes to media. To test real moves, run a copy with made-up files. `SCRATCH` is
the folder for temporary files, see `AGENTS.local.md`. Set the two `export`
lines above first.

```bash
S=$(mktemp -d "$SCRATCH/dcp-XXXX")
git ls-files -zco --exclude-standard | rsync -a --from0 --files-from=- ./ "$S/"
rsync -a frontend/dist "$S/frontend/"
mkdir -p "$S/scratch/"{movies,tv,anime,backups}
cat > "$S/dragoncp_env.env" <<EOF
SECRET_KEY="$(openssl rand -hex 32)"
JWT_SECRET_KEY="$(openssl rand -hex 32)"
TEST_MODE="0"
MOVIE_DEST_PATH="$S/scratch/movies"
TVSHOW_DEST_PATH="$S/scratch/tv"
ANIME_DEST_PATH="$S/scratch/anime"
BACKUP_PATH="$S/scratch/backups"
EOF
venv/bin/python "$S/scripts/manage_admins.py" add tester --random --no-force-change
systemd-run --user --unit=dragoncp-throwaway --collect --working-directory="$S" \
  "$PWD/venv/bin/python" -m gunicorn --config deploy/gunicorn.conf.py \
  --bind 127.0.0.1:5070 app:app
```

The file list leaves out secrets and databases. Add no `REMOTE_*` key, and never copy a
real database: it holds the connections to the real services. Before you press anything,
`grep 'Database path' "$S/logs/dragoncp_backend.log"` must name a file in `$S`; if not,
stop it at once. Afterwards: `systemctl --user stop dragoncp-throwaway`, then
`rm -rf "${S:?}"`. (Not verified: the last command of the block. The rest was tried.)
Do not use port 5060: browsers refuse it.

## Change a port (not verified)

- **Beta:** `PORT` and `--bind` in the command above, `dev` in
  `frontend/vite.config.ts`, and `CORS_ORIGINS` in its env file.
- **Production:** `Environment=PORT=` in the service file, `sudo systemctl daemon-reload`,
  restart. The env file has no effect on it. Then everything that names the old port:
  a tunnel's route and `CORS_ORIGINS` ([public address](public-address.md)), the
  webhook addresses in Sonarr, Radarr and Seerr, `prod` in `frontend/vite.config.ts`,
  the default in `deploy.sh`, and this page.

## Move the Backups folder (not verified)

With no copy running, stop both instances. Copy the tree, do not move it. Change
`BACKUP_PATH` in both env files. It must stand beside the library folders, never inside
one. Start, press **Check now** on Backups, compare the number of versions and restore
one file. Only then remove the old tree. Do not undo a restore made before the move: its
run holds full paths to the old folder.

## Shrink old transfer logs

Only for rows from before progress lines were collapsed, and it cannot be undone.
`venv/bin/python scripts/compact_transfer_logs.py` only reports. To apply: save the
database (step 1), stop the app, add `--apply`, start the app.
