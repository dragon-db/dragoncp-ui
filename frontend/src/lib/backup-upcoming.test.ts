import assert from "node:assert/strict";
import { test } from "node:test";
import { formatTimeUntil, predictUpcomingDeletes } from "./backup-upcoming.ts";
import { parseApiTime } from "./time.ts";
import type { IndexVersion, RetentionRule } from "./backup-types.ts";

const NOW = Date.UTC(2026, 10, 28, 12, 0, 0); // 28 Nov 2026 12:00 UTC
const HOUR = 3_600_000;
const DAY = 86_400_000;

function iso(ms: number): string {
  return parseApiTime(ms)!.toISOString();
}

function makeRule(overrides: Partial<RetentionRule> = {}): RetentionRule {
  return {
    enabled: true,
    keep: 2,
    grace_hours: 24,
    keep_movies: 0,
    keep_shows: 0,
    keep_anime: 0,
    max_age_days: 0,
    extras_days: 0,
    unidentified_days: 0,
    max_gb: 0,
    daily: false,
    ...overrides,
  };
}

function makeVersion(
  id: string,
  capturedAtMs: number,
  overrides: Partial<IndexVersion> = {}
): IndexVersion {
  return {
    capture_id: id,
    kind: "slot",
    display: "Example Show · S01E12",
    library: "shows",
    title: "Example Show",
    title_folder: "Example Show",
    media_title_id: 42,
    season_number: 1,
    episode_number: 12,
    release_year: null,
    captured_at: iso(capturedAtMs),
    reason: "sync_replace",
    reason_label: "Replaced by a sync",
    origin: "sync",
    run_id: null,
    pinned: false,
    total_size: 1_000_000_000,
    file_count: 1,
    capture_path: `shows/Example Show/${id}`,
    checked_at: null,
    link: {
      state: "ok",
      label: "Ready",
      explain: "",
      group: "ok",
      restorable: true,
      flags: [],
      title_folder: "Example Show",
      target: null,
      current: null,
    },
    files: [
      {
        name: `Example Show - S01E12 [${id}].mkv`,
        size: 1_000_000_000,
        is_media: true,
        role: "video",
        library_path: null,
        path_source: "recorded",
        season_number: 1,
        episode_number: 12,
        media_file_id: null,
        fingerprinted: true,
      },
    ],
    ...overrides,
  };
}

test("oldest copies above keep count are selected first, respecting grace period", () => {
  // v1 (oldest, 5 days ago), v2 (10 hours ago), v3 (5 hours ago), v4 (1 hour ago)
  // keep = 2, grace = 24h:
  // - v4, v3 are newest 2 -> kept
  // - v1 is already past grace -> due now
  // - v2 is inside grace -> becomes eligible in 14h (included in 3-day window, not 0-day window)
  const versions = [
    makeVersion("v1", NOW - 5 * DAY),
    makeVersion("v2", NOW - 10 * HOUR),
    makeVersion("v3", NOW - 5 * HOUR),
    makeVersion("v4", NOW - 1 * HOUR),
  ];

  const dueOnly = predictUpcomingDeletes(versions, makeRule(), 0, NOW);
  assert.deepEqual(
    dueOnly.items.map((item) => item.version.capture_id),
    ["v1"]
  );
  assert.equal(dueOnly.dueNowCount, 1);
  assert.equal(dueOnly.soonCount, 0);

  const next3Days = predictUpcomingDeletes(versions, makeRule(), 3, NOW);
  assert.deepEqual(
    next3Days.items.map((item) => item.version.capture_id),
    ["v1", "v2"]
  );
  assert.equal(next3Days.items[0].dueNow, true);
  assert.equal(next3Days.items[1].dueNow, false);
  assert.equal(next3Days.items[1].msUntil, 14 * HOUR);
});

test("pinned versions are never scheduled for auto-delete", () => {
  const versions = [
    makeVersion("v1", NOW - 10 * DAY, { pinned: true }),
    makeVersion("v2", NOW - 5 * DAY),
    makeVersion("v3", NOW - 2 * DAY),
  ];
  const result = predictUpcomingDeletes(versions, makeRule({ keep: 1 }), 7, NOW);
  assert.deepEqual(
    result.items.map((item) => item.version.capture_id),
    ["v2"]
  );
});

test("max_age_days predicts backups crossing the age threshold within the horizon", () => {
  // max_age_days = 30: a 28-day-old sole backup crosses in 2 days (inside 3-day window)
  // a 20-day-old backup crosses in 10 days (outside 3-day window, inside 14-day window)
  const versions = [
    makeVersion("old-28d", NOW - 28 * DAY, { episode_number: 1 }),
    makeVersion("old-20d", NOW - 20 * DAY, { episode_number: 2 }),
  ];
  const rule = makeRule({ max_age_days: 30 });

  const in3 = predictUpcomingDeletes(versions, rule, 3, NOW);
  assert.deepEqual(
    in3.items.map((item) => item.version.capture_id),
    ["old-28d"]
  );
  assert.equal(in3.items[0].rule, "max_age");
  assert.equal(in3.items[0].msUntil, 2 * DAY);

  const in14 = predictUpcomingDeletes(versions, rule, 14, NOW);
  assert.deepEqual(
    in14.items.map((item) => item.version.capture_id),
    ["old-28d", "old-20d"]
  );
});

test("formatTimeUntil formats due now, hours, and days clearly", () => {
  assert.equal(formatTimeUntil(0), "Due now");
  assert.equal(formatTimeUntil(3 * HOUR), "In 3h");
  assert.equal(formatTimeUntil(26 * HOUR), "In 2 days");
});
