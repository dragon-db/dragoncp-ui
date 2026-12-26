import { toMs } from "./time.ts";
import type { IndexVersion, RetentionRule, RuleId } from "./backup-types.ts";

const HOUR_MS = 3_600_000;
const DAY_MS = 86_400_000;

export interface UpcomingDelete {
  version: IndexVersion;
  rule: RuleId;
  why: string;
  /** Epoch milliseconds when this version becomes eligible for auto-delete. */
  eligibleAtMs: number;
  /** True when the version is already eligible on the next auto-delete run. */
  dueNow: boolean;
  /** Milliseconds remaining until eligibility (0 when already due). */
  msUntil: number;
  /** Primary file name inside this backup, when known. */
  fileName: string | null;
}

export interface UpcomingSummary {
  items: UpcomingDelete[];
  dueNowCount: number;
  soonCount: number;
  totalSize: number;
}

function pad2(value: number): string {
  return String(value).padStart(2, "0");
}

function countKeys(version: IndexVersion): string[] {
  if (version.kind !== "slot") return [];
  const titleKey =
    version.media_title_id != null
      ? `title:${version.media_title_id}`
      : `${version.library ?? ""}:${(
          version.title_folder ||
          version.title ||
          version.display ||
          version.capture_id
        ).toLowerCase()}`;

  const seen = new Set<string>();
  const keys: string[] = [];
  const push = (season: number | null | undefined, episode: number | null | undefined) => {
    const where = episode != null ? `S${pad2(season ?? 0)}E${pad2(episode)}` : "movie";
    const key = `${titleKey}|${where}`;
    if (!seen.has(key)) {
      seen.add(key);
      keys.push(key);
    }
  };

  const mediaWithEp = (version.files ?? []).filter(
    (file) => file.is_media && file.episode_number != null
  );
  if (mediaWithEp.length > 0) {
    for (const file of mediaWithEp) {
      push(file.season_number ?? version.season_number, file.episode_number);
    }
  } else {
    push(version.season_number, version.episode_number);
  }
  return keys;
}

function keepForLibrary(rule: RetentionRule, library: IndexVersion["library"]): number {
  if (library === "movies" && rule.keep_movies > 0) return rule.keep_movies;
  if (library === "shows" && rule.keep_shows > 0) return rule.keep_shows;
  if (library === "anime" && rule.keep_anime > 0) return rule.keep_anime;
  return rule.keep;
}

export function primaryFileName(version: IndexVersion): string | null {
  const files = version.files ?? [];
  const media = files.find((file) => file.is_media);
  return media?.name ?? files[0]?.name ?? null;
}

/**
 * Predict which unpinned backups are already eligible for auto-delete or will
 * become eligible within `horizonDays` days under the current rule.
 *
 * Mirrors `HousekeepingMixin._select_by_rule` on the backend:
 *  - Versions per movie/episode are ranked newest-first; oldest extra copies
 *    above `keep` go first once older than `grace_hours`.
 *  - Age rules (`max_age_days`, `extras_days`, `unidentified_days`) apply
 *    after both the age limit and `grace_hours`.
 *  - Storage cap (`max_gb`) trims the oldest non-newest slot copies after
 *    `grace_hours`.
 *  - Pinned versions are never included.
 */
export function predictUpcomingDeletes(
  versions: IndexVersion[],
  rule: RetentionRule,
  horizonDays: number,
  nowMs: number = Date.now()
): UpcomingSummary {
  const graceMs = Math.max(0, rule.grace_hours) * HOUR_MS;
  const horizonMs = nowMs + Math.max(0, horizonDays) * DAY_MS;

  const timed = versions.map((version) => ({
    version,
    capturedAtMs: toMs(version.captured_at),
    keys: countKeys(version),
  }));

  // Newest first, matching `captures.recent()`.
  timed.sort((a, b) => {
    const diff = (b.capturedAtMs ?? 0) - (a.capturedAtMs ?? 0);
    if (diff !== 0) return diff;
    return b.version.capture_id.localeCompare(a.version.capture_id);
  });

  const rankBySlot = new Map<string, Map<string, number>>();
  for (const entry of timed) {
    if (entry.version.kind !== "slot") continue;
    for (const key of entry.keys) {
      let map = rankBySlot.get(key);
      if (!map) {
        map = new Map();
        rankBySlot.set(key, map);
      }
      map.set(entry.version.capture_id, map.size);
    }
  }

  const chosen = new Map<
    string,
    { version: IndexVersion; rule: RuleId; why: string; eligibleAtMs: number }
  >();

  const consider = (version: IndexVersion, ruleId: RuleId, why: string, eligibleAtMs: number) => {
    if (eligibleAtMs > horizonMs) return;
    const existing = chosen.get(version.capture_id);
    if (!existing || eligibleAtMs < existing.eligibleAtMs) {
      chosen.set(version.capture_id, { version, rule: ruleId, why, eligibleAtMs });
    }
  };

  for (const { version, capturedAtMs, keys } of timed) {
    if (version.pinned || capturedAtMs == null) continue;
    const graceEndMs = capturedAtMs + graceMs;

    // 1. Keep newest N copies per movie/episode (oldest copies go first).
    if (version.kind === "slot" && keys.length > 0) {
      const keep = keepForLibrary(rule, version.library);
      if (
        keep > 0 &&
        keys.every((key) => (rankBySlot.get(key)?.get(version.capture_id) ?? 0) >= keep)
      ) {
        consider(
          version,
          "keep",
          `Keep newest ${keep} (${keep} newer ${keep === 1 ? "copy" : "copies"} kept)`,
          graceEndMs
        );
      }
    }

    // 2. Age rules (grace period always applies as a floor).
    if (rule.max_age_days > 0) {
      consider(
        version,
        "max_age",
        `Older than ${rule.max_age_days} day${rule.max_age_days === 1 ? "" : "s"}`,
        Math.max(graceEndMs, capturedAtMs + rule.max_age_days * DAY_MS)
      );
    }
    if (rule.extras_days > 0 && version.kind === "extras") {
      consider(
        version,
        "extras_age",
        `Artwork & info older than ${rule.extras_days} day${rule.extras_days === 1 ? "" : "s"}`,
        Math.max(graceEndMs, capturedAtMs + rule.extras_days * DAY_MS)
      );
    }
    if (rule.unidentified_days > 0 && version.kind === "unsorted") {
      consider(
        version,
        "unidentified_age",
        `Unidentified file older than ${rule.unidentified_days} day${rule.unidentified_days === 1 ? "" : "s"}`,
        Math.max(graceEndMs, capturedAtMs + rule.unidentified_days * DAY_MS)
      );
    }
  }

  // 3. Storage cap: oldest non-newest slot versions go first once past grace.
  if (rule.max_gb > 0) {
    const limitBytes = rule.max_gb * 1024 ** 3;
    let remainingTotal = 0;
    for (const { version } of timed) {
      if (!chosen.has(version.capture_id)) {
        remainingTotal += version.total_size || 0;
      }
    }
    for (let i = timed.length - 1; i >= 0 && remainingTotal > limitBytes; i -= 1) {
      const { version, capturedAtMs, keys } = timed[i];
      if (
        version.pinned ||
        capturedAtMs == null ||
        chosen.has(version.capture_id) ||
        version.kind !== "slot" ||
        keys.length === 0
      ) {
        continue;
      }
      if (keys.some((key) => (rankBySlot.get(key)?.get(version.capture_id) ?? 0) === 0)) {
        continue;
      }
      const graceEndMs = capturedAtMs + graceMs;
      if (graceEndMs > horizonMs) continue;
      chosen.set(version.capture_id, {
        version,
        rule: "storage_cap",
        why: `Over ${rule.max_gb} GB cap (oldest extra copy)`,
        eligibleAtMs: graceEndMs,
      });
      remainingTotal -= version.total_size || 0;
    }
  }

  const items: UpcomingDelete[] = [...chosen.values()]
    .map((entry) => {
      const dueNow = entry.eligibleAtMs <= nowMs;
      return {
        version: entry.version,
        rule: entry.rule,
        why: entry.why,
        eligibleAtMs: entry.eligibleAtMs,
        dueNow,
        msUntil: Math.max(0, entry.eligibleAtMs - nowMs),
        fileName: primaryFileName(entry.version),
      };
    })
    .sort((a, b) => {
      if (a.dueNow !== b.dueNow) return a.dueNow ? -1 : 1;
      if (a.eligibleAtMs !== b.eligibleAtMs) return a.eligibleAtMs - b.eligibleAtMs;
      return a.version.captured_at.localeCompare(b.version.captured_at);
    });

  let dueNowCount = 0;
  let totalSize = 0;
  for (const item of items) {
    if (item.dueNow) dueNowCount += 1;
    totalSize += item.version.total_size || 0;
  }

  return {
    items,
    dueNowCount,
    soonCount: items.length - dueNowCount,
    totalSize,
  };
}

/** Human-friendly countdown label for an upcoming auto-delete row. */
export function formatTimeUntil(msUntil: number): string {
  if (msUntil <= 0) return "Due now";
  const hours = Math.ceil(msUntil / HOUR_MS);
  if (hours < 24) return `In ${hours}h`;
  const days = Math.ceil(msUntil / DAY_MS);
  return `In ${days} day${days === 1 ? "" : "s"}`;
}
