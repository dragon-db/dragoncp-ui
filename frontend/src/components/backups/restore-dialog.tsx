import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  IconAlertTriangle,
  IconArchive,
  IconArrowsExchange,
  IconBolt,
  IconCheck,
  IconClockHour4,
  IconEye,
  IconFlask,
  IconInfoCircle,
  IconRestore,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import api from "@/lib/api";
import { errorText } from "@/lib/api-error";
import { cn } from "@/lib/utils";
import { formatBytes } from "@/lib/explore-format";
import { dateTime } from "@/lib/time";
import { FullPath } from "@/components/layout/full-path";
import { useTestMode } from "@/hooks/useConfig";
import { useRestore, watchingFrom } from "@/hooks/useBackups";
import {
  reasonLabel,
  roleWord,
  type RestoreAnswer,
  type RestorePlan,
  type RestoreVersionPlan,
  type WatchingStream,
} from "@/lib/backup-types";
import { POP, POP_FOOT } from "@/components/backups/pop-class";

/**
 * The restore pop-up: clearly shows the two halves of the swap (what returns to
 * the library vs what moves out to Backups) before anything changes.
 */
export function RestorePop({
  captureIds,
  onClose,
  onOpenRun,
}: {
  captureIds: string[] | null;
  onClose: () => void;
  onOpenRun?: (runId: string) => void;
}) {
  const open = Boolean(captureIds?.length);
  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent className={cn(POP, "sm:max-w-2xl")}>
        {open && (
          <RestoreBody
            key={captureIds!.join(",")}
            captureIds={captureIds!}
            onClose={onClose}
            onOpenRun={onOpenRun}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

function RestoreBody({
  captureIds,
  onClose,
  onOpenRun,
}: {
  captureIds: string[];
  onClose: () => void;
  onOpenRun?: (runId: string) => void;
}) {
  const testMode = useTestMode();
  const restore = useRestore();
  const [watching, setWatching] = useState<WatchingStream[] | null>(null);
  const [refusal, setRefusal] = useState<string | null>(null);
  const [answer, setAnswer] = useState<RestoreAnswer | null>(null);

  const planQuery = useQuery({
    queryKey: ["backups", "restore-plan", captureIds],
    queryFn: async () => {
      const response = await api.post<{ status: string; plan: RestorePlan }>(
        "/backups/restore/plan",
        { capture_ids: captureIds }
      );
      return response.data.plan;
    },
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
  const plan = planQuery.data ?? null;
  const blocked = plan?.blocked ?? null;
  const versions = plan?.versions ?? [];
  const many = captureIds.length > 1;
  const fileCount = plan?.operations.length ?? 0;
  const keptCount = plan?.displaced.length ?? 0;

  function start(ignorePlayback: boolean) {
    setRefusal(null);
    restore.mutate(
      { captureIds, ignorePlayback },
      {
        onSuccess: (result) => {
          setWatching(null);
          setAnswer(result);
          if (result.rehearsed) toast.warning(result.message);
          else toast.success(result.message);
        },
        onError: (error: unknown) => {
          const streams = watchingFrom(error);
          const message = errorText(error, "The restore could not start.");
          if (streams && !ignorePlayback) {
            setWatching(streams);
            setRefusal(message);
          } else {
            setWatching(null);
            setRefusal(message);
            toast.error(message);
          }
        },
      }
    );
  }

  if (answer) {
    return <RestoreResult answer={answer} onClose={onClose} onOpenRun={onOpenRun} />;
  }

  return (
    <>
      <DialogHeader className="shrink-0 gap-1.5 border-b border-border bg-sidebar px-5 pt-5 pr-12 pb-4 max-sm:px-4 max-sm:pt-4 max-sm:pb-3">
        <DialogTitle className="font-display text-lg font-semibold">
          {many
            ? `Restore ${captureIds.length} backups`
            : `Restore ${plan?.slot_display || "this backup"}`}
        </DialogTitle>
        <DialogDescription className="text-[14px] text-foreground-2">
          {planQuery.isLoading
            ? "Reading the disk to see what this would do…"
            : blocked
              ? "This restore cannot run. Nothing was changed."
              : `${count(fileCount, "file")} restored to the library. ${
                  keptCount
                    ? `${count(keptCount, "current library file")} backed up from the library, not lost.`
                    : "Nothing is in their place, so nothing needs to be backed up."
                }`}
        </DialogDescription>
      </DialogHeader>

      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
        {planQuery.isLoading ? (
          <div className="space-y-3 p-5">
            {[0, 1, 2].map((row) => (
              <Skeleton key={row} className="h-24 w-full rounded-xl" />
            ))}
          </div>
        ) : planQuery.isError ? (
          <Notice tone="warn" icon={IconAlertTriangle}>
            {errorText(planQuery.error, "Could not work out what this restore would do.")}
          </Notice>
        ) : (
          <>
            {blocked && (
              <Notice tone="warn" icon={IconAlertTriangle}>
                {blocked}
              </Notice>
            )}
            {versions.map((version) => (
              <VersionPlanBlock key={version.capture_id} version={version} showName={many} />
            ))}
            {plan && !blocked && (
              <div className="space-y-2 border-t border-border bg-sidebar/40 px-5 py-3.5 text-[13px] max-sm:px-4">
                <Line icon={IconArrowsExchange}>
                  Swap operation: Undo reverses both sides until the restored file is modified.
                </Line>
                {plan.instant ? (
                  <Line icon={IconBolt}>
                    Instant: Backups and library share one disk, so files rename in place.
                  </Line>
                ) : (
                  <Line icon={IconClockHour4}>
                    Cross-disk copy: files are copied and verified in the background (
                    {formatBytes(plan.total_size)}).
                  </Line>
                )}
                {testMode && (
                  <Line icon={IconFlask} tone="warn">
                    Test mode: rehearsed only. All checks run and no files move.
                  </Line>
                )}
              </div>
            )}
          </>
        )}
      </div>

      {watching && (
        <div
          role="alert"
          className="shrink-0 border-t border-amber-500/35 bg-amber-500/10 px-5 py-3.5 text-[13.5px] max-sm:px-4"
        >
          <div className="flex items-start gap-2.5">
            <IconEye className="mt-0.5 size-4 flex-none text-amber-400" />
            <div className="min-w-0">
              <div className="font-semibold text-amber-300">Active playback detected</div>
              <p className="text-foreground-2">{refusal}</p>
              {watching.length > 0 && (
                <ul className="mt-1.5 space-y-1">
                  {watching.map((stream, index) => (
                    <li key={`${stream.path}-${index}`} className="break-all">
                      <span className="font-mono text-[13px] text-foreground">
                        {baseName(stream.path)}
                      </span>
                      <span className="text-foreground-2">
                        {stream.user ? ` · ${stream.user}` : ""}
                        {stream.device ? ` on ${stream.device}` : ""}
                        {stream.paused ? " (paused)" : ""}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </div>
      )}
      {!watching && refusal && (
        <div role="alert" className="border-t border-rose-500/35 bg-rose-500/10 px-5 py-3.5">
          <p className="text-[13.5px] text-rose-200">{refusal} Nothing was changed.</p>
        </div>
      )}

      <DialogFooter className={POP_FOOT}>
        <Button
          variant="outline"
          onClick={onClose}
          disabled={restore.isPending}
          className="h-9 text-[13.5px] max-sm:h-11 max-sm:flex-1"
        >
          {watching ? "Not now" : "Cancel"}
        </Button>
        <Button
          onClick={() => start(Boolean(watching))}
          disabled={!plan || Boolean(blocked) || restore.isPending || !fileCount}
          variant={watching ? "destructive" : "default"}
          className="h-9 text-[13.5px] max-sm:h-11 max-sm:flex-1"
        >
          <IconRestore className="size-4" />
          {restore.isPending
            ? "Restoring…"
            : watching
              ? "Restore anyway"
              : testMode
                ? "Rehearse restore"
                : many
                  ? `Restore ${captureIds.length} backups`
                  : "Restore"}
        </Button>
      </DialogFooter>
    </>
  );
}

function VersionPlanBlock({
  version,
  showName,
}: {
  version: RestoreVersionPlan;
  showName: boolean;
}) {
  return (
    <section className="border-b border-border/70 px-5 py-4 last:border-b-0 max-sm:px-4 max-sm:py-3.5">
      <div className="mb-3 flex flex-wrap items-baseline gap-x-2.5 gap-y-0.5">
        {showName && <span className="text-[15px] font-semibold">{version.display}</span>}
        <span className="text-[13px] text-foreground-2">
          Kept {dateTime(version.captured_at) || "—"} · {reasonLabel(version)}
        </span>
      </div>

      {version.blocked ? (
        <p className="flex items-start gap-2 rounded-lg border border-amber-500/35 bg-amber-500/10 px-3.5 py-2.5 text-[13.5px] text-amber-200">
          <IconAlertTriangle className="mt-0.5 size-4 flex-none text-amber-400" />
          {version.blocked}
        </p>
      ) : (
        <div className="space-y-3">
          <div className="space-y-2 rounded-xl border border-emerald-500/25 bg-emerald-500/[0.05] p-3.5">
            <div className="font-mono text-[11px] font-semibold tracking-[0.1em] text-emerald-400 uppercase">
              Restore to library
            </div>
            {version.operations.map((operation) => (
              <FullPath
                key={operation.relative_path}
                value={operation.target}
                tone="ok"
                meta={`${operation.is_media ? "Video" : roleWord(operation.role)} · ${formatBytes(
                  operation.file_size
                )}${operation.replaces ? "" : " · nothing is in its place"}`}
              />
            ))}
          </div>

          <div className="space-y-2 rounded-xl border border-amber-500/25 bg-amber-500/[0.05] p-3.5">
            <div className="font-mono text-[11px] font-semibold tracking-[0.1em] text-amber-300 uppercase">
              Back up from library
            </div>
            {version.displaced.length ? (
              version.displaced.map((file) => (
                <FullPath
                  key={file.path}
                  value={file.path}
                  meta={`${formatBytes(file.size)} · ${file.why_text}`}
                />
              ))
            ) : (
              <p className="text-[13px] text-foreground-2">
                Nothing. The library has no file here, so this only puts one back.
              </p>
            )}
          </div>

          {version.same_as_library ? (
            <Line icon={IconInfoCircle}>
              {version.reason === "manual_backup"
                ? "The library file is the same as this copy, so there is nothing to restore. Restoring anyway swaps the two, and the one left in Backups is not pinned."
                : "This copy is the same as the library file. A restore would change nothing."}
            </Line>
          ) : (
            version.reason === "manual_backup" && (
              <Line icon={IconInfoCircle}>
                Restoring moves this copy out of Backups into the library. The file there now takes
                its place in Backups, unpinned. Press Back up now again if you want a safety copy.
              </Line>
            )
          )}

          {version.warnings.map((warning) => (
            <p key={warning} className="flex items-start gap-2 text-[13px] text-amber-300">
              <IconAlertTriangle className="mt-0.5 size-4 flex-none" />
              <span className="text-pretty">{warning}</span>
            </p>
          ))}
        </div>
      )}
    </section>
  );
}

function RestoreResult({
  answer,
  onClose,
  onOpenRun,
}: {
  answer: RestoreAnswer;
  onClose: () => void;
  onOpenRun?: (runId: string) => void;
}) {
  const rehearsed = Boolean(answer.rehearsed);
  const running = Boolean(answer.running);
  const Icon = rehearsed ? IconFlask : running ? IconClockHour4 : IconCheck;
  return (
    <>
      <DialogHeader className="border-b border-border bg-sidebar px-5 pt-5 pr-12 pb-4">
        <DialogTitle className="font-display text-lg font-semibold">
          {rehearsed ? "Rehearsed, nothing moved" : running ? "Restoring" : "Restored"}
        </DialogTitle>
        <DialogDescription className="sr-only">The result of the restore.</DialogDescription>
      </DialogHeader>
      <div className="flex items-start gap-3 px-5 py-5">
        <Icon
          className={cn(
            "mt-0.5 size-5 flex-none",
            rehearsed ? "text-amber-400" : running ? "text-brand-hover" : "text-emerald-400"
          )}
        />
        <div className="space-y-2 text-[14px]">
          <p className="text-pretty text-foreground">{answer.message}</p>
          {rehearsed && (
            <p className="text-foreground-2">
              This server is in test mode. It checks everything and stops before any file moves.
            </p>
          )}
          {!rehearsed && !running && (
            <p className="text-foreground-2">
              The previous library file is now in Backups. Undo is available on the run.
            </p>
          )}
        </div>
      </div>
      <DialogFooter className={POP_FOOT}>
        {answer.run_id && onOpenRun && (
          <Button
            variant="outline"
            onClick={() => onOpenRun(answer.run_id!)}
            className="h-9 text-[13.5px] max-sm:h-11 max-sm:flex-1"
          >
            <IconArchive className="size-4" />
            View run
          </Button>
        )}
        <Button onClick={onClose} className="h-9 text-[13.5px] max-sm:h-11 max-sm:flex-1">
          Close
        </Button>
      </DialogFooter>
    </>
  );
}

function Notice({
  tone,
  icon: Icon,
  children,
}: {
  tone: "warn";
  icon: typeof IconAlertTriangle;
  children: React.ReactNode;
}) {
  return (
    <div className="flex items-start gap-3 px-5 py-5">
      <Icon className={cn("mt-0.5 size-5 flex-none", tone === "warn" && "text-amber-400")} />
      <p className="text-[14px] text-pretty text-foreground">{children}</p>
    </div>
  );
}

function Line({
  icon: Icon,
  tone,
  children,
}: {
  icon: typeof IconAlertTriangle;
  tone?: "warn";
  children: React.ReactNode;
}) {
  return (
    <p
      className={cn(
        "flex items-start gap-2",
        tone === "warn" ? "text-amber-300" : "text-foreground-2"
      )}
    >
      <Icon className="mt-0.5 size-4 flex-none" />
      <span className="text-pretty">{children}</span>
    </p>
  );
}

function count(number: number, word: string) {
  return `${number} ${word}${number === 1 ? "" : "s"}`;
}

function baseName(path: string): string {
  const parts = path.split("/");
  return parts[parts.length - 1] || path;
}
