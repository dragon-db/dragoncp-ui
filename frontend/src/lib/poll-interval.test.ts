import assert from "node:assert/strict";
import { test } from "node:test";
import { ACTIVE_POLL_MS, IDLE_POLL_MS, activeTransfersPollMs } from "./poll-interval.ts";

test("nothing active and live updates connected: the slow poll", () => {
  assert.equal(activeTransfersPollMs(0, true), IDLE_POLL_MS);
  assert.equal(IDLE_POLL_MS, 15000);
});

test("anything active keeps the quick poll, connected or not", () => {
  assert.equal(activeTransfersPollMs(1, true), ACTIVE_POLL_MS);
  assert.equal(activeTransfersPollMs(3, false), ACTIVE_POLL_MS);
  assert.equal(ACTIVE_POLL_MS, 5000);
});

test("without live updates the poll is all there is, so it stays quick", () => {
  assert.equal(activeTransfersPollMs(0, false), ACTIVE_POLL_MS);
});

test("before the first answer nothing is assumed idle", () => {
  assert.equal(activeTransfersPollMs(undefined, true), ACTIVE_POLL_MS);
  assert.equal(activeTransfersPollMs(undefined, false), ACTIVE_POLL_MS);
});
