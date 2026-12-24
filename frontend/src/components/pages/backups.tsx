import { useMemo, useState } from "react";
import { useSearch } from "@tanstack/react-router";
import { toast } from "sonner";
import {
  IconAlertTriangle,
  IconArchive,
  IconArrowLeft,
  IconChartBar,
  IconChecklist,
  IconChevronRight,
  IconClockHour4,
  IconDeviceTv,
  IconFlask,
  IconFolder,
  IconHistory,
  IconLayoutList,
  IconListDetails,
  IconListSearch,
  IconMovie,
  IconPinFilled,
  IconSearch,
  IconSortDescending2,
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
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { ScrollArea } from "@/components/ui/scroll-area";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Tabs, TabsContent } from "@/components/ui/tabs";
import { PageTabsList } from "@/components/layout/page-tabs";
import { Skeleton } from "@/components/ui/skeleton";
import { SectionCard, SectionEmpty } from "@/components/layout/section-card";
import { StatTiles } from "@/components/layout/stat-tiles";
import { useMediaQuery } from "@/hooks/use-media-query";
import { useTestMode } from "@/hooks/useConfig";
import { cn } from "@/lib/utils";
import { formatBytes } from "@/lib/explore-format";
import {
  useBackupReview,
  useBackupRunEvents,
  useBackupSlot,
  useBackupSlots,
  useBackupTitles,
  useBackupsOverview,
  useDeleteBackups,
  useDeletePreview,
  useNewestVersions,
  usePinCapture,
  useRebuildIndex,
  useUnseenRetention,
  useUnsortedBackups,
  markRetentionSeen,
  type DeleteSelection,
} from "@/hooks/useBackups";
import {
  LIBRARY_LABELS,
  seasonLabel,
  type BackupLibrary,
  type Capture,
  type DeletePreview,
  type IndexVersion,
  type SlotSort,
  type SlotSummary,
} from "@/lib/backup-types";
import { BackupHistory } from "@/components/backups/history";
import { IndexView } from "@/components/backups/index-view";
import { ReviewView } from "@/components/backups/review-view";
import { VersionFactsPop, type PinTarget } from "@/components/backups/version-facts";
import { FullPath } from "@/components/layout/full-path";
import { VersionList } from "@/components/backups/version-list";
import { RestorePop } from "@/components/backups/restore-dialog";
import { RunPop } from "@/components/backups/run-pop";
import { RunsView } from "@/components/backups/runs-view";
import { StorageBreakdownCard } from "@/components/backups/storage-breakdown";
import { AutoDeleteCard, AutoDeletePop } from "@/components/backups/auto-delete";
import { POP } from "@/components/backups/pop-class";
import {
  ClearUnsortedButton,
  DeleteDialog,
  SelectionBar,
} from "@/components/backups/delete-dialog";
import {
  DiskBar,
  HousekeepingActions,
  HousekeepingNotices,
} from "@/components/backups/housekeeping";
import { day } from "@/lib/time";

/**
 * Backups.
 *
 * Shaped like Explore on purpose — titles on the left, contents on the right,
 * details in a pop-up — because they are two views of the same library, and
 * reading them the same way is most of what makes them one system.
 *
 * The unit here is a slot: one movie, or one episode. Versions stack inside it,
 * newest first, and the library holds the current one.
 *
 * Six tabs, six questions: what is kept (Library), where each kept file
 * belongs (Index), what is worth a look (Review), what the backup engine did
 * (Runs), where the space goes and what removes it (Storage), and what
 * happened to versions that are gone (History).
 */

const LIBRARIES = [
  { id: "movies", label: "Movies", Icon: IconMovie },
  { id: "shows", label: "TV Shows", Icon: IconDeviceTv },
  { id: "anime", label: "Anime", Icon: IconLayoutList },
] as const;

type Pane = "titles" | "slots";
type Tab = "library" | "index" | "review" | "runs" | "storage" | "history";

export function BackupsPage() {
  // Where a link asked to land: a tab, or one run's pop-up on the Runs tab.
  const asked = useSearch({ from: "/_authenticated/backups" });
  const [tab, setTab] = useState<Tab>(asked.tab ?? (asked.run ? "runs" : "library"));
  const [library, setLibrary] = useState<BackupLibrary>("shows");
  const [title, setTitle] = useState<string | null>(null);
  const [slotKey, setSlotKey] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [pane, setPane] = useState<Pane>("titles");
  const [showAutoDelete, setShowAutoDelete] = useState(false);
  // The versions a restore pop-up is open for: one, or several as one run.
  const [restoreIds, setRestoreIds] = useState<string[] | null>(null);
  const [runId, setRunId] = useState<string | null>(asked.run ?? null);
  // The version whose facts are open, from the Index or the Review tab.
  const [facts, setFacts] = useState<IndexVersion | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [sort, setSort] = useState<SlotSort>("recent");

  // Two selections, kept apart on purpose: ticking items in the list means
  // "these items" (delete every version, or restore the newest of each), while
  // ticking rows in the pop-up means "these specific versions", to delete.
  const [pickedSlots, setPickedSlots] = useState<Set<string>>(new Set());
  const [pickedVersions, setPickedVersions] = useState<Set<string>>(new Set());

  const [pendingDelete, setPendingDelete] = useState<DeleteSelection | null>(null);
  const [deleteScope, setDeleteScope] = useState("");
  const [deletePreview, setDeletePreview] = useState<DeletePreview | null>(null);

  // Two panes side by side from lg up, one at a time below it — which is what
  // makes this usable on a phone without a second layout to keep in step.
  const isWide = useMediaQuery("(min-width: 1024px)");
  const testMode = useTestMode();

  const overview = useBackupsOverview();
  const titles = useBackupTitles(library);
  const slots = useBackupSlots({ library, title, search: search.trim() || undefined, sort });
  const slot = useBackupSlot(slotKey);
  const review = useBackupReview(Boolean(overview.data?.configured));
  const unsorted = useUnsortedBackups((overview.data?.totals.unsorted_count ?? 0) > 0);

  // Runs move by themselves: a restore finishing changes every list here.
  useBackupRunEvents();
  const pin = usePinCapture();
  const newest = useNewestVersions();
  const previewDelete = useDeletePreview();
  const removeMany = useDeleteBackups();
  const rebuild = useRebuildIndex();
  /** Set when a rebuild was held because the Backups folder looks unmounted. */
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

  /**
   * A title selected under one library means nothing under another, so
   * switching clears both selections. Done here rather than in an effect
   * watching `library` — the reset is part of the click, not a reaction to it.
   */
  function selectLibrary(next: BackupLibrary) {
    if (next === library) return;
    setLibrary(next);
    setTitle(null);
    setSlotKey(null);
    setPane("titles");
    clearSelection();
  }

  function clearSelection() {
    setPickedSlots(new Set());
    setPickedVersions(new Set());
  }

  function toggleSlot(slotKeyToToggle: string) {
    setPickedSlots((current) => {
      const next = new Set(current);
      if (!next.delete(slotKeyToToggle)) next.add(slotKeyToToggle);
      return next;
    });
  }

  function toggleVersion(capture: Capture) {
    setPickedVersions((current) => {
      const next = new Set(current);
      if (!next.delete(capture.capture_id)) next.add(capture.capture_id);
      return next;
    });
  }

  const totals = overview.data?.totals;
  const tiles = useMemo(
    () => [
      { label: "Items", value: totals?.slot_count ?? 0, unit: "with versions" },
      { label: "Versions", value: totals?.capture_count ?? 0, unit: "stored" },
      { label: "Size", value: formatBytes(totals?.total_size), unit: "held" },
      {
        label: "Pinned",
        value: totals?.pinned_count ?? 0,
        unit: "kept always",
        tone: (totals?.pinned_count ?? 0) > 0 ? ("ok" as const) : ("default" as const),
      },
    ],
    [totals]
  );

  /**
   * Restore several items as one run: the newest version of each one ticked.
   * Only one version of an item fits in the library, so "these items" can only
   * mean that; the pop-up then shows every file before anything moves.
   */
  function restorePickedSlots() {
    newest.mutate([...pickedSlots], {
      onSuccess: (ids) => {
        if (ids.length) setRestoreIds(ids);
        else toast.error("None of the ticked items has a version left to restore.");
      },
      onError: () => toast.error("Could not read the ticked items."),
    });
  }

  function closeSlot() {
    setSlotKey(null);
    setPickedVersions(new Set());
  }

  /** Jump from the storage numbers to one title's versions. */
  function showTitle(nextLibrary: BackupLibrary, nextTitle: string) {
    setLibrary(nextLibrary);
    setTitle(nextTitle);
    setSlotKey(null);
    setSearch("");
    setPane("slots");
    clearSelection();
    setTab("library");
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

  /**
   * Every delete goes through one path: preview, then confirm.
   *
   * Removing a stored version is the only action on this page with no undo —
   * those files are the last copy of it — so the count and the size are always
   * shown before anything happens, whether one version was picked or fifty.
   */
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
        // A rehearsal does not get a tick: nothing was deleted.
        if (result.rehearsed) toast.warning(result.message);
        else toast.success(result.message);
        setPendingDelete(null);
        setDeletePreview(null);
        clearSelection();
        if (facts && result.deleted.includes(facts.capture_id)) setFacts(null);
        // The pop-up is showing a slot that may no longer have versions.
        if (!result.rehearsed && slot.data && result.deleted_count >= slot.data.captures.length)
          setSlotKey(null);
      },
      onError: () => toast.error("Could not delete"),
    });
  }

  /*
   * The two selections stay apart all the way to the confirmation.
   *
   * Ticking an item in the list means "every version of this"; ticking a row in
   * the pop-up means "this specific version". They used to be summed into
   * one bar reading "5 selected" over a permanent deletion, which said neither
   * what would go nor how much. Each now has its own bar, in the place the
   * ticking happens, naming what it will delete.
   */
  function deleteSlots() {
    openDelete(
      { slot_keys: [...pickedSlots] },
      pickedSlots.size === 1
        ? "every version of 1 item"
        : `every version of ${pickedSlots.size} items`
    );
  }

  function deleteVersions() {
    openDelete(
      { capture_ids: [...pickedVersions] },
      pickedVersions.size === 1 ? "1 version" : `${pickedVersions.size} versions`
    );
  }

  /** What the Review tab lists that a person could act on. */
  const linked = overview.data?.links?.by_group;
  const reviewCount =
    (linked?.review?.versions ?? 0) +
    (linked?.reclaim?.versions ?? 0) +
    (review.data?.totals.removable_leftovers ?? 0);

  const notConfigured = overview.data && !overview.data.configured;

  /*
   * The in-app half of "an unattended deletion announces itself".
   *
   * Auto-delete runs on its own after a sync and takes versions nobody chose
   * to lose. Discord carries that to wherever the operator is; this carries it to
   * the page they land on when they come back, because the failure this exists
   * to prevent is finding out by noticing an absence weeks later.
   */
  const unseen = useUnseenRetention();
  const unseenCount = unseen.data?.versions ?? 0;
  // More sweeps than one page holds: the figure is a floor, not a total.
  const unseenTruncated = Boolean(unseen.data?.truncated);

  function acknowledgeRetention(openHistory: boolean) {
    markRetentionSeen();
    unseen.refetch();
    if (openHistory) setTab("history");
  }

  /*
   * The page fills the viewport and scrolls INSIDE its panes only from `lg` up.
   *
   * Below that it is an ordinary flowing column that the app shell scrolls.
   * `flex-1` is `flex: 1 1 0%` — it takes leftover space and nothing else — and
   * on a phone the header, tiles, disk bar and toolbar leave none, so the pane
   * container collapsed to zero and the titles and versions lists rendered at
   * 0px. They were in the DOM the whole time, which is why the page looked like
   * it jumped straight from the toolbar to the unidentified section.
   */
  return (
    <div
      className={cn(
        "flex flex-col gap-4 p-4 lg:min-h-0 lg:flex-1",
        // Room for the selection bar, which is docked to the viewport on a phone
        // and so covers whatever the page happens to end with — the unidentified
        // list, or the versions card when there is no unidentified section.
        // Reserved here rather than inside a list, because the bar floats over
        // the page rather than over any one of them.
        pickedSlots.size > 0 && "pb-20 lg:pb-4"
      )}
    >
      <header className="flex flex-col gap-1.5">
        <div className="flex items-center justify-between gap-3">
          <h1 className="font-display text-xl font-semibold">Backups</h1>
          <HousekeepingActions
            onOpenAutoDelete={() => setShowAutoDelete(true)}
            rebuilding={rebuild.isPending}
            onRebuild={() => runRebuild(false)}
          />
        </div>
        <p className="text-[12.5px] text-muted-foreground">
          Every file that was replaced, edited or deleted is kept here. Restoring swaps one back in
          and keeps what was there, and a restore can be undone.
        </p>
        <HousekeepingNotices unsortedCount={overview.data?.totals.unsorted_count ?? 0} />
      </header>

      {/*
        Test mode on this page, said once: nothing here touches real files.
        The Backups folder is shared with production, so restore, undo and
        delete are rehearsed and auto-delete does not run at all.
      */}
      {testMode && (
        <div
          role="note"
          className="flex items-start gap-3 rounded-xl border border-amber-500/35 bg-amber-500/[0.08] px-4 py-3"
        >
          <IconFlask className="mt-0.5 size-5 flex-none text-amber-400" />
          <div className="text-[13px]">
            <div className="font-medium text-amber-300">Test mode is on: nothing here is real</div>
            <p className="text-pretty text-muted-foreground">
              Restore, undo and delete are only rehearsed, and each rehearsal is written down as a
              run. Auto-delete does not run. No file in Backups or the library is changed.
            </p>
          </div>
        </div>
      )}

      {notConfigured && (
        <div className="flex items-start gap-3 rounded-xl border border-amber-500/35 bg-amber-500/[0.08] px-4 py-3">
          <IconAlertTriangle className="mt-0.5 size-5 flex-none text-amber-400" />
          <div className="text-[13px]">
            <div className="font-medium text-amber-400">No backup location is set</div>
            <p className="text-muted-foreground">
              Syncs will refuse to run until one is configured. Nothing is written anywhere else — a
              backup that cannot be restored is worse than none at all.
            </p>
          </div>
        </div>
      )}

      {unseenCount > 0 && (
        <div className="flex flex-wrap items-start gap-3 rounded-xl border border-amber-500/35 bg-amber-500/[0.08] px-4 py-3">
          <IconTrash className="mt-0.5 size-5 flex-none text-amber-400" />
          <div className="min-w-0 flex-1 text-[13px]">
            <div className="font-medium text-amber-400">
              Auto-delete removed {unseenTruncated ? "at least " : ""}
              {unseenCount} stored version{unseenCount === 1 ? "" : "s"}
            </div>
            <p className="text-muted-foreground">
              Nobody asked for this. It ran by itself to keep Backups inside the auto-delete rule.
              The History tab says exactly what went and where it lived.
            </p>
          </div>
          <div className="flex flex-none gap-2">
            <Button variant="outline" size="sm" onClick={() => acknowledgeRetention(false)}>
              Dismiss
            </Button>
            <Button size="sm" onClick={() => acknowledgeRetention(true)}>
              See what went
            </Button>
          </div>
        </div>
      )}

      <div className="grid gap-3 lg:grid-cols-[1fr_18rem]">
        <StatTiles items={tiles} />
        <DiskBar disk={overview.data?.disk ?? null} />
      </div>

      {/*
        One question per tab: what is stored right now, where each file
        belongs, what is worth a look, what the engine did, where the space
        goes, and what happened to versions that are gone.

        Rendered through PageTabsList rather than a segmented pill, because the
        app already has exactly one idiom for a page-level switcher and a second
        one here would make this page the odd screen out.
      */}
      <Tabs
        value={tab}
        onValueChange={(next) => setTab(next as Tab)}
        // Carries the page's height chain through to the panes, which scroll
        // inside themselves from `lg` up. Without `min-h-0` a flex child
        // refuses to shrink below its content and the inner scroll never
        // engages — the whole page scrolls instead.
        className="gap-4 lg:min-h-0 lg:flex-1"
      >
        <PageTabsList
          items={[
            { value: "library", label: "Library", icon: IconArchive },
            { value: "index", label: "Index", icon: IconListSearch },
            {
              value: "review",
              label: "Review",
              icon: IconChecklist,
              count: reviewCount || undefined,
            },
            { value: "runs", label: "Runs", icon: IconListDetails },
            { value: "storage", label: "Storage", icon: IconChartBar },
            {
              value: "history",
              label: "History",
              icon: IconHistory,
              count: unseenCount || undefined,
            },
          ]}
        />

        <TabsContent value="history">
          <BackupHistory onOpenRun={setRunId} />
        </TabsContent>

        <TabsContent value="index">
          <IndexView overview={overview.data} onOpenVersion={setFacts} />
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

        <TabsContent value="storage" className="flex flex-col gap-4">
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

        <TabsContent value="library" className="flex flex-col gap-4 lg:min-h-0 lg:flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex rounded-lg border border-border p-0.5">
              {LIBRARIES.map((entry) => (
                <button
                  key={entry.id}
                  type="button"
                  onClick={() => selectLibrary(entry.id)}
                  className={cn(
                    "inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-[12.5px] font-medium transition-colors",
                    library === entry.id
                      ? "bg-brand/15 text-brand-foreground"
                      : "text-muted-foreground hover:text-foreground"
                  )}
                >
                  <entry.Icon className="size-4" />
                  <span className="hidden sm:inline">{entry.label}</span>
                </button>
              ))}
            </div>

            {/* A floor, not just `min-w-0`: on a phone the back control joins this
            row and the field was squeezed down to its own magnifier icon.
            Below the floor the row wraps instead. */}
            <div className="relative min-w-[9rem] flex-1 sm:max-w-xs">
              <IconSearch className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
              <Input
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="Search titles"
                className="pl-8"
              />
            </div>

            <div className="flex rounded-lg border border-border p-0.5">
              {(
                [
                  { id: "recent", label: "Newest", Icon: IconClockHour4 },
                  { id: "size", label: "Largest", Icon: IconSortDescending2 },
                ] as const
              ).map((option) => (
                <button
                  key={option.id}
                  type="button"
                  onClick={() => setSort(option.id)}
                  title={
                    option.id === "size"
                      ? "Biggest first — what to delete when you need space back"
                      : "Most recently replaced first"
                  }
                  className={cn(
                    "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-[12px] font-medium transition-colors",
                    sort === option.id
                      ? "bg-brand/15 text-brand-foreground"
                      : "text-muted-foreground hover:text-foreground"
                  )}
                >
                  <option.Icon className="size-3.5" />
                  <span className="hidden sm:inline">{option.label}</span>
                </button>
              ))}
            </div>

            {!isWide && pane === "slots" && (
              <Button variant="outline" size="sm" onClick={() => setPane("titles")}>
                <IconArrowLeft className="size-4" />
                Titles
              </Button>
            )}
          </div>

          <div
            className={cn("grid gap-4 lg:min-h-0 lg:flex-1", isWide && "lg:grid-cols-[290px_1fr]")}
          >
            {(isWide || pane === "titles") && (
              <SectionCard
                label="Titles"
                className="flex flex-col lg:min-h-0"
                contentClassName="lg:min-h-0 lg:flex-1"
              >
                {/* A definite height below `lg`: the viewport inside is `size-full`,
                so a percentage height of an auto-height parent gives it nothing
                to scroll within. */}
                <ScrollArea className="max-h-[55vh] lg:h-full lg:max-h-[70vh]">
                  {titles.isLoading ? (
                    <div className="space-y-2 p-3">
                      {[0, 1, 2, 3].map((row) => (
                        <Skeleton key={row} className="h-9 w-full" />
                      ))}
                    </div>
                  ) : !titles.data?.length ? (
                    <SectionEmpty
                      icon={IconFolder}
                      title="Nothing backed up here"
                      hint={`No ${LIBRARY_LABELS[library]} have been replaced yet.`}
                    />
                  ) : (
                    <ul className="p-1.5">
                      <li>
                        <button
                          type="button"
                          onClick={() => setTitle(null)}
                          className={cn(
                            "flex w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-left text-[12.5px] transition-colors",
                            title === null
                              ? "bg-brand/12 text-brand-foreground"
                              : "hover:bg-muted/60"
                          )}
                        >
                          <IconArchive className="size-3.5 flex-none opacity-70" />
                          <span className="flex-1">Everything</span>
                        </button>
                      </li>
                      {titles.data.map((entry) => (
                        <li key={entry.title}>
                          <button
                            type="button"
                            onClick={() => {
                              setTitle(entry.title);
                              setSlotKey(null);
                              if (!isWide) setPane("slots");
                            }}
                            className={cn(
                              "flex w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-left text-[12.5px] transition-colors",
                              title === entry.title
                                ? "bg-brand/12 text-brand-foreground"
                                : "hover:bg-muted/60"
                            )}
                          >
                            <span className="min-w-0 flex-1 truncate" title={entry.title}>
                              {entry.title}
                            </span>
                            <span className="flex-none font-mono text-[10px] text-muted-foreground tabular-nums">
                              {entry.capture_count}
                            </span>
                            <span className="w-14 flex-none text-right font-mono text-[10px] text-muted-foreground tabular-nums">
                              {formatBytes(entry.total_size)}
                            </span>
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                </ScrollArea>
              </SectionCard>
            )}

            {(isWide || pane === "slots") && (
              <SectionCard
                label={title ? `Versions in ${title}` : "All versions"}
                description={
                  slots.data ? `${slots.data.total} item(s) with stored versions` : undefined
                }
                className="flex flex-col lg:min-h-0"
                contentClassName="flex flex-col lg:min-h-0 lg:flex-1"
              >
                {/* Shrinks rather than filling, so the selection bar below it has
                somewhere to go. `h-full` took the whole content box and the
                sticky bar was pulled back up over the last row of the list. */}
                <ScrollArea className="max-h-[55vh] lg:max-h-[70vh] lg:min-h-0 lg:flex-1">
                  {slots.isLoading ? (
                    <div className="space-y-2 p-3">
                      {[0, 1, 2, 3, 4].map((row) => (
                        <Skeleton key={row} className="h-11 w-full" />
                      ))}
                    </div>
                  ) : !slots.data?.slots.length ? (
                    <SectionEmpty
                      icon={IconArchive}
                      title="Nothing stored here"
                      hint="A version appears once a sync replaces or removes a file."
                    />
                  ) : (
                    <ul className="divide-y divide-border/50">
                      {slots.data.slots.map((entry) => (
                        <SlotRow
                          key={entry.slot_key}
                          slot={entry}
                          active={slotKey === entry.slot_key}
                          picked={pickedSlots.has(entry.slot_key)}
                          onPick={() => toggleSlot(entry.slot_key)}
                          onSelect={() => setSlotKey(entry.slot_key)}
                        />
                      ))}
                    </ul>
                  )}
                </ScrollArea>
                <SelectionBar
                  count={pickedSlots.size}
                  noun="item"
                  onRestore={restorePickedSlots}
                  restoreLabel={
                    pickedSlots.size === 1 ? "Restore its newest" : "Restore the newest of each"
                  }
                  restoring={newest.isPending}
                  onDelete={deleteSlots}
                  onClear={() => setPickedSlots(new Set())}
                />
              </SectionCard>
            )}
          </div>

          {(overview.data?.totals.unsorted_count ?? 0) > 0 && unsorted.data && (
            <SectionCard
              label="Unidentified"
              description="Kept, but no title could be matched to them. They can still be recovered by hand."
              actions={
                <ClearUnsortedButton
                  count={unsorted.data.length}
                  size={unsorted.data.reduce((total, capture) => total + capture.total_size, 0)}
                  busy={previewDelete.isPending || removeMany.isPending}
                  onClick={() =>
                    openDelete(
                      { capture_ids: unsorted.data!.map((capture) => capture.capture_id) },
                      `all ${unsorted.data!.length} unidentified item(s)`
                    )
                  }
                />
              }
            >
              {/* The path is the only identity these have — nothing could work
                  out what they are — so it is the one place truncating it left
                  the operator with nothing at all to go on. */}
              <ul className="divide-y divide-border/50">
                {unsorted.data.slice(0, 20).map((capture) => (
                  <li key={capture.capture_id} className="px-4 py-2.5">
                    <FullPath
                      value={capture.capture_path}
                      meta={`${capture.file_count} file(s) · ${formatBytes(capture.total_size)}`}
                    />
                  </li>
                ))}
              </ul>
            </SectionCard>
          )}
        </TabsContent>
      </Tabs>

      <Dialog open={Boolean(slotKey)} onOpenChange={(open) => !open && closeSlot()}>
        <DialogContent className={cn(POP, "sm:max-w-2xl")}>
          {/*
            The header carries the folder as well as the name. Everything below
            it acts on files inside one directory, and "Show — S01E02" alone is
            true of every copy of that episode on the disk.
          */}
          <DialogHeader className="gap-1.5 border-b border-border px-5 pt-5 pr-12 pb-3">
            <DialogTitle className="text-[13.5px] break-all">
              {slot.data?.display || "Versions"}
            </DialogTitle>
            <DialogDescription className="sr-only">
              What the library holds now, and every earlier version kept for it.
            </DialogDescription>
            {slot.data?.current?.directory && (
              <FullPath label="Library folder" value={slot.data.current.directory} />
            )}
          </DialogHeader>
          <div className="min-h-0 flex-1 overflow-y-auto">
            {slot.isError ? (
              <SectionEmpty
                icon={IconArchive}
                title="No versions left here"
                hint="They were restored or deleted. The Runs tab says which."
              />
            ) : (
              <VersionList
                captures={slot.data?.captures ?? []}
                current={slot.data?.current ?? null}
                loading={slot.isLoading}
                busyId={busyId}
                selected={pickedVersions}
                onToggle={toggleVersion}
                onRestore={(capture) => setRestoreIds([capture.capture_id])}
                onPin={togglePin}
                onDelete={(capture) =>
                  openDelete({ capture_ids: [capture.capture_id] }, "this version")
                }
                onOpenRun={setRunId}
              />
            )}
          </div>
          {/*
            Docked inside the pop-up, not to the viewport: this selection
            belongs to the item being shown. It deletes only. Two versions of
            one item cannot both be in the library, so restoring several at
            once is offered on the list of items instead.
          */}
          <SelectionBar
            count={pickedVersions.size}
            noun="version"
            docked={false}
            onDelete={deleteVersions}
            onClear={() => setPickedVersions(new Set())}
          />
        </DialogContent>
      </Dialog>

      <VersionFactsPop
        version={facts}
        busy={Boolean(facts) && busyId === facts?.capture_id}
        onClose={() => setFacts(null)}
        onRestore={(id) => setRestoreIds([id])}
        onPin={togglePin}
        onDelete={(id) => openDelete({ capture_ids: [id] }, "this version")}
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
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>The Backups folder looks empty</AlertDialogTitle>
            <AlertDialogDescription render={<div />} className="space-y-2">
              <p>{emptyFolder?.message}</p>
              <p>
                If the disk is only not mounted, cancel and mount it. Nothing is lost. If you
                emptied the folder on purpose, the list can be emptied to match: all{" "}
                {emptyFolder?.listed} entries, with their pins, are removed from the list.
              </p>
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={rebuild.isPending}>Cancel</AlertDialogCancel>
            <Button
              variant="destructive"
              disabled={rebuild.isPending}
              onClick={() => runRebuild(true)}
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

function SlotRow({
  slot,
  active,
  picked,
  onPick,
  onSelect,
}: {
  slot: SlotSummary;
  /** Currently open in the pop-up. */
  active: boolean;
  /** Ticked for deletion. */
  picked: boolean;
  onPick: () => void;
  onSelect: () => void;
}) {
  const season = seasonLabel(slot.season_number);
  return (
    <li className={cn("flex items-center", active ? "bg-brand/10" : "hover:bg-muted/40")}>
      {/*
        Base UI's checkbox forwards its click to a hidden input rendered as a
        SIBLING of the box, so a checkbox nested inside the row's button would
        toggle the row straight back. Keeping it outside the button — its own
        interactive element, not inside another — is what makes both work.
      */}
      <div className="flex items-center py-2.5 pr-1 pl-4">
        <Checkbox
          checked={picked}
          onCheckedChange={onPick}
          aria-label={`Select every version of ${slot.display}`}
        />
      </div>

      <button
        type="button"
        onClick={onSelect}
        className="flex min-w-0 flex-1 items-center gap-3 py-2.5 pr-4 pl-2 text-left"
      >
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <span className="min-w-0 truncate text-[13px] font-medium">{slot.display}</span>
            {slot.has_pinned === 1 && (
              <IconPinFilled
                className="size-3 flex-none text-brand"
                aria-label="Has a pinned version"
              />
            )}
          </div>
          <div className="mt-0.5 flex items-center gap-2 text-[11px] text-muted-foreground">
            {season && <span>{season}</span>}
            <span>
              {slot.version_count} version{slot.version_count === 1 ? "" : "s"}
            </span>
            <span>·</span>
            <span>{formatBytes(slot.total_size)}</span>
          </div>
        </div>
        <span className="hidden flex-none font-mono text-[10.5px] text-muted-foreground tabular-nums sm:inline">
          {day(slot.latest_captured_at) || "—"}
        </span>
        <IconChevronRight className="size-4 flex-none text-muted-foreground/60" />
      </button>
    </li>
  );
}

export default BackupsPage;
