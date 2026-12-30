import assert from "node:assert/strict";
import { test } from "node:test";
import type { Transfer } from "./api-types.ts";
import type { RunSummary } from "./sync-types.ts";
import {
  compactNavbarReadout,
  mergeLiveActivity,
  moreItemsSummary,
} from "./live-transfer-activity.ts";

function makeTransfer(overrides: Partial<Transfer> = {}): Transfer {
  return {
    id: "tr_1",
    status: "running",
    progress: "42%",
    media_type: "tvshows",
    folder_name: "Example Show",
    season_name: "Season 01",
    parsed_title: "Example Show",
    operation_type: "folder",
    source_path: "/remote/shows/Example Show/Season 01",
    dest_path: "/local/shows/Example Show/Season 01",
    log_count: 10,
    progress_percent: 42,
    bytes_transferred: 420_000_000,
    total_bytes: 1_000_000_000,
    speed_bps: 50_000_000,
    eta_seconds: 12,
    transport: "daemon",
    sync_run_id: "run_1",
    ...overrides,
  };
}

function makeRun(overrides: Partial<RunSummary> = {}): RunSummary {
  return {
    run_id: "run_1",
    kind: "sonarr_webhook",
    kind_label: "Sonarr webhook",
    label: "Example Show — Season 01",
    title: "Example Show",
    season_name: "Season 01",
    media_type: "tvshows",
    source: "sonarr",
    state: "transferring",
    state_label: "Copying",
    current_stage: "transfer",
    current_summary: "Copying over the fast transfer server.",
    outcome: null,
    outcome_message: null,
    transfer_id: "tr_1",
    parent_run_id: null,
    parent_relation: null,
    is_simulation: false,
    requested_by: { kind: "automated", name: "Sonarr", label: "AUTO / Sonarr" },
    stages: [
      { id: "receive", status: "passed" },
      { id: "identify", status: "passed" },
      { id: "batch", status: "passed" },
      { id: "ready", status: "passed" },
      { id: "safety", status: "passed" },
      { id: "queue", status: "passed" },
      { id: "transfer", status: "running" },
      { id: "finish", status: "pending" },
      { id: "tell", status: "pending" },
    ],
    webhook_count: 1,
    next_check_at: null,
    created_at: "2026-12-22T10:00:00Z",
    updated_at: "2026-12-22T10:00:30Z",
    started_at: "2026-12-22T10:00:00Z",
    finished_at: null,
    ...overrides,
  };
}

test("idle when neither active transfers nor live runs exist", () => {
  const summary = mergeLiveActivity([], []);
  assert.equal(summary.hasActivity, false);
  assert.equal(summary.total, 0);
  assert.equal(summary.primaryTone, "idle");
  assert.equal(summary.overallPercent, null);
  assert.equal(summary.primaryItem, null);
  assert.equal(compactNavbarReadout(summary), "");
  assert.equal(moreItemsSummary(summary), null);
});

test("deduplicates a transfer with its matching sync run and preserves live metrics + stages", () => {
  const transfer = makeTransfer({ id: "tr_1", sync_run_id: "run_1", progress_percent: 65 });
  const run = makeRun({ run_id: "run_1", transfer_id: "tr_1", state: "transferring" });
  const summary = mergeLiveActivity([transfer], [run]);

  assert.equal(summary.total, 1);
  assert.equal(summary.copyingCount, 1);
  assert.equal(summary.primaryTone, "brand");
  assert.equal(summary.overallPercent, 42); // weighted by bytes_transferred / total_bytes
  assert.equal(summary.totalSpeedBps, 50_000_000);
  assert.equal(summary.primaryItem?.stages?.length, 9);
  assert.equal(summary.primaryItem?.percent, 65);
  assert.equal(summary.primaryItem?.stageLabel, "Transfer");
});

test("includes pre-queue runs across all stages: held, waiting, playback guard, checking", () => {
  const held = makeRun({
    run_id: "run_held",
    transfer_id: null,
    state: "held",
    state_label: "Waiting for a person",
    current_stage: "batch",
    label: "Alpha Film",
  });
  const waitingDownload = makeRun({
    run_id: "run_wait",
    transfer_id: null,
    state: "waiting",
    state_label: "Waiting for the download",
    current_stage: "ready",
    label: "Bravo Show — Season 02",
  });
  const waitingPlayback = makeRun({
    run_id: "run_play",
    transfer_id: null,
    state: "waiting",
    state_label: "Waiting",
    current_stage: "safety",
    label: "Charlie Film",
  });
  const checking = makeRun({
    run_id: "run_check",
    transfer_id: null,
    state: "checking",
    state_label: "Checking safety",
    current_stage: "safety",
    label: "Delta Show — Season 01",
  });

  const summary = mergeLiveActivity([], [held, waitingDownload, waitingPlayback, checking]);
  assert.equal(summary.total, 4);
  assert.equal(summary.checkingCount, 1);
  assert.equal(summary.waitingCount, 2);
  assert.equal(summary.heldCount, 1);
  assert.equal(summary.primaryTone, "brand"); // checking is actively working
  assert.equal(summary.items[0].id, "run_check");
  assert.equal(summary.items[0].phaseLabel, "Safety check");
  assert.equal(summary.items.find((i) => i.id === "run_play")?.phaseLabel, "Waiting on viewer");
  assert.equal(summary.items.find((i) => i.id === "run_wait")?.phaseLabel, "Waiting");
  assert.equal(compactNavbarReadout(summary), "Checking · 4");
  assert.equal(moreItemsSummary(summary), "+3 more · 2 waiting, 1 held");
});

test("uses warn tone when items are only paused, queued, waiting, or held", () => {
  const waitingPlayback = makeRun({
    run_id: "run_play",
    transfer_id: null,
    state: "waiting",
    current_stage: "safety",
    label: "Charlie Film",
  });
  const summary = mergeLiveActivity([], [waitingPlayback]);
  assert.equal(summary.primaryTone, "warn");
  assert.equal(compactNavbarReadout(summary), "Viewer wait");
});

test("a sync that waits for a login says so, waiting or queued", () => {
  const waiting = makeRun({
    run_id: "run_login",
    transfer_id: null,
    state: "waiting",
    current_stage: "safety",
    login_wait: true,
  });
  const alone = mergeLiveActivity([], [waiting]);
  assert.equal(alone.items[0].phaseLabel, "Waiting for login");
  assert.equal(compactNavbarReadout(alone), "Login wait");

  const queued = makeRun({ state: "queued", current_stage: "queue", login_wait: true });
  const transfer = makeTransfer({ id: "tr_1", status: "queued", sync_run_id: "run_1" });
  assert.equal(mergeLiveActivity([transfer], [queued]).items[0].phaseLabel, "Waiting for login");
});

test("sorts transferring > finishing > checking > paused > queued > waiting > held", () => {
  const summary = mergeLiveActivity(
    [
      makeTransfer({
        id: "tr_q",
        status: "queued",
        sync_run_id: "run_q",
        folder_name: "Queued Show",
        parsed_title: "Queued Show",
      }),
      makeTransfer({
        id: "tr_p",
        status: "paused",
        sync_run_id: "run_p",
        progress_percent: 30,
        bytes_transferred: null,
        total_bytes: null,
        folder_name: "Paused Show",
        parsed_title: "Paused Show",
      }),
      makeTransfer({
        id: "tr_r",
        status: "running",
        sync_run_id: "run_r",
        progress_percent: 70,
        bytes_transferred: 700,
        total_bytes: 1000,
        folder_name: "Running Show",
        parsed_title: "Running Show",
      }),
    ],
    [
      makeRun({ run_id: "run_h", transfer_id: null, state: "held", label: "Held" }),
      makeRun({ run_id: "run_w", transfer_id: null, state: "waiting", label: "Waiting" }),
      makeRun({ run_id: "run_c", transfer_id: null, state: "checking", label: "Checking" }),
      makeRun({ run_id: "run_f", transfer_id: null, state: "finishing", label: "Finishing" }),
      makeRun({ run_id: "run_q", transfer_id: "tr_q", state: "queued", label: "Queued Show" }),
      makeRun({ run_id: "run_p", transfer_id: "tr_p", state: "paused", label: "Paused Show" }),
      makeRun({
        run_id: "run_r",
        transfer_id: "tr_r",
        state: "transferring",
        label: "Running Show",
      }),
    ]
  );

  assert.deepEqual(
    summary.items.map((i) => i.phase),
    ["transferring", "finishing", "checking", "paused", "queued", "waiting", "held"]
  );
  assert.equal(summary.overallPercent, 70);
  assert.equal(compactNavbarReadout(summary), "70% · 7");
});

test("ignores terminal runs and terminal transfers", () => {
  const summary = mergeLiveActivity(
    [makeTransfer({ status: "completed" }), makeTransfer({ id: "tr_2", status: "failed" })],
    [
      makeRun({ run_id: "run_done", state: "completed", transfer_id: null }),
      makeRun({ run_id: "run_ref", state: "refused", transfer_id: null }),
    ]
  );
  assert.equal(summary.hasActivity, false);
  assert.equal(summary.total, 0);
});

test("strips em dashes from backend run labels", () => {
  const run = makeRun({
    run_id: "run_em",
    transfer_id: null,
    state: "waiting",
    title: "Example Show",
    season_name: "Season 01",
    label: "Example Show — Season 01",
  });
  const summary = mergeLiveActivity([], [run]);
  assert.equal(summary.primaryItem?.label, "Example Show · Season 01");
  assert.equal(summary.primaryItem?.label.includes("—"), false);
});

test("computes weighted overall percent across multiple copying transfers", () => {
  const t1 = makeTransfer({
    id: "tr_1",
    sync_run_id: null,
    bytes_transferred: 100,
    total_bytes: 1000,
    progress_percent: 10,
    speed_bps: 10_000_000,
  });
  const t2 = makeTransfer({
    id: "tr_2",
    sync_run_id: null,
    bytes_transferred: 9000,
    total_bytes: 9000,
    progress_percent: 100,
    speed_bps: 20_000_000,
  });
  const summary = mergeLiveActivity([t1, t2], []);
  // (100 + 9000) / (1000 + 9000) = 91%
  assert.equal(summary.overallPercent, 91);
  assert.equal(summary.totalSpeedBps, 30_000_000);
  assert.equal(summary.totalRemainingBytes, 900);
});
