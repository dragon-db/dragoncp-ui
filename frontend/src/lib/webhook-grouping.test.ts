import assert from "node:assert/strict";
import { test } from "node:test";
import type { WebhookNotification } from "./api-types.ts";
import { groupStatus, isSyncable, statusInfo } from "./webhook-grouping.ts";

const arrival = (status: string, manual = false) =>
  ({ status, requires_manual_sync: manual }) as unknown as WebhookNotification;

test("a season waiting for a person says so, although one episode is still on its way", () => {
  assert.equal(
    groupStatus([arrival("pending"), arrival("pending", true)]),
    "MANUAL_SYNC_REQUIRED"
  );
  assert.equal(groupStatus([arrival("pending"), arrival("completed")]), "pending");
});

test("a rename for a series with no folder here is neither pending nor completed", () => {
  assert.deepEqual(statusInfo("not_here"), { label: "Not here", tone: "warn" });
});

test("a cancelled arrival is not completed, and can be synced", () => {
  const cancelled = arrival("cancelled");
  assert.equal(groupStatus([cancelled, arrival("completed")]), "cancelled");
  assert.equal(statusInfo("cancelled").label, "Cancelled");
  assert.equal(isSyncable(cancelled), true);
  assert.equal(isSyncable(arrival("completed")), false);
});
