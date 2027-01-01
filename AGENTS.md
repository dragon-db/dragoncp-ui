# DragonCP: rules for every coding agent

DragonCP copies new films and episodes from a rented remote server to a media server at
home, by itself, and keeps a record of what it brought, replaced or changed. One to
three trusted admins use it. Only AI agents develop it.

**First: is there an `AGENTS.local.md` beside this file? Read it now, all of it.** It
has the private half of these rules: the task board, which you check before you plan or
edit anything, and the facts about this machine. Git ignores it. If it is missing, you
are not on the operator's machine and have no board, no beta and no production. Make a
`venv` with `requirements-dev.txt`, run `npm ci && npm run build` in `frontend/`, do the
work, and tell the operator at the end what belongs on the board and what nobody has
looked at on a screen.

## Before you change anything

1. Read [`docs/architecture/purpose.md`](docs/architecture/purpose.md): the two servers,
   why they are never mirrors, and the rules no change may break.
2. Read the page that owns the code you will touch: `venv/bin/python
   scripts/doc_pages.py <file>`, or the map in [`docs/README.md`](docs/README.md). It
   has the rules, the reasons, what was tried and dropped, and the traps.
3. Know the whole function before you rely on it, and look for the exception.

## What never changes without the operator

- **One installation.** It runs in two copies on one machine: production, and a beta
  with `TEST_MODE=1`. The beta rehearses every change to media, on the same real
  folders; a few actions outside stay real ([testing](docs/areas/testing.md)). There are
  no other installs, users or old versions. So write no migration scripts, upgrade
  guides, compatibility layers or packaging. When a table or a folder layout changes,
  the app carries both copies across when it starts, and the old path is deleted once
  both have moved. Propose removing leftovers of that kind. "Other users might need it"
  is never a reason.
- **It works while nobody looks.** Syncs, the queue and rsync go on for weeks without an
  open page. A correct queue and a copy that survives matter more than speed, scale or
  new features. After a restart, an expired sign-in or a lost connection it must recover
  by itself or say plainly what is wrong, also when live updates reconnect or fall back.
- **One server process:** systemd, the project's `venv`, Gunicorn with threads and
  exactly 1 worker. Locks, background workers and live connections are held in memory.
- **One web client:** the React app in `frontend/`. Flask serves its build from the same
  address as `/api` and `/socket.io`, and those three always stay together.
- **Treat every endpoint as one a stranger can call.** The Sonarr and Radarr receivers
  accept the private network only, and the beta is never opened to the outside ([public
  address](docs/operations/public-address.md)). Change sign-in, secrets or another
  protection only when the operator asked for exactly that.
- **Go easy on the remote server.** No login loops, no quick retries, no scans of whole
  libraries. It can block us, and then every sync stops.

## While you work

- [`docs/STANDARD.md`](docs/STANDARD.md) is the rule book for docs and comments. A rule,
  decision or trap that changes goes on its page in the same change. No new plan files,
  no "how it was built" pages, no descriptions of screens.
- When a page and the code disagree, quietly follow neither. The standard says who wins.
- Whatever a feature decides or does by itself leaves a record with a fixed name, also
  "nothing done, because". No feature ships without
  ([logs and records](docs/areas/logs-and-records.md)).
- After you change an endpoint, a table, a live event or a record: `venv/bin/python
  scripts/build_docs.py`.
- Run the beta, deploy or roll back only as in
  [`docs/operations/deploy.md`](docs/operations/deploy.md). Never `./start.sh` or
  `python app.py`: they start the development server. Never `import app` to try
  something: it starts everything on the real database.
- One branch for each feature, in this checkout. No git worktrees.
- Python packages go in `venv`, never in the system.
- `DCP-78` in a page or a comment is a number on the private task board.

## Before you say it is finished

`venv/bin/python scripts/check.py` must end with "Nothing failed." It runs every test,
the docs check, the types and the linters in about a minute. If something fails or was
not run, say so.

## Commits and pull requests

- Commit, push or merge only when the operator asked for it.
- One subject line, then at most 5 short bullets or 2 to 3 lines. Reasons go on the
  page, measurements and test results on the board.
- No AI attribution: no `Co-Authored-By`, no "Generated with", in commits, pull requests
  or comments.

## This repository is public

Everything in it can be read by strangers: code, comments, tests, docs, commit messages,
pull requests. Never write:

- a real film, show, anime or episode title. Use stand-ins that keep the shape: `Example
  Show - S01E01`, `A.B.C.`, `Alpha - Bravo, Charlie of the Delta`
- an address, a hostname, a home folder path, an account name, a password or a key. In
  examples use `192.0.2.x`, `203.0.113.x`, `*.example`, `/home/someone` and `/srv/media`
- the name of a company we rent from, or of another private app of the operator
- a weakness that is not fixed, or a protection nobody has checked

Facts about the machine and its providers go in `AGENTS.local.md`, a weakness on the
task board. Without those, tell the operator in your reply and write it nowhere. Titles
and secrets go in no note at all.
