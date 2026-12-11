import type { ReviewState, SpaceLibrary, SpaceState } from "@/lib/remote-space-types";

export const STATE_LABEL: Record<ReviewState, string> = {
  clear: "Clear to delete",
  airing: "Still airing",
  notlocal: "Not on the media server",
  titles: "Titles waiting",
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
