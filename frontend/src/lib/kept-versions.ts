/**
 * Kept versions as Explore reads them: which episode a file is, and which
 * restore of a title can still be undone. Not a component, so the component
 * files next to it export components only.
 */

import type { BackupRun } from "./backup-types.ts";

/** What a kept-versions pop-up is open on. */
export interface KeptScope {
  /** `movies`, `tvshows` or `anime`, as Explore names its libraries. */
  mediaType: string;
  /** The title's folder in the library. */
  folder: string;
  /** `S01E02`, `movie`, `extras`, or null for everything kept for the title. */
  key: string | null;
  /** What the pop-up says it is showing. */
  label: string;
}

/** A file that is the video itself, by its ending. Subtitles and posters are not. */
export const VIDEO_FILE = /\.(?:mkv|mp4|m4v|avi|mov|wmv|ts|m2ts|webm|mpg|mpeg)$/i;

/**
 * The server's key for one file of a title. Null when it has none.
 *
 * `episodes` is the server's reading of the file's name, which the Local list
 * sends with every video (`["S01E01", "S01E02", "S01E03"]` for a range). The
 * screen never reads a name itself: one reader, on the server, decides which
 * episodes a file holds. A file with several has several keys; the first one
 * something is kept for is used, whichever part of the file that is.
 */
export function keptKeyForFile(
  mediaType: string,
  kept: Record<string, unknown> | undefined,
  episodes: string[] | undefined
): string | null {
  if (mediaType === "movies") return "movie";
  if (!episodes || episodes.length === 0) return null;
  return episodes.find((key) => kept?.[key]) ?? episodes[0];
}

/** Explore's name for a library, as Backups names it. */
const BACKUPS_LIBRARY: Record<string, string> = {
  movies: "movies",
  tvshows: "shows",
  anime: "anime",
};

/**
 * Where "Pin or delete on the Backups page" goes: the Backups list narrowed
 * to what the pop-up is showing, the title and, when it is on one episode,
 * that episode and its season. `library` is the server's own answer when it
 * has arrived.
 */
export function backupsLink(
  scope: KeptScope,
  library?: string
): { tab: "backups"; library?: string; title: string; season?: number; episode?: string } {
  // The key is the server's (`S01E02`), so its season is read from it, not from a file name.
  const season = scope.key ? /^S(\d+)E\d+$/.exec(scope.key) : null;
  return {
    tab: "backups",
    library: library ?? BACKUPS_LIBRARY[scope.mediaType],
    title: scope.folder,
    season: season ? Number(season[1]) : undefined,
    episode: scope.key ?? undefined,
  };
}

/**
 * The newest restore of this title (or of one episode of it) that really ran.
 *
 * `runs` is newest first. A rehearsal or a refused restore changed nothing, so
 * it is stepped over; the first real one is "the last restore", whether or not
 * it can still be undone.
 */
export function lastRestore(runs: BackupRun[] | undefined, key: string | null): BackupRun | null {
  for (const run of runs ?? []) {
    if (run.kind !== "restore" || run.rehearsal === 1) continue;
    if (!["completed", "partial"].includes(run.state)) continue;
    if (key === null) return run;
    if (run.restored?.some((version) => version.wheres.includes(key))) return run;
  }
  return null;
}
