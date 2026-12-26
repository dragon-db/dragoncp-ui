import { createFileRoute } from "@tanstack/react-router";
import { BackupsPage } from "@/components/pages/backups";

const TABS = ["backups", "review", "runs", "storage", "history"] as const;
export type BackupsTab = (typeof TABS)[number];

function parseTab(raw: unknown): BackupsTab | undefined {
  if (raw === "library" || raw === "index") return "backups";
  return TABS.includes(raw as BackupsTab) ? (raw as BackupsTab) : undefined;
}

/**
 * `?tab=storage` opens the page on that tab, and `?run=<run id>` opens one
 * backup run in its pop-up, so Settings and anything that names a run can
 * point at the one page where the answer lives.
 */
export const Route = createFileRoute("/_authenticated/backups")({
  validateSearch: (search: Record<string, unknown>): { tab?: BackupsTab; run?: string } => ({
    tab: parseTab(search.tab),
    run: typeof search.run === "string" && search.run ? search.run : undefined,
  }),
  component: BackupsPage,
});
