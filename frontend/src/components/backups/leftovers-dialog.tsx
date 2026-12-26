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
        <DialogHeader className="shrink-0 border-b border-border bg-sidebar px-5 pt-5 pr-12 pb-4 max-sm:px-4 max-sm:pt-4 max-sm:pb-3">
          <DialogTitle className="font-display text-lg font-semibold">
            Some leftovers could not be removed
          </DialogTitle>
          <DialogDescription className="text-[14px] text-pretty text-foreground-2">
            {answer.message}
          </DialogDescription>
        </DialogHeader>
        <ul className="min-h-0 flex-1 divide-y divide-border/60 overflow-y-auto overscroll-contain">
          {answer.refused.map((entry) => (
            <li key={entry.path} className="px-5 py-3.5">
              <FullPath value={entry.path} meta={entry.why} />
            </li>
          ))}
          {answer.errors.map((line) => (
            <li key={line} className="px-5 py-3.5 text-[13.5px] break-words text-rose-300">
              {line}
            </li>
          ))}
        </ul>
        <DialogFooter className={POP_FOOT}>
          {answer.run_id && (
            <Button
              variant="outline"
              className="h-9 text-[13.5px] max-sm:h-11 max-sm:flex-1"
              onClick={() => {
                onClose();
                onOpenRun(answer.run_id!);
              }}
            >
              View run
            </Button>
          )}
          <Button className="h-9 text-[13.5px] max-sm:h-11 max-sm:flex-1" onClick={onClose}>
            Close
          </Button>
        </DialogFooter>
      </>
    );
  }

  return (
    <>
      <DialogHeader className="shrink-0 border-b border-border bg-sidebar px-5 pt-5 pr-12 pb-4 max-sm:px-4 max-sm:pt-4 max-sm:pb-3">
        <DialogTitle className="font-display text-lg font-semibold">Remove {many}?</DialogTitle>
        <DialogDescription className="text-[14px] text-pretty text-foreground-2">
          {testMode
            ? `Test mode: rehearses removing ${many}${size ? ` (${formatBytes(size)})` : ""}. Nothing is removed.`
            : `Removes ${chosen.length === 1 ? "this item" : "these items"} from the Backups folder${size ? `, freeing ${formatBytes(size)}` : ""}. Cannot be undone. Indexed backups and library files are untouched.`}
        </DialogDescription>
      </DialogHeader>

      {testMode && (
        <div className="mx-5 mt-3.5 flex shrink-0 items-start gap-2.5 rounded-lg border border-amber-500/35 bg-amber-500/10 px-3.5 py-2.5 text-[13px] text-amber-200 max-sm:mx-4">
          <IconFlask className="mt-0.5 size-4 flex-none text-amber-400" />
          <span className="text-pretty">
            Test mode: files stay in the Backups folder. On production this cannot be undone.
          </span>
        </div>
      )}

      <ul className="min-h-0 flex-1 divide-y divide-border/60 overflow-y-auto overscroll-contain">
        {chosen.map((item) => (
          <li key={item.path} className="px-5 py-3.5 max-sm:px-4">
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
          className="flex shrink-0 items-start gap-2.5 border-t border-rose-500/35 bg-rose-500/10 px-5 py-3.5 text-[13.5px] text-rose-200 max-sm:px-4"
        >
          <IconAlertTriangle className="mt-0.5 size-4 flex-none" />
          <p className="min-w-0 text-pretty break-words">{failure}</p>
        </div>
      )}

      <DialogFooter className={POP_FOOT}>
        <Button
          variant="outline"
          className="h-9 text-[13.5px] max-sm:h-11 max-sm:flex-1"
          onClick={onClose}
          disabled={remove.isPending}
        >
          Cancel
        </Button>
        <Button
          variant={testMode ? "default" : "destructive"}
          className="h-9 text-[13.5px] max-sm:h-11 max-sm:flex-1"
          onClick={confirm}
          disabled={remove.isPending}
        >
          <IconTrash className="size-4" />
          {testMode
            ? remove.isPending
              ? "Rehearsing…"
              : "Rehearse removal"
            : remove.isPending
              ? "Removing…"
              : `Remove ${many}`}
        </Button>
      </DialogFooter>
    </>
  );
}
