import { useState } from "react";
import { toast } from "sonner";
import type { UseQueryResult } from "@tanstack/react-query";
import {
  IconAlertTriangle,
  IconCheck,
  IconHistory,
  IconLoader2,
  IconPackage,
  IconRefresh,
  IconRotateClockwise,
  IconX,
} from "@tabler/icons-react";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { SectionEmpty } from "@/components/layout/section-card";
import { ListPagination, ListSearch } from "@/components/layout/list-controls";
import { ToneChip } from "@/components/integrations/library-bits";
import { HeldOnRemote } from "@/components/integrations/sabnzbd-bits";
import { sayDone } from "@/components/integrations/sabnzbd-vocab";
import { ConfirmDialog } from "@/components/transfers/confirm-dialog";
import { useSabForget, useSabRetry } from "@/hooks/useSabnzbd";
import { errorText } from "@/lib/api-error";
import type { DownloadItem, DownloadsOverview } from "@/lib/downloads-types";
import type { SabHistory, SabHistoryRow } from "@/lib/sabnzbd-types";
import { ago, dateTime } from "@/lib/time";
import { formatBytes, formatDuration } from "@/lib/units";

/**
 * SABnzbd's History list styled to match qBittorrent's Torrents table:
 * unified search/filter header, aligned desktop columns, airy full-bleed rows,
 * and compact icon actions.
 */
export function SabnzbdHistoryPanel({
  history,
  downloads,
  view,
  onViewChange,
  search,
  onSearchChange,
  needle,
  start,
  onStartChange,
  limit,
  onLimitChange,
}: {
  history: UseQueryResult<SabHistory>;
  downloads: DownloadsOverview | undefined;
  view: "all" | "failed";
  onViewChange: (view: "all" | "failed") => void;
  search: string;
  onSearchChange: (search: string) => void;
  needle: string;
  start: number;
  onStartChange: (start: number) => void;
  limit: number;
  onLimitChange: (limit: number) => void;
}) {
  const [forgetting, setForgetting] = useState<SabHistoryRow | null>(null);
  const forget = useSabForget();
  const data = history.data;

  // The search and the filters stay up while the list loads and when it does
  // not, so a search that failed can still be changed or cleared.
  const loading = history.isLoading && !data;
  const failed = !loading && (history.isError || !data || data.state !== "ok");
  const listed = loading || failed ? undefined : data;
  const rows = listed?.rows ?? [];
  const total = listed?.total ?? 0;
  const held = new Map<string, DownloadItem>(
    (downloads?.items ?? []).map((item) => [item.key, item])
  );
  const filtered = Boolean(needle) || view !== "all";

  const runForget = async (row: SabHistoryRow) => {
    try {
      sayDone(await forget.mutateAsync(row.id));
    } catch (failure) {
      toast.error(errorText(failure, "SABnzbd did not remove it from history."));
    }
  };

  return (
    <>
      <section className="overflow-hidden rounded-xl border border-border bg-card">
        {/* Unified header: title on left, search + segmented filter + refresh on right */}
        <header className="flex flex-wrap items-center gap-x-3 gap-y-2.5 px-4 py-3 sm:px-5">
          <h2 className="font-mono text-[10px] font-semibold tracking-[0.14em] text-muted-foreground uppercase">
            {listed ? `History · ${total}` : "History"}
          </h2>

          <div className="flex flex-1 flex-wrap items-center justify-end gap-2 max-sm:basis-full">
            <ListSearch
              value={search}
              onChange={onSearchChange}
              placeholder="Search history…"
              className="h-8 min-w-[200px] flex-1 border-border/70 bg-well/70 sm:w-auto sm:max-w-sm lg:max-w-md dark:bg-well/70"
            />

            <div className="flex items-center gap-2 max-sm:w-full">
              {filtered && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    onSearchChange("");
                    onViewChange("all");
                  }}
                  className="h-8 px-2 text-xs text-muted-foreground hover:text-foreground"
                >
                  <IconX className="size-3.5" />
                  Reset
                </Button>
              )}

              <div
                role="group"
                aria-label="Filter history"
                className="inline-flex items-center gap-0.5 rounded-lg border border-border/70 bg-well/70 p-0.5"
              >
                <button
                  type="button"
                  onClick={() => onViewChange("all")}
                  aria-pressed={view === "all"}
                  className={cn(
                    "rounded-md border px-2.5 py-1 text-xs font-semibold transition-colors max-sm:min-h-9",
                    view === "all"
                      ? "border-brand/35 bg-brand/15 text-brand-foreground"
                      : "border-transparent text-muted-foreground hover:bg-muted/50 hover:text-foreground"
                  )}
                >
                  All
                </button>
                <button
                  type="button"
                  onClick={() => onViewChange("failed")}
                  aria-pressed={view === "failed"}
                  className={cn(
                    "rounded-md border px-2.5 py-1 text-xs font-semibold transition-colors max-sm:min-h-9",
                    view === "failed"
                      ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                      : "border-transparent text-muted-foreground hover:bg-muted/50 hover:text-foreground"
                  )}
                >
                  Failed
                </button>
              </div>

              <Button
                size="sm"
                variant="outline"
                className="h-8 shrink-0 border-border/70 bg-well/70 hover:bg-elevated max-sm:ml-auto max-sm:h-10 dark:bg-well/70"
                onClick={() => history.refetch()}
                disabled={history.isFetching}
              >
                <IconRefresh className={cn("size-3.5", history.isFetching && "animate-spin")} />
                <span className="max-sm:sr-only">Refresh</span>
              </Button>
            </div>
          </div>
        </header>

        <div className="border-t border-border/70">
          {loading ? (
            <div className="space-y-2 p-4 sm:p-5">
              {Array.from({ length: 5 }).map((_, i) => (
                <Skeleton key={i} className="h-16 w-full rounded-xl" />
              ))}
            </div>
          ) : failed ? (
            <SectionEmpty
              icon={IconAlertTriangle}
              title="History did not load"
              hint={
                (data && data.state !== "ok" && data.message) ||
                errorText(history.error, "SABnzbd did not answer. Try again in a moment.")
              }
              action={
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => history.refetch()}
                  disabled={history.isFetching}
                >
                  {history.isFetching ? (
                    <IconLoader2 className="size-3.5 animate-spin" />
                  ) : (
                    <IconRefresh className="size-3.5" />
                  )}
                  Retry
                </Button>
              }
            />
          ) : rows.length === 0 ? (
            <SectionEmpty
              icon={IconHistory}
              title={
                needle
                  ? `No history matches “${needle}”`
                  : view === "failed"
                    ? "No failed jobs"
                    : "History is empty"
              }
              hint={
                needle || view === "failed"
                  ? "Try clearing your filter or search."
                  : "Completed and failed SABnzbd jobs appear here."
              }
              action={
                filtered ? (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      onSearchChange("");
                      onViewChange("all");
                    }}
                  >
                    Reset filters
                  </Button>
                ) : undefined
              }
            />
          ) : (
            <>
              {/* Desktop column header */}
              <div className="hidden border-b border-border/70 bg-well/60 px-5 py-2.5 font-mono text-[10px] font-semibold tracking-[0.12em] text-foreground-3 uppercase lg:grid lg:grid-cols-[minmax(0,1fr)_132px_104px_108px_108px_84px] lg:items-center lg:gap-6">
                <span>Job</span>
                <span>Status</span>
                <span className="text-right">Size</span>
                <span className="text-right">Duration</span>
                <span className="text-right">Finished</span>
                <span className="text-right">Actions</span>
              </div>

              <ul className={cn("divide-y divide-border/70", history.isFetching && "opacity-70")}>
                {rows.map((row) => (
                  <HistoryRow
                    key={row.id}
                    row={row}
                    held={held.get(row.key)}
                    onForget={() => setForgetting(row)}
                    forgetting={forget.isPending && forget.variables === row.id}
                  />
                ))}
              </ul>
            </>
          )}

          <ListPagination
            offset={start}
            limit={limit}
            total={total}
            count={rows.length}
            onOffsetChange={onStartChange}
            onLimitChange={onLimitChange}
            noun="jobs"
          />
        </div>
      </section>

      <ConfirmDialog
        open={forgetting !== null}
        onOpenChange={(open) => !open && setForgetting(null)}
        title="Remove from SABnzbd history?"
        description={
          <>
            <span className="font-medium [overflow-wrap:anywhere] text-foreground">
              {forgetting?.name}
            </span>{" "}
            will be removed from SABnzbd&apos;s history list. No files are deleted from disk.
          </>
        }
        confirmLabel="Remove"
        destructive={false}
        onConfirm={() => forgetting && runForget(forgetting)}
      />
    </>
  );
}

function HistoryRow({
  row,
  held,
  onForget,
  forgetting,
}: {
  row: SabHistoryRow;
  held: DownloadItem | undefined;
  onForget: () => void;
  forgetting: boolean;
}) {
  const retry = useSabRetry();
  const runRetry = async () => {
    try {
      sayDone(await retry.mutateAsync(row.id));
    } catch (failure) {
      toast.error(errorText(failure, "SABnzbd did not retry it."));
    }
  };

  const when = row.completed_at ?? row.added_at;
  const whenRel = when ? ago(when, { dateAfterDays: 7 }) : "—";
  const category = row.category && row.category !== "*" ? row.category : "";
  const statusChip =
    row.phase === "done" ? (
      <ToneChip tone="ok" icon={IconCheck} label="Completed" size="default" />
    ) : row.phase === "failed" ? (
      <ToneChip tone="crit" icon={IconAlertTriangle} label="Failed" size="default" />
    ) : (
      <ToneChip tone="warn" icon={IconPackage} label={row.status || "Working"} size="default" />
    );

  const actions = (
    <div className="flex shrink-0 items-center justify-end gap-1.5">
      {row.can_retry && (
        <Button
          size="icon-sm"
          variant="ghost"
          className="size-7 text-muted-foreground hover:bg-muted/70 hover:text-foreground max-lg:size-9"
          onClick={runRetry}
          disabled={retry.isPending}
          title="Retry download"
          aria-label={`Retry ${row.name}`}
        >
          {retry.isPending ? (
            <IconLoader2 className="size-3.5 animate-spin" />
          ) : (
            <IconRotateClockwise className="size-3.5" />
          )}
        </Button>
      )}
      {row.phase !== "working" && (
        <Button
          size="icon-sm"
          variant="ghost"
          className="size-7 text-muted-foreground hover:bg-muted/70 hover:text-foreground max-lg:size-9"
          onClick={onForget}
          disabled={forgetting}
          title="Remove from history (keeps files)"
          aria-label={`Remove ${row.name} from history`}
        >
          {forgetting ? (
            <IconLoader2 className="size-3.5 animate-spin" />
          ) : (
            <IconX className="size-3.5" />
          )}
        </Button>
      )}
    </div>
  );

  return (
    <li className="px-4 py-4.5 transition-colors hover:bg-white/[0.025] sm:px-5 lg:py-5">
      {/* Desktop structured row */}
      <div className="hidden lg:grid lg:grid-cols-[minmax(0,1fr)_132px_104px_108px_108px_84px] lg:items-center lg:gap-6">
        <div className="min-w-0 space-y-2">
          <div className="text-[14px] leading-snug font-medium [overflow-wrap:anywhere] text-foreground">
            {row.name}
          </div>
          {(category || row.doing || held) && (
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[12px] text-muted-foreground">
              {category && <span className="font-mono text-[11.5px]">{category}</span>}
              {row.doing && <span>{row.doing}</span>}
              <HeldOnRemote item={held} />
            </div>
          )}
          {row.fail_message && (
            <p className="text-[12px] [overflow-wrap:anywhere] text-rose-300">{row.fail_message}</p>
          )}
        </div>

        <div>{statusChip}</div>

        <div className="text-right font-mono text-[13px] text-foreground-2 tabular-nums">
          {row.bytes > 0 ? formatBytes(row.bytes) : "—"}
        </div>

        <div className="text-right font-mono text-[12.5px] text-muted-foreground tabular-nums">
          {row.took_seconds != null && row.phase === "done"
            ? formatDuration(row.took_seconds)
            : "—"}
        </div>

        <div
          className="text-right font-mono text-[12px] text-muted-foreground tabular-nums"
          title={when ? dateTime(when) : undefined}
        >
          {whenRel}
        </div>

        {actions}
      </div>

      {/* Mobile & tablet stacked row */}
      <div className="space-y-2.5 lg:hidden">
        <div className="flex items-start gap-2.5">
          <span className="min-w-0 flex-1 text-[14px] leading-snug font-medium [overflow-wrap:anywhere] text-foreground">
            {row.name}
          </span>
          {actions}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {statusChip}
          {category && (
            <span className="font-mono text-[11.5px] text-muted-foreground">{category}</span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[12px] text-muted-foreground tabular-nums">
          {row.bytes > 0 && <span className="text-foreground-2">{formatBytes(row.bytes)}</span>}
          {row.took_seconds != null && row.phase === "done" && (
            <span>{formatDuration(row.took_seconds)}</span>
          )}
          {when && <span title={dateTime(when)}>{whenRel}</span>}
          {row.doing && <span className="font-sans">{row.doing}</span>}
        </div>

        {row.fail_message && (
          <p className="text-[12px] [overflow-wrap:anywhere] text-rose-300">{row.fail_message}</p>
        )}

        <HeldOnRemote item={held} />
      </div>
    </li>
  );
}
