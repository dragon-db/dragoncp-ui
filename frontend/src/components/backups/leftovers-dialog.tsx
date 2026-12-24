import { useState } from "react";
import { toast } from "sonner";
import { IconAlertTriangle, IconFlask, IconTrash } from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { FullPath } from "@/components/layout/full-path";
import { POP, POP_FOOT } from "@/components/backups/pop-class";
import { useRemoveLeftovers } from "@/hooks/useBackups";
import { errorText } from "@/lib/api-error";
import { formatBytes } from "@/lib/explore-format";
import { plural } from "@/lib/media-index-format";
import { cn } from "@/lib/utils";
import type { Leftover, LeftoversResult } from "@/lib/backup-types";

/**
 * The confirmation for removing leftovers.
 *
 * It lists exactly the paths that were ticked, frozen when it opened, because
 * there is no undo. The server reads each one again before it removes it, so
 * one that changed in between stays, and the answer here says why.
 */
export function LeftoversPop({
  chosen,
  testMode,
  onClose,
  onOpenRun,
}: {
  chosen: Leftover[] | null;
  testMode: boolean;
  onClose: () => void;
  onOpenRun: (runId: string) => void;
}) {
  return (
    <Dialog open={Boolean(chosen)} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className={cn(POP, "sm:max-w-2xl")}>
        {chosen && (
          <Body chosen={chosen} testMode={testMode} onClose={onClose} onOpenRun={onOpenRun} />
        )}
      </DialogContent>
    </Dialog>
  );
}

function Body({
  chosen,
  testMode,
  onClose,
  onOpenRun,
}: {
  chosen: Leftover[];
  testMode: boolean;
  onClose: () => void;
  onOpenRun: (runId: string) => void;
}) {
  const remove = useRemoveLeftovers();
  const [answer, setAnswer] = useState<LeftoversResult | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const size = chosen.reduce((sum, item) => sum + item.size, 0);
  const many = plural(chosen.length, "leftover");

  function confirm() {
    setFailure(null);
    remove.mutate(
      chosen.map((item) => item.path),
      {
        onSuccess: (result) => {
          const stayed = result.refused.length + result.errors.length > 0;
          // A rehearsal does not get a tick: nothing was removed.
          if (result.rehearsed || stayed) toast.warning(result.message);
          else toast.success(result.message);
          if (stayed) setAnswer(result);
          else onClose();
        },
        onError: (error) => setFailure(errorText(error, "The leftovers could not be removed.")),
      }
    );
  }

  if (answer) {
    return (
      <>
        <DialogHeader className="px-5 pt-5 pr-12 pb-3">
          <DialogTitle className="text-base">Some leftovers stayed</DialogTitle>
          <DialogDescription className="text-[12.5px] text-pretty">
            {answer.message}
          </DialogDescription>
        </DialogHeader>
        <ul className="min-h-0 flex-1 divide-y divide-border/50 overflow-y-auto border-t border-border/70">
          {answer.refused.map((entry) => (
            <li key={entry.path} className="px-5 py-3">
              <FullPath value={entry.path} meta={entry.why} />
            </li>
          ))}
          {answer.errors.map((line) => (
            <li key={line} className="px-5 py-3 text-[12.5px] break-words text-rose-300">
              {line}
            </li>
          ))}
        </ul>
        <DialogFooter className={POP_FOOT}>
          {answer.run_id && (
            <Button
              variant="outline"
              className="max-sm:h-11"
              onClick={() => {
                onClose();
                onOpenRun(answer.run_id!);
              }}
            >
              See the run
            </Button>
          )}
          <Button className="max-sm:h-11" onClick={onClose}>
            Close
          </Button>
        </DialogFooter>
      </>
    );
  }

  return (
    <>
      <DialogHeader className="px-5 pt-5 pr-12 pb-3">
        <DialogTitle className="text-base">Remove {many}?</DialogTitle>
        <DialogDescription className="text-[12.5px] text-pretty">
          {testMode
            ? `Test mode: this only rehearses removing ${many}${size ? ` (${formatBytes(size)})` : ""}. Nothing is removed.`
            : `This removes ${chosen.length === 1 ? "it" : "them"} from the Backups folder${size ? `, freeing ${formatBytes(size)}` : ""}. It cannot be undone. No kept version and no library file is touched.`}
        </DialogDescription>
      </DialogHeader>

      {testMode && (
        <div className="mx-5 mb-3 flex items-start gap-2 rounded-lg border border-amber-500/35 bg-amber-500/[0.08] px-3 py-2 text-[12px] text-amber-300">
          <IconFlask className="mt-px size-3.5 flex-none" />
          <span className="text-pretty">
            Everything below stays in the Backups folder. On the live server this cannot be undone,
            and no kept version and no library file is touched.
          </span>
        </div>
      )}

      <ul className="min-h-0 flex-1 divide-y divide-border/50 overflow-y-auto border-t border-border/70">
        {chosen.map((item) => (
          <li key={item.path} className="px-5 py-3">
            <FullPath
              value={item.path}
              meta={[item.label, item.size ? formatBytes(item.size) : null]
                .filter(Boolean)
                .join(" · ")}
              tone="danger"
            />
          </li>
        ))}
      </ul>

      {failure && (
        <div
          role="alert"
          className="flex items-start gap-2 border-t border-rose-500/35 bg-rose-500/[0.08] px-5 py-3 text-[12.5px] text-rose-200"
        >
          <IconAlertTriangle className="mt-px size-4 flex-none" />
          <p className="min-w-0 text-pretty break-words">{failure}</p>
        </div>
      )}

      <DialogFooter className={POP_FOOT}>
        <Button
          variant="outline"
          className="max-sm:h-11"
          onClick={onClose}
          disabled={remove.isPending}
        >
          Cancel
        </Button>
        <Button
          variant={testMode ? "default" : "destructive"}
          className="max-sm:h-11"
          onClick={confirm}
          disabled={remove.isPending}
        >
          <IconTrash className="size-4" />
          {testMode
            ? remove.isPending
              ? "Rehearsing…"
              : "Rehearse it"
            : remove.isPending
              ? "Removing…"
              : `Remove ${many}`}
        </Button>
      </DialogFooter>
    </>
  );
}
