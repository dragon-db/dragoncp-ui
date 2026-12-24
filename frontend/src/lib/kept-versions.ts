/**
 * Kept versions as Explore reads them: which episode a file is, and which
 * restore of a title can still be undone. Not a component, so the component
 * files next to it export components only.
 */

import { episodeKey, type BackupRun } from "@/lib/backup-types";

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

const CODE = /S(\d{1,3})E(\d{1,4})/i;

/** A file that is the video itself, by its ending. Subtitles and posters are not. */
export const VIDEO_FILE = /\.(?:mkv|mp4|m4v|avi|mov|wmv|ts|m2ts|webm|mpg|mpeg)$/i;

/** A second episode written right after the first: S01E01E02, S01E01-E02, S01E01-02. */
const NEXT_EPISODE = /^(?:[\s._-]*E(\d{1,4})|-(\d{1,2})(?![0-9a-z]))/i;

/**
 * The server's key for one file of a title, from its name. Null when it has
 * none. A double episode has two; the first one something is kept for is used.
 */
export function keptKeyForFile(
  name: string,
  mediaType: string,
  kept?: Record<string, unknown>
): string | null {
  if (mediaType === "movies") return "movie";
  const match = name.match(CODE);
  if (!match) return null;
  const first = episodeKey(Number(match[1]), Number(match[2]));
  let rest = name.slice((match.index ?? 0) + match[0].length);
  let key = first;
  while (key && kept && !kept[key]) {
    const next = rest.match(NEXT_EPISODE);
    if (!next) return first;
    key = episodeKey(Number(match[1]), Number(next[1] ?? next[2]));
    rest = rest.slice(next[0].length);
  }
  return key;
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
