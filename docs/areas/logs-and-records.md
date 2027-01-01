# Logs and records: what to know before changing them

## What it is for

DragonCP works alone, so afterwards what it wrote down is the only witness. A person
reads it to see which part spoke and what went wrong. An AI reads it to judge how the
whole app behaves: what ran, how often, what failed and why, what never ran. The area
covers the log files, records, numbers and the report. Who did what is the [activity trail](sign-in-and-activity.md).

## How it flows

**One line.** Any code logs with an ordinary `logging` logger. `Annotate`
(`telemetry/lines.py`) runs in the thread that spoke and adds who (a service from
`telemetry/services.py`), for which job, and the error being handled. A second thread
writes the line twice: to `logs/dragoncp_backend.log` for people and, as one JSON object,
to `logs/dragoncp_backend.jsonl` for programs.

**Who is speaking.** What the line says itself (`extra={'service': ...}`), else the file
it was written in, else a library's logger, else, for a file every service shares,
whoever is using it.

**Which job.** `telemetry.working_on(job=...)` marks everything logged inside. The
*trace* is the first job of a chain: a copy has its own job and its sync's trace, so one
search shows the whole story. A new thread starts with nothing: `carry` hands the job
over, `afresh` says that the thread begins one of its own.

**One record.** Something decided or done has a fixed name, an outcome (ok, failed or
skipped), a reason unless it is ok, and facts. There are three lists of names, because
two engines keep their records with their runs:

| Names | Written by | Kept in |
|---|---|---|
| `services/sync_engine/events.py` | `_stage` and `_event` of the Sync Engine | `sync_run_event` |
| `services/backup_engine/stages.py` | `Handle.record` | `backup_run_event` |
| `telemetry/events.py` | `telemetry.event` | `app_event`, 180 days |

All three are counted per day, version, service, name and outcome in `app_event_day`,
which is never cleaned. A practice sync and everything on the beta count as a rehearsal.

**The writer.** `event` puts the record in a queue in memory and returns. One thread
(`Recorder`) saves what waits once a second. A busy database is asked again; a record that
cannot be saved is set aside alone. What is lost is counted by reason (`records.lost`).

**Numbers.** Calls to outside services, logins, requests from the browser, runs of jobs and
waits for the database are too many for a record each. `telemetry/meters.py` adds them up
per hour in `app_meter_hour`, by operation, version and rehearsal. Only a change gets a
record: a service stops answering, and answers again. Every 5 minutes `HealthWatch` saves
memory, load, open files and queue lengths.

**Kept for good.** `telemetry/measures.py` names the facts that stay when a record goes:
how often, sums, and how values were spread, per day in `app_stat_day`. A spread is a few
counters, from which P50, P95 and P99 are read for any period.

**Reading it back.** The Logs page reads the JSON file from its end and stops after 12 MB
(`MOST_BYTES`), because it asks every few seconds. "Show the whole story" does not read the
file: `chain` collects the records of all three tables by id. The report (`Report`)
answers what failed, what never ran, what is unfinished and what got slower than the
period before. `scripts/app_report.py` gives it for any period, also while the server
runs; the Download button gives the last 7 days.
[Every record](../generated/records.md).

**An error in a page** is told by the page (`reportBrowserError`) and becomes
`browser.error`.

**Start and stop.** `deploy/gunicorn.conf.py` has the stop written down. A start that
finds no such record says that the run before it was killed (`app.crashed`).

## Rules that must hold

1. Writing a line or a record never waits for a disk or the database, never raises, and
   never changes what a sync, the queue or a backup decides. What does not fit in the
   queue is dropped and counted (`tests/test_telemetry_records.py`). A record that needs
   the database is put together by the writer (`event_later`).
2. Every line has a service. A new file needs a place in `telemetry/services.py`
   (`tests/test_telemetry.py`).
3. No thread, timer or pool call without `carry` or `afresh`, except the loops named in
   `tests/test_telemetry.py`. The next copy starts on the thread that ends the last one:
   without `afresh` it would be logged as part of it. The queue's promotion is `afresh`
   too, and a record about another copy names its own sync and practice mark
   (`test_the_next_copy_has_nothing_of_the_one_that_ends`).
4. No decision without a record, "nothing done, because" included. Each has a name from
   a list. A name is never changed, because the totals of earlier months are kept under
   it. A new meaning gets a new name (`tests/test_sync_records.py`).
5. Nothing is printed. Scripts and `start.py` may.
6. The level says what the line means: ERROR is something that failed for good, WARNING
   something odd that DragonCP dealt with, INFO a decision or a result, DEBUG a step.
   Expected things (a pause, an expired sign-in) are INFO or DEBUG.
7. Secrets are hidden before a line leaves its thread, in facts too
   (`telemetry/redact.py`). Titles, paths and addresses are not: the files stay on this
   machine.
8. Nothing here asks the remote server or an outside service.
9. Cleaning touches `app_event`, `app_once`, `app_meter_hour` and `app_health` only, and
   leaves the last start and stop: the next start needs them
   (`test_cleaning_keeps_the_last_start`).
10. The report hides titles, paths, addresses and account names unless asked, so it can be
    pasted to an outside AI. A fact passes when it is a number or its name is in `WORDS`
    (`telemetry/names.py`). A new fact with text in it stays out until somebody adds it
    (`HidingTests` in `tests/test_app_report.py`).
11. Reading is read-only and in short questions. A copy that cannot save its row within 5
    seconds fails, so one long read of the database can break it
    (`test_reading_changes_nothing`).
12. What a page reports is cut, and above 20 a minute only counted
    (`test_too_much_from_a_page_is_refused_or_only_counted`). The page tells an error once
    and not through `api`, which signs the admin out on a 401. A new error boundary must
    call `reportBrowserError` too.
13. What splits a number is a fixed word of the code, never a title, a path or an id: it
    is kept for good (`test_only_fixed_words_split_a_number`). Each outside call gives
    its `operation` (`test_every_call_says_what_it_asks`).
14. A job ends once in the totals. A second closing record (`once`) takes back the first
    (`test_the_last_end_of_a_job_takes_the_place_of_the_one_before`).
15. Not known is left empty, never 0 and never a guess.

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| A tag with a name people know on every line (operator, 2026-12-29) | Someone who sees "Integration: Sonarr" knows where to look | Module names |
| Two files with the same lines | A person and a program need different things, and a program should not have to read sentences | One JSON file; an outside log service |
| The same database, no new package | One process, one to three admins, one file to copy before a deploy | A separate database file, which would double what a deploy has to copy |
| The two engines keep their own event tables | The screens show them with their run, and they go with it | One table for all |
| The id of the sync is the trace of everything it causes | Copies, webhooks and backups already hold it | A separate id for each chain |
| `telemetry/` is not under `services/` | Importing `services` loads the whole app, and logging starts before that | |
| The report judges by daily totals, not by rows | Rows go with their run or after 180 days, and "never ran" must stay true | Counting `backup_run_event` as the Backups page does: that number covers only the runs still kept |
| On the beta the report counts rehearsals | There everything is one, and an empty report helps nobody | |

## Traps

- A kill loses about the last second of records. Before a kill nothing says that it
  comes; look for `app.crashed` at the next start.
- A warning written inside an `except` block carries that error in the JSON line, marked
  `handled`. It is background and not a fault of its own.
- The log is cut by size and the JSON lines are longer, so the two files go back to
  different days. The totals do not depend on either.
- A title that is in no table and stands without quotes in a sentence is not hidden in the
  report. Give the title as a fact, not in the reason.
- A sentence of the Activity page is made of names, so the report shows the action and the
  error instead, and leaves it out when the part that failed has a record of its own.
- The log is cut while somebody reads it. `_all_backwards` opens every part first; opening
  them one by one reads a part twice or finds it gone.
- "Fewer files than planned" compares videos with every kind of file, and
  `files_in_last_pass` is of the last rsync. So a copy of two runs is left out.
- One thing that happens gives one record. Two lines about the same scan or button under
  one name count it twice; the second needs a name of its own.
- A percentile is right to about a tenth. The lowest and highest are exact, or empty when
  a correction took one back that cannot be read again.
- A service can answer 200 and still say no (SABnzbd, qBittorrent, TMDB). `judge` counts
  that as a refusal; the service counts as up.
- Socket.IO logs every packet on the beta. Measure the log on production.
- The size of the app includes the file cache of copies in what systemd reports.
  `app_memory_mb` leaves it out, `file_cache_mb` is the rest.

## Where to start

| To change | Read |
|---|---|
| A service or its tag | `telemetry/services.py`: `_LIST`, `_FILES` |
| What a line looks like | `telemetry/lines.py`: `TextFormatter`, `JsonFormatter` |
| Files, sizes, levels | `logging_setup.py`: `configure_logging` |
| A new record | `telemetry/events.py`: `KINDS`; `telemetry/recorder.py`: `event` |
| Jobs and threads | `telemetry/context.py`: `working_on`, `carry`, `afresh` |
| Counting calls | `services/connectors/transport.py`: `send`; `telemetry/meters.py`: `called` |
| Numbers kept for good | `telemetry/measures.py`: `MEASURED`; `telemetry/reasons.py`: `kind_of` |
| The Logs page | `telemetry/log_files.py`: `read`; `telemetry/chain.py`: `chain`; `routes/logs.py` |
| The report | `telemetry/report.py`: `Report`; `telemetry/names.py`: `Hider`; `scripts/app_report.py` |
| Errors in a page | `frontend/src/services/browser-errors.ts`: `reportBrowserError`; `telemetry/browser.py`: `reported` |
| The health check | `telemetry/health.py`: `HealthWatch` |
| Tables and how long rows stay | `models/telemetry.py`: `TelemetryStore`; `models/database.py`: `_create_telemetry_tables` |

## Proof

`tests/test_telemetry.py`, `tests/test_telemetry_records.py`, `tests/test_sync_records.py`,
`tests/test_service_records.py`, `tests/test_work_records.py`, `tests/test_telemetry_numbers.py`,
`tests/test_app_report.py`, `tests/test_logging_setup.py`.
