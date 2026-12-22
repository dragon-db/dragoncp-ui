import { createFileRoute } from "@tanstack/react-router";
import { useExploreViewport } from "@/components/explore/use-explore-viewport";
import { ExploreLocal } from "@/components/explore/local-view";
import { ExplorePage } from "@/components/pages/explore";
import type { FileLibrary } from "@/lib/local-files-types";

/**
 * `series` and `season` open Explore on one folder. A Sonarr or Radarr title's
 * panel links here to fetch only what is missing, when syncing the whole season
 * folder would also remove the episodes kept only here.
 */
interface ExploreSearch {
  series?: string;
  season?: string;
  /**
   * `titles` opens on Needs titles. The titles-ready alert links here with
   * `view=local`, where every title is listed.
   */
  filter?: string;
  /**
   * `local` shows the library as it is on the media server's own disks, where
   * files can be cut, copied, pasted, renamed and deleted, and where the tools
   * that change a file live. Absent is the Remote view: what the remote server
   * has, compared with what is here.
   */
  view?: "local";
  /** The folder open in the Local view, inside the library. */
  path?: string;
  /**
   * A sync (its transfer) that replaced edited files in that folder, and the
   * edit they lost: Edit tracks opens on those files with that edit's choices
   * filled in. The "edited file replaced" alert links here.
   */
  replaced?: string;
  job?: string;
}

const LOCAL_LIBRARIES: readonly string[] = ["movies", "tvshows", "anime"];

/**
 * What Explore calls a film's own list of files — a folder with no seasons
 * (`display_name` in `services/explore/compare.py`). A link that names a film
 * opens straight on it, as clicking the film in the tree does.
 */
const MOVIE_FILES = "Files";

function text(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value : undefined;
}

export const Route = createFileRoute("/_authenticated/media/$type")({
  validateSearch: (search: Record<string, unknown>): ExploreSearch => ({
    series: text(search.series),
    season: text(search.season),
    filter: text(search.filter),
    view: search.view === "local" ? "local" : undefined,
    path: search.view === "local" ? text(search.path) : undefined,
    replaced: search.view === "local" ? text(search.replaced) : undefined,
    job: search.view === "local" ? text(search.job) : undefined,
  }),
  component: ExploreComponent,
});

function ExploreComponent() {
  useExploreViewport();
  const { type } = Route.useParams();
  const { series, season, filter, view, path, replaced, job } = Route.useSearch();
  if (view === "local" && LOCAL_LIBRARIES.includes(type)) {
    // Keyed on the library only: opening a folder keeps the tree as it was.
    return (
      <ExploreLocal
        key={`local|${type}`}
        library={type as FileLibrary}
        path={path ?? ""}
        initialFilter={filter}
        reapply={replaced ? { transfer: replaced, job: job ?? "" } : undefined}
      />
    );
  }
  const initialSeason = season ?? (type === "movies" && series ? MOVIE_FILES : undefined);
  // Keying on the library throws away the open series, season, expanded rows
  // and ticked files when you switch. A TV series has no meaning inside Anime,
  // and carrying it over left the file list empty with no way back. A link to
  // another folder starts afresh the same way.
  return (
    <ExplorePage
      key={`${type}|${series ?? ""}|${initialSeason ?? ""}|${filter ?? ""}`}
      mediaType={type}
      initialSeries={series}
      initialSeason={series ? initialSeason : undefined}
      initialFilter={filter}
    />
  );
}
