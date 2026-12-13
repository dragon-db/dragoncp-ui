import { Link } from "@tanstack/react-router";
import { IconChevronRight } from "@tabler/icons-react";
import { formatAgo, formatSize } from "@/components/dashboard/disk-utils";
import type { RemoteBreakdown as Breakdown } from "@/lib/downloads-types";
import { cn } from "@/lib/utils";

/**
 * Where the remote space went (2.4.1): the last measurement of the remote
 * server, split into what holds it. One thin bar, and beside it the list that
 * names each part and gives its size, so no figure is read from colour alone.
 *
 * The colours are a fixed order per part, checked for colour-blind separation
 * on this card's surface. "Everything else" is what the measurement did not
 * cover, and stays grey.
 */
const COLOR: Record<string, string> = {
  library: "#338ced",
  seeding: "#e76624",
  leftover: "#00a888",
  private: "#d28e05",
  downloads: "#e24d8b",
  other: "#6b6b70",
};

function share(bytes: number, total: number) {
  if (!total) return "";
  const percent = (100 * bytes) / total;
  return percent > 0 && percent < 1 ? "<1%" : `${Math.round(percent)}%`;
}

export function RemoteBreakdown({
  breakdown,
  detailed = false,
}: {
  breakdown: Breakdown;
  /** With each part's explanation under its name: for the pop-up. */
  detailed?: boolean;
}) {
  const parts = breakdown.buckets.filter((bucket) => bucket.bytes > 0);
  const total = parts.reduce((sum, bucket) => sum + bucket.bytes, 0);
  if (!total) return null;
  const old = (breakdown.age_seconds ?? 0) > 24 * 3600;
  const summary = parts
    .map((bucket) => `${bucket.label} ${formatSize(bucket.bytes)}, ${share(bucket.bytes, total)}`)
    .join("; ");

  return (
    <div className="flex flex-col gap-2.5">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        {!detailed && (
          <span className="text-[13px] font-semibold text-foreground">
            Where the remote space went
          </span>
        )}
        <span className={cn("text-xs text-muted-foreground", old && "text-amber-400")}>
          measured {formatAgo(breakdown.age_seconds) || "just now"}
          {breakdown.clients_connected === 0 ? " · no download client connected" : ""}
          {breakdown.clients_connected > 0 && !breakdown.clients_live
            ? " · a download client did not answer"
            : ""}
        </span>
        <span className="flex-1" />
        {breakdown.removable.bytes > 0 && (
          <Link
            to="/remote-space"
            search={{ tab: "downloads" }}
            className="inline-flex items-center gap-0.5 rounded text-xs font-semibold text-foreground transition-colors hover:text-brand-hover focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
          >
            {formatSize(breakdown.removable.bytes)} of leftover downloads can be removed
            <IconChevronRight className="size-3.5" />
          </Link>
        )}
      </div>

      <div
        className="flex h-2 gap-0.5 overflow-hidden rounded-full"
        role="img"
        aria-label={`The remote server's used space: ${summary}`}
      >
        {parts.map((bucket) => (
          <span
            key={bucket.key}
            className="h-full min-w-[3px] rounded-full"
            title={`${bucket.label}: ${formatSize(bucket.bytes)} (${share(bucket.bytes, total)})`}
            style={{
              flexGrow: bucket.bytes,
              flexBasis: 0,
              background: COLOR[bucket.key] ?? COLOR.other,
            }}
          />
        ))}
      </div>

      <ul
        className={cn(
          "m-0 grid list-none gap-x-5 gap-y-1.5 p-0 text-xs",
          detailed ? "grid-cols-1" : "grid-cols-1 sm:grid-cols-2 lg:grid-cols-3"
        )}
      >
        {parts.map((bucket) => (
          <li key={bucket.key} className="flex min-w-0 items-start gap-2">
            <span
              aria-hidden
              className="mt-[0.3rem] size-2 shrink-0 rounded-[2px]"
              style={{ background: COLOR[bucket.key] ?? COLOR.other }}
            />
            <span className="min-w-0 flex-1">
              <span className="text-foreground">{bucket.label}</span>
              {detailed && bucket.hint && (
                <span className="block text-muted-foreground">{bucket.hint}</span>
              )}
            </span>
            <span className="shrink-0 font-mono text-muted-foreground tabular-nums">
              {formatSize(bucket.bytes)} · {share(bucket.bytes, total)}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
