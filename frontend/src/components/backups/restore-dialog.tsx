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
import { EYEBROW, POP, POP_FOOT } from "@/components/backups/pop-class";

/**
 * The restore pop-up.
 *
 * A restore is a swap. So the pop-up says two things for every version, in
 * this order: which file goes back and exactly where, and which file the
 * library holds now, which is not lost but kept as a new version. Both come
 * from the plan the server made, the same plan it then runs.
 *
 * One version or many: they are one run, and all of it happens or none of it.
 */
export function RestorePop({
  captureIds,
  onClose,
  onOpenRun,
}: {
  /** The versions to restore. Null or empty closes the pop-up. */
  captureIds: string[] | null;
  onClose: () => void;
  /** Open the run that did it, where the stages and Undo are. */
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

  // Asked fresh every time the pop-up opens: the plan describes the disk as it
  // is now, and a plan from a minute ago may name a file a sync has replaced.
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
      <DialogHeader className="px-5 pt-5 pr-12 pb-3">
        <DialogTitle className="text-base">
          {many
            ? `Restore ${captureIds.length} versions`
            : `Restore ${plan?.slot_display || "this version"}`}
        </DialogTitle>
        <DialogDescription className="text-[12.5px]">
          {planQuery.isLoading
            ? "Reading the disk to see what this would do…"
            : blocked
              ? "This restore cannot run. Nothing was changed."
              : `${count(fileCount, "file")} ${fileCount === 1 ? "goes" : "go"} back to the library. ${
                  keptCount
                    ? `${count(keptCount, "file")} there now ${keptCount === 1 ? "is" : "are"} kept in Backups, not lost.`
                    : "Nothing is in their place, so nothing has to move out."
                }`}
        </DialogDescription>
      </DialogHeader>

      <div className="min-h-0 flex-1 overflow-y-auto border-t border-border/70">
        {planQuery.isLoading ? (
          <div className="space-y-2 p-4">
            {[0, 1, 2].map((row) => (
              <Skeleton key={row} className="h-20 w-full" />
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
          </>
        )}
      </div>

      {plan && !blocked && (
        <div className="space-y-1.5 border-t border-border/70 px-5 py-3 text-[12px]">
          <Line icon={IconArrowsExchange}>
            This is a swap. Undo puts everything back the way it is now, for as long as the restored
            file is not changed again.
          </Line>
          {plan.instant ? (
            <Line icon={IconBolt}>
              Instant: Backups and the library are on the same disk, so files are only moved, not
              copied.
            </Line>
          ) : (
            <Line icon={IconClockHour4}>
              Backups is on another disk. Each file is copied and checked, so this carries on in the
              background ({formatBytes(plan.total_size)}).
            </Line>
          )}
          {testMode && (
            <Line icon={IconFlask} tone="warn">
              Test mode: this is only rehearsed. Every check runs, and no file is moved.
            </Line>
          )}
        </div>
      )}

      {watching && (
        <div
          role="alert"
          className="border-t border-amber-500/35 bg-amber-500/[0.08] px-5 py-3 text-[12.5px]"
        >
          <div className="flex items-start gap-2">
            <IconEye className="mt-px size-4 flex-none text-amber-400" />
            <div className="min-w-0">
              <div className="font-medium text-amber-300">Someone is watching</div>
              <p className="text-muted-foreground">{refusal}</p>
              {watching.length > 0 && (
                <ul className="mt-1.5 space-y-0.5">
                  {watching.map((stream, index) => (
                    <li key={`${stream.path}-${index}`} className="break-all">
                      <span className="font-mono text-[11.5px]">{baseName(stream.path)}</span>
                      <span className="text-muted-foreground">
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
        <div role="alert" className="border-t border-rose-500/35 bg-rose-500/[0.08] px-5 py-3">
          <p className="text-[12.5px] text-rose-200">{refusal} Nothing was changed.</p>
        </div>
      )}

      <DialogFooter className={POP_FOOT}>
        <Button variant="outline" onClick={onClose} disabled={restore.isPending}>
          {watching ? "Not now" : "Cancel"}
        </Button>
        <Button
          onClick={() => start(Boolean(watching))}
          disabled={!plan || Boolean(blocked) || restore.isPending || !fileCount}
          variant={watching ? "destructive" : "default"}
        >
          <IconRestore className="size-4" />
          {restore.isPending
            ? "Restoring…"
            : watching
              ? "Restore anyway"
              : testMode
                ? "Rehearse the restore"
                : many
                  ? `Restore ${captureIds.length} versions`
                  : "Restore"}
        </Button>
      </DialogFooter>
    </>
  );
}

/** One version's part of the plan: what goes back, and what moves out for it. */
function VersionPlanBlock({
  version,
  showName,
}: {
  version: RestoreVersionPlan;
  showName: boolean;
}) {
  return (
    <section className="border-b border-border/60 px-5 py-3.5 last:border-b-0">
      <div className="mb-2 flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        {showName && <span className="text-[13px] font-medium">{version.display}</span>}
        <span className="text-[11.5px] text-muted-foreground">
          Kept {dateTime(version.captured_at) || "—"} · {reasonLabel(version)}
        </span>
      </div>

      {version.blocked ? (
        <p className="flex items-start gap-2 text-[12.5px] text-amber-300">
          <IconAlertTriangle className="mt-px size-4 flex-none" />
          {version.blocked}
        </p>
      ) : (
        <div className="space-y-3">
          <div className="space-y-2">
            <div className={cn(EYEBROW, "text-emerald-400/90")}>Goes back to the library</div>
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

          <div className="space-y-2">
            <div className={cn(EYEBROW, "text-amber-400/90")}>
              In the library now, kept as a new version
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
              <p className="text-[12px] text-muted-foreground">
                Nothing. The library has no file here, so this only puts one back.
              </p>
            )}
          </div>

          {version.warnings.map((warning) => (
            <p key={warning} className="flex items-start gap-2 text-[12px] text-amber-400">
              <IconAlertTriangle className="mt-px size-3.5 flex-none" />
              <span className="text-pretty">{warning}</span>
            </p>
          ))}
        </div>
      )}
    </section>
  );
}

/** What happened, said plainly: done, carrying on, or only rehearsed. */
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
      <DialogHeader className="px-5 pt-5 pr-12 pb-3">
        <DialogTitle className="text-base">
          {rehearsed ? "Rehearsed, nothing moved" : running ? "Restoring" : "Restored"}
        </DialogTitle>
        <DialogDescription className="sr-only">The result of the restore.</DialogDescription>
      </DialogHeader>
      <div className="flex items-start gap-3 border-t border-border/70 px-5 py-5">
        <Icon
          className={cn(
            "mt-0.5 size-5 flex-none",
            rehearsed ? "text-amber-400" : running ? "text-brand" : "text-emerald-400"
          )}
        />
        <div className="space-y-1.5 text-[13px]">
          <p className="text-pretty">{answer.message}</p>
          {rehearsed && (
            <p className="text-muted-foreground">
              This server is in test mode. It shares its library and its Backups folder with the
              live server, so it checks everything and then stops before the first file moves.
            </p>
          )}
          {!rehearsed && !running && (
            <p className="text-muted-foreground">
              The file that was in the library is in Backups now. Undo is on the run.
            </p>
          )}
        </div>
      </div>
      <DialogFooter className={POP_FOOT}>
        {answer.run_id && onOpenRun && (
          <Button variant="outline" onClick={() => onOpenRun(answer.run_id!)}>
            <IconArchive className="size-4" />
            See the run
          </Button>
        )}
        <Button onClick={onClose}>Close</Button>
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
    <div className="flex items-start gap-3 px-5 py-6">
      <Icon className={cn("size-5 flex-none", tone === "warn" && "text-amber-400")} />
      <p className="text-[13px] text-pretty">{children}</p>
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
        tone === "warn" ? "text-amber-300" : "text-muted-foreground"
      )}
    >
      <Icon className="mt-px size-3.5 flex-none" />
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
