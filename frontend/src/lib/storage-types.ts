/** The storage monitor's answer: every disk's last stored reading. */

import type { RemoteBreakdown } from "@/lib/downloads-types";

export type DiskState = "live" | "stale" | "unreadable" | "pending";
export type DiskBand = "ok" | "warning" | "critical";
export type DiskSource = "local" | "disk_api" | "ssh";

export interface StoragePoint {
  at: string;
  percent: number;
}

export interface StorageDisk {
  key: string;
  label: string;
  kind: "local" | "remote";
  path: string;
  mount_point: string;
  device: string;
  band: DiskBand;
  /** Read and shown, never announced. */
  muted: boolean;
  /** live: read in the last 45 minutes. stale: the last good figure, older. */
  state: DiskState;
  /** Why the newest attempt failed, when it did. */
  error: string;
  percent: number | null;
  used_bytes: number | null;
  free_bytes: number | null;
  /** Used plus free: what can be used. */
  total_bytes: number | null;
  source: DiskSource | null;
  read_at: string | null;
  age_seconds: number | null;
  change_24h_bytes: number | null;
  /** At the last week's pace; null when not filling. */
  full_in_days: number | null;
  /** The last 7 days, one point per two hours. */
  history: StoragePoint[];
}

export interface StorageTraffic {
  used_percent: number;
  last_reset: string | null;
  next_reset: string | null;
  read_at: string | null;
  warning_percent: number;
  age_seconds: number | null;
}

export interface StorageOverview {
  success: boolean;
  checked_at: string | null;
  next_check_at: string | null;
  checking: boolean;
  alerts_enabled: boolean;
  warning_percent: number;
  critical_percent: number;
  /** The saved traffic line. Also on `traffic`, which is null until the disk API answers. */
  traffic_warning_percent: number;
  /** "09:00", "18:00": in the media server's time zone. */
  reminder_times: string[];
  time_zone: string;
  disks: StorageDisk[];
  traffic: StorageTraffic | null;
  /** Where the remote space is, from the last measurement. Null before the first. */
  remote_breakdown?: RemoteBreakdown | null;
  disk_api: {
    configured: boolean;
    down_since: string | null;
    /** When it last answered; null before the first reading. */
    answered_at: string | null;
    error: string;
    can_restart: boolean;
  };
}
