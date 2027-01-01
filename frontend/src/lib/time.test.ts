/**
 * The time layer, run under Node with the device zone set to somewhere that is
 * not IST (`npm test` runs it in New York and in Tokyo). Every expected value
 * below is IST: if one of them moved with the device's zone, the layer would
 * be reading the device instead of the rule.
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  ago,
  clock,
  dateTime,
  day,
  dayKey,
  isFutureDay,
  isToday,
  setTimeRule,
  stamp,
  toMs,
  type TimeRule,
} from "./time.ts";

// What `timeutil.display_rule()` serves. The backend test
// `tests/test_timeutil.py` pins the same outputs for the same inputs.
const RULE: TimeRule = {
  zone: "Asia/Kolkata",
  zone_label: "IST",
  patterns: {
    clock: "h:mm A",
    clock_seconds: "h:mm:ss A",
    day: "D MMM YYYY",
    day_short: "D MMM",
    date_time: "D MMM YYYY, h:mm A",
    date_time_short: "D MMM, h:mm A",
  },
  months: ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
  server_offset_minutes: 330,
};
setTimeRule(RULE);

// One moment, 2026-10-06 13:01:05 UTC = 6:31:05 PM IST, in every stored shape.
const MOMENT = Date.UTC(2026, 9, 6, 13, 1, 5);
const SHAPES: Record<string, string | number> = {
  "A local, no zone": "2026-10-06T18:31:05",
  "B UTC, no zone": "2026-10-06 13:01:05",
  "C UTC, Z": "2026-10-06T13:01:05Z",
  "C UTC, offset": "2026-10-06T13:01:05+00:00",
  "C other offset": "2026-10-06T09:01:05-04:00",
  "D epoch seconds": MOMENT / 1000,
  "D epoch milliseconds": MOMENT,
  "D epoch text": String(MOMENT / 1000),
};

test("every stored shape reads as the same moment", () => {
  for (const [name, value] of Object.entries(SHAPES)) {
    assert.equal(toMs(value), MOMENT, name);
  }
});

test("fractions of a second survive", () => {
  assert.equal(toMs("2026-10-06T13:01:05.250Z"), MOMENT + 250);
  assert.equal(toMs("2026-10-06 13:01:05.250000"), MOMENT + 250);
  assert.equal(toMs("2026-10-06T18:31:05.827791"), MOMENT + 828);
});

test("nothing and nonsense read as null, and print as empty", () => {
  for (const value of [null, undefined, "", "   ", "not a time", NaN]) {
    assert.equal(toMs(value), null);
    assert.equal(clock(value), "");
    assert.equal(dateTime(value), "");
    assert.equal(ago(value), "");
  }
});

test("times print in IST, 12-hour, whatever the device zone is", () => {
  for (const [name, value] of Object.entries(SHAPES)) {
    assert.equal(clock(value), "6:31 PM", name);
    assert.equal(clock(value, { seconds: true }), "6:31:05 PM", name);
    assert.equal(day(value), "6 Oct 2026", name);
    assert.equal(day(value, { year: false }), "6 Oct", name);
    assert.equal(dateTime(value), "6 Oct 2026, 6:31 PM", name);
    assert.equal(dayKey(value), "2026-10-06", name);
  }
});

test("midnight and noon are 12, not 0", () => {
  assert.equal(clock("2026-10-06T18:30:00Z"), "12:00 AM");
  assert.equal(clock("2026-10-06T06:30:00Z"), "12:00 PM");
  assert.equal(clock("2026-10-06T19:35:00Z"), "1:05 AM");
});

test("the calendar day is the IST day, not the UTC or device day", () => {
  // 7:30 PM UTC on the 6th is 1:00 AM IST on the 7th.
  assert.equal(day("2026-10-06T19:30:00Z"), "7 Oct 2026");
  assert.equal(dayKey("2026-10-06T19:30:00Z"), "2026-10-07");
  // 6:29 PM UTC on Dec 31 is still Dec 31 in IST; 6:30 PM is the new year.
  assert.equal(day("2026-12-31T18:29:59Z"), "31 Dec 2026");
  assert.equal(day("2026-12-31T18:30:00Z"), "1 Jan 2027");
});

test("a bare date is that calendar day, with no zone applied", () => {
  assert.equal(day("2026-10-04"), "4 Oct 2026");
  assert.equal(day("2026-01-01"), "1 Jan 2026");
  assert.equal(day("2026-12-31", { year: false }), "31 Dec");
});

test("stamp is the clock for today and the date otherwise", () => {
  const now = Date.UTC(2026, 9, 6, 15, 0, 0); // 8:30 PM IST on 6 Oct
  assert.equal(stamp(MOMENT, { now }), "6:31 PM");
  assert.equal(stamp(MOMENT, { now, seconds: true }), "6:31:05 PM");
  // 20 h earlier is 10:31 PM IST the day before.
  assert.equal(stamp(MOMENT - 20 * 3600_000, { now }), "5 Oct, 10:31 PM");
  // The year shows once it is not the year of "now".
  assert.equal(stamp(MOMENT, { now: Date.UTC(2027, 0, 1, 12, 0, 0) }), "6 Oct 2026, 6:31 PM");
  assert.equal(isToday(MOMENT, now), true);
  assert.equal(isToday(MOMENT - 20 * 3600_000, now), false);
  // 7:00 PM UTC is already tomorrow in IST.
  assert.equal(isToday(Date.UTC(2026, 9, 6, 19, 0, 0), now), false);
});

test("ago counts from the real moment", () => {
  const now = MOMENT + 30 * 60_000;
  // The Webhooks bug: a UTC time with no zone, 30 minutes old, read "6h ago".
  assert.equal(ago("2026-10-06 13:01:05", { now }), "30 min ago");
  assert.equal(ago("2026-10-06 13:01:05", { now, short: true }), "30m ago");
  assert.equal(ago("2026-10-06T18:31:05", { now }), "30 min ago");
  assert.equal(ago(MOMENT, { now: MOMENT + 10_000 }), "just now");
  assert.equal(ago(MOMENT, { now: MOMENT + 3 * 3600_000 }), "3 h ago");
  assert.equal(ago(MOMENT, { now: MOMENT + 3 * 3600_000, short: true }), "3h ago");
  assert.equal(ago(MOMENT, { now: MOMENT + 86400_000 }), "1 day ago");
  assert.equal(ago(MOMENT, { now: MOMENT + 5 * 86400_000 }), "5 days ago");
  assert.equal(ago(MOMENT, { now: MOMENT + 5 * 86400_000, short: true }), "5d ago");
  // A clock a little ahead of ours is "just now", not a negative age.
  assert.equal(ago(MOMENT, { now: MOMENT - 5000 }), "just now");
});

test("ago switches to the date when asked", () => {
  const now = MOMENT + 9 * 86400_000;
  assert.equal(ago(MOMENT, { now, dateAfterDays: 7 }), day(MOMENT, { year: "auto" }));
  assert.equal(ago(MOMENT, { now: MOMENT + 86400_000, dateAfterDays: 7 }), "1 day ago");
});

test("an air date is future or not by the IST calendar", () => {
  const now = Date.UTC(2026, 9, 6, 19, 0, 0); // 12:30 AM IST on 7 Oct
  assert.equal(isFutureDay("2026-10-07", now), false);
  assert.equal(isFutureDay("2026-10-08", now), true);
  assert.equal(isFutureDay("2026-10-06", now), false);
  assert.equal(isFutureDay(null, now), false);
});
