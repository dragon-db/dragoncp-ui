/**
 * Words and small helpers shared by the Media index page (titles and files).
 *
 * Kept out of the component files so fast refresh keeps working: a module that
 * exports both components and plain functions loses it.
 */
import type { FileEventKind, FileLibrary } from "@/lib/media-file-types";
import type { MediaTitle, TitleState } from "@/lib/media-title-types";

export const LIBRARY_ORDER: FileLibrary[] = ["movies", "tvshows", "anime"];

export const LIBRARY_LABEL: Record<FileLibrary, string> = {
  movies: "Movies",
  tvshows: "TV",
  anime: "Anime",
};

export function libraryLabel(library: string | null | undefined): string {
  return library && library in LIBRARY_LABEL ? LIBRARY_LABEL[library as FileLibrary] : "No library";
}

/**
 * TMDB's address for a poster path, at one of its fixed widths: 92 px for a
 * list row (40 px shown, sharp on a 2x screen), 154 px for a card or the pick
 * window, 342 px for a poster wall, 500 px for a title's pop-up. Null for no
 * path, so the poster tile shows its library's glyph instead.
 */
export function tmdbPoster(
  path: string | null | undefined,
  width: "w92" | "w154" | "w342" | "w500"
): string | null {
  return path && path.startsWith("/") ? `https://image.tmdb.org/t/p/${width}${path}` : null;
}

/** The title's page on TMDB, opened in a new tab. Null without an id. */
export function tmdbUrl(kind: "movie" | "tv" | null | undefined, id: number | null | undefined) {
  if (!id || id < 1) return null;
  return `https://www.themoviedb.org/${kind === "movie" ? "movie" : "tv"}/${encodeURIComponent(id)}`;
}

/**
 * "7.19 TB" as a number and a unit, so the unit can sit smaller. Two decimals
 * under 10, so the per-library tiles add up to the total.
 */
export function sizeParts(bytes: number | null | undefined): [string, string] {
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let value = Number(bytes || 0);
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const text =
    value >= 100 || unit === 0
      ? String(Math.round(value))
      : value >= 10
        ? value.toFixed(1)
        : value.toFixed(2);
  return [text, units[unit]];
}

/** "Example Show", "Example Show and Example Film", "A, B and C". */
export function andList(items: string[]): string {
  if (items.length < 2) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

/** "S01E02" from a file name or path, upper case; "" when there is none. */
export function episodeOf(path: string): string {
  return (path.match(/S\d{2}E\d{2,3}/i) ?? [""])[0].toUpperCase();
}

/** A title's name as people know it: TMDB's, then the service's, then the folder. */
export function titleName(title: MediaTitle): string {
  return title.tmdb?.name ?? title.title ?? title.folder ?? `Title ${title.id}`;
}

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString()} ${n === 1 ? one : many}`;
}

/** The same rules the backend counts by (models/media_title.py). */
export function titleStateOf(title: MediaTitle & { split_with?: unknown[] }): TitleState {
  if (title.tmdb) return "matched";
  if (title.split_with?.length) return "split";
  if (title.tmdb_none) return "none";
  return title.searched_at ? "pick" : "waiting";
}

export const TITLE_STATE_LABEL: Record<TitleState, string> = {
  matched: "Matched",
  split: "In two folders",
  pick: "Need a pick",
  waiting: "Not looked up",
  none: "Not on TMDB",
};

/** The flag a title carries in the list while it needs something. */
export const TITLE_FLAG: Partial<Record<TitleState, string>> = {
  pick: "Needs a pick",
  split: "In two folders",
  waiting: "Not looked up",
};

/** Who gave a title its TMDB id, as a short phrase. */
export function matchedByText(tmdb: NonNullable<MediaTitle["tmdb"]>): string {
  switch (tmdb.matched_by) {
    case "radarr":
      return "from Radarr";
    case "sonarr":
      return "from Sonarr";
    case "auto":
      return "matched by name and year";
    case "admin":
      return tmdb.picked_by ? `picked by ${tmdb.picked_by}` : "picked by hand";
  }
}

export function sourceLabel(source: MediaTitle["source"]): string {
  return source === "sonarr"
    ? "Sonarr"
    : source === "radarr"
      ? "Radarr"
      : "Only on the media server";
}

export const EVENT_LABEL: Record<FileEventKind, string> = {
  indexed: "Found here",
  arrived: "Arrived",
  replaced: "Replaced",
  upgraded: "Upgraded",
  edited: "Tracks edited",
  undone: "Edit undone",
  renamed: "Renamed",
  removed: "Removed",
  remote_removed: "Deleted from the remote server",
  restored: "Restored",
  fixed: "Corrected",
};

/** "Example Show - S01E01 - Pilot.mkv" from a path inside a library. */
export function fileName(relPath: string): string {
  const at = relPath.lastIndexOf("/");
  return at === -1 ? relPath : relPath.slice(at + 1);
}

/** "Example Show (2020)/Season 01" from a path inside a library. */
export function folderOf(relPath: string): string {
  const at = relPath.lastIndexOf("/");
  return at === -1 ? "" : relPath.slice(0, at);
}

/** "today at 09:12", or "Dec 5 at 09:12". Empty for no time. */
export function whenText(iso: string | null | undefined): string {
  if (!iso) return "";
  const moment = new Date(iso);
  if (Number.isNaN(moment.getTime())) return "";
  const time = moment.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (moment.toDateString() === new Date().toDateString()) return `today at ${time}`;
  return `${moment.toLocaleDateString([], { month: "short", day: "numeric" })} at ${time}`;
}

export const TITLE_SORTS: {
  value: "name" | "size" | "files" | "year";
  label: string;
  by: string;
}[] = [
  { value: "name", label: "Name", by: "by name" },
  { value: "size", label: "Size", by: "biggest first" },
  { value: "files", label: "Files", by: "most files first" },
  { value: "year", label: "Year", by: "newest first" },
];
