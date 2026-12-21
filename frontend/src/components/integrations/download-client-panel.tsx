import { Link } from "@tanstack/react-router";
import { IconAlertTriangle, IconChevronRight, IconDatabase } from "@tabler/icons-react";
import { Skeleton } from "@/components/ui/skeleton";
import type { DownloadItem, DownloadsOverview } from "@/lib/downloads-types";
import { ago, dateTime } from "@/lib/time";
import { formatBytes } from "@/lib/units";
import { cn } from "@/lib/utils";

type ClientId = "qbittorrent" | "sabnzbd";

function sumBytes(items: DownloadItem[], pick: (item: DownloadItem) => number): number {
  return items.reduce((total, item) => total + pick(item), 0);
}

/**
 * Non-fatal health warnings for a download client (e.g. unmeasured paths or
 * stale scan), shown at the top of the client's main page only when present.
 */
export function ClientHealthWarnings({
  client,
  data,
}: {
  client: ClientId;
  data: DownloadsOverview | undefined;
}) {
  const warnings = (data?.health ?? []).filter(
    (entry) => entry.client === client && entry.kind !== "down"
  );
  if (warnings.length === 0) return null;

  return (
    <>
      {warnings.map((warning) => (
        <div
          key={warning.kind}
          className="flex items-start gap-3 rounded-xl border border-amber-400/30 bg-amber-400/[0.06] px-4 py-3 text-[13px]"
        >
          <IconAlertTriangle className="mt-0.5 size-4 shrink-0 text-amber-400" />
          <div className="min-w-0">
            <p className="font-semibold text-foreground">{warning.title}</p>
            <p className="text-muted-foreground">{warning.text}</p>
          </div>
        </div>
      ))}
    </>
  );
}

/**
 * Compact disk & cleanup summary strip shared by qBittorrent and SABnzbd.
 * Loaded asynchronously from `/api/downloads` so it never blocks the live
 * client view; renders immediately if cached or fills in cleanly once ready.
 */
export function ClientDiskStrip({
  client,
  data,
  loading,
  error,
}: {
  client: ClientId;
  data: DownloadsOverview | undefined;
  loading: boolean;
  error: boolean;
}) {
  if (loading && !data) {
    return (
      <div className="flex flex-wrap items-center gap-4 rounded-xl border border-border bg-card px-4 py-3">
        <Skeleton className="h-4 w-24" />
        <Skeleton className="h-4 w-32" />
        <Skeleton className="h-4 w-28" />
        <Skeleton className="h-4 w-28" />
        <Skeleton className="ml-auto h-4 w-36" />
      </div>
    );
  }
  if (error || !data) return null;

  const mine = data.items.filter((item) => item.client === client);
  const by = (state: DownloadItem["state"]) => mine.filter((item) => item.state === state);
  const leftover = [...by("leftover"), ...by("stuck")];
  const library = by("library");
  const fourth = client === "qbittorrent" ? [...by("private"), ...by("unchecked")] : by("busy");

  const totalBytes = sumBytes(mine, (item) => item.bytes);
  const leftoverBytes = sumBytes(leftover, (item) => item.frees_bytes);
  const libraryBytes = sumBytes(library, (item) => item.bytes);
  const fourthBytes = sumBytes(fourth, (item) => item.bytes);

  return (
    <div className="flex flex-wrap items-center gap-x-5 gap-y-2.5 rounded-xl border border-border bg-card px-4 py-3 text-[12.5px]">
      <span className="inline-flex items-center gap-1.5 font-mono text-[10px] font-semibold tracking-[0.12em] text-muted-foreground uppercase">
        <IconDatabase className="size-3.5 text-muted-foreground/80" />
        Disk
      </span>

      {data.measured_at ? (
        <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5">
          <DiskMetric
            label="On disk"
            value={formatBytes(totalBytes)}
            count={mine.length}
            tone="default"
          />
          <DiskMetric
            label="Leftover"
            value={formatBytes(leftoverBytes)}
            count={leftover.length}
            tone={leftover.length > 0 ? "warn" : "muted"}
          />
          <DiskMetric
            label="In library"
            value={formatBytes(libraryBytes)}
            count={library.length}
            tone="ok"
          />
          <DiskMetric
            label={client === "qbittorrent" ? "Private kept" : "Busy"}
            value={formatBytes(fourthBytes)}
            count={fourth.length}
            tone="muted"
          />
        </div>
      ) : (
        <span className="text-muted-foreground">
          Folders not measured yet — leftover breakdown will appear after the first scan.
        </span>
      )}

      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 sm:ml-auto">
        {data.measured_at && (
          <span
            className="font-mono text-[11px] text-muted-foreground tabular-nums"
            title={dateTime(data.measured_at)}
          >
            Measured {ago(data.measured_at) || "just now"}
          </span>
        )}
        <Link
          to="/remote-space"
          search={{ tab: "downloads" }}
          className="inline-flex items-center gap-0.5 rounded text-[12.5px] font-semibold text-foreground transition-colors hover:text-brand-hover focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          Leftover downloads
          <IconChevronRight className="size-3.5" />
        </Link>
      </div>
    </div>
  );
}

function DiskMetric({
  label,
  value,
  count,
  tone,
}: {
  label: string;
  value: string;
  count: number;
  tone: "default" | "warn" | "ok" | "muted";
}) {
  return (
    <span className="inline-flex items-baseline gap-1.5 tabular-nums">
      <span className="text-muted-foreground">{label}</span>
      <span
        className={cn(
          "font-mono font-semibold",
          tone === "warn" && "text-amber-300",
          tone === "ok" && "text-emerald-300/90",
          tone === "default" && "text-foreground",
          tone === "muted" && "text-foreground-2"
        )}
      >
        {value}
      </span>
      <span className="font-mono text-[11px] text-muted-foreground/80">({count})</span>
    </span>
  );
}
