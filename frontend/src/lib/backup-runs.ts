/**
 * Backup-run vocabulary that is not a component: the tone of each state, and
 * the order the stages are drawn in. Kept out of the component files so they
 * export components only, which is what fast refresh needs.
 */

import type { PipelineTone } from "@/lib/pipeline";
import type { BackupRun, BackupStageDef, RunStageStatus } from "@/lib/backup-types";

export const BACKUP_STATE_TONE: Record<string, PipelineTone> = {
  waiting: "brand",
  running: "brand",
  completed: "ok",
  partial: "warn",
  failed: "crit",
  refused: "warn",
  rehearsed: "muted",
  interrupted: "warn",
};

/** The seven stages, in order. The server's catalogue wins when it has loaded. */
export const BACKUP_STAGE_ORDER = [
  "receive",
  "identify",
  "guard",
  "move",
  "file",
  "verify",
  "finish",
] as const;

/** A list row's stages as the strip wants them: in order, each with its status. */
export function stageStrip(
  run: Pick<BackupRun, "stages">,
  defs?: BackupStageDef[]
): { id: string; status: RunStageStatus }[] {
  const order = defs?.length ? defs.map((def) => def.id) : [...BACKUP_STAGE_ORDER];
  return order.map((id) => ({ id, status: run.stages?.[id] ?? "pending" }));
}

/** The states a run can be filtered by, in the order the chips show them. */
export const RUN_STATE_FILTERS = [
  { value: "all", label: "All", states: [] as string[] },
  { value: "live", label: "Working", states: ["waiting", "running"] },
  { value: "completed", label: "Done", states: ["completed"] },
  { value: "trouble", label: "Needs a look", states: ["partial", "failed", "interrupted"] },
  { value: "refused", label: "Stopped", states: ["refused"] },
  { value: "rehearsed", label: "Rehearsed", states: ["rehearsed"] },
] as const;
