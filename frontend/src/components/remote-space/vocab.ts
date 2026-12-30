import type { DownloadItem } from "@/lib/downloads-types";
import type { ReviewState, SpaceLibrary, SpaceState } from "@/lib/remote-space-types";
import type { StorageDisk } from "@/lib/storage-types";
// A relative path with its ending, so `npm test` can load this file under Node.
import { formatBytes, formatDuration, formatSpeed } from "../../lib/units.ts";

export const STATE_LABEL: Record<ReviewState, string> = {
  clear: "Clear to delete",
  airing: "Still airing",
  notlocal: "Not on the media server",
  titles: "Titles waiting",
  seeding: "A torrent seeds these files",
  busy: "Busy",
};

/** The order the list shows them in: what can go first. */
export const STATE_ORDER: Record<SpaceState, number> = {
  clear: 0,
  airing: 1,
  notlocal: 2,
  busy: 3,
};

export const LIBRARY_LABEL: Record<SpaceLibrary, string> = {
  movies: "Movies",
  tvshows: "TV",
  anime: "Anime",
};

/**
 * A row's poster is 44 px wide; Sonarr and Radarr hand out the full-size
 * image. Both image hosts serve a small one beside it.
 */
export function smallPoster(url: string): string {
  if (!url) return "";
  if (url.includes("image.tmdb.org/t/p/")) return url.replace(/\/t\/p\/[^/]+\//, "/t/p/w154/");
  if (url.includes("artworks.thetvdb.com") && !/_t\.\w+$/.test(url)) {
    return url.replace(/\.(jpe?g|png|webp)$/i, "_t.$1");
  }
  return url;
}

/** How full the remote disk would be with this much freed. Null without a reading. */
export function percentAfter(disk: StorageDisk | undefined, frees: number): number | null {
  if (!disk || disk.used_bytes == null || !disk.total_bytes) return null;
  return (100 * Math.max(0, disk.used_bytes - frees)) / disk.total_bytes;
}

/* ---- 2.4.4: what a torrent is doing, and who says it is private ---- */

type SeedingFacts = Pick<DownloadItem, "seeding" | "up_speed">;
type PrivacyFacts = Pick<DownloadItem, "private" | "privacy_by" | "tracker_name">;

/** "Seeding now · 1.2 MiB/s", "Seeding, nobody downloading", "Stopped". */
export function seedingWords(item: SeedingFacts): string {
  if (item.seeding === "active") return `Seeding now · ${formatSpeed(item.up_speed)}`;
  if (item.seeding === "idle") return "Seeding, nobody downloading";
  if (item.seeding === "stopped") return "Stopped, not seeding";
  // Not finished yet, and already handing on what it has.
  if (item.up_speed > 0) return `Uploading now · ${formatSpeed(item.up_speed)}`;
  return "";
}

/** Uploading to someone this moment: what a row marks in green. */
export function uploadingNow(item: Partial<SeedingFacts>): boolean {
  return item.seeding === "active" || (item.up_speed ?? 0) > 0;
}

/** One word for the row. */
export function privacyLabel(item: Pick<DownloadItem, "private">): string {
  if (item.private === true) return "Private";
  if (item.private === false) return "Public";
  return "Tracker type not known";
}

/** Who says so, in a sentence, for the pop-ups. */
export function privacyWords(item: PrivacyFacts): string {
  const name = item.tracker_name;
  if (item.privacy_by === "both") {
    return `Private. qBittorrent and Prowlarr both say so${name ? ` (${name})` : ""}.`;
  }
  if (item.privacy_by === "prowlarr") {
    return `Kept as private. Prowlarr lists ${name || "its tracker"} as private, and qBittorrent does not.`;
  }
  if (item.private === true) {
    return "Private. qBittorrent says so; Prowlarr does not list this tracker.";
  }
  if (item.private === false) {
    return name
      ? `Public. qBittorrent says so, and Prowlarr lists ${name} as public.`
      : "Public. qBittorrent says so; Prowlarr does not list this tracker.";
  }
  return "Not known yet, so it is treated as private.";
}

interface TorrentRow {
  tracker?: string;
  tracker_name?: string;
  ratio?: number | null;
  uploaded_bytes?: number | null;
  seeding_seconds?: number | null;
  seeding?: DownloadItem["seeding"];
  up_speed?: number;
}

/** What a torrent has done so far: "Alpha Tracker · ratio 1.25 · uploaded 37 GiB · seeded 12 d 4 h". */
export function torrentRecord(row: TorrentRow): string {
  const seeded = formatDuration(row.seeding_seconds);
  return [
    trackerLabel(row),
    // qBittorrent answers -1 when nothing was downloaded through it.
    row.ratio != null && row.ratio >= 0 ? `ratio ${row.ratio.toFixed(2)}` : "",
    row.uploaded_bytes != null ? `uploaded ${formatBytes(row.uploaded_bytes)}` : "",
    seeded ? `seeded ${seeded}` : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

/** The same, ending in what it is doing now: "… · Stopped, not seeding". */
export function torrentFacts(row: TorrentRow): string {
  return [
    torrentRecord(row),
    seedingWords({ seeding: row.seeding ?? null, up_speed: row.up_speed ?? 0 }),
  ]
    .filter(Boolean)
    .join(" · ");
}

/** The tracker as Prowlarr names it, or its site when Prowlarr does not list it. */
export function trackerLabel(item: { tracker?: string; tracker_name?: string }): string {
  return item.tracker_name || item.tracker || "";
}
