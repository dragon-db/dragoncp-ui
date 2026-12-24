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
  const tone =
    disk.percent_used >= 90 ? "bg-rose-500" : disk.percent_used >= 75 ? "bg-amber-500" : "bg-brand";

  return (
    <div className="rounded-xl border border-border bg-card px-4 py-3">
      <div className="mb-2 flex items-baseline justify-between gap-2">
        <span className="font-mono text-[10px] tracking-[0.06em] text-muted-foreground uppercase">
          Backup disk
        </span>
        <span className="font-mono text-[11px] tabular-nums">
          {formatBytes(disk.free)} free of {formatBytes(disk.total)}
        </span>
      </div>
      <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
        <div
          className={cn("h-full rounded-full", tone)}
          style={{ width: `${disk.percent_used}%` }}
        />
      </div>
      <div className="mt-1.5 text-[11px] text-muted-foreground">
        {disk.percent_used}% used
        {disk.percent_used >= 75 && ". Old versions are worth removing."}
      </div>
    </div>
  );
}

/**
 * The Backups page's two standing actions, on the title's row: as buttons
 * from `sm` up, in a "⋯" menu on a phone, so the title and its controls share
 * one line there (operator, 2026-10-20).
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
        className="hidden sm:inline-flex"
      >
        <IconTrash className="size-4" />
        Auto-delete
      </Button>
      <Button
        variant="outline"
        size="sm"
        onClick={onRebuild}
        disabled={rebuilding}
        className="hidden sm:inline-flex"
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
    <div className="flex flex-wrap items-center gap-2">
      <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/35 bg-amber-500/10 px-2.5 py-1 text-[11px] text-amber-400">
        <IconFolderQuestion className="size-3.5" />
        {unsortedCount} unidentified
      </span>
    </div>
  );
}
