import { useStorage } from "@/hooks/useStorage";
import type { StorageDisk, StorageOverview } from "@/lib/storage-types";

/** Every disk the storage monitor reads, with the lines the alerts use. */
export function useDisks(): {
  disks: StorageDisk[];
  overview: StorageOverview | undefined;
  isLoading: boolean;
  warning: number;
  critical: number;
} {
  const storage = useStorage();
  return {
    disks: storage.data?.disks ?? [],
    overview: storage.data,
    isLoading: storage.isLoading,
    warning: storage.data?.warning_percent ?? 90,
    critical: storage.data?.critical_percent ?? 95,
  };
}

export type Severity = "ok" | "warn" | "crit";

/**
 * The bar's colour follows the same two lines the Discord alerts use, so the
 * screen and the messages never disagree (they used to: 78/92 here, 90/95 there).
 */
export function diskSeverity(pct: number | null, warning = 90, critical = 95): Severity {
  if (pct == null) return "ok";
  if (pct >= critical) return "crit";
  if (pct >= warning) return "warn";
  return "ok";
}

// Tailwind class maps — brand gradient for the calm case, warm only when filling.
export const sevBarFill: Record<Severity, string> = {
  ok: "bg-brand-gradient-x",
  warn: "bg-amber-400",
  crit: "bg-rose-400",
};

export const sevText: Record<Severity, string> = {
  ok: "text-brand-hover",
  warn: "text-amber-400",
  crit: "text-rose-400",
};

export const sevDot: Record<Severity, string> = {
  ok: "bg-brand-hover",
  warn: "bg-amber-400",
  crit: "bg-rose-400",
};

const GIB = 1024 ** 3;
const TIB = 1024 ** 4;

/** Binary units, the ones `df -h` and the remote server's quota count in. */
export function formatSize(bytes: number | null | undefined): string {
  if (bytes == null) return "—";
  const size = Math.abs(bytes);
  const sign = bytes < 0 ? "-" : "";
  const whole = (value: number) => Math.round(value).toLocaleString("en-US");
  if (size >= 10 * TIB) return `${sign}${(size / TIB).toFixed(1)} TiB`;
  if (size >= 10 * GIB) return `${sign}${whole(size / GIB)} GiB`;
  if (size >= GIB) return `${sign}${(size / GIB).toFixed(1)} GiB`;
  return `${sign}${whole(size / 1024 ** 2)} MiB`;
}

/** "3 min ago", "2 h ago", "4 d ago". */
export function formatAgo(seconds: number | null | undefined): string {
  if (seconds == null) return "";
  if (seconds < 90) return "just now";
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)} h ago`;
  return `${Math.round(seconds / 86400)} d ago`;
}

export function sourceText(disk: StorageDisk): string {
  if (disk.source === "disk_api") return "via disk API";
  if (disk.source === "ssh") return "via SSH";
  return "";
}

export function fullInText(days: number | null | undefined): string {
  if (days == null) return "";
  if (days < 1) return "full in less than a day";
  const whole = Math.round(days);
  return `full in about ${whole} day${whole === 1 ? "" : "s"}`;
}

export function dayText(iso: string | null | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleDateString(undefined, { day: "numeric", month: "short" });
}
