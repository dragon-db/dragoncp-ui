import { createFileRoute } from "@tanstack/react-router";
import { BackupsPage } from "@/components/pages/backups";

const TABS = ["library", "index", "review", "runs", "storage", "history"] as const;
type BackupsTab = (typeof TABS)[number];

/**
 * `?tab=storage` opens the page on that tab, and `?run=<run id>` opens one
 * backup run in its pop-up, so Settings and anything that names a run can
 * point at the one page where the answer lives.
 */
export const Route = createFileRoute("/_authenticated/backups")({
  validateSearch: (search: Record<string, unknown>): { tab?: BackupsTab; run?: string } => ({
    tab: TABS.includes(search.tab as BackupsTab) ? (search.tab as BackupsTab) : undefined,
    run: typeof search.run === "string" && search.run ? search.run : undefined,
  }),
  component: BackupsPage,
});
