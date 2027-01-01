import { useEffect, useRef, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  IconAlertTriangle,
  IconArchive,
  IconCheck,
  IconClockHour4,
  IconFlask,
  IconInfoCircle,
  IconPinned,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { POP, POP_FOOT } from "@/components/backups/pop-class";
import {
  useBackUp,
  useBackupRun,
  useBackUpPlan,
  useStopBackUp,
  type BackUpScope,
} from "@/hooks/useBackups";
import { errorText } from "@/lib/api-error";
import type { BackUpFile, BackUpPlan, BackupRunDetail } from "@/lib/backup-types";
import { formatBytes } from "@/lib/explore-format";
import { dateTime } from "@/lib/time";
import { cn } from "@/lib/utils";

const HEAD =
  "shrink-0 gap-1.5 border-b border-border bg-sidebar px-5 pt-5 pr-12 pb-4 max-sm:px-4 max-sm:pt-4 max-sm:pb-3";
const BUTTON = "h-9 text-[13.5px] max-sm:h-11 max-sm:flex-1";

/**
 * "Back up now": what is copied, how much room it takes, then how far it is.
 *
 * The run belongs to the server and goes on without this pop-up. It is watched
 * here also while the pop-up is closed, so its end is still told.
 */
export function BackUpPop({
  scope,
  onClose,
  onSeeKept,
}: {
  scope: BackUpScope | null;
  onClose: () => void;
  onSeeKept?: () => void;
}) {
  const queryClient = useQueryClient();
  // A run is shown for the press it came from. The next press is a new `scope`.
  const [watched, setWatched] = useState<{ id: string; scope: BackUpScope } | null>(null);
  const watching = useBackupRun(watched?.id ?? null);
  const run = watching.data;
  const ended = run && !run.live ? run : null;
  const told = useRef<string | null>(null);
  const open = scope !== null;

  useEffect(() => {
    if (!ended || told.current === ended.run_id) return;
    told.current = ended.run_id;
    for (const key of ["slot", "for-media", "overview", "index", "runs"]) {
      void queryClient.invalidateQueries({ queryKey: ["backups", key] });
    }
    if (!open) {
      const say = ended.state === "completed" ? toast.success : toast.warning;
      say(ended.outcome_message ?? "The backup ended.");
    }
  }, [ended, open, queryClient]);

  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent className={cn(POP, "sm:max-w-lg")}>
        {open &&
          (watched?.scope === scope ? (
            <RunBody
              run={run}
              error={run ? null : watching.error}
              onRetry={() => void watching.refetch()}
              onClose={onClose}
              onSeeKept={onSeeKept}
            />
          ) : (
            <PlanBody
              key={`${scope.library}:${scope.paths.join("|")}`}
              scope={scope}
              onClose={onClose}
              onRun={(id) => setWatched({ id, scope })}
            />
          ))}
      </DialogContent>
    </Dialog>
  );
}

function PlanBody({
  scope,
  onClose,
  onRun,
}: {
  scope: BackUpScope;
  onClose: () => void;
  onRun: (runId: string) => void;
}) {
  const query = useBackUpPlan(scope);
  const start = useBackUp();
  const plan = query.data;
  const [pin, setPin] = useState(true);
  const [pinAlso, setPinAlso] = useState(false);
  const [refusal, setRefusal] = useState<string | null>(null);

  const ready = plan?.files.filter((file) => file.state === "ready") ?? [];
  // A copy that is already there and not pinned can still be pinned from here.
  const unpinned = Boolean(plan?.files.some((file) => file.kept?.pinned === false));
  const onlyPin = ready.length === 0 && pin && unpinned;
  const can = Boolean(plan && !plan.blocked && (ready.length ? plan.room : onlyPin));

  function press() {
    if (!plan) return;
    setRefusal(null);
    start.mutate(
      {
        ...scope,
        seen: plan.seen,
        pin,
        pin_also: pinAlso ? plan.pushes_out.map((one) => one.capture_id) : [],
      },
      {
        onSuccess: (answer) => onRun(answer.run_id),
        onError: (error) => {
          setRefusal(errorText(error, "The backup could not start."));
          void query.refetch();
        },
      }
    );
  }

  return (
    <>
      <DialogHeader className={HEAD}>
        <DialogTitle className="font-display text-lg font-semibold">Back up now</DialogTitle>
        <DialogDescription className="text-[14px] text-foreground-2">
          Copies {scope.paths.length === 1 ? "this file" : "these files"} into Backups. What is in
          your library stays as it is.
        </DialogDescription>
      </DialogHeader>

      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
        {query.isPending ? (
          <div className="space-y-3 p-5">
            <Skeleton className="h-16 w-full rounded-xl" />
            <Skeleton className="h-10 w-full rounded-xl" />
          </div>
        ) : !plan ? (
          <div className="p-5">
            <Note icon={IconAlertTriangle} tone="warn">
              {errorText(query.error, "Could not look at the files.")}
            </Note>
          </div>
        ) : (
          <PlanFacts plan={plan} />
        )}
        {plan && !plan.blocked && (ready.length > 0 || unpinned) && (
          <div className="space-y-1 border-t border-border bg-sidebar/40 px-5 py-2 max-sm:px-4">
            <Tick checked={pin} onChange={setPin}>
              Pin this copy, so auto-delete never removes it
            </Tick>
            {plan.pushes_out.length > 0 && (
              <>
                <Note icon={IconInfoCircle} tone="warn">
                  {pushedOut(plan)}
                </Note>
                <Tick checked={pinAlso} onChange={setPinAlso}>
                  {plan.pushes_out.length === 1 ? "Pin that one too" : "Pin those too"}
                </Tick>
              </>
            )}
          </div>
        )}
      </div>

      {(refusal || plan?.running) && (
        <div role="alert" className="shrink-0 border-t border-border px-5 py-3 max-sm:px-4">
          <Note icon={IconAlertTriangle} tone="warn">
            {refusal ?? "Another backup is being copied right now."}
          </Note>
        </div>
      )}

      <DialogFooter className={POP_FOOT}>
        <Button variant="outline" onClick={onClose} className={BUTTON}>
          Cancel
        </Button>
        {plan?.running ? (
          <Button onClick={() => onRun(plan.running!)} className={BUTTON}>
            Show it
          </Button>
        ) : (
          <Button onClick={press} disabled={!can || start.isPending} className={BUTTON}>
            {onlyPin ? <IconPinned className="size-4" /> : <IconArchive className="size-4" />}
            {start.isPending
              ? "Starting…"
              : plan?.test_mode
                ? "Rehearse backup"
                : onlyPin
                  ? "Pin the copy"
                  : "Back up now"}
          </Button>
        )}
      </DialogFooter>
    </>
  );
}

function PlanFacts({ plan }: { plan: BackUpPlan }) {
  const free = plan.free_bytes;
  return (
    <>
      <ul className="divide-y divide-border/70">
        {plan.files.map((file) => (
          <li key={file.path} className="px-5 py-3 max-sm:px-4">
            <div className="text-[13.5px] [overflow-wrap:anywhere] text-foreground">
              {file.name}
            </div>
            <div
              className={cn(
                "text-[13px]",
                file.state === "blocked" ? "text-amber-300" : "text-foreground-2"
              )}
            >
              {fileLine(file)}
            </div>
          </li>
        ))}
      </ul>
      <div className="space-y-2 border-t border-border px-5 py-3 max-sm:px-4">
        {plan.blocked ? (
          <Note icon={IconAlertTriangle} tone="warn">
            {plan.blocked}
          </Note>
        ) : (
          plan.copy_bytes > 0 && (
            <dl className="grid grid-cols-3 gap-2 text-[13px]">
              <Fact label="Copy" value={formatBytes(plan.copy_bytes)} />
              <Fact label="Free in Backups" value={formatBytes(free)} />
              <Fact
                label="Free after"
                value={
                  free === null
                    ? formatBytes(null)
                    : formatBytes(Math.max(0, free - plan.copy_bytes))
                }
              />
            </dl>
          )
        )}
        {!plan.blocked && !plan.room && (
          <Note icon={IconAlertTriangle} tone="warn">
            Not enough free space: needs {formatBytes(plan.copy_bytes)} and{" "}
            {formatBytes(plan.spare_bytes)} to spare.
          </Note>
        )}
        {plan.test_mode && (
          <Note icon={IconFlask} tone="warn">
            Test mode: this only rehearses. Nothing is copied.
          </Note>
        )}
      </div>
    </>
  );
}

function RunBody({
  run,
  error,
  onRetry,
  onClose,
  onSeeKept,
}: {
  run: BackupRunDetail | undefined;
  error: Error | null;
  onRetry: () => void;
  onClose: () => void;
  onSeeKept?: () => void;
}) {
  const stop = useStopBackUp();
  const live = !run || run.live;
  const progress = run?.options.progress;
  const good = run?.state === "completed";
  const percent = progress?.total ? Math.min(100, (progress.copied / progress.total) * 100) : 0;
  const Icon = live ? IconClockHour4 : good ? IconCheck : IconAlertTriangle;
  return (
    <>
      <DialogHeader className={HEAD}>
        <DialogTitle className="font-display text-lg font-semibold">
          {live
            ? "Backing up"
            : good
              ? "Backed up"
              : run.state === "rehearsed"
                ? "Rehearsed, nothing copied"
                : run.state_label}
        </DialogTitle>
        <DialogDescription className="text-[14px] [overflow-wrap:anywhere] text-foreground-2">
          {run?.label ?? (error ? "It was started." : "Starting…")}
        </DialogDescription>
      </DialogHeader>
      <div className="flex min-h-0 flex-1 items-start gap-3 overflow-y-auto px-5 py-5 max-sm:px-4">
        <Icon
          className={cn(
            "mt-0.5 size-5 flex-none",
            live ? "text-brand-hover" : good ? "text-emerald-400" : "text-amber-400"
          )}
        />
        <div className="min-w-0 flex-1 space-y-2.5 text-[14px]" aria-live="polite">
          {error ? (
            <>
              <p className="[overflow-wrap:anywhere] text-amber-300">
                {errorText(error, "Could not look how far it is.")}
              </p>
              <p className="text-[13px] text-foreground-2">
                The backup goes on without this window.
              </p>
            </>
          ) : live ? (
            <>
              <p className="text-foreground">
                {!progress
                  ? "Starting…"
                  : progress.checking
                    ? "Checking the copy"
                    : `Copying ${formatBytes(progress.copied)} of ${formatBytes(progress.total)}`}
              </p>
              <div
                role="progressbar"
                aria-label="Copied so far"
                aria-valuenow={Math.round(percent)}
                aria-valuemin={0}
                aria-valuemax={100}
                className="h-1.5 overflow-hidden rounded-full bg-muted"
              >
                <div
                  className="h-full rounded-full bg-brand transition-[width] motion-reduce:transition-none"
                  style={{ width: `${percent}%` }}
                />
              </div>
              <p className="text-[13px] text-foreground-2">You can close this. The copy goes on.</p>
            </>
          ) : (
            <p className="[overflow-wrap:anywhere] text-foreground">{run.outcome_message}</p>
          )}
        </div>
      </div>
      <DialogFooter className={POP_FOOT}>
        {error ? (
          <Button variant="outline" onClick={onRetry} className={BUTTON}>
            Try again
          </Button>
        ) : live ? (
          <Button
            variant="outline"
            disabled={!run || stop.isPending || stop.isSuccess}
            onClick={() =>
              stop.mutate(run!.run_id, {
                onError: (error) => toast.error(errorText(error, "It could not be stopped.")),
              })
            }
            className={BUTTON}
          >
            {stop.isPending || stop.isSuccess ? "Stopping…" : "Stop"}
          </Button>
        ) : (
          onSeeKept &&
          run.actual_files > 0 && (
            <Button variant="outline" onClick={onSeeKept} className={BUTTON}>
              <IconArchive className="size-4" />
              See it in Backups
            </Button>
          )
        )}
        <Button onClick={onClose} className={BUTTON}>
          Close
        </Button>
      </DialogFooter>
    </>
  );
}

function fileLine(file: BackUpFile): string {
  if (file.state === "blocked") return file.why;
  if (file.kept) {
    const when = dateTime(file.kept.captured_at) || "earlier";
    return `Already backed up on ${when}${file.kept.pinned ? ", pinned" : ", not pinned"}. Unchanged since, so it is not copied again.`;
  }
  const more = file.others
    ? ` + ${file.others} subtitle or info file${file.others === 1 ? "" : "s"}`
    : "";
  return `${formatBytes(file.total)}${more}`;
}

function pushedOut(plan: BackUpPlan): string {
  const [first] = plan.pushes_out;
  return plan.pushes_out.length === 1
    ? `With this copy, the version of ${first.display} kept on ${dateTime(first.captured_at) || "an earlier day"} (${formatBytes(first.total_size)}) goes at the next auto-delete.`
    : `With these copies, ${plan.pushes_out.length} older versions (${formatBytes(
        plan.pushes_out.reduce((sum, one) => sum + one.total_size, 0)
      )}) go at the next auto-delete.`;
}

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0">
      <dt className="text-foreground-2">{label}</dt>
      <dd className="text-[14px] font-semibold text-foreground tabular-nums">{value}</dd>
    </div>
  );
}

function Tick({
  checked,
  onChange,
  children,
}: {
  checked: boolean;
  onChange: (next: boolean) => void;
  children: ReactNode;
}) {
  return (
    <label className="flex min-h-11 cursor-pointer items-center gap-3 text-[14px] text-foreground">
      <Checkbox checked={checked} onCheckedChange={(next) => onChange(next === true)} />
      <span>{children}</span>
    </label>
  );
}

function Note({
  icon: Icon,
  tone,
  children,
}: {
  icon: typeof IconAlertTriangle;
  tone?: "warn";
  children: ReactNode;
}) {
  return (
    <p
      className={cn(
        "flex items-start gap-2 text-[13px]",
        tone === "warn" ? "text-amber-300" : "text-foreground-2"
      )}
    >
      <Icon className="mt-0.5 size-4 flex-none" />
      <span className="min-w-0 text-pretty [overflow-wrap:anywhere]">{children}</span>
    </p>
  );
}
