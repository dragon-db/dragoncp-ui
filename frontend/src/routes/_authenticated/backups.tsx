import { createFileRoute } from "@tanstack/react-router";
import { BackupsPage } from "@/components/pages/backups";

const TABS = ["backups", "review", "runs", "storage", "history"] as const;
export type BackupsTab = (typeof TABS)[number];

function parseTab(raw: unknown): BackupsTab | undefined {
  if (raw === "library" || raw === "index") return "backups";
  return TABS.includes(raw as BackupsTab) ? (raw as BackupsTab) : undefined;
}

/** What the Backups list is narrowed to: one title, one of its seasons, one episode. */
export interface BackupsScope {
  /** `movies`, `shows` or `anime`. */
  library?: string;
  /** The title's folder in the library. */
  title?: string;
  season?: number;
  /** `S01E02`, `movie` or `extras`, as the server keys it. */
  episode?: string;
}

export type BackupsSearch = { tab?: BackupsTab; run?: string } & BackupsScope;

const LIBRARIES = ["movies", "shows", "anime"];
const EPISODE = /^(?:S\d{1,3}E\d{1,4}|movie|extras)$/;

function text(raw: unknown): string | undefined {
  return typeof raw === "string" && raw ? raw : undefined;
}

function parseSeason(raw: unknown): number | undefined {
  const season = typeof raw === "number" ? raw : typeof raw === "string" ? Number(raw) : NaN;
  return Number.isInteger(season) && season >= 0 ? season : undefined;
}

/**
 * `?tab=storage` opens the page on that tab, and `?run=<run id>` opens one
 * backup run in its pop-up, so Settings and anything that names a run can
 * point at the one page where the answer lives. `?library=&title=&season=
 * &episode=` opens the list on one title, season or episode: Explore links
 * here with them, so "pin or delete" lands on the versions it was showing.
 */
export const Route = createFileRoute("/_authenticated/backups")({
  validateSearch: (search: Record<string, unknown>): BackupsSearch => ({
    tab: parseTab(search.tab),
    run: text(search.run),
    library: LIBRARIES.includes(search.library as string) ? (search.library as string) : undefined,
    title: text(search.title),
    season: parseSeason(search.season),
    episode: EPISODE.test(String(search.episode ?? "")) ? String(search.episode) : undefined,
  }),
  component: BackupsPage,
});
