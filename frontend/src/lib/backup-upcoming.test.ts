import assert from "node:assert/strict";
import { test } from "node:test";
import { formatTimeUntil, msUntilEligible } from "./backup-upcoming.ts";
import type { AutoDeleteQueueItem, IndexVersion } from "./backup-types.ts";

const NOW = Date.UTC(2026, 10, 28, 12, 0, 0);
const HOUR = 3_600_000;

function item(dueNow: boolean, eligibleAt: string | null): AutoDeleteQueueItem {
  return {
    version: { capture_id: "v1" } as IndexVersion,
    rule: "keep",
    why: "",
    due_now: dueNow,
    eligible_at: eligibleAt,
  };
}

test("due now is the server's word, whatever the date says", () => {
  assert.equal(msUntilEligible(item(true, "2026-12-30T00:00:00Z"), NOW), 0);
  assert.equal(formatTimeUntil(msUntilEligible(item(true, null), NOW)), "Due now");
});

test("a version that is not due yet never reads as due now", () => {
  assert.equal(msUntilEligible(item(false, "2026-11-28T15:00:00Z"), NOW), 3 * HOUR);
  // The clock here runs ahead of the server's: still not due.
  assert.ok(msUntilEligible(item(false, "2026-11-28T11:00:00Z"), NOW) > 0);
  assert.ok(msUntilEligible(item(false, null), NOW) > 0);
});

test("the wait is worded in hours, then days", () => {
  assert.equal(formatTimeUntil(0), "Due now");
  assert.equal(formatTimeUntil(HOUR), "In 1h");
  assert.equal(formatTimeUntil(23 * HOUR), "In 23h");
  assert.equal(formatTimeUntil(25 * HOUR), "In 2 days");
  assert.equal(formatTimeUntil(24 * HOUR), "In 1 day");
});
