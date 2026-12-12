import { createFileRoute } from "@tanstack/react-router";
import { RemoteSpacePage } from "@/components/pages/remote-space";

export const Route = createFileRoute("/_authenticated/remote-space/")({
  validateSearch: (search: Record<string, unknown>): { tab?: "downloads" } =>
    search.tab === "downloads" ? { tab: "downloads" } : {},
  component: RemoteSpacePage,
});
