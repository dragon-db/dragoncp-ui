import { toast } from "sonner";
import {
  IconAlertTriangle,
  IconCircleCheck,
  IconClockHour4,
  IconListCheck,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { FullPath } from "@/components/layout/full-path";
import { useNow } from "@/components/settings/settings-model";
import { useCheckBackupIndex } from "@/hooks/useBackups";
import { errorText } from "@/lib/api-error";
import { plural } from "@/lib/media-index-format";
import { ago } from "@/lib/time";
import { cn } from "@/lib/utils";
import type { IndexCheck } from "@/lib/backup-types";

/**
 * Whether the index still matches the Backups folder, and the button that
 * looks again. A check reads the folder and fills in what is missing; it
 * never moves or deletes a file, so it needs no confirmation.
 */
export function IndexCheckLine({
  check,
  loading,
}: {
  check: IndexCheck | undefined;
  loading: boolean;
}) {
  const now = useNow(30_000);
  const run = useCheckBackupIndex();
  const notListed = check?.not_listed ?? [];
  const trouble = check?.ok === false || check?.in_step === false;
  const checked = Boolean(check?.checked_at);
  const Glyph = trouble ? IconAlertTriangle : checked ? IconCircleCheck : IconClockHour4;

  function checkNow() {
    run.mutate(undefined, {
      onSuccess: (result) => {
        if (result.not_listed?.length) toast.warning(result.message);
        else toast.success(result.message);
      },
      onError: (error) => toast.error(errorText(error, "The check could not run.")),
    });
  }

  return (
    <div
      className={cn(
        "overflow-hidden rounded-xl border bg-card",
        trouble ? "border-amber-500/35" : "border-border"
      )}
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2.5 px-4 py-3">
        <Glyph
          className={cn(
            "size-5 flex-none",
            trouble ? "text-amber-400" : checked ? "text-emerald-400" : "text-muted-foreground"
          )}
        />
        <div className="min-w-0 flex-1 text-[13px]">
          {loading && !check ? (
            <Skeleton className="h-5 w-full max-w-md" />
          ) : (
            <p className="text-pretty">
              {check?.summary ??
                (check
                  ? "The index has not been compared with the Backups folder yet."
                  : "The last check could not be read.")}
              {checked && (
                <span className="text-muted-foreground">
                  {" "}
                  Checked {ago(check?.checked_at, { now })}.
                </span>
              )}
            </p>
          )}
        </div>
        <Button
          variant="outline"
          size="sm"
          onClick={checkNow}
          disabled={run.isPending}
          className="max-sm:h-11 max-sm:w-full"
        >
          <IconListCheck className="size-4" />
          {run.isPending ? "Checking…" : "Check now"}
        </Button>
      </div>

      {notListed.length > 0 && (
        <div role="note" className="border-t border-amber-500/35 bg-amber-500/[0.08] px-4 py-3">
          <p className="text-[13px] font-medium text-amber-300">
            {plural(notListed.length, "folder")} in Backups could not be listed
          </p>
          <ul className="mt-2 max-h-72 space-y-2.5 overflow-y-auto">
            {notListed.map((entry) => (
              <li key={entry.path}>
                <FullPath value={entry.path} meta={entry.why} />
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
