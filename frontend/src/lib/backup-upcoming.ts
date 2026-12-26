/**
 * The auto-delete queue as the Backups page shows it.
 *
 * Which versions are in it is the server's answer (`GET
 * /api/backups/retention/queue`): the rule itself works it out, with pins, an
 * Undo still on offer, what each folder holds on disk and every episode of a
 * double episode. Nothing here decides what is due; this only words the wait.
 */
import { toMs } from "./time.ts";
import type { AutoDeleteQueueItem, IndexVersion } from "./backup-types.ts";

const HOUR_MS = 3_600_000;
const DAY_MS = 86_400_000;

/** The file a queue row names: the version's video, or its first file. */
export function primaryFileName(version: IndexVersion): string | null {
  const files = version.files ?? [];
  const media = files.find((file) => file.is_media);
  return media?.name ?? files[0]?.name ?? null;
}

/** Milliseconds until a queued version may be removed; 0 when it is due now. */
export function msUntilEligible(item: AutoDeleteQueueItem, nowMs: number = Date.now()): number {
  if (item.due_now) return 0;
  const at = toMs(item.eligible_at);
  // "Not yet" is the server's word. A clock that runs ahead here must not
  // turn it into "due now".
  return at == null ? HOUR_MS : Math.max(60_000, at - nowMs);
}

/** Human-friendly countdown label for an upcoming auto-delete row. */
export function formatTimeUntil(msUntil: number): string {
  if (msUntil <= 0) return "Due now";
  const hours = Math.ceil(msUntil / HOUR_MS);
  if (hours < 24) return `In ${hours}h`;
  const days = Math.ceil(msUntil / DAY_MS);
  return `In ${days} day${days === 1 ? "" : "s"}`;
}
