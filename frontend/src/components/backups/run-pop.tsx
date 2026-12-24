import { useState } from "react";
import {
  IconArrowNarrowRight,
  IconCheck,
  IconFlask,
  IconPlayerSkipForward,
  IconX,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { ActorBadge } from "@/components/activity/actor-badge";
import { FullPath } from "@/components/layout/full-path";
import { FactLine, StageNode, StageStatusBadge } from "@/components/pipeline/pipeline-bits";
import { StageFlow } from "@/components/pipeline/stage-flow";
import { BackupKindBadge, BackupStateBadge } from "@/components/backups/run-bits";
import { EYEBROW, POP } from "@/components/backups/pop-class";
import { LinkedRun, UndoBlock } from "@/components/backups/undo-block";
import { useBackupRun } from "@/hooks/useBackups";
import { errorText } from "@/lib/api-error";
import { formatBytes } from "@/lib/explore-format";
import { clock, stamp } from "@/lib/time";
import { cn } from "@/lib/utils";
import {
  LIBRARY_LABELS,
  actionWord,
  mediaLine,
  roleWord,
  type BackupLibrary,
  type BackupRunDetail,
  type BackupRunEvent,
  type BackupRunItem,
  type BackupRunStage,
} from "@/lib/backup-types";

/** How many file lines are drawn before the rest is counted instead. */
const ITEMS_SHOWN = 100;

/**
 * One Backup Engine run, in a pop-up.
 *
 * Read top to bottom it answers: what was asked and by whom, how it ended,
 * which of the seven stages said what, and what happened to every file. A
 * restore also carries its Undo here, with the reason when Undo is no longer
 * possible.
 */
export function RunPop({
  runId,
  onClose,
  onOpenRun,
}: {
  runId: string | null;
  onClose: () => void;
  /** Show another run: the restore an undo reversed, or the undo of a restore. */
  onOpenRun: (runId: string) => void;
}) {
  return (
    <Dialog open={Boolean(runId)} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className={cn(POP, "sm:max-w-3xl")}>
        {runId && <RunBody key={runId} runId={runId} onOpenRun={onOpenRun} />}
      </DialogContent>
    </Dialog>
  );
}

function RunBody({ runId, onOpenRun }: { runId: string; onOpenRun: (runId: string) => void }) {
  const query = useBackupRun(runId);
  const run = query.data;

  if (query.isLoading) {
    return (
      <div className="flex flex-col gap-3 p-5">
        <DialogTitle className="sr-only">Loading the run</DialogTitle>
        <Skeleton className="h-6 w-2/3" />
        <Skeleton className="h-4 w-1/2" />
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-48 w-full" />
      </div>
    );
  }

  if (!run) {
    const status = (query.error as { response?: { status?: number } } | null)?.response?.status;
    return (
      <div className="flex flex-col gap-3 p-5 pr-12">
        <DialogTitle>{status === 404 ? "No such run" : "Could not load this run"}</DialogTitle>
        <p className="text-sm text-muted-foreground">
          {status === 404
            ? "It is no longer in the records."
            : errorText(query.error, "The server did not answer.")}
        </p>
        {status !== 404 && (
          <Button variant="outline" className="self-start" onClick={() => query.refetch()}>
            Try again
          </Button>
        )}
      </div>
    );
  }

  return <RunDetailView run={run} onOpenRun={onOpenRun} />;
}

/** The stage worth opening without being asked: where it is, or where it went wrong. */
function stageNeedingEyes(run: BackupRunDetail): string | null {
  const found = run.stages.find((stage) =>
    ["failed", "refused", "waiting", "running"].includes(stage.status)
  );
  return found?.id ?? null;
}

function RunDetailView({
  run,
  onOpenRun,
}: {
  run: BackupRunDetail;
  onOpenRun: (runId: string) => void;
}) {
  const [chosen, setChosen] = useState<string | null | undefined>(undefined);
  const selected = chosen === undefined ? stageNeedingEyes(run) : chosen;
  const stage = run.stages.find((entry) => entry.id === selected) ?? null;
  const stageIndex = stage ? run.stages.indexOf(stage) : -1;
  const records = stage ? run.events.filter((event) => event.stage === stage.id) : run.events;
  const restoreRun = typeof run.options.restore_run === "string" ? run.options.restore_run : null;

  return (
    <>
      <DialogHeader className="gap-2 px-5 pt-5 pr-12 pb-3">
        <div className="flex flex-wrap items-center gap-2">
          <BackupKindBadge kind={run.kind} label={run.kind_label} />
          <BackupStateBadge state={run.state} label={run.state_label} />
          {run.rehearsal === 1 && run.state !== "rehearsed" && (
            <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-[10px] font-bold tracking-wide text-amber-300 uppercase">
              <IconFlask className="size-3" />
              Test mode
            </span>
          )}
        </div>
        <DialogTitle className="text-base break-words">{run.label || run.kind_label}</DialogTitle>
        <DialogDescription className="text-[12.5px] text-pretty">
          {run.outcome_message ||
            (run.live ? "Still working. This refreshes by itself." : "No result was written.")}
        </DialogDescription>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
          <ActorBadge kind={run.requested_by_kind} name={run.requested_by_name} size="sm" />
          <FactLine
            facts={[
              stamp(run.created_at, { seconds: true }),
              run.library ? (LIBRARY_LABELS[run.library as BackupLibrary] ?? run.library) : null,
              mediaLine({ title: run.title, season_number: run.season_number }) || null,
              run.bytes_moved ? formatBytes(run.bytes_moved) : null,
            ]}
          />
        </div>
      </DialogHeader>

      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto border-t border-border/70 px-5 py-4">
        <Counts run={run} />

        {run.kind === "restore" && run.undo && (
          <UndoBlock runId={run.run_id} state={run.undo} onOpenRun={onOpenRun} />
        )}
        {run.kind === "undo" && restoreRun && (
          <LinkedRun
            text="This put back what a restore had swapped."
            action="See that restore"
            onClick={() => onOpenRun(restoreRun)}
          />
        )}

        <section className="space-y-3">
          <div className={EYEBROW}>The flow</div>
          <StageFlow
            runId={run.run_id}
            stages={run.stages}
            currentStage={run.current_stage}
            live={run.live}
            selected={selected}
            onPick={(stageId) => setChosen(stageId === selected ? null : stageId)}
            length={7}
          />
          {stage ? (
            <StageBlock stage={stage} index={stageIndex} />
          ) : (
            <p className="text-[11.5px] text-muted-foreground">
              Pick a stage to read what it decided. Every record of the run is below.
            </p>
          )}
        </section>

        <section className="space-y-2">
          <div className={EYEBROW}>
            {stage ? `Records of “${stage.label}”` : "Records"} · {records.length}
          </div>
          {records.length ? (
            <ul className="divide-y divide-border/50 rounded-xl border border-border bg-card">
              {records.map((event) => (
                <RecordRow key={event.id} event={event} />
              ))}
            </ul>
          ) : (
            <p className="text-[12px] text-muted-foreground">This stage wrote no record.</p>
          )}
        </section>

        <section className="space-y-2">
          <div className={EYEBROW}>Files · {run.items.length}</div>
          {run.items.length ? (
            <>
              <ul className="divide-y divide-border/50 rounded-xl border border-border bg-card">
                {run.items.slice(0, ITEMS_SHOWN).map((item) => (
                  <ItemRow key={item.id} item={item} />
                ))}
              </ul>
              {run.items.length > ITEMS_SHOWN && (
                <p className="text-[11.5px] text-muted-foreground">
                  and {run.items.length - ITEMS_SHOWN} more files, not listed here.
                </p>
              )}
            </>
          ) : (
            <p className="text-[12px] text-muted-foreground">This run touched no file.</p>
          )}
        </section>

        <p className="font-mono text-[10.5px] break-all text-muted-foreground/70">
          Run {run.run_id}
          {run.transfer_id ? ` · transfer ${run.transfer_id}` : ""}
        </p>
      </div>
    </>
  );
}

/** Planned against done: the one comparison every run ends with. */
function Counts({ run }: { run: BackupRunDetail }) {
  const cells: Array<[string, number, string]> = [
    ["Planned", run.expected_files, "text-foreground"],
    ["Done", run.actual_files, "text-emerald-300"],
    ["Failed", run.failed_files, run.failed_files ? "text-rose-300" : "text-muted-foreground"],
    ["Left", run.skipped_files, run.skipped_files ? "text-amber-300" : "text-muted-foreground"],
  ];
  return (
    <div className="grid grid-cols-4 gap-2">
      {cells.map(([label, value, tone]) => (
        <div key={label} className="rounded-lg border border-border bg-card px-3 py-2">
          <div className={EYEBROW}>{label}</div>
          <div className={cn("font-mono text-[15px] font-semibold tabular-nums", tone)}>
            {value}
          </div>
        </div>
      ))}
    </div>
  );
}

/** What one stage is for, what it decided, and why this kind of run treats it differently. */
function StageBlock({ stage, index }: { stage: BackupRunStage; index: number }) {
  const showNote = stage.mode !== "run" && stage.note && stage.note !== stage.summary;
  return (
    <div className="rounded-xl border border-border bg-card">
      <div className="flex items-start gap-3 px-4 py-3">
        <StageNode status={stage.status} className="mt-0.5 size-7" iconClassName="size-3.5" />
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
            <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
              {index + 1}
            </span>
            <span className="text-sm font-semibold">{stage.label}</span>
            <span className="text-xs text-muted-foreground">{stage.tagline}</span>
            {stage.mode === "diff" && (
              <span className="rounded-[5px] border border-amber-500/30 px-1 py-px text-[9px] font-semibold tracking-wide text-amber-300/90 uppercase">
                Runs differently
              </span>
            )}
          </div>
          <p className="text-[13px] text-pretty text-foreground/85">
            {stage.summary || (stage.status === "pending" ? "Not reached yet." : stage.description)}
          </p>
          {showNote && (
            <p className="text-[12px] text-pretty text-muted-foreground">{stage.note}</p>
          )}
        </div>
        <StageStatusBadge status={stage.status} />
      </div>
    </div>
  );
}

const OUTCOME: Record<string, { icon: typeof IconCheck; tone: string; word: string }> = {
  ok: { icon: IconCheck, tone: "text-emerald-400", word: "ok" },
  failed: { icon: IconX, tone: "text-rose-400", word: "failed" },
  skipped: { icon: IconPlayerSkipForward, tone: "text-muted-foreground", word: "skipped" },
};

function RecordRow({ event }: { event: BackupRunEvent }) {
  const outcome = OUTCOME[event.outcome] ?? OUTCOME.ok;
  const Glyph = outcome.icon;
  return (
    <li className="flex items-start gap-2.5 px-3.5 py-2.5">
      <Glyph className={cn("mt-0.5 size-3.5 flex-none", outcome.tone)} aria-label={outcome.word} />
      <div className="min-w-0 flex-1">
        <p className="text-[12.5px] text-pretty">{event.message}</p>
        <div className="mt-0.5 flex flex-wrap items-center gap-x-2 font-mono text-[10.5px] text-muted-foreground">
          <span>{event.event}</span>
          {event.outcome !== "ok" && event.reason && event.reason !== event.message && (
            <span className="break-all">· {event.reason}</span>
          )}
        </div>
      </div>
      <span className="flex-none font-mono text-[10.5px] text-muted-foreground tabular-nums">
        {clock(event.created_at, { seconds: true })}
      </span>
    </li>
  );
}

const ITEM_STATE: Record<string, { label: string; tone: string }> = {
  done: { label: "Done", tone: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300" },
  failed: { label: "Failed", tone: "border-rose-500/40 bg-rose-500/15 text-rose-300" },
  skipped: { label: "Left", tone: "border-amber-500/40 bg-amber-500/15 text-amber-300" },
  planned: { label: "Planned", tone: "border-border bg-muted/40 text-muted-foreground" },
};

function baseName(path: string | null | undefined): string {
  if (!path) return "";
  const parts = path.split("/");
  return parts[parts.length - 1] || path;
}

/** One file: what it is, where it belongs, what was done with it, and from where to where. */
function ItemRow({ item }: { item: BackupRunItem }) {
  const state = ITEM_STATE[item.state] ?? ITEM_STATE.planned;
  const display = typeof item.data?.display === "string" ? item.data.display : null;
  const why = typeof item.data?.why === "string" ? item.data.why : null;
  const name = display || baseName(item.library_path || item.to_path || item.from_path) || "—";
  const library = item.library
    ? (LIBRARY_LABELS[item.library as BackupLibrary] ?? item.library)
    : null;
  const media = mediaLine(item);

  return (
    <li className="px-3.5 py-2.5">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span
          className={cn(
            "rounded-full border px-2 py-px text-[9.5px] font-bold tracking-[0.05em] uppercase",
            state.tone
          )}
        >
          {state.label}
        </span>
        <span className="text-[11.5px] text-muted-foreground">{actionWord(item.action)}</span>
        {item.method && (
          <span className="font-mono text-[10.5px] text-muted-foreground/80">
            {item.method === "rename" ? "moved" : "copied"}
          </span>
        )}
        {item.size != null && item.size > 0 && (
          <span className="ml-auto font-mono text-[10.5px] text-muted-foreground tabular-nums">
            {formatBytes(item.size)}
          </span>
        )}
      </div>
      <div className="mt-1 font-mono text-[12px] leading-snug font-semibold break-all">{name}</div>
      <FactLine className="mt-0.5" facts={[library, media || null, roleWord(item.role)]} />
      {item.library_path && (
        <div className="mt-0.5 font-mono text-[11px] break-all text-muted-foreground">
          {item.library_path}
        </div>
      )}
      {(item.reason || why) && (
        <p
          className={cn(
            "mt-1 text-[12px] text-pretty",
            item.state === "failed" ? "text-rose-300" : "text-muted-foreground"
          )}
        >
          {item.reason || why}
        </p>
      )}
      {(item.from_path || item.to_path) && (
        <details className="mt-1.5 text-[12px]">
          <summary className="flex w-fit cursor-pointer items-center gap-1 text-muted-foreground hover:text-foreground">
            From
            <IconArrowNarrowRight className="size-3.5" />
            to
          </summary>
          <div className="mt-1.5 space-y-2 border-l border-border/70 pl-2.5">
            <FullPath label="From" value={item.from_path} />
            <FullPath label="To" value={item.to_path} />
          </div>
        </details>
      )}
    </li>
  );
}
