import { useMemo } from "react";
import { cn } from "@/lib/utils";
import { formatSpan, stageAnchor } from "@/lib/pipeline";
import type { RunDetail, RunEvent, StageDetail } from "@/lib/sync-types";
import { useTransferLogs } from "@/hooks/useTransfers";
import { formatBytes, formatEta, formatSpeed } from "@/lib/transfer-progress";
import { StageNode, StageStatusBadge } from "@/components/pipeline/pipeline-bits";
import {
  Fact,
  PathBlock,
  ProgressMeter,
  TransportBadge,
} from "@/components/transfers/transfer-bits";
import { TransferLogConsole } from "@/components/transfers/transfer-logs";
import { StatusBadge } from "@/components/webhooks/webhook-bits";
import { IconInfoCircle, IconX } from "@tabler/icons-react";
import { stamp, toMs } from "@/lib/time";

/**
 * One stage of a sync, opened from its card in the flow above: what it
 * decided, the facts it decided on, and the log lines it wrote.
 *
 * One at a time, on purpose. The flow already says how every stage ended in a
 * word; reading nine sentences and nine logs to find the one that matters is
 * what the cards are there to spare. A skipped stage still opens — why it was
 * skipped is the point of showing it.
 */
export function StagePanel({
  run,
  stage,
  index,
  showTransferFacts = true,
  onClose,
}: {
  run: RunDetail;
  stage: StageDetail;
  /** Its place in the pipeline, from 0. */
  index: number;
  /**
   * The copy's own progress, facts and rsync output under the Transfer stage.
   * Off inside a transfer's row, which already shows all three.
   */
  showTransferFacts?: boolean;
  onClose: () => void;
}) {
  const took = durationText(stage.started_at, stage.finished_at);
  // A skipped stage's reason is usually the kind's own note; say it once.
  const showPolicy =
    stage.mode !== "run" && stage.policy_note && stage.policy_note !== stage.summary;

  return (
    <section
      // Several runs can be open on one page — one per expanded transfer — so
      // the anchor carries the run as well as the stage.
      id={stageAnchor(run.run_id, stage.id)}
      aria-label={`Stage ${index + 1}, ${stage.label}`}
      className="scroll-mt-20 rounded-xl border border-border bg-card"
    >
      <header className="flex items-start gap-3 border-b border-border/70 px-4 py-3">
        <StageNode status={stage.status} className="mt-0.5 size-7" iconClassName="size-3.5" />
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
            <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
              {index + 1}
            </span>
            <span className="text-sm font-semibold text-foreground">{stage.label}</span>
            <span className="text-xs text-muted-foreground">{stage.tagline}</span>
            {stage.mode === "diff" && (
              <span className="rounded-[5px] border border-amber-500/30 px-1 py-px text-[9px] font-semibold tracking-wide text-amber-300/90 uppercase">
                Runs differently
              </span>
            )}
          </div>
          <p className="text-[13px] text-pretty text-foreground/85">
            {stage.summary || (stage.status === "pending" ? "Not reached yet." : "")}
          </p>
        </div>
        <div className="flex shrink-0 flex-col items-end gap-1">
          <StageStatusBadge status={stage.status} />
          {(stage.started_at || took) && (
            // A finished step shows when it ended, so the last step's time is
            // when the sync ended; a step still working shows when it began.
            <span
              className="font-mono text-[10.5px] text-muted-foreground tabular-nums"
              title={
                stage.finished_at
                  ? `Started ${stamp(stage.started_at, { seconds: true })}, ended ${stamp(stage.finished_at, { seconds: true })}`
                  : undefined
              }
            >
              {stage.finished_at
                ? `ended ${stamp(stage.finished_at, { seconds: true })}`
                : stamp(stage.started_at, { seconds: true })}
              {took && ` · ${took}`}
            </span>
          )}
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close the stage's details"
          className="-mt-0.5 -mr-1.5 rounded-md p-1 text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground"
        >
          <IconX className="size-4" />
        </button>
      </header>

      <div className="flex flex-col gap-4 px-4 py-3.5">
        {showPolicy && (
          <p className="flex items-start gap-2 rounded-lg border border-border bg-background/50 px-3 py-2 text-xs text-muted-foreground">
            <IconInfoCircle className="mt-px size-3.5 shrink-0" />
            <span>
              <span className="font-semibold text-foreground/90">
                {stage.mode === "skip" ? "Skipped" : "Runs differently"} for {run.kind_label}:
              </span>{" "}
              {stage.policy_note}
            </span>
          </p>
        )}

        {(stage.id !== "transfer" || showTransferFacts) && (
          <StageFacts run={run} stage={stage} expanded />
        )}

        <EventLog events={stage.events} />
      </div>
    </section>
  );
}

/** The facts a stage decided on, drawn for the stages that have any. */
function StageFacts({
  run,
  stage,
  expanded,
}: {
  run: RunDetail;
  stage: StageDetail;
  expanded: boolean;
}) {
  const detail = (stage.detail ?? {}) as Record<string, unknown>;

  // What asked, by name: the webhooks linked to this sync. In the side panel
  // the same list has a card of its own; here it answers "which episodes".
  if (stage.id === "receive" && run.webhooks.length > 0) {
    return <WebhookFacts run={run} />;
  }

  if (stage.id === "identify" && stage.status !== "pending") {
    return (
      <div className="grid gap-3 sm:grid-cols-2">
        <PathBlock label="From (remote server)" value={run.source_path ?? undefined} />
        <PathBlock label="To (this disk)" value={run.dest_path ?? undefined} />
      </div>
    );
  }

  if (stage.id === "ready") {
    return <ReadyFacts run={run} detail={detail} />;
  }

  if (stage.id === "safety" && "incoming_count" in detail) {
    return <SafetyFacts detail={detail} />;
  }

  if (stage.id === "transfer" && run.transfer) {
    return <TransferFacts run={run} stage={stage} expanded={expanded} />;
  }

  return null;
}

function WebhookFacts({ run }: { run: RunDetail }) {
  return (
    <div className="flex flex-col gap-1">
      <span className="text-[10px] font-semibold tracking-[0.1em] text-muted-foreground uppercase">
        Webhooks linked · {run.webhooks.length}
      </span>
      <ul className="flex flex-col divide-y divide-border/60 rounded-md border border-border bg-background/60">
        {run.webhooks.map((hook) => (
          <li key={hook.notification_id} className="flex items-center gap-2 px-2.5 py-1.5">
            <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-foreground/85">
              {hook.label || hook.notification_id}
            </span>
            <StatusBadge
              status={
                hook.requires_manual_sync && hook.status === "pending"
                  ? "MANUAL_SYNC_REQUIRED"
                  : hook.status
              }
            />
          </li>
        ))}
      </ul>
    </div>
  );
}

function ReadyFacts({ run, detail }: { run: RunDetail; detail: Record<string, unknown> }) {
  const downloading = asList(detail.detail);
  const stuck = asList(detail.stuck_detail);
  const eta = typeof detail.eta_seconds === "number" ? formatSpan(detail.eta_seconds) : "";
  // "playback" is the Safety stage's wait, not this one's.
  const waitingHere = run.ready_mode === "ask" || run.ready_mode === "timer";
  if (!waitingHere && !downloading.length && !stuck.length) return null;
  return (
    <div className="flex flex-col gap-3">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Fact
          label="Decided by"
          value={
            run.ready_mode === "ask"
              ? "Asking Sonarr"
              : run.ready_mode === "timer"
                ? "The fallback wait"
                : undefined
          }
        />
        <Fact
          label="Times asked"
          value={run.checks_made ? String(run.checks_made) : undefined}
          mono
        />
        <Fact label="Still downloading" value={numberText(detail.blocking)} mono tone="warn" />
        <Fact label="Time left (Sonarr)" value={eta || undefined} mono />
        <Fact
          label="Fallback wait ends"
          value={
            run.ready_mode === "timer" ? stamp(run.timer_due_at, { seconds: true }) : undefined
          }
          mono
        />
        <Fact
          label="Gives up waiting"
          value={stamp(run.ready_deadline_at, { seconds: true })}
          mono
        />
      </div>
      <FileList label="Downloading" items={downloading} />
      <FileList label="Stuck in Sonarr — not waited for" items={stuck} tone="warn" />
    </div>
  );
}

/** "x.mkv — alex on Living room TV (paused)", one per stream on a file this sync replaces. */
function watchingLines(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value
    .filter((item): item is Record<string, unknown> => !!item && typeof item === "object")
    .map((item) => {
      const file =
        String(item.path ?? "")
          .split("/")
          .pop() ?? "";
      const who = [item.user && String(item.user), item.device && `on ${String(item.device)}`]
        .filter(Boolean)
        .join(" ");
      return [file, who].filter(Boolean).join(" — ") + (item.paused ? " (paused)" : "");
    })
    .filter(Boolean);
}

function SafetyFacts({ detail }: { detail: Record<string, unknown> }) {
  const watching = watchingLines(detail.watching);
  if (watching.length && detail.incoming_count === undefined) {
    // A sync with no dry run of its own (a list of files, a restore).
    return (
      <FileList
        label="Being watched now — not replaced until it ends"
        items={watching}
        tone="warn"
      />
    );
  }
  // A sync checked before 2.4.2 mirrored the remote folder: what it listed, it
  // deleted. Since then a sync only replaces the old version of a file that
  // arrives (kept in Backups) and leaves everything else that is only here.
  const addOnly = detail.kept_count !== undefined || detail.replaced_count !== undefined;
  const deleting = Number(detail.deleted_count ?? 0);
  if (!addOnly) {
    return (
      <div className="flex flex-col gap-3">
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Fact label="Would copy" value={numberText(detail.incoming_count) ?? "0"} mono />
          <Fact
            label="Would delete"
            value={numberText(detail.deleted_count) ?? "0"}
            mono
            tone={deleting > 0 ? "warn" : undefined}
          />
          <Fact
            label="On the remote server"
            value={numberText(detail.server_file_count) ?? "0"}
            mono
          />
          <Fact label="On this disk" value={numberText(detail.local_file_count) ?? "0"} mono />
        </div>
        <FileList label="Files it would copy" items={asList(detail.incoming_files)} />
        <FileList label="Files it would delete" items={asList(detail.deleted_files)} tone="warn" />
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-3">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
        <Fact label="Would copy" value={numberText(detail.incoming_count) ?? "0"} mono />
        <Fact
          label="Old versions replaced"
          value={numberText(detail.replaced_count ?? detail.deleted_count) ?? "0"}
          mono
        />
        <Fact label="Only here, kept" value={numberText(detail.kept_count) ?? "0"} mono />
        {Number(detail.edited_count ?? 0) > 0 && (
          <Fact label="Edited here, kept" value={numberText(detail.edited_count)} mono />
        )}
        {Number(detail.overwritten_edited_count ?? 0) > 0 && (
          <Fact
            label={
              detail.overwritten_edited_sure === false
                ? "Edited here, may be written over"
                : "Edited here, written over"
            }
            value={numberText(detail.overwritten_edited_count)}
            mono
          />
        )}
        <Fact
          label="On the remote server"
          value={numberText(detail.server_file_count) ?? "0"}
          mono
        />
        <Fact label="On this disk" value={numberText(detail.local_file_count) ?? "0"} mono />
      </div>
      <FileList
        label="Being watched now — not replaced until it ends"
        items={watching}
        tone="warn"
      />
      <FileList label="Files it would copy" items={asList(detail.incoming_files)} />
      <FileList
        label="Old versions it replaces — moved to Backups once the new file is here"
        items={asList(detail.replaced_files ?? detail.deleted_files)}
      />
      <FileList
        label="Old versions with tracks edited here — the edit is not carried to the new file"
        items={asList(detail.replaced_edited_files)}
        tone="warn"
      />
      <FileList
        label={
          detail.overwritten_edited_sure === false
            ? "Tracks edited here — possibly written over (could not compare dates); a file written over goes to Backups"
            : "Tracks edited here — the remote file is newer and is copied over it; the edited file goes to Backups"
        }
        items={asList(detail.overwritten_edited_files)}
        tone="warn"
      />
      <FileList
        label="Tracks edited here — kept, not copied again"
        items={asList(detail.edited_files)}
      />
      <FileList label="Only on this disk — left alone" items={asList(detail.kept_files)} />
    </div>
  );
}

function TransferFacts({
  run,
  stage,
  expanded,
}: {
  run: RunDetail;
  stage: StageDetail;
  expanded: boolean;
}) {
  const transfer = run.transfer!;
  const running = transfer.status === "running";
  const stats = (stage.detail ?? {}) as Record<string, unknown>;
  // The rsync output is the Transfer stage's own log; fetched only while the
  // stage is open, and kept fresh only while rsync is still writing it.
  const logsQuery = useTransferLogs(transfer.transfer_id, { enabled: expanded, live: running });
  const percent = Math.round(transfer.progress_percent ?? 0);
  const size =
    transfer.total_bytes != null
      ? `${formatBytes(transfer.bytes_transferred ?? 0)} of ${formatBytes(transfer.total_bytes)}`
      : undefined;

  return (
    <div className="flex flex-col gap-3">
      {(running || transfer.status === "paused") && (
        <div className="flex items-center gap-2.5">
          <ProgressMeter percent={percent} status={transfer.status} className="flex-1" />
          <span className="w-10 shrink-0 text-right font-mono text-[11px] text-foreground tabular-nums">
            {percent}%
          </span>
        </div>
      )}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Fact
          label="Route"
          value={
            transfer.transport ? (
              <TransportBadge transport={transfer.transport} />
            ) : run.is_simulation ? (
              "Local (rehearsal)"
            ) : undefined
          }
        />
        <Fact label="Moved" value={size} mono />
        <Fact label="Speed" value={running ? formatSpeed(transfer.speed_bps) : undefined} mono />
        <Fact
          label="Time left"
          value={running ? formatEta(transfer.eta_seconds) : undefined}
          mono
        />
        <Fact label="Files copied" value={numberText(stats.regular_files_transferred)} mono />
        <Fact label="Old versions to Backups" value={numberText(stats.old_versions_moved)} mono />
        <Fact
          label="Files deleted"
          value={Number(stats.deleted_files ?? 0) > 0 ? numberText(stats.deleted_files) : undefined}
          mono
        />
        <Fact label="Size moved" value={stringText(stats.total_transferred_size)} mono />
        <Fact label="Average speed" value={stringText(stats.avg_speed)} mono />
      </div>
      <TransferLogConsole
        title={run.label}
        logs={logsQuery.data?.logs ?? []}
        live={running}
        loading={logsQuery.isLoading}
      />
    </div>
  );
}

const LEVEL_TONE: Record<string, string> = {
  error: "text-rose-400",
  warning: "text-amber-400",
  success: "text-emerald-400",
};

/** The stage's own log lines, oldest first. */
function EventLog({ events }: { events: RunEvent[] }) {
  const lines = useMemo(() => events.slice(-200), [events]);
  if (!lines.length) {
    return <p className="text-xs text-muted-foreground">Nothing was logged at this stage.</p>;
  }
  return (
    <div className="flex flex-col gap-1.5">
      <span className="text-[10px] font-semibold tracking-[0.1em] text-muted-foreground uppercase">
        Log · {events.length} line{events.length === 1 ? "" : "s"}
        {events.length > lines.length && ` · last ${lines.length}`}
      </span>
      <ol className="flex max-h-72 flex-col gap-1 overflow-y-auto rounded-md border border-border bg-background/60 px-2.5 py-2 font-mono text-[11.5px] leading-relaxed">
        {lines.map((event) => (
          <li key={event.id} className="flex gap-2.5">
            <span className="shrink-0 text-muted-foreground/70 tabular-nums">
              {stamp(event.created_at, { seconds: true })}
            </span>
            <span
              className={cn("min-w-0 break-words", LEVEL_TONE[event.level] ?? "text-foreground/85")}
            >
              {event.message}
            </span>
          </li>
        ))}
      </ol>
    </div>
  );
}

function FileList({ label, items, tone }: { label: string; items: string[]; tone?: "warn" }) {
  if (!items.length) return null;
  const shown = items.slice(0, 12);
  return (
    <div className="flex flex-col gap-1">
      <span className="text-[10px] font-semibold tracking-[0.1em] text-muted-foreground uppercase">
        {label}
      </span>
      <ul
        className={cn(
          "flex flex-col gap-0.5 rounded-md border border-border bg-background/60 px-2.5 py-1.5 font-mono text-[11px] break-all",
          tone === "warn" ? "text-amber-300/90" : "text-foreground/80"
        )}
      >
        {shown.map((item) => (
          <li key={item}>{item}</li>
        ))}
        {items.length > shown.length && (
          <li className="text-muted-foreground">and {items.length - shown.length} more</li>
        )}
      </ul>
    </div>
  );
}

function asList(value: unknown): string[] {
  return Array.isArray(value) ? value.map(String).filter(Boolean) : [];
}

function numberText(value: unknown): string | undefined {
  return typeof value === "number" && Number.isFinite(value) ? String(value) : undefined;
}

function stringText(value: unknown): string | undefined {
  return typeof value === "string" && value ? value : undefined;
}

function durationText(started: string | null, finished: string | null): string {
  if (!started || !finished) return "";
  const from = toMs(started);
  const to = toMs(finished);
  if (from == null || to == null) return "";
  const seconds = (to - from) / 1000;
  return seconds >= 1 ? formatSpan(seconds) : "";
}
