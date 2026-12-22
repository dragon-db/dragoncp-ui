import { useMemo } from "react";
import { useActiveTransfers } from "@/hooks/useTransfers";
import { useSyncCatalogue, useSyncRuns } from "@/hooks/useSync";
import { mergeLiveActivity, type LiveActivitySummary } from "@/lib/live-transfer-activity";

/**
 * App-wide view of every transfer and sync currently in flight across all
 * nine pipeline stages (held, waiting, checking, queued, transferring, paused,
 * finishing).
 *
 * All three underlying hooks share stable TanStack Query keys, so mounting
 * this across AppSidebar, AppNavbar and MobileNav adds no duplicate requests.
 */
export function useLiveTransferActivity(): LiveActivitySummary {
  const activeQuery = useActiveTransfers();
  const liveRunsQuery = useSyncRuns({ state: "live", limit: 50 });
  const catalogueQuery = useSyncCatalogue();

  const transfers = activeQuery.data?.transfers;
  const runs = liveRunsQuery.data?.runs;
  const stageDefs = catalogueQuery.data?.stages;

  return useMemo(
    () => mergeLiveActivity(transfers ?? [], runs ?? [], stageDefs),
    [transfers, runs, stageDefs]
  );
}
