import { useState } from "react";
import { toast } from "sonner";
import { IconAlertTriangle, IconArrowBackUp, IconEye } from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import { useUndoRestore, watchingFrom } from "@/hooks/useBackups";
import { errorText } from "@/lib/api-error";
import { cn } from "@/lib/utils";
import type { UndoAnswer, UndoState, WatchingStream } from "@/lib/backup-types";

/**
 * Undo for a restore, wherever a restore is shown: its run, and the kept
 * versions of a title in Explore. A single part, so the offer, the "someone is
 * watching" refusal and the reason it is gone read the same in both places.
 */

/** A restore's Undo: the button while it is possible, the reason once it is not. */
export function UndoBlock({
  runId,
  state,
  onOpenRun,
  onDone,
  quietWhenGone = false,
}: {
  /** The restore this would undo. */
  runId: string;
  state: UndoState;
  onOpenRun?: (runId: string) => void;
  /** Called once the undo has run (or been rehearsed). */
  onDone?: (answer: UndoAnswer) => void;
  /** Draw nothing when undo is not possible, instead of the reason. */
  quietWhenGone?: boolean;
}) {
  const undo = useUndoRestore();
  const [watching, setWatching] = useState<WatchingStream[] | null>(null);
  const [refusal, setRefusal] = useState<string | null>(null);

  if (state.undone_by) {
    if (quietWhenGone) return null;
    return (
      <LinkedRun
        text="This restore was undone. Every file is back where it was before it."
        action={onOpenRun ? "See the undo" : undefined}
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
      <div className="flex items-start gap-2.5 rounded-xl border border-border bg-card px-4 py-3 text-[12.5px]">
        <IconArrowBackUp className="mt-px size-4 flex-none text-muted-foreground" />
        <div>
          <div className="font-medium">Undo is not possible any more</div>
          <p className="text-muted-foreground">{state.reason}</p>
        </div>
      </div>
    );
  }

  return (
    <div className="rounded-xl border border-brand/35 bg-brand/[0.07] px-4 py-3 text-[12.5px]">
      <div className="flex flex-wrap items-center gap-3">
        <div className="min-w-0 flex-1">
          <div className="font-medium">This restore can be undone</div>
          <p className="text-muted-foreground">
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
          className="max-sm:h-11"
        >
          <IconArrowBackUp className="size-4" />
          {undo.isPending ? "Undoing…" : watching ? "Undo anyway" : "Undo this restore"}
        </Button>
      </div>
      {refusal && (
        <p
          role="alert"
          className={cn(
            "mt-2 flex items-start gap-2",
            watching ? "text-amber-300" : "text-rose-300"
          )}
        >
          {watching ? (
            <IconEye className="mt-px size-4 flex-none" />
          ) : (
            <IconAlertTriangle className="mt-px size-4 flex-none" />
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
    <div className="flex flex-wrap items-center gap-3 rounded-xl border border-border bg-card px-4 py-3 text-[12.5px]">
      <IconArrowBackUp className="size-4 flex-none text-muted-foreground" />
      <p className="min-w-0 flex-1 text-pretty">{text}</p>
      {action && (
        <Button size="sm" variant="outline" onClick={onClick} className="max-sm:h-11">
          {action}
        </Button>
      )}
    </div>
  );
}
