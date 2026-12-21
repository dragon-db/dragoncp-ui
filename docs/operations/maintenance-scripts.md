# Maintenance and Operator Scripts

Last updated: 2026-12-18
Primary files: `scripts/compact_transfer_logs.py`, `scripts/manage_admins.py`

## Purpose

Two scripts ship in `scripts/`. They are run by hand from a shell on the machine that holds the database. None of them is called by the application, and none of them is wired into startup.

| Script | Writes to the database? | Safe while the app runs? |
| --- | --- | --- |
| `compact_transfer_logs.py` | Only with `--apply` | No, when applying |
| `manage_admins.py` | Yes — one row in `admin_account` | Yes, by design |

`manage_admins.py` is the odd one out: it is meant to be run against a live installation, and its changes take effect on the next request without a restart. It has its own page — [admin-accounts.md](admin-accounts.md) — because it is the only supported way to add, rename, disable or reset an administrator, and is not covered further here.

Both work on the same SQLite file the application uses. The app resolves its database as `dragoncp.db` in the project root (`models/database.py`), so that is the file to think about in every section below.

The v1 to v2 migration script and its schema check were removed in 2.4.3. DragonCP runs in one place only (see `AGENTS.md`, "Single installation"), that database has been v2 since 2.0.0, and the app creates the current schema itself on startup, so nothing here migrates a database.

Run everything from the project checkout, using the project virtualenv. `compact_transfer_logs.py` imports application code, so a bare system Python will usually fail on it.

---

## `compact_transfer_logs.py` — shrink stored rsync progress lines

### What it does

Rewrites the stored log of past transfers so that each run of consecutive rsync progress lines is reduced to its newest line. Every other line is kept as it is. Only the `logs` column of the `transfers` table is touched — no other column and no other table.

Transfers created recently already collapse progress lines as they are written. This script applies the same rule to rows that predate that change, where the stored log is mostly superseded progress ticks. The reasoning, and the measured effect, is in [../plans/rsync-log-streaming.md](../plans/rsync-log-streaming.md).

Progress figures themselves live in their own columns, so the numbers the UI shows are not affected by dropping the intermediate lines.

### Usage

```
python scripts/compact_transfer_logs.py                      # report only, no changes
python scripts/compact_transfer_logs.py --apply              # rewrite the rows
python scripts/compact_transfer_logs.py --apply --backup     # rewrite, copy the file aside first
python scripts/compact_transfer_logs.py --apply --db /path/to/dragoncp.db
```

- No flags — **report only**. This is the default, and the recommended first run. It scans every row and prints how many transfers were scanned, how many would change, log lines before and after, the size of the log column before and after, and the single transfer with the biggest saving. It changes nothing and ends with a reminder to re-run with `--apply`.
- `--apply` — write the compacted logs back, then `VACUUM` to reclaim the freed pages and report the file size before and after. Without the `VACUUM` the file would stay the same size on disk.
- `--backup` — copy the database to `<db>.pre_log_compaction_<YYYYmmdd_HHMMSS>` before writing. This only happens when `--apply` is also given; on a report-only run the flag has no effect.
- `--db PATH` — operate on another file. Default is `dragoncp.db` in the project root, worked out from the script's own location.

Because the script imports the application's rsync progress parser from `services/transfer_service.py`, run it from the checkout with the project virtualenv active.

### Is it destructive?

With `--apply`, yes, but narrowly. The intermediate progress lines are removed from storage permanently. Nothing else about a transfer changes, and rows whose log is not valid JSON are skipped rather than rewritten.

Without `--apply` it is completely read-only.

### Is it reversible?

Not on its own. The removed lines are gone once `VACUUM` has run. `--backup` is the only route back, which is why it is worth passing every time you pass `--apply`.

### Before running

1. **Run it without `--apply` first** and read the report.
2. **Stop the application, or at least wait until no transfers are running.** The script reads every row up front and writes the compacted versions back afterwards. Any log lines a live transfer appends in between are inside that window and will be replaced by the earlier snapshot. `VACUUM` also wants the file to itself.
3. Pass `--backup` alongside `--apply`, or take your own copy of `dragoncp.db` first.

---

## Related documentation

- [../reference/database-schema.md](../reference/database-schema.md) — the current live schema
- [../plans/rsync-log-streaming.md](../plans/rsync-log-streaming.md) — why log compaction exists and what remains outstanding
- [./runtime-and-deployment.md](./runtime-and-deployment.md) — how the application is run in production
- [../features/queue/README.md](../features/queue/README.md) — in-memory queue state, which does not survive a stop
