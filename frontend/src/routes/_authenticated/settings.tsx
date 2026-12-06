import { createFileRoute, redirect } from "@tanstack/react-router";
import { SETTINGS_TABS, SettingsPage, type SettingsTab } from "@/components/pages/settings";

/**
 * `tab` opens Settings on one tab, so other pages can link straight to it.
 * `tab=index` was Media index, which moved to its own page on 2026-11-29; an
 * old link or bookmark lands there instead.
 */
export const Route = createFileRoute("/_authenticated/settings")({
  validateSearch: (search: Record<string, unknown>): { tab?: SettingsTab | "index" } => ({
    tab:
      search.tab === "index" || SETTINGS_TABS.includes(search.tab as SettingsTab)
        ? (search.tab as SettingsTab | "index")
        : undefined,
  }),
  beforeLoad: ({ search }) => {
    if (search.tab === "index") throw redirect({ to: "/media-index", replace: true });
  },
  component: SettingsComponent,
});

function SettingsComponent() {
  const { tab } = Route.useSearch();
  return <SettingsPage tab={tab && tab !== "index" ? tab : "remote"} />;
}
