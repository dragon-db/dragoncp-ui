import { useEffect, useState } from "react";
import { Link } from "@tanstack/react-router";
import { cn } from "@/lib/utils";
import { Skeleton } from "@/components/ui/skeleton";
import { IconChevronRight, IconCloud, IconDatabase, IconTransfer } from "@tabler/icons-react";
import {
  useDisks,
  diskSeverity,
  sevBarFill,
  sevText,
  formatSize,
  formatAgo,
  sourceText,
  fullInText,
  dayText,
} from "@/components/dashboard/disk-utils";
import { RemoteBreakdown } from "@/components/dashboard/remote-breakdown";
import { StorageDialog } from "@/components/dashboard/storage-dialog";
import type { StorageDisk, StoragePoint, StorageTraffic } from "@/lib/storage-types";

/** The last week as a line: its own scale, so a slow climb still shows. */
function Sparkline({ points, className }: { points: StoragePoint[]; className?: string }) {
  if (points.length < 4) return null;
  const values = points.map((p) => p.percent);
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = Math.max(max - min, 0.5);
  const width = 64;
  const height = 16;
  const path = values
    .map((value, i) => {
      const x = (i / (values.length - 1)) * width;
      const y = height - 1 - ((value - min) / span) * (height - 2);
      return `${i ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)}`;
    })
    .join(" ");
  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      className={cn("h-4 w-16 shrink-0", className)}
      role="img"
      aria-label={`Last 7 days: ${min}% to ${max}%`}
    >
      <path d={path} fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  );
}

function DiskCell({
  disk,
  warning,
  critical,
  onOpen,
}: {
  disk: StorageDisk;
  warning: number;
  critical: number;
  onOpen: () => void;
}) {
  const sev = diskSeverity(disk.percent, warning, critical);
  const Icon = disk.kind === "remote" ? IconCloud : IconDatabase;
  const pending = disk.state === "pending";
  const unreadable = disk.state === "unreadable";
  const stale = disk.state === "stale";
  const known = disk.percent != null;

  // What the small line under the bar says, by state.
  let status: string;
  let statusTone = "text-muted-foreground";
  if (pending) {
    status = "waiting for the first reading";
  } else if (unreadable) {
    status = known ? `can't be read · last figure ${formatAgo(disk.age_seconds)}` : "can't be read";
    statusTone = "text-rose-400";
  } else if (stale) {
    status = `last read ${formatAgo(disk.age_seconds)}`;
    statusTone = "text-amber-400";
  } else {
    status = [sourceText(disk), `read ${formatAgo(disk.age_seconds)}`].filter(Boolean).join(" · ");
  }

  return (
    <button
      type="button"
      onClick={onOpen}
      className="-m-1.5 flex flex-col gap-2 rounded-lg p-1.5 text-left transition-colors hover:bg-white/[0.03] focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
      title={disk.error || `${disk.label}: open the details`}
    >
      <div className="flex items-center gap-2">
        <Icon className="size-4 shrink-0 text-muted-foreground" />
        <span className="truncate text-[13px] font-semibold text-foreground">{disk.label}</span>
        <span className="flex-1" />
        <span
          className={cn(
            "font-mono text-xs font-medium",
            unreadable ? "text-rose-400" : stale ? "text-amber-400" : sevText[sev]
          )}
        >
          {known ? `${disk.percent}%` : "—"}
        </span>
      </div>
      <div className="h-1.5 overflow-hidden rounded-full bg-black/25">
        <div
          className={cn(
            "h-full rounded-full",
            sevBarFill[sev],
            (stale || unreadable) && "opacity-50"
          )}
          style={{ width: `${Math.min(100, Math.max(0, disk.percent ?? 0))}%` }}
        />
      </div>
      <div className="flex flex-col gap-1 font-mono text-[10px] text-muted-foreground">
        <div className="flex justify-between gap-2">
          <span>{known ? `${formatSize(disk.used_bytes)} used` : "—"}</span>
          <span className={cn(sev === "crit" && !unreadable && sevText.crit)}>
            {known ? `${formatSize(disk.free_bytes)} free` : ""}
          </span>
        </div>
        <div className="flex items-center justify-between gap-2">
          <span className={cn("truncate", statusTone)}>{status}</span>
          <Sparkline points={disk.history} className={sevText[sev]} />
        </div>
        {disk.full_in_days != null && !unreadable && (
          <span className={cn(disk.full_in_days <= 7 ? "text-amber-400" : undefined)}>
            {fullInText(disk.full_in_days)}
          </span>
        )}
      </div>
    </button>
  );
}

function TrafficCell({ traffic, onOpen }: { traffic: StorageTraffic; onOpen: () => void }) {
  const over = traffic.used_percent >= traffic.warning_percent;
  const old = (traffic.age_seconds ?? 0) > 45 * 60;
  return (
    <button
      type="button"
      onClick={onOpen}
      className="-m-1.5 flex flex-col gap-2 rounded-lg p-1.5 text-left transition-colors hover:bg-white/[0.03] focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
      title="Remote traffic: open the details"
    >
      <div className="flex items-center gap-2">
        <IconTransfer className="size-4 shrink-0 text-muted-foreground" />
        <span className="truncate text-[13px] font-semibold text-foreground">Remote traffic</span>
        <span className="flex-1" />
        <span
          className={cn(
            "font-mono text-xs font-medium",
            over ? "text-amber-400" : "text-brand-hover"
          )}
        >
          {traffic.used_percent}%
        </span>
      </div>
      <div className="h-1.5 overflow-hidden rounded-full bg-black/25">
        <div
          className={cn("h-full rounded-full", over ? "bg-amber-400" : "bg-brand-gradient-x")}
          style={{ width: `${Math.min(100, Math.max(0, traffic.used_percent))}%` }}
        />
      </div>
      <div className="flex flex-col gap-1 font-mono text-[10px] text-muted-foreground">
        <span>used this period</span>
        <span className={cn("truncate", old && "text-amber-400")}>
          {old
            ? `last read ${formatAgo(traffic.age_seconds)}`
            : traffic.next_reset
              ? `resets ${dayText(traffic.next_reset)}`
              : ""}
        </span>
      </div>
    </button>
  );
}

export function StorageStrip() {
  const { disks, overview, isLoading, warning, critical } = useDisks();
  const [open, setOpen] = useState(false);
  const localCount = disks.filter((d) => d.kind === "local").length;
  const remoteCount = disks.filter((d) => d.kind === "remote").length;
  const traffic = overview?.traffic ?? null;

  // A storage alert in Notifications links here with ?storage=open.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("storage")) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- the address opens the pop-up once
      setOpen(true);
      params.delete("storage");
      const rest = params.toString();
      window.history.replaceState(null, "", window.location.pathname + (rest ? `?${rest}` : ""));
    }
  }, []);

  return (
    <section className="rounded-xl border border-border bg-card px-4 py-3.5">
      <div className="mb-3 flex items-baseline gap-2">
        <span className="font-display text-xs font-semibold tracking-[0.12em] text-foreground/80 uppercase">
          Storage
        </span>
        {!isLoading && disks.length > 0 && (
          <span className="text-xs text-muted-foreground">
            {localCount} local{remoteCount ? ` · ${remoteCount} remote` : ""}
          </span>
        )}
        <span className="flex-1" />
        {!isLoading && remoteCount > 0 && (
          <Link
            to="/remote-space"
            className="inline-flex items-center gap-0.5 rounded text-xs text-muted-foreground transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
          >
            Free up remote space
            <IconChevronRight className="size-3.5" />
          </Link>
        )}
        {!isLoading && disks.length > 0 && (
          <button
            type="button"
            onClick={() => setOpen(true)}
            className="inline-flex items-center gap-0.5 rounded text-xs text-muted-foreground transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
          >
            Details and alerts
            <IconChevronRight className="size-3.5" />
          </button>
        )}
      </div>

      {isLoading ? (
        <div className="grid grid-cols-1 gap-x-6 gap-y-4 sm:grid-cols-2 lg:grid-cols-4">
          {[1, 2, 3, 4].map((i) => (
            <Skeleton key={i} className="h-16 w-full" />
          ))}
        </div>
      ) : disks.length ? (
        <div
          className={cn(
            "grid grid-cols-1 gap-x-6 gap-y-4 sm:grid-cols-2",
            disks.length + (traffic ? 1 : 0) > 4 ? "lg:grid-cols-5" : "lg:grid-cols-4"
          )}
        >
          {disks.map((disk) => (
            <DiskCell
              key={disk.key}
              disk={disk}
              warning={warning}
              critical={critical}
              onOpen={() => setOpen(true)}
            />
          ))}
          {traffic && <TrafficCell traffic={traffic} onOpen={() => setOpen(true)} />}
        </div>
      ) : (
        <div className="py-4 text-center text-sm text-muted-foreground">
          No disk information available
        </div>
      )}

      {overview?.remote_breakdown && remoteCount > 0 && (
        <div className="mt-4 border-t border-border pt-3.5">
          <RemoteBreakdown breakdown={overview.remote_breakdown} />
        </div>
      )}

      {overview && <StorageDialog open={open} onOpenChange={setOpen} overview={overview} />}
    </section>
  );
}
