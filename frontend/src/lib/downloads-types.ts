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

/**
 * Who says a torrent is private or public. "prowlarr" means qBittorrent did
 * not call it private and Prowlarr's list of trackers did: it is kept.
 */
export type PrivacyBy = "" | "qbittorrent" | "prowlarr" | "both";

/** Seeding and uploading now, seeding with nobody taking, or stopped. */
export type Seeding = "active" | "idle" | "stopped" | null;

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
  /** How many other downloads hold hard links to its files, in folders of their own. */
  linked_with: number;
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
  /** The tracker's host, never its address: that carries a passkey. */
  tracker: string;
  /** What Prowlarr calls that tracker; empty when it does not list it. */
  tracker_name: string;
  /** What Prowlarr says of it: "private", "semiprivate", "public" or "". */
  tracker_privacy: string;
  privacy_by: PrivacyBy;
  uploaded_bytes: number | null;
  /** Bytes a second, as of the last time the list was read. */
  up_speed: number;
  seeding: Seeding;
  seeding_seconds: number | null;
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
  /** Measured folders that could not be read whole: nothing is offered while there is one. */
  unread_folders: string[];
  rehearsal: boolean;
  max_items: number;
  running_job: string | null;
  built_at: string;
  /** How many tracker sites Prowlarr named, and when it was last asked. */
  tracker_names: { count: number; at: string | null };
}

/** Another torrent that seeds the same files. */
export interface DownloadSibling {
  key: string;
  name: string;
  client_name: string;
  tracker: string;
  tracker_name: string;
  private: boolean | null;
  privacy_by: PrivacyBy;
  state: DownloadState;
  why: string;
  can_pick: boolean;
  bytes: number;
  seeding: Seeding;
  up_speed: number;
  ratio: number | null;
  uploaded_bytes: number | null;
  seeding_seconds: number | null;
}

export interface TrackerHealth {
  state: "working" | "unregistered" | "down" | "waiting" | "none";
  words: string;
  count: number;
  working: number;
  failing: number;
  /** At most eight, the named and the failing first. */
  trackers: {
    host: string;
    name: string;
    /** What Prowlarr lists this tracker as, or "" when it does not list it. */
    listed?: "private" | "semiprivate" | "public" | "";
    state: "working" | "failing" | "updating" | "waiting" | "off";
    message: string;
  }[];
  /** DHT, PeX and LSD. On a private torrent all three are off. */
  special?: {
    name: string;
    state: "working" | "failing" | "updating" | "waiting" | "off";
    message: string;
  }[];
}

/** One download, with what is only asked for when a person opens it. */
export interface DownloadDetails extends DownloadItem {
  shared: DownloadSibling[];
  /** Downloads in a folder of their own that hold hard links to its files. */
  linked?: DownloadSibling[];
  /** Read from qBittorrent this moment. Null for usenet, folders, or no answer. */
  live: {
    client_state: string;
    seeding: Seeding;
    up_speed: number;
    uploaded_bytes: number | null;
    ratio: number | null;
    seeding_seconds: number | null;
    /** -1 when qBittorrent does not say. */
    seeds: number;
    peers: number;
    active_at: string | null;
  } | null;
  trackers: TrackerHealth | null;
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
  tracker?: string;
  tracker_name?: string;
  privacy_by?: PrivacyBy;
  ratio?: number | null;
  uploaded_bytes?: number | null;
  seeding_seconds?: number | null;
  seeding?: Seeding;
  up_speed?: number;
  /** How many other torrents seed the same files. */
  shared_with?: number;
  /** Those torrents. Its files only go once every one of them is removed too. */
  shared_keys?: string[];
  /** The other downloads with hard links to the same library files that could go too. The same rule. */
  linked_keys?: string[];
  /** How many downloads with hard links to its files are kept whatever is ticked. Their space is not in `bytes`. */
  linked_kept?: number;
  /**
   * A SABnzbd job found through Sonarr or Radarr's history (2.4.4). True when
   * nothing of it is on the disk and only its line in SABnzbd's history is
   * left; false when a folder of leftovers is.
   */
  only_history?: boolean;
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
  /** Every other torrent on the same files, and whether it is in this review. */
  shared?: (DownloadSibling & { in_review: boolean })[];
}

export interface DownloadsReview {
  kind: "downloads";
  items: DownloadReviewItem[];
  totals: {
    count: number;
    bytes: number;
    frees_bytes: number;
    /** What really stays on the disk after the cleanup, each shared file once. */
    stays_bytes: number;
  };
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
