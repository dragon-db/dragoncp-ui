import { useState } from "react";
import { toast } from "sonner";
import { IconAlertTriangle, IconArrowBackUp, IconEye } from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import { useUndoRestore, watchingFrom } from "@/hooks/useBackups";
import { errorText } from "@/lib/api-error";
import { cn } from "@/lib/utils";
import type { UndoAnswer, UndoState, WatchingStream } from "@/lib/backup-types";

/**
 * Undo for a restore, shared between the Run pop-up and Explore's kept-versions
 * pop-up.
 */

export function UndoBlock({
  runId,
  state,
  onOpenRun,
  onDone,
  quietWhenGone = false,
}: {
  runId: string;
  state: UndoState;
  onOpenRun?: (runId: string) => void;
  onDone?: (answer: UndoAnswer) => void;
  quietWhenGone?: boolean;
}) {
  const undo = useUndoRestore();
  const [watching, setWatching] = useState<WatchingStream[] | null>(null);
  const [refusal, setRefusal] = useState<string | null>(null);

  if (state.undone_by) {
    if (quietWhenGone) return null;
    return (
      <LinkedRun
        text="Restore undone — files returned to their prior locations."
        action={onOpenRun ? "View undo run" : undefined}
        onClick={() => onOpenRun?.(state.undone_by!)}
      />
    );
  }

  function start(ignorePlayback: boolean) {
    setRefusal(null);
    undo.mutate(
      { runId, ignorePlayback },
      {
        onSuccess: (result) => {
          setWatching(null);
          if (result.rehearsed) toast.warning(result.message);
          else toast.success(result.message);
          onDone?.(result);
        },
        onError: (error: unknown) => {
          const streams = watchingFrom(error);
          const message = errorText(error, "The undo could not start.");
          setRefusal(message);
          setWatching(streams && !ignorePlayback ? streams : null);
          if (!streams || ignorePlayback) toast.error(message);
        },
      }
    );
  }

  if (!state.available) {
    if (quietWhenGone) return null;
    return (
      <div className="flex items-start gap-2.5 rounded-xl border border-border bg-well/60 px-4 py-3 text-[13.5px]">
        <IconArrowBackUp className="mt-0.5 size-4 flex-none text-foreground-2" />
        <div>
          <div className="font-semibold text-foreground">Undo unavailable</div>
          <p className="mt-0.5 text-foreground-2">{state.reason}</p>
        </div>
      </div>
    );
  }

  return (
    <div className="rounded-xl border border-brand/35 bg-brand/[0.08] px-4 py-3.5 text-[13.5px]">
      <div className="flex flex-wrap items-center gap-3">
        <div className="min-w-0 flex-1">
          <div className="font-semibold text-foreground">Restore can be undone</div>
          <p className="mt-0.5 text-foreground-2">
            {state.returns ?? 0} file{state.returns === 1 ? " goes" : "s go"} back to Backups
            {state.comes_back
              ? `, and ${state.comes_back} return${state.comes_back === 1 ? "s" : ""} to the library`
              : ""}
            . Offered until the restored file is changed again.
          </p>
        </div>
        <Button
          size="sm"
          variant={watching ? "destructive" : "default"}
          disabled={undo.isPending}
          onClick={() => start(Boolean(watching))}
          className="h-9 text-[13.5px] max-sm:h-11"
        >
          <IconArrowBackUp className="size-4" />
          {undo.isPending ? "Undoing…" : watching ? "Undo anyway" : "Undo this restore"}
        </Button>
      </div>
      {refusal && (
        <p
          role="alert"
          className={cn(
            "mt-2.5 flex items-start gap-2 text-[13px]",
            watching ? "text-amber-300" : "text-rose-300"
          )}
        >
          {watching ? (
            <IconEye className="mt-0.5 size-4 flex-none" />
          ) : (
            <IconAlertTriangle className="mt-0.5 size-4 flex-none" />
          )}
          <span className="text-pretty">{refusal}</span>
        </p>
      )}
    </div>
  );
}

export function LinkedRun({
  text,
  action,
  onClick,
}: {
  text: string;
  action?: string;
  onClick: () => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-xl border border-border bg-well/60 px-4 py-3 text-[13.5px]">
      <IconArrowBackUp className="size-4 flex-none text-foreground-2" />
      <p className="min-w-0 flex-1 text-pretty text-foreground">{text}</p>
      {action && (
        <Button
          size="sm"
          variant="outline"
          onClick={onClick}
          className="h-9 text-[13.5px] max-sm:h-11"
        >
          {action}
        </Button>
      )}
    </div>
  );
}
