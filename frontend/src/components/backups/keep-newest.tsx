import { useState } from "react";
import { toast } from "sonner";
import { IconFlask, IconStack2 } from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { POP, POP_FOOT } from "@/components/backups/pop-class";
import { useKeepNewestApply, useKeepNewestPreview } from "@/hooks/useBackups";
import { errorText } from "@/lib/api-error";
import { formatBytes } from "@/lib/explore-format";
import { dateTime } from "@/lib/time";
import { cn } from "@/lib/utils";

const KEEP_CHOICES = [1, 2, 3, 5] as const;
const LIST_SHOWN = 60;

/**
 * "Keep the newest N" for the ticked backups: of each movie or episode among
 * them, the newest N stay and the older ticked ones are deleted.
 *
 * The server counts, the way auto-delete counts (pins, an Undo still on
 * offer, a video against videos only, every episode of a double episode), and
 * the list it shows here is the only thing "Delete" removes.
 */
export function KeepNewestPop({
  captureIds,
  onClose,
  onDone,
}: {
  /** The ticked versions, or null when the pop-up is closed. */
  captureIds: string[] | null;
  onClose: () => void;
  /** After a run that removed something: the selection is stale. */
  onDone: () => void;
}) {
  return (
    <Dialog open={Boolean(captureIds)} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className={cn(POP, "sm:max-w-xl")}>
        {captureIds && (
          <Body
            key={captureIds.join("|")}
            captureIds={captureIds}
            onClose={onClose}
            onDone={onDone}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

function Body({
  captureIds,
  onClose,
  onDone,
}: {
  captureIds: string[];
  onClose: () => void;
  onDone: () => void;
}) {
  const [keep, setKeep] = useState<number>(1);
  const [all, setAll] = useState(false);
  // Every N is its own question: the list on screen is always the answer to
  // the N on screen, and "Delete" sends exactly that list.
  const preview = useKeepNewestPreview(captureIds, keep);
  const apply = useKeepNewestApply();
  const shown = preview.isFetching ? null : (preview.data ?? null);

  const candidates = shown?.candidates ?? [];
  const count = shown?.candidate_count ?? 0;

  function run() {
    if (!shown || count === 0) return;
    apply.mutate(
      {
        capture_ids: captureIds,
        keep,
        approved: candidates.map((candidate) => candidate.capture_id),
      },
      {
        onSuccess: (result) => {
          if (result.deleted_count > 0) toast.success(result.message);
          else toast.warning(result.message);
          if (result.deleted_count > 0) onDone();
          if (result.not_previewed?.length) {
            // Something changed since the list was drawn: show the new list.
            void preview.refetch();
            return;
          }
          onClose();
        },
        onError: (error: unknown) => toast.error(errorText(error, "The cleanup could not run.")),
      }
    );
  }

  return (
    <>
      <DialogHeader className="shrink-0 gap-1.5 border-b border-border bg-sidebar px-5 pt-5 pr-12 pb-4 max-sm:px-4 max-sm:pt-4 max-sm:pb-3">
        <DialogTitle className="font-display text-lg font-semibold">
          Keep the newest, delete older
        </DialogTitle>
        <DialogDescription className="text-[14px] text-pretty text-foreground-2">
          Each movie or episode keeps its newest backups, counted over all of its backups, ticked or
          not. Only ticked ones can be deleted, so every ticked backup may go when newer unticked
          ones exist. Deleting has no undo.
        </DialogDescription>
      </DialogHeader>

      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain px-5 py-4 max-sm:px-4 max-sm:py-3.5">
        <div className="flex flex-wrap items-center gap-2.5">
          <span className="text-[13.5px] font-medium text-foreground">Keep the newest</span>
          <div
            role="group"
            aria-label="How many to keep"
            className="inline-flex h-10 items-center divide-x divide-border overflow-hidden rounded-lg border border-border bg-well sm:h-9"
          >
            {KEEP_CHOICES.map((choice) => (
              <button
                key={choice}
                type="button"
                aria-pressed={keep === choice}
                onClick={() => {
                  setKeep(choice);
                  setAll(false);
                }}
                className={cn(
                  "h-full min-w-11 px-3 text-[13.5px] font-medium tabular-nums transition-colors",
                  keep === choice
                    ? "bg-brand/15 text-brand-foreground"
                    : "text-foreground-2 hover:bg-elevated hover:text-foreground"
                )}
              >
                {choice}
              </button>
            ))}
          </div>
          <span className="text-[13.5px] text-foreground-2">of each movie or episode</span>
        </div>

        <ul className="list-disc space-y-1 pl-5 text-[13px] text-pretty text-foreground-2">
          <li>
            The grace period of auto-delete does not apply here: a backup made today can be deleted.
          </li>
          <li>Pinned backups, and backups an Undo still needs, always stay.</li>
          <li>
            A video is only pushed out by newer videos of the same movie or episode, never by a
            subtitle, an info file or a trailer.
          </li>
        </ul>

        {shown?.test_mode && (
          <p className="flex items-start gap-2 rounded-lg border border-amber-500/35 bg-amber-500/10 px-3.5 py-2.5 text-[13px] text-pretty text-amber-200">
            <IconFlask className="mt-0.5 size-4 flex-none" />
            Test mode: the Backups folder is shared with the live server, so nothing is deleted
            here. The list below is still what would go.
          </p>
        )}

        {preview.isError && !shown ? (
          <p className="rounded-lg border border-destructive/40 bg-destructive/10 px-3.5 py-2.5 text-[13.5px] text-foreground">
            {errorText(preview.error, "Could not work out what would be deleted.")}
          </p>
        ) : !shown ? (
          <p className="rounded-lg border border-border bg-card px-3.5 py-2.5 text-[13.5px] text-foreground-2">
            Counting…
          </p>
        ) : count === 0 ? (
          <p className="rounded-lg border border-border bg-card px-3.5 py-2.5 text-[13.5px] text-pretty text-foreground">
            Nothing would be deleted. Each ticked backup is one of these: among the newest {keep} of
            its movie or episode, pinned, still needed by an Undo, or the only copy of what it
            holds. A movie or episode with a backup that cannot be read right now is left alone too.
          </p>
        ) : (
          <div className="space-y-2.5">
            <p className="text-[14px] text-foreground">
              <span className="font-semibold">
                {count} backup{count === 1 ? "" : "s"}
              </span>{" "}
              would be deleted, freeing{" "}
              <span className="font-semibold">{formatBytes(shown.candidate_size)}</span>.{" "}
              <span className="text-foreground-2">
                {shown.staying} of the {shown.selected} ticked stay.
              </span>
            </p>
            <ul className="max-h-64 divide-y divide-border/60 overflow-y-auto rounded-xl border border-border bg-card">
              {(all ? candidates : candidates.slice(0, LIST_SHOWN)).map((candidate) => (
                <li key={candidate.capture_id} className="px-3.5 py-2.5">
                  <div className="flex items-baseline gap-2">
                    <span className="min-w-0 flex-1 text-[13.5px] font-medium break-words text-foreground">
                      {candidate.display}
                    </span>
                    <span className="flex-none font-mono text-[12.5px] text-foreground-2 tabular-nums">
                      {formatBytes(candidate.total_size)}
                    </span>
                  </div>
                  <div className="mt-0.5 text-[12.5px] text-pretty text-foreground-2">
                    Kept {dateTime(candidate.captured_at)}
                    {candidate.why ? ` · ${candidate.why}` : ""}
                  </div>
                </li>
              ))}
            </ul>
            {candidates.length > LIST_SHOWN && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => setAll((value) => !value)}
                className="h-9 text-[13px] max-sm:h-11"
              >
                {all ? `Show the first ${LIST_SHOWN} only` : `Show all ${candidates.length}`}
              </Button>
            )}
          </div>
        )}
      </div>

      <DialogFooter className={POP_FOOT}>
        <Button variant="outline" onClick={onClose} className="h-9 max-sm:h-11 max-sm:flex-1">
          Cancel
        </Button>
        <Button
          variant="destructive"
          disabled={!shown || count === 0 || apply.isPending}
          onClick={run}
          className="h-9 max-sm:h-11 max-sm:flex-1"
        >
          <IconStack2 className="size-4" />
          {apply.isPending ? "Deleting…" : `Delete ${count} older backup${count === 1 ? "" : "s"}`}
        </Button>
      </DialogFooter>
    </>
  );
}
