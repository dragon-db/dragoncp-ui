import { formatSize } from "@/components/dashboard/disk-utils";

/**
 * Speeds, durations and small sizes, in the binary units the download clients
 * and the remote server count in.
 */

/** "640 KiB/s", "12.4 MiB/s". */
export function formatSpeed(bytesPerSecond: number | null | undefined): string {
  const speed = bytesPerSecond ?? 0;
  if (speed <= 0) return "0 KiB/s";
  if (speed >= 1024 ** 3) return `${(speed / 1024 ** 3).toFixed(2)} GiB/s`;
  if (speed >= 1024 ** 2) return `${(speed / 1024 ** 2).toFixed(1)} MiB/s`;
  return `${Math.max(1, Math.round(speed / 1024))} KiB/s`;
}

/** "40 s", "5 min", "1 h 20 min", "2 d 3 h". */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || seconds < 0) return "";
  if (seconds < 60) return `${Math.max(1, Math.round(seconds))} s`;
  const totalMinutes = Math.round(seconds / 60);
  if (totalMinutes < 60) return `${totalMinutes} min`;
  const totalHours = Math.floor(totalMinutes / 60);
  if (totalHours < 24) {
    const minutes = totalMinutes % 60;
    return `${totalHours} h${minutes ? ` ${minutes} min` : ""}`;
  }
  const roundedHours = Math.round(seconds / 3600);
  const days = Math.floor(roundedHours / 24);
  const hours = roundedHours % 24;
  return `${days} d${hours ? ` ${hours} h` : ""}`;
}

/** A size too small for `formatSize`'s whole MiB: "640 KiB". */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null) return "—";
  if (bytes > 0 && bytes < 1024 ** 2) return `${Math.max(1, Math.round(bytes / 1024))} KiB`;
  return formatSize(bytes);
}
