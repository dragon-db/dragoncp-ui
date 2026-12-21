import type { DownloadState, PrivacyBy } from "@/lib/downloads-types";
import type { QbitFilesStay, QbitLock, QbitTorrent } from "@/lib/qbittorrent-types";
import type { Tone } from "@/components/integrations/library-vocab";

/** Number of other torrents cross-seeded with this one (same folder or hard-linked). */
export function crossCount(torrent: Pick<QbitTorrent, "same_count" | "links_count">): number {
  return torrent.same_count + torrent.links_count;
}

/** Crisp cross-seed label for badges. */
export function crossWords(torrent: Pick<QbitTorrent, "same_count" | "links_count">): string {
  const others = crossCount(torrent);
  if (!others) return "";
  return `Cross-seed +${others}`;
}

/**
 * Only hard links tie it to the others: each torrent has file names of its
 * own, so its files can be deleted without breaking the rest.
 */
export function linkedOnly(torrent: Pick<QbitTorrent, "same_count" | "links_count">): boolean {
  return torrent.same_count === 0 && torrent.links_count > 0;
}

/** Tooltip text for a cross-seed badge. */
export function crossHint(torrent: Pick<QbitTorrent, "same_count" | "links_count">): string {
  const others = crossCount(torrent);
  if (!others) return "";
  const torrents = others === 1 ? "torrent" : "torrents";
  if (linkedOnly(torrent)) {
    return `${others} other ${torrents} ${others === 1 ? "holds" : "hold"} hard links to the same data. Deleting this one with its files removes only its own copies, and frees little or no space.`;
  }
  return `Cross-seeded with ${others} other ${torrents}. Deleting one keeps the files on disk.`;
}

/** Why Delete is disabled, short enough for a menu item or callout. */
export const LOCK_WORDS: Record<Exclude<QbitLock, "">, string> = {
  private: "Private tracker — protected",
  unknown: "Tracker privacy unknown — protected",
  unjudged: "Pending check",
  busy: "Active in Sonarr / Radarr",
};

/** Why deleting a torrent will leave its files on disk. */
export const FILES_STAY_WORDS: Record<Exclude<QbitFilesStay, "">, string> = {
  shared: "Cross-seeded by another torrent — files will stay on disk.",
  missing: "Files are missing on disk — only the torrent entry will be removed.",
  library: "Files live inside the library folder — they will stay on disk.",
};

/** Clean, scannable torrent status labels mapped from qBittorrent's client_state. */
const CLIENT_STATE_LABELS: Record<string, string> = {
  uploading: "Seeding",
  forcedup: "Seeding",
  stalledup: "Seeding · idle",
  queuedup: "Queued",
  checkingup: "Checking",
  stoppedup: "Stopped",
  pausedup: "Stopped",
  downloading: "Downloading",
  forceddl: "Downloading",
  stalleddl: "Stalled",
  queueddl: "Queued",
  metadl: "Metadata",
  forcedmetadl: "Metadata",
  allocating: "Allocating",
  checkingdl: "Checking",
  checkingresumedata: "Checking",
  moving: "Moving",
  stoppeddl: "Paused",
  pauseddl: "Paused",
  missingfiles: "Files missing",
  error: "Error",
};

export function statusLabel(
  torrent: Pick<QbitTorrent, "status_words"> & { client_state?: string }
): string {
  const key = (torrent.client_state ?? "").trim().toLowerCase();
  return CLIENT_STATE_LABELS[key] || torrent.status_words;
}

/** Crisp one-line privacy verification summary for the detail drawer header. */
export function privacySummary(item: {
  private: boolean | null;
  privacy_by?: PrivacyBy;
  tracker_name?: string;
}): string {
  const tracker = item.tracker_name;
  if (item.privacy_by === "both") {
    return `Confirmed private by qBittorrent & Prowlarr${tracker ? ` (${tracker})` : ""}`;
  }
  if (item.privacy_by === "prowlarr") {
    return `Protected as private via Prowlarr${tracker ? ` (${tracker})` : ""}`;
  }
  if (item.private === true) {
    return "Private tracker (qBittorrent flag)";
  }
  if (item.private === false) {
    return tracker ? `Public tracker · Prowlarr (${tracker})` : "Public tracker";
  }
  return "Tracker privacy unknown — treated as private";
}

/** Cleanup verdict pill metadata for the Storage & cleanup section. */
export const VERDICT_META: Record<DownloadState, { label: string; tone: Tone }> = {
  leftover: { label: "Leftover", tone: "warn" },
  stuck: { label: "Stuck / missing", tone: "crit" },
  library: { label: "In library", tone: "ok" },
  private: { label: "Private · kept", tone: "warn" },
  busy: { label: "Active", tone: "brand" },
  unchecked: { label: "Unverified", tone: "warn" },
  unread: { label: "Not measured", tone: "muted" },
};

export function isStoppedState(torrent: Pick<QbitTorrent, "client_state">): boolean {
  return /^(stopped|paused)/i.test(torrent.client_state);
}
