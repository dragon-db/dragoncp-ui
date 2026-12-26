import { IconDatabaseCog, IconFolderQuestion, IconTrash } from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import { PageHeaderMenu } from "@/components/layout/page-header";
import { cn } from "@/lib/utils";
import { formatBytes } from "@/lib/explore-format";
import type { DiskUsage } from "@/lib/backup-types";

/**
 * Disk pressure, and the page's two standing actions.
 *
 * Free space on the disk is shown and never acted on. The only thing that
 * removes versions by itself is the auto-delete rule, which has its own card
 * and pop-up (`auto-delete.tsx`).
 */

export function DiskBar({ disk }: { disk: DiskUsage | null }) {
  if (!disk) return null;
  const barTone =
    disk.percent_used >= 90
      ? "bg-rose-400"
      : disk.percent_used >= 75
        ? "bg-amber-400"
        : "bg-brand-gradient-x";
  const pctTone =
    disk.percent_used >= 90
      ? "text-rose-400"
      : disk.percent_used >= 75
        ? "text-amber-400"
        : "text-foreground";

  return (
    <div className="flex flex-col justify-between rounded-xl border border-border bg-card px-4 py-3.5">
      <div className="flex items-baseline justify-between gap-2">
        <span className="font-mono text-[11px] font-semibold tracking-[0.08em] text-foreground-2 uppercase">
          Backup disk
        </span>
        <span className={cn("font-display text-lg font-semibold tabular-nums", pctTone)}>
          {disk.percent_used}%
        </span>
      </div>
      <div className="my-2 h-2 w-full overflow-hidden rounded-full bg-white/8">
        <div
          className={cn("h-full rounded-full transition-all", barTone)}
          style={{ width: `${Math.min(100, disk.percent_used)}%` }}
        />
      </div>
      <div className="flex flex-wrap items-baseline justify-between gap-x-2 text-[13px] text-foreground-2 tabular-nums">
        <span>
          {formatBytes(disk.free)} free of {formatBytes(disk.total)}
        </span>
        {disk.percent_used >= 75 && (
          <span className="text-amber-300">Disk above 75% — consider pruning old backups.</span>
        )}
      </div>
    </div>
  );
}

/**
 * The Backups page's two standing actions, on the title's row: as buttons
 * from `sm` up, in a "⋯" menu on a phone, so the title and its controls share
 * one line there.
 */
export function HousekeepingActions({
  onOpenAutoDelete,
  onRebuild,
  rebuilding,
}: {
  onOpenAutoDelete: () => void;
  onRebuild: () => void;
  rebuilding: boolean;
}) {
  return (
    <div className="flex shrink-0 items-center gap-2">
      <Button
        variant="outline"
        size="sm"
        onClick={onOpenAutoDelete}
        className="hidden h-9 px-3 text-[13.5px] sm:inline-flex"
      >
        <IconTrash className="size-4" />
        Auto-delete
      </Button>
      <Button
        variant="outline"
        size="sm"
        onClick={onRebuild}
        disabled={rebuilding}
        className="hidden h-9 px-3 text-[13.5px] sm:inline-flex"
      >
        <IconDatabaseCog className="size-4" />
        {rebuilding ? "Rebuilding…" : "Rebuild index"}
      </Button>
      <PageHeaderMenu
        items={[
          { label: "Auto-delete", icon: IconTrash, onSelect: onOpenAutoDelete },
          {
            label: rebuilding ? "Rebuilding…" : "Rebuild index",
            icon: IconDatabaseCog,
            onSelect: onRebuild,
            disabled: rebuilding,
          },
        ]}
      />
    </div>
  );
}

/** Under the page's description: backups nobody could identify. Nothing when there are none. */
export function HousekeepingNotices({ unsortedCount }: { unsortedCount: number }) {
  if (unsortedCount <= 0) return null;
  return (
    <div className="flex flex-wrap items-center gap-2 pt-1">
      <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/35 bg-amber-500/10 px-3 py-1 text-[13px] font-medium text-amber-300">
        <IconFolderQuestion className="size-4" />
        {unsortedCount} unidentified
      </span>
    </div>
  );
}
