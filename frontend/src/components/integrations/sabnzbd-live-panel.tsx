import { useState } from "react";
import type { UseQueryResult } from "@tanstack/react-query";
import {
  IconAlertTriangle,
  IconChevronRight,
  IconCircleCheck,
  IconDownload,
  IconInfoCircle,
  IconPackage,
  IconPlayerPause,
} from "@tabler/icons-react";
import { Skeleton } from "@/components/ui/skeleton";
import {
  ClientDiskStrip,
  ClientHealthWarnings,
} from "@/components/integrations/download-client-panel";
import { Notice, ToneChip } from "@/components/integrations/library-bits";
import { SabUnavailable } from "@/components/integrations/sabnzbd-bits";
import { SabnzbdHistoryPanel } from "@/components/integrations/sabnzbd-history-panel";
import { sabSize } from "@/components/integrations/sabnzbd-vocab";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { useDownloads } from "@/hooks/useDownloads";
import { useSabHistory, useSabLive } from "@/hooks/useSabnzbd";
import { errorText } from "@/lib/api-error";
import type { SabHistory, SabHistoryRow, SabLive, SabQueueJob } from "@/lib/sabnzbd-types";
import { formatBytes, formatDuration, formatSpeed } from "@/lib/units";
import { cn } from "@/lib/utils";

/**
 * SABnzbd's unified Downloads view (matching qBittorrent's layout): 4 overview
 * KPI tiles, progressive Disk & cleanup strip, conditional Active queue card,
 * and structured History list — each source loading independently in parallel.
 */
export function SabnzbdLivePanel({
  onOpenSettings,
  onOpenProblems,
}: {
  onOpenSettings: () => void;
  onOpenProblems: () => void;
}) {
  const [view, setView] = useState<"all" | "failed">("all");
  const [search, setSearch] = useState("");
  const [limit, setLimit] = useState(25);
  const needle = useDebouncedValue(search.trim(), 350);
  // A page belongs to the search it was reached under. A new search starts
  // from the top once it has settled, and not a request sooner.
  const [page, setPage] = useState({ start: 0, needle });
  const start = page.needle === needle ? page.start : 0;
  const setStart = (next: number) => setPage({ start: next, needle });

  const live = useSabLive();
  const downloads = useDownloads();
  const history = useSabHistory({ start, limit, search: needle, failed: view === "failed" });
  const data = live.data;

  // The last job on this page went: step back to the last page that has one.
  const total =
    history.isPlaceholderData || history.data?.state !== "ok" ? null : (history.data.total ?? 0);
  const lastStart = total == null ? null : Math.max(0, Math.floor((total - 1) / limit) * limit);
  if (lastStart != null && start > lastStart) setStart(lastStart);

  if (!live.isLoading && (live.isError || !data || data.state !== "ok")) {
    return (
      <SabUnavailable
        state={data?.state}
        message={data?.message ?? errorText(live.error, "")}
        onOpenSettings={onOpenSettings}
      />
    );
  }

  // One list of children whether or not the queue has answered yet, so History
  // keeps its place, and with it what is open or under way in it.
  return (
    <div className="space-y-4">
      {history.data?.rehearsal && (
        <Notice tone="muted" icon={IconInfoCircle}>
          Test mode is active — actions run every safety check without changing SABnzbd.
        </Notice>
      )}

      {data && <ClientHealthWarnings client="sabnzbd" data={downloads.data} />}

      {data ? (
        <LiveTiles data={data} history={history} onOpenProblems={onOpenProblems} />
      ) : (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          {Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="h-[88px] w-full rounded-xl" />
          ))}
        </div>
      )}

      {/* Shared progressive Disk & Cleanup strip (from /api/downloads) */}
      <ClientDiskStrip
        client="sabnzbd"
        data={downloads.data}
        loading={downloads.isLoading}
        error={downloads.isError}
      />

      {data && <ActiveQueue data={data} />}

      {/* Structured History table/list */}
      <SabnzbdHistoryPanel
        history={history}
        downloads={downloads.data}
        view={view}
        onViewChange={(next) => {
          setView(next);
          setStart(0);
        }}
        search={search}
        onSearchChange={setSearch}
        needle={needle}
        start={start}
        onStartChange={setStart}
        limit={limit}
        onLimitChange={(next) => {
          setLimit(next);
          setStart(0);
        }}
      />
    </div>
  );
}

function queueOf(data: SabLive) {
  const jobs = data.jobs ?? [];
  const working = data.working ?? [];
  const downloading = !data.paused && jobs.some((job) => job.phase === "downloading");
  return { jobs, working, downloading };
}

/** Overview KPI strip (4 cards matching qBittorrent). */
function LiveTiles({
  data,
  history,
  onOpenProblems,
}: {
  data: SabLive;
  history: UseQueryResult<SabHistory>;
  onOpenProblems: () => void;
}) {
  const { jobs, working, downloading } = queueOf(data);
  const warnings = data.warnings ?? 0;

  const headline = data.paused
    ? "Paused"
    : downloading
      ? formatSpeed(data.speed_bytes)
      : working.length
        ? "Unpacking"
        : jobs.length
          ? data.status || "Waiting"
          : "Idle";

  const statusMeta = [
    jobs.length > 0 && `${formatBytes(data.left_bytes)} left`,
    downloading && data.time_left_seconds ? `ETA ${formatDuration(data.time_left_seconds)}` : null,
    data.paused && data.resumes_in_seconds
      ? `resumes in ${formatDuration(data.resumes_in_seconds)}`
      : null,
    working.length > 0 && `${working.length} unpacking`,
  ].filter(Boolean);

  const sizes = history.data?.sizes;
  const totalDownloaded = sabSize(sizes?.total);
  const subDownloaded = [
    sabSize(sizes?.day) && `${sabSize(sizes?.day)} today`,
    sabSize(sizes?.month) && `${sabSize(sizes?.month)} this month`,
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      {/* Card 1: Status & live speed */}
      <div className="rounded-xl border border-border bg-card px-4 py-3">
        <div className="mb-1.5 flex items-center justify-between gap-2">
          <span className="font-mono text-[10px] tracking-[0.06em] text-muted-foreground uppercase">
            Status
          </span>
          {data.version && (
            <span className="font-mono text-[10px] text-muted-foreground/80">v{data.version}</span>
          )}
        </div>
        <div className="flex items-baseline gap-1.5">
          <span
            className={cn(
              "inline-flex items-center gap-1.5 font-display text-2xl font-semibold tabular-nums",
              data.paused
                ? "text-amber-400"
                : downloading
                  ? "text-brand-hover"
                  : working.length
                    ? "text-amber-300"
                    : "text-foreground"
            )}
          >
            {data.paused ? (
              <IconPlayerPause className="size-4.5 shrink-0" />
            ) : downloading ? (
              <IconDownload className="size-4.5 shrink-0" />
            ) : null}
            {headline}
          </span>
        </div>
        <div className="mt-1 truncate text-[11.5px] text-muted-foreground">
          {statusMeta.length > 0 ? statusMeta.join(" · ") : "Queue empty"}
        </div>
      </div>

      {/* Card 2: Downloaded volume */}
      <div className="rounded-xl border border-border bg-card px-4 py-3">
        <div className="mb-1.5 font-mono text-[10px] tracking-[0.06em] text-muted-foreground uppercase">
          Downloaded
        </div>
        {history.isLoading && !sizes ? (
          <div className="space-y-2 pt-0.5">
            <Skeleton className="h-6 w-24" />
            <Skeleton className="h-3.5 w-32" />
          </div>
        ) : (
          <>
            <div className="flex items-baseline gap-1.5">
              <span className="font-display text-2xl font-semibold text-foreground tabular-nums">
                {totalDownloaded || "—"}
              </span>
              {totalDownloaded && <span className="text-[11px] text-muted-foreground">total</span>}
            </div>
            <div className="mt-1 truncate font-mono text-[11px] text-muted-foreground tabular-nums">
              {subDownloaded || "No recent downloads"}
            </div>
          </>
        )}
      </div>

      {/* Card 3: Free space on temp/incomplete disk */}
      <div className="rounded-xl border border-border bg-card px-4 py-3">
        <div className="mb-1.5 font-mono text-[10px] tracking-[0.06em] text-muted-foreground uppercase">
          Free space
        </div>
        <div className="flex items-baseline gap-1.5">
          <span className="font-display text-2xl font-semibold text-foreground tabular-nums">
            {data.free_bytes != null ? formatBytes(data.free_bytes) : "—"}
          </span>
        </div>
        <div className="mt-1 truncate text-[11.5px] text-muted-foreground">
          {data.speed_limit_bytes
            ? `Limit: ${formatSpeed(data.speed_limit_bytes)}`
            : "Incomplete folder volume"}
        </div>
      </div>

      {/* Card 4: Interactive Warnings / Health tile -> jumps to Problems */}
      <button
        type="button"
        onClick={onOpenProblems}
        className={cn(
          "group rounded-xl border bg-card px-4 py-3 text-left transition-colors",
          warnings > 0
            ? "border-amber-400/35 bg-amber-400/[0.05] hover:border-amber-400/55 hover:bg-amber-400/[0.09]"
            : "border-border hover:border-border/80 hover:bg-elevated/40"
        )}
      >
        <div className="mb-1.5 flex items-center justify-between gap-2">
          <span className="font-mono text-[10px] tracking-[0.06em] text-muted-foreground uppercase">
            Warnings
          </span>
          {warnings > 0 ? (
            <IconAlertTriangle className="size-3.5 text-amber-400" />
          ) : (
            <IconCircleCheck className="size-3.5 text-emerald-400/80" />
          )}
        </div>
        <div className="flex items-baseline gap-1.5">
          <span
            className={cn(
              "font-display text-2xl font-semibold tabular-nums",
              warnings > 0 ? "text-amber-400" : "text-emerald-400"
            )}
          >
            {warnings > 0 ? warnings : "Clean"}
          </span>
          {warnings > 0 && (
            <span className="text-[11px] text-muted-foreground">
              {warnings === 1 ? "warning" : "warnings"}
            </span>
          )}
        </div>
        <div className="mt-1 inline-flex items-center gap-0.5 text-[11.5px] text-muted-foreground group-hover:text-foreground">
          <span>{warnings > 0 ? "View in Problems" : "Open Problems"}</span>
          <IconChevronRight className="size-3.5 transition-transform group-hover:translate-x-0.5" />
        </div>
      </button>
    </div>
  );
}

/** Active Queue & Unpacking card: only shown when something is active. */
function ActiveQueue({ data }: { data: SabLive }) {
  const { jobs, working, downloading } = queueOf(data);
  // The queue can hold more jobs than the server lists here.
  const waiting = Math.max(jobs.length, data.waiting ?? 0);
  const activeCount = waiting + working.length;
  const more = waiting - jobs.length;
  if (activeCount === 0) return null;

  return (
    <section className="overflow-hidden rounded-xl border border-border bg-card">
      <header className="flex items-center justify-between gap-3 px-4 py-3 sm:px-5">
        <h2 className="font-mono text-[10px] font-semibold tracking-[0.14em] text-muted-foreground uppercase">
          Active queue · {activeCount}
        </h2>
        {downloading && (
          <span className="inline-flex items-center gap-1.5 font-mono text-[11px] font-medium text-brand-hover tabular-nums">
            <span className="size-1.5 animate-pulse rounded-full bg-brand-hover" />
            {formatSpeed(data.speed_bytes)}
          </span>
        )}
      </header>

      <ul className="divide-y divide-border/70 border-t border-border/70">
        {working.map((row) => (
          <WorkingRow key={row.id} row={row} />
        ))}
        {jobs.map((job) => (
          <QueueRow key={job.id} job={job} paused={Boolean(data.paused)} />
        ))}
        {more > 0 && (
          <li className="px-4 py-3 text-[12.5px] text-muted-foreground sm:px-5">
            +{more} more waiting in the queue
          </li>
        )}
      </ul>
    </section>
  );
}

function QueueRow({ job, paused }: { job: SabQueueJob; paused: boolean }) {
  const active = job.phase === "downloading" && !paused;
  const done = Math.max(0, job.total_bytes - job.left_bytes);
  const percent = Math.floor(job.percent);

  return (
    <li className="space-y-2.5 px-4 py-4 sm:px-5">
      <div className="flex items-start gap-3">
        <span className="min-w-0 flex-1 text-[14px] leading-snug font-medium [overflow-wrap:anywhere] text-foreground">
          {job.name}
        </span>
        <span
          className={cn(
            "shrink-0 font-mono text-[13px] font-semibold tabular-nums",
            active ? "text-brand-hover" : "text-muted-foreground"
          )}
        >
          {percent}%
        </span>
      </div>
      <div
        className="h-1.5 w-full overflow-hidden rounded-full bg-white/8"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        aria-label={`${job.name} progress`}
      >
        <div
          className={cn(
            "h-full rounded-full transition-[width] duration-500",
            active ? "bg-brand-gradient-x" : "bg-muted-foreground/50"
          )}
          style={{ width: `${job.percent}%` }}
        />
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-muted-foreground">
        <span className={cn(!active && "font-medium text-foreground-2")}>
          {paused && job.phase === "downloading" ? "Paused" : job.status}
        </span>
        <span className="font-mono tabular-nums">
          {formatBytes(done)} / {formatBytes(job.total_bytes)}
        </span>
        {active && job.time_left_seconds != null && job.time_left_seconds > 0 && (
          <span className="font-mono tabular-nums">
            ETA {formatDuration(job.time_left_seconds)}
          </span>
        )}
        {job.unpacking && <span className="font-mono">unpacked {job.unpacking}</span>}
        {job.category && job.category !== "*" && (
          <span className="font-mono text-[11.5px]">{job.category}</span>
        )}
        {job.priority && job.priority !== "Normal" && <span>{job.priority} priority</span>}
      </div>
    </li>
  );
}

function WorkingRow({ row }: { row: SabHistoryRow }) {
  return (
    <li className="space-y-1.5 px-4 py-4 sm:px-5">
      <div className="flex items-start gap-3">
        <span className="min-w-0 flex-1 text-[14px] leading-snug font-medium [overflow-wrap:anywhere] text-foreground">
          {row.name}
        </span>
        <ToneChip tone="warn" icon={IconPackage} label={row.status} size="default" />
      </div>
      <p className="text-[12px] text-muted-foreground">
        {[
          row.doing,
          row.bytes > 0 ? formatBytes(row.bytes) : "",
          row.category !== "*" ? row.category : "",
        ]
          .filter(Boolean)
          .join(" · ") || "Finished downloading — checking and unpacking."}
      </p>
    </li>
  );
}
