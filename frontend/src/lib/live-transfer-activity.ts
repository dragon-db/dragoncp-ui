import type { Transfer } from "@/lib/api-types";
import type { RunSummary, StageDef, StageStatus } from "@/lib/sync-types";

/**
 * Unified model of every transfer or sync currently in flight, across all
 * nine pipeline stages — from held/waiting/checking through queued, copying,
 * paused, and finishing.
 *
 * Pure module (type-only imports) so Node's test runner can verify it directly.
 */

export type LivePhase =
  "transferring" | "finishing" | "checking" | "paused" | "queued" | "waiting" | "held";

export type LiveTone = "brand" | "warn" | "idle";

export interface LiveActivityItem {
  /** Stable unique key across both sources (run id when known, else transfer id). */
  id: string;
  runId: string | null;
  transferId: string | null;
  title: string;
  seasonName: string | null;
  label: string;
  mediaType: string | null;
  isSimulation: boolean;
  phase: LivePhase;
  /** True when work is actively executing right now (brand purple, animated). */
  isWorking: boolean;
  /** Short status word for badges and compact pills. */
  phaseLabel: string;
  /** Current pipeline stage id (`ready`, `safety`, `queue`, `transfer`, …). */
  stageId: string | null;
  /** Human-readable current stage label (`Ready check`, `Safety check`, …). */
  stageLabel: string | null;
  /** Nine-segment stage strip when backed by a sync run. */
  stages: { id: string; status: StageStatus }[] | null;
  /** Engine's plain-English sentence for what this item is doing right now. */
  summary: string | null;
  /** 0–100 when copying or paused; null when not yet copying. */
  percent: number | null;
  speedBps: number | null;
  etaSeconds: number | null;
  bytesTransferred: number | null;
  totalBytes: number | null;
  transport: string | null;
  queueReason: string | null;
  transfer: Transfer | null;
  run: RunSummary | null;
}

export interface LiveActivitySummary {
  items: LiveActivityItem[];
  total: number;
  hasActivity: boolean;
  copyingCount: number;
  workingCount: number;
  pausedCount: number;
  queuedCount: number;
  waitingCount: number;
  heldCount: number;
  checkingCount: number;
  finishingCount: number;
  /** Combined bytes/sec across all actively copying transfers. */
  totalSpeedBps: number;
  /** Remaining bytes across copying transfers that report total size. */
  totalRemainingBytes: number;
  /**
   * Aggregate 0–100 progress across copying transfers (weighted by total_bytes
   * when available, else simple average), or paused transfers if none are
   * copying. Null when everything is in pre-copy / post-copy stages.
   */
  overallPercent: number | null;
  /** Brand when anything is actively moving/checking; warn when only waiting/paused/queued/held. */
  primaryTone: LiveTone;
  /** Most important active item to headline in compact surfaces like the sidebar. */
  primaryItem: LiveActivityItem | null;
}

const FALLBACK_STAGE_LABELS: Record<string, string> = {
  receive: "Receive",
  identify: "Identify",
  batch: "Batch",
  ready: "Ready check",
  safety: "Safety check",
  queue: "Queue",
  transfer: "Transfer",
  finish: "Finish",
  tell: "Tell",
};

const PHASE_PRIORITY: Record<LivePhase, number> = {
  transferring: 0,
  finishing: 1,
  checking: 2,
  paused: 3,
  queued: 4,
  waiting: 5,
  held: 6,
};

const LIVE_RUN_STATES = new Set([
  "held",
  "waiting",
  "checking",
  "queued",
  "transferring",
  "paused",
  "finishing",
]);

const ACTIVE_TRANSFER_STATUSES = new Set(["running", "pending", "queued", "paused"]);

function clampPercent(value: number): number {
  return Math.max(0, Math.min(100, Math.round(value)));
}

function readTransferPercent(transfer: Transfer): number {
  if (transfer.progress_percent != null && Number.isFinite(transfer.progress_percent)) {
    return clampPercent(transfer.progress_percent);
  }
  if (transfer.progress) {
    const match = transfer.progress.match(/(\d{1,3})%/);
    if (match) return clampPercent(Number(match[1]));
  }
  return 0;
}

export function resolveStageLabel(
  stageId: string | null | undefined,
  stageDefs?: StageDef[]
): string | null {
  if (!stageId) return null;
  const fromDef = stageDefs?.find((stage) => stage.id === stageId)?.label;
  return fromDef ?? FALLBACK_STAGE_LABELS[stageId] ?? stageId;
}

function resolvePhase(transfer: Transfer | null, run: RunSummary | null): LivePhase {
  if (transfer) {
    if (transfer.status === "running" || transfer.status === "pending") return "transferring";
    if (transfer.status === "paused") return "paused";
    if (run?.state === "finishing") return "finishing";
    if (transfer.status === "queued") return "queued";
  }
  switch (run?.state) {
    case "transferring":
      return "transferring";
    case "finishing":
      return "finishing";
    case "checking":
      return "checking";
    case "paused":
      return "paused";
    case "queued":
      return "queued";
    case "waiting":
      return "waiting";
    case "held":
    default:
      return "held";
  }
}

function resolvePhaseLabel(
  phase: LivePhase,
  transfer: Transfer | null,
  run: RunSummary | null
): string {
  switch (phase) {
    case "transferring":
      return transfer?.status === "pending" ? "Starting" : "Copying";
    case "finishing":
      return "Finishing";
    case "checking":
      return "Safety check";
    case "paused":
      return "Paused";
    case "queued":
      if (run?.login_wait) return "Waiting for login";
      if (transfer?.queue_reason === "path") return "Waiting for folder";
      return "Queued";
    case "waiting":
      if (run?.login_wait) return "Waiting for login";
      if (run?.current_stage === "safety") return "Waiting on viewer";
      return "Waiting";
    case "held":
      return "Held";
  }
}

function stripEmDash(value: string): string {
  return value.replace(/\s*—\s*/g, " · ");
}

function buildItem(
  transfer: Transfer | null,
  run: RunSummary | null,
  stageDefs?: StageDef[]
): LiveActivityItem {
  const phase = resolvePhase(transfer, run);
  const isWorking = phase === "transferring" || phase === "checking" || phase === "finishing";
  const rawTitle =
    transfer?.parsed_title || transfer?.folder_name || run?.title || run?.label || "Transfer";
  const title = stripEmDash(rawTitle);
  const seasonName = transfer?.season_name || run?.season_name || null;
  const label = seasonName
    ? `${title} · ${seasonName}`
    : run?.label
      ? stripEmDash(run.label)
      : title;

  const stageId =
    run?.current_stage ?? (transfer ? (transfer.status === "queued" ? "queue" : "transfer") : null);
  const stageLabel = resolveStageLabel(stageId, stageDefs);

  const hasTransferProgress = transfer != null && (phase === "transferring" || phase === "paused");
  const isRunning = transfer?.status === "running";

  return {
    id: run?.run_id ?? transfer?.id ?? "unknown",
    runId: run?.run_id ?? transfer?.sync_run_id ?? null,
    transferId: transfer?.id ?? run?.transfer_id ?? null,
    title,
    seasonName,
    label,
    mediaType: transfer?.media_type ?? run?.media_type ?? null,
    isSimulation: Boolean(transfer?.is_simulation || run?.is_simulation),
    phase,
    isWorking,
    phaseLabel: resolvePhaseLabel(phase, transfer, run),
    stageId,
    stageLabel,
    stages: run?.stages ?? null,
    summary: run?.current_summary ? stripEmDash(run.current_summary) : null,
    percent: hasTransferProgress ? readTransferPercent(transfer) : null,
    speedBps: isRunning && transfer.speed_bps != null ? transfer.speed_bps : null,
    etaSeconds: isRunning && transfer.eta_seconds != null ? transfer.eta_seconds : null,
    bytesTransferred: transfer?.bytes_transferred ?? null,
    totalBytes: transfer?.total_bytes ?? null,
    transport: transfer?.transport ?? null,
    queueReason: transfer?.queue_reason ?? null,
    transfer,
    run,
  };
}

/**
 * Merge active transfer rows (which carry live speed/percent/ETA) with live
 * sync runs (which cover all 9 stages including held, waiting, checking, and
 * finishing). Deduplicates pairs that represent the same job.
 */
export function mergeLiveActivity(
  transfers: Transfer[] = [],
  runs: RunSummary[] = [],
  stageDefs?: StageDef[]
): LiveActivitySummary {
  const activeTransfers = transfers.filter((t) => ACTIVE_TRANSFER_STATUSES.has(t.status));
  const liveRuns = runs.filter((r) => LIVE_RUN_STATES.has(r.state));

  const runById = new Map<string, RunSummary>();
  const runByTransferId = new Map<string, RunSummary>();
  for (const run of liveRuns) {
    runById.set(run.run_id, run);
    if (run.transfer_id) runByTransferId.set(run.transfer_id, run);
  }

  const matchedRunIds = new Set<string>();
  const items: LiveActivityItem[] = [];

  for (const transfer of activeTransfers) {
    const run =
      runByTransferId.get(transfer.id) ??
      (transfer.sync_run_id ? runById.get(transfer.sync_run_id) : undefined) ??
      null;
    if (run) matchedRunIds.add(run.run_id);
    items.push(buildItem(transfer, run, stageDefs));
  }

  for (const run of liveRuns) {
    if (matchedRunIds.has(run.run_id)) continue;
    items.push(buildItem(null, run, stageDefs));
  }

  items.sort((a, b) => {
    const phaseDiff = PHASE_PRIORITY[a.phase] - PHASE_PRIORITY[b.phase];
    if (phaseDiff !== 0) return phaseDiff;
    // Higher progress first among copying/paused transfers so the soonest to
    // finish headlines the compact sidebar dock.
    const pctDiff = (b.percent ?? -1) - (a.percent ?? -1);
    if (pctDiff !== 0) return pctDiff;
    return a.label.localeCompare(b.label);
  });

  let copyingCount = 0;
  let finishingCount = 0;
  let checkingCount = 0;
  let pausedCount = 0;
  let queuedCount = 0;
  let waitingCount = 0;
  let heldCount = 0;
  let totalSpeedBps = 0;
  let totalRemainingBytes = 0;

  const copyingItems: LiveActivityItem[] = [];
  const pausedItems: LiveActivityItem[] = [];

  for (const item of items) {
    switch (item.phase) {
      case "transferring":
        copyingCount += 1;
        copyingItems.push(item);
        if (item.speedBps && Number.isFinite(item.speedBps)) {
          totalSpeedBps += item.speedBps;
        }
        if (item.totalBytes != null && item.bytesTransferred != null) {
          totalRemainingBytes += Math.max(0, item.totalBytes - item.bytesTransferred);
        }
        break;
      case "finishing":
        finishingCount += 1;
        break;
      case "checking":
        checkingCount += 1;
        break;
      case "paused":
        pausedCount += 1;
        pausedItems.push(item);
        break;
      case "queued":
        queuedCount += 1;
        break;
      case "waiting":
        waitingCount += 1;
        break;
      case "held":
        heldCount += 1;
        break;
    }
  }

  const workingCount = copyingCount + checkingCount + finishingCount;
  const overallPercent = computeOverallPercent(copyingItems.length ? copyingItems : pausedItems);
  const primaryTone: LiveTone = items.length === 0 ? "idle" : workingCount > 0 ? "brand" : "warn";

  return {
    items,
    total: items.length,
    hasActivity: items.length > 0,
    copyingCount,
    workingCount,
    pausedCount,
    queuedCount,
    waitingCount,
    heldCount,
    checkingCount,
    finishingCount,
    totalSpeedBps,
    totalRemainingBytes,
    overallPercent,
    primaryTone,
    primaryItem: items[0] ?? null,
  };
}

function computeOverallPercent(items: LiveActivityItem[]): number | null {
  if (!items.length) return null;

  const allHaveTotals = items.every(
    (item) =>
      item.totalBytes != null &&
      item.totalBytes > 0 &&
      item.bytesTransferred != null &&
      Number.isFinite(item.bytesTransferred)
  );
  if (allHaveTotals) {
    let done = 0;
    let total = 0;
    for (const item of items) {
      done += Math.max(0, item.bytesTransferred ?? 0);
      total += item.totalBytes ?? 0;
    }
    if (total > 0) return clampPercent((done / total) * 100);
  }

  const percents = items
    .map((item) => item.percent)
    .filter((value): value is number => value != null && Number.isFinite(value));
  if (!percents.length) return null;
  const sum = percents.reduce((acc, value) => acc + value, 0);
  return clampPercent(sum / percents.length);
}

/**
 * Compact headline for the top navbar pill on `sm+` screens, e.g.
 * "42%", "42% · 3", "Checking", "2 waiting", "Paused", "Held".
 */
export function compactNavbarReadout(summary: LiveActivitySummary): string {
  if (!summary.hasActivity) return "";
  if (summary.copyingCount > 0) {
    const pct = summary.overallPercent != null ? `${summary.overallPercent}%` : "Copying";
    return summary.total > 1 ? `${pct} · ${summary.total}` : pct;
  }
  if (summary.finishingCount > 0) {
    return summary.total > 1 ? `Finishing · ${summary.total}` : "Finishing";
  }
  if (summary.checkingCount > 0) {
    return summary.total > 1 ? `Checking · ${summary.total}` : "Checking";
  }
  if (summary.pausedCount > 0) {
    const pct = summary.overallPercent != null ? ` ${summary.overallPercent}%` : "";
    return summary.total > 1 ? `Paused · ${summary.total}` : `Paused${pct}`;
  }
  if (summary.queuedCount > 0) {
    return `${summary.total} queued`;
  }
  if (summary.waitingCount > 0) {
    if (summary.total === 1 && summary.primaryItem?.stageId === "safety") {
      if (summary.primaryItem.run?.login_wait) return "Login wait";
      return "Viewer wait";
    }
    return summary.total > 1 ? `${summary.total} waiting` : "Waiting";
  }
  if (summary.heldCount > 0) {
    return summary.total > 1 ? `${summary.total} held` : "Held";
  }
  return `${summary.total} active`;
}

/**
 * Short breakdown of everything behind the primary item, for the sidebar dock
 * footer when more than one transfer/sync is live.
 */
export function moreItemsSummary(summary: LiveActivitySummary): string | null {
  if (summary.total <= 1) return null;
  const rest = summary.items.slice(1);
  const parts: string[] = [];
  const counts: Partial<Record<LivePhase, number>> = {};
  for (const item of rest) {
    counts[item.phase] = (counts[item.phase] ?? 0) + 1;
  }
  if (counts.transferring) parts.push(`${counts.transferring} copying`);
  if (counts.checking) parts.push(`${counts.checking} checking`);
  if (counts.finishing) parts.push(`${counts.finishing} finishing`);
  if (counts.paused) parts.push(`${counts.paused} paused`);
  if (counts.queued) parts.push(`${counts.queued} queued`);
  if (counts.waiting) parts.push(`${counts.waiting} waiting`);
  if (counts.held) parts.push(`${counts.held} held`);
  return `+${rest.length} more${parts.length ? ` · ${parts.join(", ")}` : ""}`;
}
