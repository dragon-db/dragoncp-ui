/** SABnzbd's own page in Integrations: its queue, history and problems (2.4.4). */

/** `off`: not connected in DragonCP. `down`: connected, but it did not answer. */
export type SabState = "ok" | "off" | "down";

export interface SabQueueJob {
  id: string;
  name: string;
  /** SABnzbd's own word: Downloading, Queued, Paused, Fetching… */
  status: string;
  phase: "downloading" | "paused" | "waiting";
  percent: number;
  total_bytes: number;
  left_bytes: number;
  time_left_seconds: number | null;
  category: string;
  priority: string;
  /** Files unpacked while still arriving, as SABnzbd writes it: "10/30". */
  unpacking: string;
}

export interface SabHistoryRow {
  id: string;
  /** The same key Leftover downloads lists it under. */
  key: string;
  name: string;
  status: string;
  phase: "done" | "failed" | "working";
  category: string;
  bytes: number;
  added_at: string | null;
  completed_at: string | null;
  took_seconds: number | null;
  fail_message: string;
  /** What SABnzbd is doing to it now, while it is still working on it. */
  doing: string;
  can_retry: boolean;
}

export interface SabLive {
  state: SabState;
  message: string;
  version?: string;
  /** SABnzbd's own word: Idle, Downloading, Paused. */
  status?: string;
  paused?: boolean;
  resumes_in_seconds?: number | null;
  speed_bytes?: number;
  total_bytes?: number;
  left_bytes?: number;
  time_left_seconds?: number | null;
  speed_limit_bytes?: number | null;
  /** Free space where SABnzbd keeps unfinished jobs. */
  free_bytes?: number | null;
  waiting?: number;
  warnings?: number;
  jobs?: SabQueueJob[];
  /** Finished arriving, still being checked, repaired or unpacked. */
  working?: SabHistoryRow[];
  at?: string;
}

export interface SabHistory {
  state: SabState;
  message: string;
  rows?: SabHistoryRow[];
  start?: number;
  limit?: number;
  total?: number;
  /** As SABnzbd writes them: "208.5 G". */
  sizes?: { day: string; week: string; month: string; total: string };
  rehearsal?: boolean;
}

export interface SabWarning {
  kind: "warning" | "error" | "info";
  text: string;
  at: string | null;
}

export interface SabOrphan {
  name: string;
  /** The key Leftover downloads lists this folder under, when it is known. */
  key: string;
}

export interface SabProblems {
  state: SabState;
  message: string;
  orphans?: SabOrphan[];
  orphans_error?: string;
  warnings?: SabWarning[];
  warnings_total?: number;
  warnings_error?: string;
  rehearsal?: boolean;
}

/** What a change answers with. `rehearsal` on a test instance: nothing was sent. */
export interface SabDone {
  message: string;
  rehearsal?: boolean;
  /** Deleting orphaned jobs only: the folders that went, and those that would not. */
  deleted?: string[];
  failed?: { name: string; why: string }[];
}
