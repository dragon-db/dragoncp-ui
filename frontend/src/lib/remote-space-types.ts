/** Remote space: what is on the remote server, and the delete run from it. */

import type { HolderRow } from "@/lib/downloads-types";

export type SpaceState = "clear" | "airing" | "notlocal" | "busy";
/**
 * The review and the run also ask Sonarr whether episodes still named TBA
 * have their real titles now, and qBittorrent whether a torrent seeds from
 * these very files. The list cannot: those are questions per title.
 */
export type ReviewState = SpaceState | "titles" | "seeding";
export type SpaceLibrary = "movies" | "tvshows" | "anime";

export interface SpaceWarning {
  kind: "airing" | "notlocal" | "titles" | "seeding";
  text: string;
}

/** Episodes of one season still named TBA, as the review found them. */
export interface SpaceTitles {
  /** Files on the media server still named TBA. */
  named: number;
  /** How many Sonarr has a real title for now. */
  ready: number;
  /** How many Sonarr has no title for yet. */
  waiting: number;
  /** Old name to new, for the ready ones (the first 30). */
  renames: { old_name: string; new_name: string }[];
  /** True when the admin should look before deleting. */
  hold: boolean;
  text: string;
}

/** One season, or one film. */
export interface SpaceItem {
  /** `sonarr:<tvdb id>:<season>` or `radarr:<tmdb id>`. */
  key: string;
  source: "sonarr" | "radarr";
  service: string;
  library: SpaceLibrary;
  title: string;
  year: number | null;
  /** "Season 2", "Specials" or "Film". */
  what: string;
  season_number: number | null;
  files: number;
  bytes: number;
  /** Bytes a download still holds. Null until the remote server has been read. */
  seeding_bytes: number | null;
  frees_bytes: number;
  state: SpaceState;
  why: string;
  warnings: SpaceWarning[];
  /** Episodes of it on the media server still named TBA. */
  tba: number;
  poster: string;
  /** This title in Sonarr or Radarr's own pages; empty when a browser cannot reach it. */
  service_url: string;
  monitored: boolean;
}

export interface SpaceStop {
  service: string;
  kind: "recycle_bin" | "unknown";
  title: string;
  text: string;
}

export interface SpaceOverview {
  items: SpaceItem[];
  counts: Record<SpaceState, number>;
  clear: { count: number; bytes: number; frees_bytes: number; seeding_bytes: number };
  services: Record<string, { name: string; live: boolean; message: string }>;
  stops: SpaceStop[];
  seeding_read_at: string | null;
  seeding_age_seconds: number | null;
  /** Test mode: a run checks everything and changes nothing. */
  rehearsal: boolean;
  /** The most one run takes. */
  max_items: number;
  built_at: string;
  running_job: string | null;
}

/** One item as the review or a run sees it: read again, file by file. */
export interface ReviewItem {
  key: string;
  title: string;
  what: string;
  label: string;
  season_number: number | null;
  files: number;
  bytes: number;
  seeding_bytes: number | null;
  frees_bytes: number;
  state: ReviewState;
  why: string;
  warnings: SpaceWarning[];
  /** Null when no episode of it is named TBA, which is nearly always. */
  titles?: SpaceTitles | null;
  /** Why this one cannot be deleted right now; empty when it can. */
  stop: string;
  gone: boolean;
  does: string;
  /** What this review showed of it (warnings and files); sent back with the delete. */
  seen: string;
  /** The downloads that still hold its files (2.4.1). Empty when none, or unread. */
  downloads?: HolderRow[];
}

export interface SpaceReview {
  items: ReviewItem[];
  /**
   * Whether the downloads holding these files could be read, and what
   * removing the offered ones would free on top (each download once).
   */
  downloads?: { known: boolean; why: string; count: number; bytes: number };
  totals: {
    count: number;
    bytes: number;
    frees_bytes: number;
    seeding_bytes: number;
    seeding_known: boolean;
  };
  seeding_unread: string;
  needs_title: number;
  rehearsal: boolean;
}

export type JobItemStatus = "waiting" | "running" | "deleted" | "rehearsed" | "skipped" | "failed";

export interface JobItem extends ReviewItem {
  status: JobItemStatus;
  /** Index into the steps while running. */
  step: number | null;
  message: string;
  freed_bytes?: number;
  /** False when it was deleted with the remote server unread, so its size is unknown. */
  freed_known?: boolean;
}

export interface SpaceJob {
  job_id: string;
  /** Seasons and films, or leftover downloads. Absent on runs from 2.4.0. */
  kind?: "library" | "downloads";
  status: "running" | "done" | "interrupted";
  rehearsal: boolean;
  actor_name: string | null;
  created_at: string;
  finished_at: string | null;
  freed_bytes: number;
  message: string;
  remote_percent?: number | null;
  items: JobItem[];
}

export const RUN_STEPS = [
  "Checking both disks again",
  "Unmonitoring",
  "Deleting",
  "Confirming it is gone",
  "Removing its downloads",
] as const;
