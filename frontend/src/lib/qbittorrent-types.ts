/** qBittorrent's own page in Integrations: its torrents and what can be done to one (2.4.4). */

import type { DownloadState, PrivacyBy, Seeding, TrackerHealth } from "@/lib/downloads-types";

/** `off`: not connected in DragonCP. `down`: connected, but it did not answer. */
export type QbitState = "ok" | "off" | "down";

/** qBittorrent's many states, in the few groups the page filters by. */
export type QbitStatus = "problem" | "seeding" | "downloading" | "checking" | "stopped" | "other";

/** Why a torrent cannot be deleted from here. "" when it can. */
export type QbitLock = "" | "private" | "unknown" | "unjudged" | "busy";

/** Why a delete would leave its files where they are. "" when it would not. */
export type QbitFilesStay = "" | "shared" | "missing" | "library";

export interface QbitTorrent {
  hash: string;
  name: string;
  category: string;
  /** `null`: not known, so it is treated as private. */
  private: boolean | null;
  /** Who says it is private: qBittorrent, Prowlarr's tracker list, or both. */
  privacy_by: PrivacyBy;
  /** The tracker's site. Never its address: that carries a passkey. */
  tracker: string;
  /** The tracker as Prowlarr names it, or "". */
  tracker_name: string;
  /** qBittorrent's own word, for the curious: `stalledUP`, `stoppedUP`… */
  client_state: string;
  status: QbitStatus;
  status_words: string;
  forced: boolean;
  /** 0 to 1. */
  progress: number;
  size_bytes: number;
  left_bytes: number;
  down_speed: number;
  up_speed: number;
  eta_seconds: number | null;
  ratio: number | null;
  uploaded_bytes: number | null;
  seeding: Seeding;
  seeding_seconds: number | null;
  /** -1 when qBittorrent does not say. */
  seeds: number;
  peers: number;
  added_at: string | null;
  active_at: string | null;
  /** How many other torrents are in the same folder: cross-seeds. */
  same_count: number;
  /** How many others hold hard links to its files in a folder of their own. */
  links_count: number;
  /** What Leftover downloads makes of it. "" when it has not looked yet. */
  verdict: DownloadState | "";
  used_by_library: boolean;
  lock: QbitLock;
  files_stay: QbitFilesStay;
}

export interface QbitTorrents {
  success: boolean;
  state: QbitState;
  message: string;
  torrents?: QbitTorrent[];
  totals?: {
    count: number;
    private: number;
    public: number;
    unknown: number;
    /** Torrents that share their files with another torrent. */
    cross: number;
    bytes: number;
    down_speed: number;
    up_speed: number;
    uploading: number;
  };
  categories?: { name: string; count: number }[];
  /** Tracker sites Prowlarr names. 0 when it is not connected. */
  tracker_names?: number;
  judged_at?: string | null;
  measured_at?: string | null;
  rehearsal?: boolean;
}

/** Another torrent on the same files. */
export interface QbitSibling {
  hash: string;
  name: string;
  category: string;
  private: boolean | null;
  privacy_by: PrivacyBy;
  tracker: string;
  tracker_name: string;
  status: QbitStatus;
  status_words: string;
  ratio: number | null;
  uploaded_bytes: number | null;
  up_speed: number;
  size_bytes: number;
  /** In the same folder, or holding hard links in a folder of its own. */
  how: "same" | "links";
}

export interface QbitTorrentDetails extends QbitTorrent {
  success: boolean;
  key: string;
  tags: string[];
  completed_at: string | null;
  trackers_count: number;
  verdict_why: string;
  /** In words, why it cannot be deleted from here. */
  delete_refused: string;
  files_stay_why: string;
  siblings: QbitSibling[];
  save_path: string;
  /** `null` when qBittorrent did not list its trackers this time. */
  trackers: TrackerHealth | null;
  rehearsal: boolean;
}

export type QbitAction = "stop" | "start" | "force-start" | "reannounce";

export interface QbitDone {
  success: boolean;
  message: string;
  /** A test instance: everything was checked and nothing was sent. */
  rehearsal?: boolean;
  files_gone?: boolean;
}
