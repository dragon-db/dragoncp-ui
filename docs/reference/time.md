# Time: one rule

Last updated: 2026-12-17
Primary files: `timeutil.py`, `frontend/src/lib/time.ts`

Every time a person reads in DragonCP is **IST, 12-hour**, wherever it came
from: our own records, Sonarr, Radarr, Seerr, Jellyfin, Prowlarr, a file's
modified time, a Socket.IO event, a Discord message, or a sentence the server
built. This page is the rule and the two modules that carry it. Nothing else in
the code reads, converts or formats a time.

| Shown as | Example |
|---|---|
| Clock | `6:31 PM`, with seconds `6:31:05 PM` |
| Day | `6 Oct 2026`, short `6 Oct` |
| Date and time | `6 Oct 2026, 6:31 PM`, short `6 Oct, 6:31 PM` |
| How long ago | `just now`, `30 min ago`, `3 h ago`, `2 days ago` (tight rows: `30m ago`, `3h ago`, `2d ago`) |

## Where the rule is declared

Once, in `timeutil.DISPLAY_RULE`: the zone (`Asia/Kolkata`) and the patterns.
Patterns use only the tokens `YYYY MMM DD D HH H hh h mm ss A`.

The React app does not carry a copy. It is handed the rule two ways:

- **Inline in the page.** When Flask serves the SPA shell it places a JSON data
  block, `<script type="application/json" id="dragoncp-config">`, in the
  `<head>` (`frontend_serving.py`). `lib/time.ts` reads it before the first
  render. This is every production load, and costs no request.
- **`GET /api/time-rule`**, no sign-in needed, for a page something else served
  (the Vite dev server, the Docker frontend image). `main.tsx` waits for it
  before the first render. If the backend cannot be reached it gives up after
  about four seconds so the sign-in screen can say so, keeps asking in the
  background, and until an answer comes prints times in the device's own
  format. With no backend there are none to print.

To change how times look, edit `DISPLAY_RULE` and restart. Both halves follow.

## What is stored

Storage was left as it is. The database holds four shapes, sometimes in one
column:

| Shape | Example | Written by | Means |
|---|---|---|---|
| A | `2026-10-06T18:31:03.827791` | `datetime.now().isoformat()` | server local time, no zone |
| B | `2026-10-06 13:01:00` | SQLite `CURRENT_TIMESTAMP` | UTC, no zone |
| C | `2026-10-06T13:01:05+00:00`, `...Z` | `datetime.now(timezone.utc)` | UTC, zone marked |
| D | `1791291690.49` | `time.time()` | epoch seconds |

One `transfers` row holds `created_at` as B beside `start_time` as A: the same
moment, 5 h 30 min apart on paper. That gap is what used to show on screen.

There was no one-time rewrite of old rows, and new rows still arrive in A and
B. The shapes are unambiguous once read by the rule below, so nothing depends
on a migration.

## The reader

`timeutil.parse(value)` is the only reader on the backend. It returns an aware
UTC `datetime`, or `None` for nothing or for text that is not a time.

- A value with a zone, or an epoch number: taken as it is. A number of `1e11`
  or more is milliseconds.
- A zone-less value with a **space** is UTC. Only SQLite writes that.
- A zone-less value with a **`T`** is server local time. Only
  `datetime.now().isoformat()` writes that.
- `assume='utc'` or `assume='local'` settles a zone-less value by hand, for a
  field whose writer does not follow the shape rule.

`timeutil.epoch(value)` is the same reading as epoch seconds.

`toMs(value)` in `lib/time.ts` follows the same rule, using the server's offset
from the served rule for shape A. It should never need it; see the next
section.

Readers kept on purpose, each pointed only at zone-marked values:
`services/sync_engine/coverage.py`, `services/alert_service.py`,
`services/auto_scanner.py`, `services/jellyfin/recorder.py`, and the storage,
downloads, Seerr and Prowlarr services. They decide syncs or read third-party
ISO times, and were left untouched in 2.4.3.

## The wire

Everything that leaves `/api` through `jsonify`, and every Socket.IO packet,
passes through `timeutil.normalise_payload`:

- a string that is, in whole, a zone-less date and time is read by the rule
  and rewritten as UTC with a `Z` (`2026-10-06T13:01:00Z`);
- a time that already carries a zone, a bare date (`2026-10-06`, an air date),
  a number, and all other text pass through untouched. A log line that starts
  with a time is text.

It is installed in `app.py`: `timeutil.install_json_boundary(app)` for Flask
and `SocketIO(app, json=timeutil.SocketJSON)` for the socket. Routes do not
call it. A response built by hand with `Response(...)` is not covered; none of
those carries a time today.

So the browser never receives a zone-less time, and no screen guesses.

## Printing

| Backend (`timeutil`) | React (`lib/time.ts`) | Prints |
|---|---|---|
| `clock(v, seconds=False)` | `clock(v, { seconds })` | `6:31 PM` |
| `day(v, year=True)` | `day(v, { year })` | `6 Oct 2026` |
| `date_time(v, year=True)` | `dateTime(v, { year })` | `6 Oct 2026, 6:31 PM` |
| `ago(v)` | `ago(v, { short, dateAfterDays, now })` | `30 min ago` |
| | `stamp(v, { seconds })` | the clock for today, otherwise `6 Oct, 6:31 PM` |

React only: `year: "auto"` drops the year when it is this one; `isToday`,
`isFutureDay` and `dayKey` judge the calendar day in IST, not on the device; a
bare `2026-10-06` passed to `day` prints as that calendar day with no zone
applied.

On the backend these are used for text the server writes: auto-scan reasons,
Media index notes, the sync's "starts at" and "wait ends at" lines, the remote
session's "trying again at", and the storage, downloads and Remote space
Discord messages.

**Log files are the exception.** They stay in server local 24-hour time
(`logging_setup.py`), because they are read beside other system logs.

## Sync step times

In a sync's detail, a finished step shows when it **ended** ("ended 12:59:07
PM"), and a step still working shows when it began. The last step's time is
therefore when the sync ended. Hovering shows both.

## What keeps it this way

- **Frontend lint.** `eslint.config.js` bans `new Date(...)`, `Date.parse`,
  `toLocaleTimeString`, `toLocaleDateString` and `Intl.DateTimeFormat`
  everywhere except `src/lib/time.ts`. `Date.now()` stays allowed: it is a
  plain number with no zone in it. `npm run lint` fails on a new one.
- **Frontend test.** `npm test` runs `src/lib/time.test.ts` under Node twice,
  with the device zone set to New York and to Tokyo. Every expected value is
  IST.
- **Backend test.** `tests/test_timeutil.py` reads every shape under three
  server zones, checks the wire and the printed text, checks the served rule
  matches the fixture in the frontend test, and fails the build when a source
  file formats a clock time with `strftime` outside `timeutil.py`. A value that
  is stored or sent to a service and never read by a person is marked on its
  line with `# not-display-time: <reason>`, or its file is listed in the test
  with the reason.

## Known limits

- Shape A is read as the server's local zone **at read time**. Moving the
  server to another zone would shift old A values. The server is in IST and
  stays there.
- SQL that sorts or compares two columns of different shapes is unchanged:
  `ORDER BY updated_at` on `media_title`, and Explore's run history sorting on
  `COALESCE(end_time, created_at)`. Rows can sit up to 5 h 30 min out of order
  in those two lists; the times printed on them are right.
- Retention clean-ups (`datetime('now', ...)` comparisons) were not touched and
  remove the same rows as before.

## Related

- [api.md](api.md) - `GET /api/time-rule`, and the note that every time in a
  response is UTC with its zone
- [frontend.md](frontend.md) - `lib/time.ts` among the library modules
- [database-schema.md](database-schema.md) - the columns and their defaults
- [../getting-started/testing.md](../getting-started/testing.md) - running both
  test suites
