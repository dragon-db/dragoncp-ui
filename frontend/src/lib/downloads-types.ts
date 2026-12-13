/** Leftover downloads: what the download clients hold on the remote server (2.4.1). */

import type { SpaceLibrary } from "@/lib/remote-space-types";

/**
 * What DragonCP makes of one download. Only `leftover` and `stuck` can be
 * picked; a private torrent never can.
 */
export type DownloadState =
  "leftover" | "stuck" | "library" | "private" | "unchecked" | "busy" | "unread";

export type DownloadKind = "torrent" | "usenet" | "folder";
export type DownloadClient = "qbittorrent" | "sabnzbd" | "";

/** One torrent, one usenet job, or one folder no client lists. */
export interface DownloadItem {
  /** `qbittorrent:<hash>`, `sabnzbd:<job id>` or `folder:<id>`. */
  key: string;
  kind: DownloadKind;
  client: DownloadClient;
  client_name: string;
  name: string;
  path: string;
  category: string;
  files: number;
  /** Its size on the remote server. */
  bytes: number;
  /** What removing it would free: files with no other name. */
  frees_bytes: number;
  /** Bytes the library also has a name for. */
  linked_bytes: number;
  /** How many other torrents seed the same files. */
  shared_with: number;
  used_by: { library: SpaceLibrary | ""; title: string; season: number | null }[];
  used_by_count: number;
  state: DownloadState;
  why: string;
  can_pick: boolean;
  /** Pickable and older than the one-tap line (90 days). */
  old: boolean;
  /** Null when its tracker type is not known yet. */
  private: boolean | null;
  client_state: string;
  progress: number | null;
  ratio: number | null;
  tracker: string;
  added_at: string | null;
  completed_at: string | null;
  age_days: number | null;
}

export interface ClientStatus {
  id: string;
  name: string;
  /** Set up and switched on in Integrations. */
  connected: boolean;
  /** It answered this read. */
  live: boolean;
  message: string;
  version: string;
}

/** A client that is down, paused or in error right now. */
export interface ClientHealth {
  client: string;
  name: string;
  kind: string;
  title: string;
  text: string;
  since: string | null;
}

export interface DownloadsOverview {
  items: DownloadItem[];
  counts: Record<DownloadState, number>;
  bytes: Record<DownloadState, number>;
  removable: { count: number; bytes: number };
  old: { count: number; bytes: number; days: number };
  clients: Record<string, ClientStatus>;
  health: ClientHealth[];
  measured_at: string | null;
  measure_age_seconds: number | null;
  measuring: boolean;
  measure_error: string;
  skipped_folders: { path: string; client: string; why: string }[];
  rehearsal: boolean;
  max_items: number;
  running_job: string | null;
  built_at: string;
}

/** A download that still holds files of a season or film in a Library review. */
export interface HolderRow {
  key: string;
  kind: DownloadKind;
  client_name: string;
  name: string;
  /** What the review offers: remove it with the season, or keep it. */
  action: "remove" | "keep";
  why: string;
  /** What removing it frees on top of the season itself. */
  bytes: number;
  held_bytes: number;
  private: boolean | null;
  /** Set once a run has started. */
  status?: "waiting" | "pending" | "removed" | "kept" | "failed" | "rehearsed";
  freed_bytes?: number;
}

/** One download as the review sees it: read again on the remote server. */
export interface DownloadReviewItem {
  key: string;
  kind: DownloadKind | "";
  title: string;
  label: string;
  /** The client's name, or "No download client". */
  what: string;
  client: string;
  path: string;
  files: number;
  bytes: number;
  frees_bytes: number;
  state: DownloadState;
  why: string;
  warnings: { kind: string; text: string }[];
  stop: string;
  gone: boolean;
  does: string;
  seen: string;
}

export interface DownloadsReview {
  kind: "downloads";
  items: DownloadReviewItem[];
  totals: { count: number; bytes: number; frees_bytes: number };
  rehearsal: boolean;
}

/** Where the remote space is, from the last measurement. */
export interface RemoteBreakdown {
  measured_at: string;
  age_seconds: number | null;
  used_bytes: number | null;
  measured_bytes: number;
  buckets: { key: string; label: string; bytes: number; hint: string }[];
  removable: { count: number; bytes: number };
  clients_connected: number;
  clients_live: boolean;
}

export const DOWNLOAD_RUN_STEPS = [
  "Checking it again",
  "Removing",
  "Confirming it is gone",
] as const;
