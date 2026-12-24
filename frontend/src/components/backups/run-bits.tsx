import type { ComponentType } from "react";
import {
  IconAdjustments,
  IconArrowBackUp,
  IconCheck,
  IconCircleDashed,
  IconClockHour4,
  IconCompass,
  IconDatabaseCog,
  IconEraser,
  IconFlask,
  IconListCheck,
  IconLoader2,
  IconPackageImport,
  IconRefresh,
  IconRestore,
  IconRobot,
  IconShieldExclamation,
  IconTool,
  IconTrash,
  IconAlertTriangle,
} from "@tabler/icons-react";
import { cn } from "@/lib/utils";
import { TONE_BADGE } from "@/lib/pipeline";
import { BACKUP_STATE_TONE } from "@/lib/backup-runs";

type Icon = ComponentType<{ className?: string }>;

const KIND_ICON: Record<string, Icon> = {
  sync: IconRefresh,
  explore: IconCompass,
  repair: IconTool,
  track_edit: IconAdjustments,
  track_rename: IconAdjustments,
  file_delete: IconTrash,
  restore: IconRestore,
  undo: IconArrowBackUp,
  auto_delete: IconRobot,
  manual_delete: IconTrash,
  pickup: IconPackageImport,
  rebuild: IconDatabaseCog,
  check: IconListCheck,
  leftovers: IconEraser,
};

/** What asked for a run, as the same quiet chip a sync's kind gets. */
export function BackupKindBadge({
  kind,
  label,
  className,
}: {
  kind: string;
  label: string;
  className?: string;
}) {
  const Glyph = KIND_ICON[kind] ?? IconCircleDashed;
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center gap-1 rounded-[5px] border border-border bg-black/30 px-1.5 py-0.5 text-[10px] font-semibold tracking-wide text-muted-foreground uppercase",
        className
      )}
    >
      <Glyph className="size-[11px]" />
      {label}
    </span>
  );
}

const STATE_ICON: Record<string, Icon> = {
  waiting: IconClockHour4,
  running: IconLoader2,
  completed: IconCheck,
  partial: IconAlertTriangle,
  failed: IconAlertTriangle,
  refused: IconShieldExclamation,
  rehearsed: IconFlask,
  interrupted: IconAlertTriangle,
};

/** How a run ended, or what it is doing, in the engine's own words. */
export function BackupStateBadge({
  state,
  label,
  className,
}: {
  state: string;
  label: string;
  className?: string;
}) {
  const Glyph = STATE_ICON[state] ?? IconCircleDashed;
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-bold tracking-wide uppercase",
        TONE_BADGE[BACKUP_STATE_TONE[state] ?? "muted"],
        className
      )}
    >
      <Glyph className={cn("size-3", state === "running" && "animate-spin")} />
      {label}
    </span>
  );
}
