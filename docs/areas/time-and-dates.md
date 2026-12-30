# Time and dates: what to know before changing it

## What it is for

Every time an admin sees is Indian time on a 12-hour clock, wherever the browser
or the server is. One backend file decides the form, and the web app follows it.

## How it flows

1. Code stores a time in one of four shapes:

| Shape | Written by | Means |
|---|---|---|
| `2026-10-06 13:01:00` | SQLite `CURRENT_TIMESTAMP` | UTC |
| `2026-10-06T18:31:03` | `datetime.now().isoformat()` | The server's own zone |
| The same with `Z` or an offset | `utc_now_iso` | What it says |
| A number | Epoch | Seconds, or milliseconds from 1e11 up |

   One `transfers` row holds the first in `created_at` and the second in
   `start_time`.
2. `parse` in `timeutil.py` reads all four: with no zone, a space means UTC and a
   `T` means the server's zone.
3. On the way out, `install_json_boundary` (JSON answers) and `SocketJSON` (live
   events) turn every zone-less date and time into UTC with `Z`.
4. The page carries `DISPLAY_RULE`, and `frontend/src/lib/time.ts` formats with it.
   Discord texts are formatted in Python with the same rule.

## Rules that must hold

1. Only `timeutil.py` and `frontend/src/lib/time.ts` format a time for people. Log
   files are the exception. (`OneLayerOnlyTests`, and the lint rule in
   `frontend/eslint.config.js`)
2. The browser never gets a zone-less date and time in JSON or a live event.
   Dates alone and text inside a longer line are left as they are. (`WireTests`)
3. An answer built by hand with `Response(...)` skips step 3. The stored webhook
   JSON does so on purpose: it is shown as received. (no direct test)
4. Use `utc_now_iso` for a new column, and one shape per column. (no direct test)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| Indian time, 12-hour, everywhere, from one rule in the backend (operator, 2.4.3, DCP-8, GitHub #72) | Screens and Discord showed different zones and forms | Each browser's own zone; a second copy of the rule in the web app |
| Old rows were not rewritten | The reader understands every shape | A migration |
| Log files stay on server time, 24-hour | They are read beside the system's logs | |

## Traps

- Some private readers take a zone-less value as UTC even with a `T`, the opposite
  of `parse`: `_utc` in `services/sync_engine/coverage.py`, `_moment` in
  `services/alert_service.py`, `_parse` in `services/auto_scanner.py`. Give them
  only values with a zone.
- Do not compare or sort two shapes as text: `T` sorts after a space, and the
  zones differ. Explore's history (`services/explore/store.py`) falls back to
  `created_at` for a transfer that never started, so that row can sit in the wrong
  place while its time reads right.
- Changing the server's time zone moves every old `T` value.
- The lint rule does not catch `toLocaleString` on a date.
- The web app waits up to 4 seconds for the rule, then draws with the browser's own
  zone and asks again every 5 seconds. The Vite dev server has no rule in its page
  and asks `/api/time-rule`, which needs no sign-in.

## Where to start

| To change | Read |
|---|---|
| The zone or the form | `timeutil.py`: `DISPLAY_RULE` |
| Reading or sending | `timeutil.py`: `parse`, `normalise_payload` |
| A time on a screen | `frontend/src/lib/time.ts`: `clock`, `dateTime`, `stamp`, `ago` |
| A line the format test should skip | Mark it `# not-display-time: <reason>` |

## Proof

`tests/test_timeutil.py`, and `frontend/src/lib/time.test.ts`, which runs in two
time zones and reads its rule from a fixture the Python test pins. The
`/api/time-rule` route has no direct test.
