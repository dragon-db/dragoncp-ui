import { useMemo, useState } from "react";
import { useNavigate, useSearch } from "@tanstack/react-router";
import { toast } from "sonner";
import {
  IconAlertTriangle,
  IconArchive,
  IconChartBar,
  IconChecklist,
  IconFlask,
  IconHistory,
  IconListDetails,
  IconTrash,
} from "@tabler/icons-react";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent } from "@/components/ui/tabs";
import { PageHeader } from "@/components/layout/page-header";
import { PageTabsList } from "@/components/layout/page-tabs";
import { StatTiles } from "@/components/layout/stat-tiles";
import { useTestMode } from "@/hooks/useConfig";
import { cn } from "@/lib/utils";
import { formatBytes } from "@/lib/explore-format";
import {
  useSameSlotVersions,
  useBackupReview,
  useBackupRunEvents,
  useBackupsOverview,
  useDeleteBackups,
  useDeletePreview,
  usePinCapture,
  useRebuildIndex,
  useUnseenRetention,
  markRetentionSeen,
  type DeleteSelection,
} from "@/hooks/useBackups";
import type { BackupLibrary, DeletePreview, IndexVersion } from "@/lib/backup-types";
import type { BackupsScope, BackupsTab } from "@/routes/_authenticated/backups";
import { BackupHistory } from "@/components/backups/history";
import { IndexView, type FocusTitleRequest } from "@/components/backups/index-view";
import { ReviewView } from "@/components/backups/review-view";
import { VersionFactsPop, type PinTarget } from "@/components/backups/version-facts";
import { RestorePop } from "@/components/backups/restore-dialog";
import { RunPop } from "@/components/backups/run-pop";
import { RunsView } from "@/components/backups/runs-view";
import { StorageBreakdownCard } from "@/components/backups/storage-breakdown";
import { AutoDeleteCard, AutoDeletePop } from "@/components/backups/auto-delete";
import { UpcomingDeletes } from "@/components/backups/upcoming-deletes";
import { DeleteDialog } from "@/components/backups/delete-dialog";
import {
  DiskBar,
  HousekeepingActions,
  HousekeepingNotices,
} from "@/components/backups/housekeeping";

/**
 * Backups.
 *
 * Five tabs: Backups (unified index-based browser with search, filters, sort,
 * bulk actions, and in-place file compare), Review (items needing a look &
 * disk leftovers), Runs (engine audit log), Storage (auto-delete rule &
 * breakdown), History (activity trail including deleted versions).
 */

export function BackupsPage() {
  const asked = useSearch({ from: "/_authenticated/backups" });
  const navigate = useNavigate({ from: "/backups" });
  const scope = useMemo<BackupsScope>(
    () => ({
      library: asked.library,
      title: asked.title,
      season: asked.season,
      episode: asked.episode,
    }),
    [asked.library, asked.title, asked.season, asked.episode]
  );
  // The scope lives in the address bar, so a link can carry it and a reload keeps it.
  const setScope = (next: BackupsScope) =>
    void navigate({
      search: (current) => ({
        ...current,
        library: next.title ? next.library : undefined,
        title: next.title,
        season: next.season,
        episode: next.episode,
      }),
      replace: true,
    });
  const [tab, setTab] = useState<BackupsTab>(asked.tab ?? (asked.run ? "runs" : "backups"));
  const [focusTitle, setFocusTitle] = useState<FocusTitleRequest | null>(null);
  const [showAutoDelete, setShowAutoDelete] = useState(false);
  const [restoreIds, setRestoreIds] = useState<string[] | null>(null);
  const [runId, setRunId] = useState<string | null>(asked.run ?? null);
  const [facts, setFacts] = useState<IndexVersion | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const [pendingDelete, setPendingDelete] = useState<DeleteSelection | null>(null);
  const [deleteScope, setDeleteScope] = useState("");
  const [deletePreview, setDeletePreview] = useState<DeletePreview | null>(null);

  const testMode = useTestMode();

  const overview = useBackupsOverview();
  const review = useBackupReview(Boolean(overview.data?.configured));
  // The other versions of the movie or episode whose details are open. Asked
  // from the server: the list on screen is one page and may not hold them.
  const sameSlot = useSameSlotVersions(facts?.capture_id ?? null);

  useBackupRunEvents();
  const pin = usePinCapture();
  const previewDelete = useDeletePreview();
  const removeMany = useDeleteBackups();
  const rebuild = useRebuildIndex();
  const [emptyFolder, setEmptyFolder] = useState<{ listed: number; message: string } | null>(null);
  const runRebuild = (acceptEmpty: boolean) =>
    rebuild.mutate(acceptEmpty ? { accept_empty: true } : undefined, {
      onSuccess: (result) => {
        if (result.status === "needs_confirm") {
          setEmptyFolder({ listed: result.listed ?? 0, message: result.message });
          return;
        }
        setEmptyFolder(null);
        toast.success(result.message);
      },
      onError: () => toast.error("Could not rebuild the index"),
    });

  const totals = overview.data?.totals;
  const tiles = useMemo(
    () => [
      { label: "Items", value: totals?.slot_count ?? "—", unit: "with versions" },
      { label: "Versions", value: totals?.capture_count ?? "—", unit: "stored" },
      { label: "Total size", value: formatBytes(totals?.total_size), unit: "held" },
      {
        label: "Pinned",
        value: totals?.pinned_count ?? "—",
        unit: "kept always",
        tone: (totals?.pinned_count ?? 0) > 0 ? ("ok" as const) : ("default" as const),
      },
    ],
    [totals]
  );

  function showTitle(nextLibrary: BackupLibrary, nextTitle: string) {
    setFocusTitle((current) => ({
      library: nextLibrary,
      title: nextTitle,
      seq: (current?.seq ?? 0) + 1,
    }));
    // Another title was asked for: whatever the list was narrowed to before
    // (a title, season or episode from a link) no longer applies.
    setScope({});
    setTab("backups");
  }

  function togglePin(capture: PinTarget) {
    setBusyId(capture.capture_id);
    pin.mutate(
      { captureId: capture.capture_id, pinned: !capture.pinned },
      {
        onSuccess: (result) => toast.success(result.message),
        onError: () => toast.error("Could not update the pin"),
        onSettled: () => setBusyId(null),
      }
    );
  }

  function openDelete(selection: DeleteSelection, scope: string) {
    setPendingDelete(selection);
    setDeleteScope(scope);
    setDeletePreview(null);
    previewDelete.mutate(selection, {
      onSuccess: setDeletePreview,
      onError: () => {
        toast.error("Could not work out what this would remove");
        setPendingDelete(null);
      },
    });
  }

  function confirmDelete() {
    if (!pendingDelete) return;
    removeMany.mutate(pendingDelete, {
      onSuccess: (result) => {
        if (result.rehearsed) toast.warning(result.message);
        else toast.success(result.message);
        setPendingDelete(null);
        setDeletePreview(null);
        if (facts && result.deleted.includes(facts.capture_id)) setFacts(null);
      },
      onError: () => toast.error("Could not delete"),
    });
  }

  const linked = overview.data?.links?.by_group;
  const reviewCount =
    (linked?.review?.versions ?? 0) +
    (linked?.reclaim?.versions ?? 0) +
    (review.data?.totals.removable_leftovers ?? 0);

  const notConfigured = overview.data && !overview.data.configured;
  const unseen = useUnseenRetention();
  const unseenCount = unseen.data?.versions ?? 0;
  const unseenTruncated = Boolean(unseen.data?.truncated);

  function acknowledgeRetention(openHistory: boolean) {
    markRetentionSeen();
    unseen.refetch();
    if (openHistory) setTab("history");
  }

  const factSiblings = useMemo(() => {
    const matches = facts ? (sameSlot.data ?? []) : [];
    return matches.length > 1 && matches.some((entry) => entry.capture_id === facts?.capture_id)
      ? matches
      : [];
  }, [facts, sameSlot.data]);

  const tabItems = useMemo(
    () => [
      { value: "backups" as const, label: "Backups", icon: IconArchive },
      {
        value: "review" as const,
        label: "Review",
        icon: IconChecklist,
        count: reviewCount || undefined,
      },
      { value: "runs" as const, label: "Runs", icon: IconListDetails },
      { value: "storage" as const, label: "Storage", icon: IconChartBar },
      {
        value: "history" as const,
        label: "History",
        icon: IconHistory,
        count: unseenCount || undefined,
      },
    ],
    [reviewCount, unseenCount]
  );

  return (
    <div className="flex flex-col gap-3.5 p-3.5 sm:gap-5 sm:p-6 lg:min-h-0 lg:flex-1">
      <div className="space-y-2">
        <PageHeader
          title="Backups"
          description="Earlier copies of replaced, edited or deleted files. Compare them side by side, swap one back in, or undo a restore."
        >
          <HousekeepingActions
            onOpenAutoDelete={() => setShowAutoDelete(true)}
            rebuilding={rebuild.isPending}
            onRebuild={() => runRebuild(false)}
          />
        </PageHeader>
        <HousekeepingNotices unsortedCount={overview.data?.totals.unsorted_count ?? 0} />
      </div>

      {testMode && (
        <div
          role="note"
          className="flex items-center gap-2.5 rounded-xl border border-amber-500/30 bg-amber-500/[0.08] px-4 py-2.5 text-[13.5px] text-amber-200"
        >
          <IconFlask className="size-4 flex-none text-amber-400" />
          <span className="text-pretty">
            <strong className="font-semibold text-amber-300">Test mode:</strong> restore, undo and
            delete are rehearsed only, auto-delete is paused, and no file on disk changes.
          </span>
        </div>
      )}

      {notConfigured && (
        <div className="flex items-start gap-3 rounded-xl border border-amber-500/35 bg-amber-500/10 px-4 py-3 text-[14px]">
          <IconAlertTriangle className="mt-0.5 size-5 flex-none text-amber-400" />
          <div>
            <div className="font-semibold text-amber-300">No backup location is set</div>
            <p className="mt-0.5 text-foreground-2">
              Syncs will refuse to run until a backup folder is configured.
            </p>
          </div>
        </div>
      )}

      {unseenCount > 0 && (
        <div className="flex flex-wrap items-center gap-3 rounded-xl border border-amber-500/35 bg-amber-500/10 px-4 py-3 text-[14px]">
          <IconTrash className="size-5 flex-none text-amber-400" />
          <div className="min-w-0 flex-1">
            <div className="font-semibold text-amber-300">
              Auto-delete removed {unseenTruncated ? "at least " : ""}
              {unseenCount} stored version{unseenCount === 1 ? "" : "s"}
            </div>
            <p className="text-[13.5px] text-foreground-2">
              It ran by itself to stay inside the auto-delete rule. History lists every file.
            </p>
          </div>
          <div className="flex flex-none gap-2">
            <Button
              variant="outline"
              size="sm"
              className="h-9 text-[13.5px]"
              onClick={() => acknowledgeRetention(false)}
            >
              Dismiss
            </Button>
            <Button
              size="sm"
              className="h-9 text-[13.5px]"
              onClick={() => acknowledgeRetention(true)}
            >
              See what went
            </Button>
          </div>
        </div>
      )}

      {/* Compact single-card summary on phones; full tiles + DiskBar from sm up */}
      <div className="rounded-xl border border-border bg-card p-3.5 sm:hidden">
        <div className="grid grid-cols-4 divide-x divide-border/70 text-center">
          <div className="px-1">
            <div className="font-display text-[17px] leading-tight font-bold text-foreground tabular-nums">
              {totals?.slot_count ?? 0}
            </div>
            <div className="mt-0.5 text-[11px] font-medium text-foreground-2">Items</div>
          </div>
          <div className="px-1">
            <div className="font-display text-[17px] leading-tight font-bold text-foreground tabular-nums">
              {totals?.capture_count ?? 0}
            </div>
            <div className="mt-0.5 text-[11px] font-medium text-foreground-2">Backups</div>
          </div>
          <div className="px-1">
            <div className="font-display text-[17px] leading-tight font-bold whitespace-nowrap text-foreground tabular-nums">
              {formatBytes(totals?.total_size)}
            </div>
            <div className="mt-0.5 text-[11px] font-medium text-foreground-2">Size</div>
          </div>
          <div className="px-1">
            <div
              className={cn(
                "font-display text-[17px] leading-tight font-bold tabular-nums",
                (totals?.pinned_count ?? 0) > 0 ? "text-emerald-400" : "text-foreground"
              )}
            >
              {totals?.pinned_count ?? 0}
            </div>
            <div className="mt-0.5 text-[11px] font-medium text-foreground-2">Pinned</div>
          </div>
        </div>
        {overview.data?.disk && (
          <div className="mt-3 border-t border-border/70 pt-2.5">
            <div className="flex items-baseline justify-between text-[12px]">
              <span className="font-medium text-foreground-2">
                Backup disk · {formatBytes(overview.data.disk.free)} free
              </span>
              <span className="font-mono font-semibold text-foreground tabular-nums">
                {overview.data.disk.percent_used.toFixed(1)}%
              </span>
            </div>
            <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-well">
              <div
                className={cn(
                  "h-full rounded-full",
                  overview.data.disk.percent_used >= 95
                    ? "bg-rose-500"
                    : overview.data.disk.percent_used >= 85
                      ? "bg-amber-400"
                      : "bg-brand"
                )}
                style={{ width: `${Math.min(100, Math.max(0, overview.data.disk.percent_used))}%` }}
              />
            </div>
          </div>
        )}
      </div>

      <div className="hidden gap-3 sm:grid lg:grid-cols-[1fr_20rem]">
        <StatTiles items={tiles} />
        <DiskBar disk={overview.data?.disk ?? null} />
      </div>

      {overview.data?.configured && (
        <UpcomingDeletes
          rule={overview.data.retention}
          testMode={testMode}
          busyId={busyId}
          onPin={togglePin}
          onOpenVersion={setFacts}
          onOpenSettings={() => setShowAutoDelete(true)}
        />
      )}

      <Tabs
        value={tab}
        onValueChange={(next) => setTab(next as BackupsTab)}
        className="gap-4 sm:gap-5 lg:min-h-0 lg:flex-1"
      >
        {/* Mobile single-row 5-column bar: all 5 tabs visible at once with zero clipping */}
        <div
          role="tablist"
          aria-label="Backups sections"
          className="grid grid-cols-5 gap-1 rounded-xl border border-border bg-card p-1 sm:hidden"
        >
          {tabItems.map((item) => {
            const active = tab === item.value;
            const Icon = item.icon;
            return (
              <button
                key={item.value}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setTab(item.value)}
                className={cn(
                  "relative flex min-h-11 flex-col items-center justify-center gap-1 rounded-lg px-1 py-1.5 text-[11px] font-medium transition-colors",
                  active
                    ? "bg-brand/15 text-brand-foreground ring-1 ring-brand/35 ring-inset"
                    : "text-foreground-2 hover:bg-elevated hover:text-foreground"
                )}
              >
                <Icon className="size-4 flex-none" />
                <span className="leading-none">{item.label}</span>
                {item.count !== undefined && (
                  <span
                    className={cn(
                      "absolute top-0.5 right-0.5 rounded-full px-1 py-0.5 font-mono text-[9.5px] leading-none font-semibold tabular-nums",
                      active ? "bg-brand/30 text-brand-foreground" : "bg-elevated text-foreground-2"
                    )}
                  >
                    {item.count}
                  </span>
                )}
              </button>
            );
          })}
        </div>

        <PageTabsList items={tabItems} className="hidden sm:flex" />

        <TabsContent value="backups">
          <IndexView
            key={focusTitle?.seq ?? 0}
            overview={overview.data}
            initialFocus={focusTitle}
            scope={scope}
            onScope={setScope}
            onOpenVersion={setFacts}
            onRestoreVersions={(ids) => setRestoreIds(ids)}
            onDeleteVersions={(ids, seen) =>
              openDelete(
                { capture_ids: ids, seen_links: seen },
                ids.length === 1 ? "1 backup" : `${ids.length} backups`
              )
            }
          />
        </TabsContent>

        <TabsContent value="review">
          <ReviewView
            testMode={testMode}
            onOpenVersion={setFacts}
            onDeleteVersions={(ids, seen) =>
              openDelete(
                { capture_ids: ids, seen_links: seen },
                ids.length === 1 ? "1 version" : `${ids.length} versions`
              )
            }
            onOpenRun={setRunId}
          />
        </TabsContent>

        <TabsContent value="runs">
          <RunsView onOpenRun={setRunId} />
        </TabsContent>

        <TabsContent value="storage" className="flex flex-col gap-5">
          {overview.data && (
            <AutoDeleteCard
              rule={overview.data.retention}
              testMode={testMode}
              onOpen={() => setShowAutoDelete(true)}
            />
          )}
          <StorageBreakdownCard
            breakdown={overview.data?.breakdown}
            reasons={overview.data?.reasons}
            total={totals?.total_size ?? 0}
            onPickTitle={showTitle}
          />
        </TabsContent>

        <TabsContent value="history">
          <BackupHistory onOpenRun={setRunId} />
        </TabsContent>
      </Tabs>

      <VersionFactsPop
        version={facts}
        siblings={factSiblings}
        onSelectVersion={setFacts}
        busy={Boolean(facts) && busyId === facts?.capture_id}
        onClose={() => setFacts(null)}
        onRestore={(id) => setRestoreIds([id])}
        onPin={togglePin}
        onDelete={(id, seen) =>
          openDelete({ capture_ids: [id], seen_links: { [id]: seen } }, "this backup")
        }
        onOpenRun={setRunId}
      />

      <RestorePop
        captureIds={restoreIds}
        onClose={() => setRestoreIds(null)}
        onOpenRun={(id) => {
          setRestoreIds(null);
          setRunId(id);
        }}
      />

      <RunPop runId={runId} onClose={() => setRunId(null)} onOpenRun={setRunId} />

      <AlertDialog
        open={emptyFolder !== null}
        onOpenChange={(open) => !open && !rebuild.isPending && setEmptyFolder(null)}
      >
        <AlertDialogContent className="bg-card">
          <AlertDialogHeader>
            <AlertDialogTitle className="font-display text-lg font-semibold">
              The Backups folder looks empty
            </AlertDialogTitle>
            <AlertDialogDescription
              render={<div />}
              className="space-y-2 text-[14px] text-foreground-2"
            >
              <p>{emptyFolder?.message}</p>
              <p>
                If the disk is only not mounted, cancel and mount it. Nothing is lost. If you
                emptied the folder on purpose, the list can be emptied to match: all{" "}
                {emptyFolder?.listed} entries, with their pins, are removed from the list.
              </p>
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={rebuild.isPending} className="h-9 max-sm:h-11">
              Cancel
            </AlertDialogCancel>
            <Button
              variant="destructive"
              disabled={rebuild.isPending}
              onClick={() => runRebuild(true)}
              className="h-9 text-[13.5px] max-sm:h-11"
            >
              Empty the list
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <DeleteDialog
        open={Boolean(pendingDelete)}
        onOpenChange={(open) => {
          if (!open) {
            setPendingDelete(null);
            setDeletePreview(null);
          }
        }}
        preview={deletePreview}
        loading={previewDelete.isPending}
        submitting={removeMany.isPending}
        scope={deleteScope}
        testMode={testMode}
        onConfirm={confirmDelete}
      />

      {overview.data && (
        <AutoDeletePop
          open={showAutoDelete}
          onOpenChange={setShowAutoDelete}
          rule={overview.data.retention}
          testMode={testMode}
          onOpenRun={setRunId}
        />
      )}
    </div>
  );
}

export default BackupsPage;
