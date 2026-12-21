import { useMemo, useState } from "react";
import { toast } from "sonner";
import {
  IconArrowDown,
  IconArrowUp,
  IconCopy,
  IconInfoCircle,
  IconLock,
  IconRefresh,
  IconSearchOff,
  IconShieldCheck,
  IconWorld,
  IconX,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { SectionEmpty } from "@/components/layout/section-card";
import { FilterChips, ListPagination, ListSearch } from "@/components/layout/list-controls";
import { Notice } from "@/components/integrations/library-bits";
import {
  ClientDiskStrip,
  ClientHealthWarnings,
} from "@/components/integrations/download-client-panel";
import {
  CrossMark,
  ForcedMark,
  LibraryMark,
  PrivacyBadge,
  QbitUnavailable,
  StatusChip,
  TorrentRowActions,
} from "@/components/integrations/qbittorrent-bits";
import { QbitDeleteDialog } from "@/components/integrations/qbittorrent-delete-dialog";
import { QbitTorrentSheet } from "@/components/integrations/qbittorrent-torrent-sheet";
import { crossCount } from "@/components/integrations/qbittorrent-vocab";
import { useDownloads } from "@/hooks/useDownloads";
import { useQbitRefresh, useQbitTorrents } from "@/hooks/useQbittorrent";
import { errorText } from "@/lib/api-error";
import type { QbitTorrent } from "@/lib/qbittorrent-types";
import { ago, dateTime } from "@/lib/time";
import { formatBytes, formatDuration, formatSpeed } from "@/lib/units";
import { cn } from "@/lib/utils";

type StatusFilter = "all" | "seeding" | "downloading" | "stopped" | "checking" | "problem";
type KindFilter = "any" | "private" | "public" | "cross";
type SortKey = "added" | "name" | "size" | "ratio" | "uploading" | "uploaded";

const SORTS: { value: SortKey; label: string }[] = [
  { value: "added", label: "Newest first" },
  { value: "name", label: "Name (A–Z)" },
  { value: "size", label: "Largest first" },
  { value: "ratio", label: "Highest ratio" },
  { value: "uploaded", label: "Most uploaded" },
  { value: "uploading", label: "Upload speed" },
];

const ALL_CATEGORIES = "\u0000all";
const NO_CATEGORY = "\u0000none";

function matchesKind(row: QbitTorrent, kind: KindFilter): boolean {
  if (kind === "private") return row.private !== false;
  if (kind === "public") return row.private === false;
  if (kind === "cross") return crossCount(row) > 0;
  return true;
}

function sorted(rows: QbitTorrent[], sort: SortKey): QbitTorrent[] {
  // The server sends them newest first.
  if (sort === "added") return rows;
  const by: Record<Exclude<SortKey, "added">, (a: QbitTorrent, b: QbitTorrent) => number> = {
    name: (a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" }),
    size: (a, b) => b.size_bytes - a.size_bytes,
    ratio: (a, b) => (b.ratio ?? -1) - (a.ratio ?? -1),
    uploaded: (a, b) => (b.uploaded_bytes ?? 0) - (a.uploaded_bytes ?? 0),
    uploading: (a, b) => b.up_speed - a.up_speed,
  };
  return [...rows].sort(by[sort]);
}

/**
 * qBittorrent's Torrents tab: live overview tiles, fast search & cross-filtered
 * status/privacy/cross-seed controls, a structured torrent list, and a slide-over
 * inspector for trackers, cross-seeds, and storage/cleanup details.
 */
export function QbittorrentTorrentsPanel({ onOpenSettings }: { onOpenSettings: () => void }) {
  const torrents = useQbitTorrents();
  const downloads = useDownloads();
  const refresh = useQbitRefresh();
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState<StatusFilter>("all");
  const [kind, setKind] = useState<KindFilter>("any");
  const [category, setCategory] = useState(ALL_CATEGORIES);
  const [sort, setSort] = useState<SortKey>("added");
  const [offset, setOffset] = useState(0);
  const [limit, setLimit] = useState(25);
  const [open, setOpen] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<QbitTorrent | null>(null);
  const data = torrents.data;
  const all = useMemo(() => data?.torrents ?? [], [data?.torrents]);
  const listed = data?.state === "ok";

  // A category qBittorrent no longer has is not in the list to pick again, so
  // its filter goes with it. Left on, it would hide every row with no way out.
  if (
    listed &&
    category !== ALL_CATEGORIES &&
    !(data.categories ?? []).some((entry) => (entry.name || NO_CATEGORY) === category)
  ) {
    setCategory(ALL_CATEGORIES);
    setOffset(0);
  }

  const needle = search.trim().toLowerCase();

  // Base search + category filter shared by status and kind cross-counts.
  const baseMatched = useMemo(
    () =>
      all.filter((row) => {
        if (category === NO_CATEGORY && row.category) return false;
        if (category !== ALL_CATEGORIES && category !== NO_CATEGORY && row.category !== category) {
          return false;
        }
        if (!needle) return true;
        return [row.name, row.tracker_name, row.tracker, row.category, row.hash].some((text) =>
          text.toLowerCase().includes(needle)
        );
      }),
    [all, category, needle]
  );

  // Narrowed by kind (for status chip counts) and by status (for kind chip counts).
  const byKind = useMemo(
    () => baseMatched.filter((row) => matchesKind(row, kind)),
    [baseMatched, kind]
  );
  const byStatus = useMemo(
    () => (status === "all" ? baseMatched : baseMatched.filter((row) => row.status === status)),
    [baseMatched, status]
  );
  const shown = useMemo(
    () => sorted(status === "all" ? byKind : byKind.filter((row) => row.status === status), sort),
    [byKind, status, sort]
  );

  // Fewer rows than the page was turned to: it steps back for good, so it does
  // not jump forward again when the list grows.
  const lastOffset = Math.max(0, Math.floor((shown.length - 1) / limit) * limit);
  if (listed && offset > lastOffset) setOffset(lastOffset);

  // Progressive loading: whichever of /qbittorrent/torrents or /downloads resolves
  // first renders right away while the other fills in cleanly in the background.
  if (torrents.isLoading) {
    return (
      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          {Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="h-[88px] w-full rounded-xl" />
          ))}
        </div>
        <ClientDiskStrip
          client="qbittorrent"
          data={downloads.data}
          loading={downloads.isLoading}
          error={downloads.isError}
        />
        <div className="space-y-2">
          {Array.from({ length: 6 }).map((_, i) => (
            <Skeleton key={i} className="h-16 w-full rounded-xl" />
          ))}
        </div>
      </div>
    );
  }

  if (torrents.isError || !data || data.state !== "ok") {
    return (
      <QbitUnavailable
        state={data?.state}
        message={data?.message ?? errorText(torrents.error, "")}
        onOpenSettings={onOpenSettings}
      />
    );
  }

  const totals = data.totals;
  const totalCount = totals?.count ?? all.length;
  const privateTotal = (totals?.private ?? 0) + (totals?.unknown ?? 0);
  const publicTotal = totals?.public ?? 0;
  const crossTotal = totals?.cross ?? 0;
  const upSpeed = totals?.up_speed ?? 0;
  const downSpeed = totals?.down_speed ?? 0;
  const uploadingCount = totals?.uploading ?? 0;
  const moving = upSpeed > 0 || downSpeed > 0;
  const problemTotal = all.filter((row) => row.status === "problem").length;
  const checkingTotal = all.filter((row) => row.status === "checking").length;
  const privatePct = totalCount > 0 ? Math.round((privateTotal / totalCount) * 100) : 0;

  const statusCount = (wanted: StatusFilter) =>
    wanted === "all" ? byKind.length : byKind.filter((row) => row.status === wanted).length;

  const statuses = [
    { value: "all", label: "All", count: statusCount("all") },
    { value: "seeding", label: "Seeding", count: statusCount("seeding") },
    { value: "downloading", label: "Downloading", count: statusCount("downloading") },
    { value: "stopped", label: "Stopped", count: statusCount("stopped") },
    // Stays while it is the filter in use, so it can always be turned off.
    ...(checkingTotal > 0 || status === "checking"
      ? [{ value: "checking", label: "Checking", count: statusCount("checking") }]
      : []),
    { value: "problem", label: "Problems", count: statusCount("problem") },
  ];

  const kindCount = (wanted: KindFilter) =>
    wanted === "any" ? byStatus.length : byStatus.filter((row) => matchesKind(row, wanted)).length;

  const categories = [
    { value: ALL_CATEGORIES, label: "All categories" },
    ...(data.categories ?? []).map((entry) => ({
      value: entry.name || NO_CATEGORY,
      label: `${entry.name || "Uncategorized"} (${entry.count})`,
    })),
  ];

  const page = shown.slice(offset, offset + limit);
  const back = () => setOffset(0);
  const filtered =
    Boolean(needle) || status !== "all" || kind !== "any" || category !== ALL_CATEGORIES;

  const toggleKind = (target: KindFilter) => {
    setKind((current) => (current === target ? "any" : target));
    back();
  };

  const resetFilters = () => {
    setSearch("");
    setStatus("all");
    setKind("any");
    setCategory(ALL_CATEGORIES);
    back();
  };

  return (
    <div className="space-y-4">
      {data.rehearsal && (
        <Notice tone="muted" icon={IconInfoCircle}>
          Test mode is active — actions run every safety check without changing qBittorrent.
        </Notice>
      )}

      <ClientHealthWarnings client="qbittorrent" data={downloads.data} />

      {/* Overview KPI strip */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {/* Total torrents & footprint */}
        <div className="rounded-xl border border-border bg-card px-4 py-3">
          <div className="mb-1.5 font-mono text-[10px] tracking-[0.06em] text-muted-foreground uppercase">
            Torrents
          </div>
          <div className="flex items-baseline gap-2">
            <span className="font-display text-2xl font-semibold text-foreground tabular-nums">
              {totalCount}
            </span>
            <span className="font-mono text-[12px] text-muted-foreground tabular-nums">
              {formatBytes(totals?.bytes ?? 0)}
            </span>
          </div>
          <div className="mt-1 text-[11.5px] text-muted-foreground">
            {problemTotal > 0 ? (
              <button
                type="button"
                onClick={() => {
                  setStatus(status === "problem" ? "all" : "problem");
                  back();
                }}
                className="font-medium text-rose-400 underline-offset-2 hover:underline"
              >
                {problemTotal} with {problemTotal === 1 ? "error" : "errors"}
              </button>
            ) : uploadingCount > 0 ? (
              <span className="text-emerald-400/90 tabular-nums">
                {uploadingCount} actively uploading
              </span>
            ) : (
              <span>All healthy</span>
            )}
          </div>
        </div>

        {/* Private vs Public split */}
        <div className="rounded-xl border border-border bg-card px-4 py-3">
          <div className="mb-1.5 flex items-center justify-between gap-2">
            <span className="font-mono text-[10px] tracking-[0.06em] text-muted-foreground uppercase">
              Trackers
            </span>
            {Boolean(data.tracker_names) && (
              <span
                className="inline-flex items-center gap-0.5 font-mono text-[9.5px] text-emerald-400/85"
                title="Verified against Prowlarr's indexer list"
              >
                <IconShieldCheck className="size-3" />
                Prowlarr
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
            <button
              type="button"
              onClick={() => toggleKind("private")}
              className={cn(
                "inline-flex items-center gap-1 rounded font-display text-lg font-semibold tabular-nums transition-opacity",
                kind === "public" ? "opacity-45 hover:opacity-80" : "text-amber-300",
                kind === "private" && "underline decoration-amber-400/60 underline-offset-4"
              )}
              title="Filter private torrents"
            >
              <IconLock className="size-3.5 text-amber-400" />
              {privateTotal}
              <span className="font-sans text-[11px] font-normal text-muted-foreground">
                private
              </span>
            </button>
            <button
              type="button"
              onClick={() => toggleKind("public")}
              className={cn(
                "inline-flex items-center gap-1 rounded font-display text-lg font-semibold tabular-nums transition-opacity",
                kind === "private" ? "opacity-45 hover:opacity-80" : "text-sky-300",
                kind === "public" && "underline decoration-sky-400/60 underline-offset-4"
              )}
              title="Filter public torrents"
            >
              <IconWorld className="size-3.5 text-sky-400" />
              {publicTotal}
              <span className="font-sans text-[11px] font-normal text-muted-foreground">
                public
              </span>
            </button>
          </div>
          <div className="mt-2 flex h-1.5 w-full overflow-hidden rounded-full bg-white/8">
            {totalCount > 0 && (
              <>
                <div
                  className="h-full bg-amber-400/75 transition-[width] duration-300"
                  style={{ width: `${privatePct}%` }}
                />
                <div
                  className="h-full bg-sky-400/65 transition-[width] duration-300"
                  style={{ width: `${100 - privatePct}%` }}
                />
              </>
            )}
          </div>
        </div>

        {/* Cross-seeds interactive card */}
        <button
          type="button"
          onClick={() => toggleKind("cross")}
          className={cn(
            "rounded-xl border bg-card px-4 py-3 text-left transition-colors",
            kind === "cross"
              ? "border-violet-400/50 bg-violet-500/[0.08] ring-1 ring-violet-400/25"
              : "border-border hover:border-border/80 hover:bg-elevated/40"
          )}
        >
          <div className="mb-1.5 flex items-center justify-between gap-2">
            <span className="font-mono text-[10px] tracking-[0.06em] text-muted-foreground uppercase">
              Cross-seeds
            </span>
            <IconCopy
              className={cn(
                "size-3.5",
                kind === "cross" ? "text-violet-300" : "text-muted-foreground/70"
              )}
            />
          </div>
          <div className="flex items-baseline gap-1.5">
            <span
              className={cn(
                "font-display text-2xl font-semibold tabular-nums",
                crossTotal > 0 ? "text-violet-300" : "text-muted-foreground"
              )}
            >
              {crossTotal}
            </span>
            <span className="text-[11px] text-muted-foreground">
              {crossTotal === 1 ? "torrent" : "torrents"}
            </span>
          </div>
          <div className="mt-1 text-[11.5px] text-muted-foreground">
            {kind === "cross" ? "Showing cross-seeds only" : "Click to filter cross-seeds"}
          </div>
        </button>

        {/* Live transfer rate */}
        <div className="rounded-xl border border-border bg-card px-4 py-3">
          <div className="mb-1.5 flex items-center justify-between gap-2">
            <span className="font-mono text-[10px] tracking-[0.06em] text-muted-foreground uppercase">
              Transfer
            </span>
            {moving ? (
              <span className="inline-flex items-center gap-1 font-mono text-[9.5px] text-emerald-400">
                <span className="size-1.5 animate-pulse rounded-full bg-emerald-400" />
                Live
              </span>
            ) : (
              <span className="font-mono text-[9.5px] text-muted-foreground/70">Idle</span>
            )}
          </div>
          <div className="space-y-1">
            <div className="flex items-center gap-1.5 font-mono text-[13px] tabular-nums">
              <IconArrowUp
                className={cn(
                  "size-3.5 shrink-0",
                  upSpeed > 0 ? "text-emerald-400" : "text-muted-foreground/60"
                )}
              />
              <span
                className={cn(
                  upSpeed > 0 ? "font-semibold text-emerald-400" : "text-muted-foreground"
                )}
              >
                {formatSpeed(upSpeed)}
              </span>
              {uploadingCount > 0 && (
                <span className="text-[11px] text-muted-foreground">({uploadingCount})</span>
              )}
            </div>
            <div className="flex items-center gap-1.5 font-mono text-[13px] tabular-nums">
              <IconArrowDown
                className={cn(
                  "size-3.5 shrink-0",
                  downSpeed > 0 ? "text-brand-hover" : "text-muted-foreground/60"
                )}
              />
              <span
                className={cn(
                  downSpeed > 0 ? "font-semibold text-brand-hover" : "text-muted-foreground"
                )}
              >
                {formatSpeed(downSpeed)}
              </span>
            </div>
          </div>
        </div>
      </div>

      {/* Dynamically loaded Disk & Cleanup strip (from /api/downloads) */}
      <ClientDiskStrip
        client="qbittorrent"
        data={downloads.data}
        loading={downloads.isLoading}
        error={downloads.isError}
      />

      {/* Main Torrents list card */}
      <section className="overflow-hidden rounded-xl border border-border bg-card">
        {/* Unified header: title on left, search + category + sort + refresh on right */}
        <header className="flex flex-wrap items-center gap-x-3 gap-y-2.5 px-4 py-3 sm:px-5">
          <div className="flex items-center gap-2.5">
            <h2 className="font-mono text-[10px] font-semibold tracking-[0.14em] text-muted-foreground uppercase">
              {filtered
                ? `Torrents · ${shown.length} of ${all.length}`
                : `Torrents · ${all.length}`}
            </h2>
          </div>

          <div className="flex flex-1 flex-wrap items-center justify-end gap-2 max-sm:basis-full">
            <ListSearch
              value={search}
              onChange={(value) => {
                setSearch(value);
                back();
              }}
              placeholder="Search name, tracker, category, hash…"
              className="h-8 min-w-[200px] flex-1 border-border/70 bg-well/70 sm:w-auto sm:max-w-sm lg:max-w-md dark:bg-well/70"
            />
            <div className="flex items-center gap-2 max-sm:w-full">
              {(categories.length > 2 || category !== ALL_CATEGORIES) && (
                <Select
                  items={categories}
                  value={category}
                  onValueChange={(value) => {
                    setCategory((value as string) ?? ALL_CATEGORIES);
                    back();
                  }}
                >
                  <SelectTrigger
                    size="sm"
                    className="h-8 min-w-[144px] border-border/70 bg-well/70 max-sm:h-10 max-sm:min-w-0 max-sm:flex-1 dark:bg-well/70"
                    aria-label="Category"
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {categories.map((entry) => (
                      <SelectItem key={entry.value} value={entry.value}>
                        {entry.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              )}
              <Select
                items={SORTS}
                value={sort}
                onValueChange={(value) => {
                  setSort((value as SortKey) ?? "added");
                  back();
                }}
              >
                <SelectTrigger
                  size="sm"
                  className="h-8 min-w-[140px] border-border/70 bg-well/70 max-sm:h-10 max-sm:min-w-0 max-sm:flex-1 dark:bg-well/70"
                  aria-label="Sort by"
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {SORTS.map((entry) => (
                    <SelectItem key={entry.value} value={entry.value}>
                      {entry.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Button
                size="sm"
                variant="outline"
                className="h-8 shrink-0 border-border/70 bg-well/70 hover:bg-elevated max-sm:h-10 dark:bg-well/70"
                onClick={() =>
                  refresh.mutate(undefined, {
                    onError: (failure) =>
                      toast.error(errorText(failure, "qBittorrent did not answer.")),
                  })
                }
                disabled={refresh.isPending}
              >
                <IconRefresh className={cn("size-3.5", refresh.isPending && "animate-spin")} />
                <span className="max-sm:sr-only">Refresh</span>
              </Button>
            </div>
          </div>
        </header>

        {/* Balanced filter strip: status tabs on left, segmented privacy/cross-seed toggles on right */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/70 bg-well/25 px-4 py-2 sm:px-5">
          <div className="flex flex-wrap items-center gap-1">
            <FilterChips
              choices={statuses}
              value={status}
              onChange={(value) => {
                setStatus(value as StatusFilter);
                back();
              }}
            />
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {filtered && (
              <Button
                size="sm"
                variant="ghost"
                onClick={resetFilters}
                className="h-7 px-2 text-xs text-muted-foreground hover:text-foreground"
              >
                <IconX className="size-3.5" />
                Reset
              </Button>
            )}
            <div
              role="group"
              aria-label="Filter by tracker type"
              className="inline-flex flex-wrap items-center gap-0.5 rounded-lg border border-border/70 bg-well/70 p-0.5"
            >
              <KindChip
                active={kind === "private"}
                tone="warn"
                icon={IconLock}
                label="Private"
                count={kindCount("private")}
                onClick={() => toggleKind("private")}
              />
              <KindChip
                active={kind === "public"}
                tone="info"
                icon={IconWorld}
                label="Public"
                count={kindCount("public")}
                onClick={() => toggleKind("public")}
              />
              <KindChip
                active={kind === "cross"}
                tone="violet"
                icon={IconCopy}
                label="Cross-seeds"
                count={kindCount("cross")}
                onClick={() => toggleKind("cross")}
              />
            </div>
          </div>
        </div>

        <div className="border-t border-border/70">
          {shown.length === 0 ? (
            <SectionEmpty
              icon={IconSearchOff}
              title={
                all.length === 0
                  ? "qBittorrent has no torrents"
                  : needle
                    ? `No torrents match “${search.trim()}”`
                    : "No torrents match these filters"
              }
              hint={
                filtered
                  ? "Try clearing a filter or broadening your search."
                  : "Torrents added to qBittorrent will appear here."
              }
              action={
                filtered ? (
                  <Button size="sm" variant="outline" onClick={resetFilters}>
                    Reset filters
                  </Button>
                ) : undefined
              }
            />
          ) : (
            <>
              {/* Desktop column header */}
              <div className="hidden border-b border-border/70 bg-well/60 px-5 py-2.5 font-mono text-[10px] font-semibold tracking-[0.12em] text-foreground-3 uppercase lg:grid lg:grid-cols-[minmax(0,1fr)_148px_104px_124px_96px_76px] lg:items-center lg:gap-6">
                <span>Torrent</span>
                <span>Status</span>
                <span className="text-right">Size</span>
                <span className="text-right">Ratio / Up</span>
                <span className="text-right">Added</span>
                <span className="text-right">Actions</span>
              </div>

              <ul className="divide-y divide-border/70">
                {page.map((row) => (
                  <TorrentRow
                    key={row.hash}
                    torrent={row}
                    selected={open === row.hash}
                    onOpen={() => setOpen(row.hash)}
                    onDelete={setDeleting}
                  />
                ))}
              </ul>
            </>
          )}

          <ListPagination
            offset={offset}
            limit={limit}
            total={shown.length}
            count={page.length}
            onOffsetChange={setOffset}
            onLimitChange={(next) => {
              setLimit(next);
              back();
            }}
            noun="torrents"
          />
        </div>
      </section>

      <QbitTorrentSheet
        hash={open}
        listed={open ? all.find((row) => row.hash === open) : undefined}
        onClose={() => setOpen(null)}
        onOpen={setOpen}
        onDelete={setDeleting}
      />
      <QbitDeleteDialog
        torrent={deleting}
        rehearsal={Boolean(data.rehearsal)}
        onClose={() => setDeleting(null)}
        onDone={() => {
          if (!data.rehearsal && deleting?.hash === open) setOpen(null);
          setDeleting(null);
        }}
      />
    </div>
  );
}

const KIND_ACTIVE: Record<"warn" | "info" | "violet", string> = {
  warn: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  info: "border-sky-500/40 bg-sky-500/15 text-sky-300",
  violet: "border-violet-400/45 bg-violet-500/15 text-violet-200",
};

function KindChip({
  active,
  tone,
  icon: Glyph,
  label,
  count,
  onClick,
}: {
  active: boolean;
  tone: "warn" | "info" | "violet";
  icon: typeof IconLock;
  label: string;
  count: number;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={cn(
        "flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-semibold transition-colors max-sm:min-h-10",
        active
          ? KIND_ACTIVE[tone]
          : "border-transparent text-muted-foreground hover:bg-muted/50 hover:text-foreground"
      )}
    >
      <Glyph className="size-3.5 shrink-0" />
      <span>{label}</span>
      <span
        className={cn(
          "font-mono text-[10.5px] tabular-nums",
          active ? "opacity-80" : "text-muted-foreground/60"
        )}
      >
        {count}
      </span>
    </button>
  );
}

function TorrentRow({
  torrent,
  selected,
  onOpen,
  onDelete,
}: {
  torrent: QbitTorrent;
  selected: boolean;
  onOpen: () => void;
  onDelete: (torrent: QbitTorrent) => void;
}) {
  const done = torrent.progress >= 1;
  const percent = Math.floor(torrent.progress * 100);
  const tracker = torrent.tracker_name || torrent.tracker;
  const hasRatio = torrent.ratio != null && torrent.ratio >= 0;
  const goodRatio = hasRatio && (torrent.ratio ?? 0) >= 1;
  const hasUploaded = torrent.uploaded_bytes != null && torrent.uploaded_bytes > 0;
  const addedRel = torrent.added_at ? ago(torrent.added_at, { dateAfterDays: 7 }) : "—";
  // 0 is "no time left to speak of", not a duration to print.
  const eta = torrent.status === "downloading" ? (torrent.eta_seconds ?? 0) : 0;

  return (
    <li
      onClick={onOpen}
      className={cn(
        "group/row cursor-pointer px-4 py-4.5 transition-colors sm:px-5 lg:py-5",
        selected ? "bg-brand/[0.06]" : "hover:bg-white/[0.025]"
      )}
    >
      {/* Desktop structured grid row */}
      <div className="hidden lg:grid lg:grid-cols-[minmax(0,1fr)_148px_104px_124px_96px_76px] lg:items-center lg:gap-6">
        {/* Col 1: Name + progress + clean metadata line */}
        <div className="min-w-0 space-y-2.5">
          <button
            type="button"
            onClick={(event) => {
              event.stopPropagation();
              onOpen();
            }}
            className="block max-w-full rounded-sm text-left text-[14px] leading-snug font-medium [overflow-wrap:anywhere] text-foreground transition-colors group-hover/row:text-white focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
          >
            {torrent.name}
          </button>

          {!done && (
            <div
              className="h-1.5 w-full max-w-md overflow-hidden rounded-full bg-white/8"
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={percent}
              aria-label={`${torrent.name} progress`}
            >
              <div
                className={cn(
                  "h-full rounded-full transition-[width] duration-500",
                  torrent.status === "downloading"
                    ? "bg-brand-gradient-x"
                    : "bg-muted-foreground/50"
                )}
                style={{ width: `${percent}%` }}
              />
            </div>
          )}

          <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-[12px]">
            <PrivacyBadge item={torrent} />
            {(tracker || torrent.category) && (
              <span className="inline-flex min-w-0 items-center gap-2 text-muted-foreground">
                {tracker && (
                  <span
                    className="max-w-[220px] truncate font-medium text-foreground-2"
                    title={tracker}
                  >
                    {tracker}
                  </span>
                )}
                {tracker && torrent.category && (
                  <span className="text-foreground-3" aria-hidden="true">
                    ·
                  </span>
                )}
                {torrent.category && (
                  <span className="font-mono text-[11.5px] text-muted-foreground">
                    {torrent.category}
                  </span>
                )}
              </span>
            )}
            <CrossMark torrent={torrent} />
            {torrent.used_by_library && <LibraryMark />}
            {torrent.forced && <ForcedMark />}
          </div>
        </div>

        {/* Col 2: Status + live speeds */}
        <div className="flex flex-col items-start gap-1.5">
          <StatusChip torrent={torrent} size="default" />
          {(torrent.up_speed > 0 || torrent.down_speed > 0) && (
            <div className="flex flex-wrap items-center gap-x-2.5 font-mono text-[11.5px] tabular-nums">
              {torrent.up_speed > 0 && (
                <span className="inline-flex items-center gap-0.5 font-medium text-emerald-400">
                  <IconArrowUp className="size-3" />
                  {formatSpeed(torrent.up_speed)}
                </span>
              )}
              {torrent.down_speed > 0 && (
                <span className="inline-flex items-center gap-0.5 font-medium text-brand-hover">
                  <IconArrowDown className="size-3" />
                  {formatSpeed(torrent.down_speed)}
                </span>
              )}
            </div>
          )}
        </div>

        {/* Col 3: Size (+ % / ETA if incomplete) */}
        <div className="text-right font-mono tabular-nums">
          <div className="text-[13px] text-foreground-2">{formatBytes(torrent.size_bytes)}</div>
          {!done && (
            <div className="mt-1 text-[11px] text-muted-foreground">
              {percent}%{eta ? ` · ${formatDuration(eta)}` : ""}
            </div>
          )}
        </div>

        {/* Col 4: Ratio / Uploaded */}
        <div className="text-right font-mono tabular-nums">
          <div
            className={cn(
              "text-[13px]",
              goodRatio
                ? "font-semibold text-emerald-400"
                : hasRatio && (torrent.ratio ?? 0) > 0
                  ? "text-foreground-2"
                  : "text-muted-foreground/70"
            )}
          >
            {hasRatio ? torrent.ratio!.toFixed(2) : "—"}
          </div>
          {hasUploaded && (
            <div className="mt-1 text-[11.5px] text-muted-foreground">
              ↑ {formatBytes(torrent.uploaded_bytes!)}
            </div>
          )}
        </div>

        {/* Col 5: Added */}
        <div
          className="text-right font-mono text-[12px] text-muted-foreground tabular-nums"
          title={torrent.added_at ? dateTime(torrent.added_at) : undefined}
        >
          {addedRel}
        </div>

        {/* Col 6: Compact Actions */}
        <TorrentRowActions torrent={torrent} onInspect={onOpen} onDelete={onDelete} />
      </div>

      {/* Mobile & tablet compact card layout */}
      <div className="space-y-3 lg:hidden">
        <div className="flex items-start gap-2.5">
          <button
            type="button"
            onClick={(event) => {
              event.stopPropagation();
              onOpen();
            }}
            className="min-w-0 flex-1 rounded-sm text-left text-[14px] leading-snug font-medium [overflow-wrap:anywhere] text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
          >
            {torrent.name}
          </button>
          <TorrentRowActions torrent={torrent} onInspect={onOpen} onDelete={onDelete} />
        </div>

        {!done && (
          <div
            className="h-1.5 w-full overflow-hidden rounded-full bg-white/8"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={percent}
            aria-label={`${torrent.name} progress`}
          >
            <div
              className={cn(
                "h-full rounded-full transition-[width] duration-500",
                torrent.status === "downloading" ? "bg-brand-gradient-x" : "bg-muted-foreground/50"
              )}
              style={{ width: `${percent}%` }}
            />
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2">
          <PrivacyBadge item={torrent} />
          <StatusChip torrent={torrent} size="default" />
          <CrossMark torrent={torrent} />
          {torrent.used_by_library && <LibraryMark />}
          {torrent.forced && <ForcedMark />}
        </div>

        <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 font-mono text-[12px] text-muted-foreground tabular-nums">
          <span className="text-foreground-2">
            {done
              ? formatBytes(torrent.size_bytes)
              : `${percent}% of ${formatBytes(torrent.size_bytes)}`}
          </span>
          {!done && eta > 0 && <span>{formatDuration(eta)} left</span>}
          {tracker && (
            <span className="font-sans font-medium [overflow-wrap:anywhere] text-foreground-2">
              {tracker}
            </span>
          )}
          {torrent.category && (
            <span className="rounded-md border border-border/70 bg-well/80 px-2 py-0.5 text-[11px]">
              {torrent.category}
            </span>
          )}
          {hasRatio && (
            <span className={goodRatio ? "font-semibold text-emerald-400" : undefined}>
              R {torrent.ratio!.toFixed(2)}
            </span>
          )}
          {hasUploaded && <span>↑ {formatBytes(torrent.uploaded_bytes!)}</span>}
          {torrent.up_speed > 0 && (
            <span className="inline-flex items-center gap-0.5 font-semibold text-emerald-400">
              <IconArrowUp className="size-3" />
              {formatSpeed(torrent.up_speed)}
            </span>
          )}
          {torrent.down_speed > 0 && (
            <span className="inline-flex items-center gap-0.5 font-semibold text-brand-hover">
              <IconArrowDown className="size-3" />
              {formatSpeed(torrent.down_speed)}
            </span>
          )}
          {torrent.added_at && <span title={dateTime(torrent.added_at)}>{addedRel}</span>}
        </div>
      </div>
    </li>
  );
}
