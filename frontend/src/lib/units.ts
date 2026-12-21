/**
 * Sizes, speeds and durations, in the binary units the download clients and
 * the remote server count in.
 *
 * This file imports nothing, so `npm test` can run it under Node directly.
 */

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

/** A size too small for `formatSize`'s whole MiB: "640 KiB". */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null) return "—";
  if (bytes > 0 && bytes < 1024 ** 2) return `${Math.max(1, Math.round(bytes / 1024))} KiB`;
  return formatSize(bytes);
}

/** "640 KiB/s", "12.4 MiB/s". */
export function formatSpeed(bytesPerSecond: number | null | undefined): string {
  const speed = bytesPerSecond ?? 0;
  if (speed <= 0) return "0 KiB/s";
  if (speed >= 1024 ** 3) return `${(speed / 1024 ** 3).toFixed(2)} GiB/s`;
  if (speed >= 1024 ** 2) return `${(speed / 1024 ** 2).toFixed(1)} MiB/s`;
  return `${Math.max(1, Math.round(speed / 1024))} KiB/s`;
}

/**
 * "40 s", "5 min", "1 h 20 min", "2 d 3 h". Empty for no time at all: a
 * torrent that never seeded has no "seeded for" to show.
 */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds <= 0) return "";
  // Rounded first, so 59.6 s is a minute and never "60 s".
  const whole = Math.round(seconds);
  if (whole < 60) return `${Math.max(1, whole)} s`;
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
