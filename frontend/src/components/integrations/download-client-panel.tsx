import { Link } from "@tanstack/react-router";
import { IconAlertTriangle, IconChevronRight } from "@tabler/icons-react";
import { formatAgo, formatSize } from "@/components/dashboard/disk-utils";
import { Skeleton } from "@/components/ui/skeleton";
import { useDownloads } from "@/hooks/useDownloads";
import { errorText } from "@/lib/api-error";
import type { DownloadItem } from "@/lib/downloads-types";

/**
 * What one download client holds on the remote server, in a few figures
 * (2.4.1). The list itself, and removing anything, is on Remote space.
 */

function sum(items: DownloadItem[], pick: (item: DownloadItem) => number) {
  return items.reduce((total, item) => total + pick(item), 0);
}

function Figure({ label, value, note }: { label: string; value: string; note: string }) {
  return (
    <div className="flex min-w-0 flex-col gap-1 rounded-xl border border-border/70 bg-card/50 px-4 py-3.5">
      <span className="text-xs font-semibold text-muted-foreground">{label}</span>
      <span className="font-display text-xl font-semibold text-foreground tabular-nums">
        {value}
      </span>
      <span className="text-xs text-muted-foreground">{note}</span>
    </div>
  );
}

export function DownloadClientPanel({
  connectorId,
  name,
  onOpenSettings,
}: {
  connectorId: string;
  name: string;
  onOpenSettings: () => void;
}) {
  const downloads = useDownloads();

  if (downloads.isLoading) {
    return (
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {[1, 2, 3, 4].map((i) => (
          <Skeleton key={i} className="h-24 w-full" />
        ))}
      </div>
    );
  }
  if (downloads.isError || !downloads.data) {
    return (
      <p className="rounded-xl border border-border/70 bg-card/50 px-4 py-8 text-center text-sm text-muted-foreground">
        {errorText(downloads.error, `What ${name} holds could not be read.`)}
      </p>
    );
  }

  const data = downloads.data;
  const status = data.clients[connectorId];
  const health = data.health.filter((one) => one.client === connectorId);
  const mine = data.items.filter((item) => item.client === connectorId);
  const by = (state: DownloadItem["state"]) => mine.filter((item) => item.state === state);
  const leftover = [...by("leftover"), ...by("stuck")];
  const kept = [...by("private"), ...by("unchecked")];

  return (
    <div className="flex flex-col gap-4">
      {status && !status.live && (
        <div className="flex items-start gap-3 rounded-xl border border-amber-400/30 bg-amber-400/[0.06] px-4 py-3 text-sm">
          <IconAlertTriangle className="mt-0.5 size-4 shrink-0 text-amber-400" />
          <div className="min-w-0 flex-1">
            <p className="font-semibold text-foreground">{name} did not answer</p>
            <p className="text-muted-foreground">
              {status.message || "No answer."} Check the address and sign-in details.
            </p>
          </div>
          <button
            type="button"
            onClick={onOpenSettings}
            className="shrink-0 rounded text-sm font-semibold text-foreground underline-offset-2 hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
          >
            Open its settings
          </button>
        </div>
      )}

      {health
        .filter((one) => one.kind !== "down")
        .map((one) => (
          <div
            key={one.kind}
            className="flex items-start gap-3 rounded-xl border border-amber-400/30 bg-amber-400/[0.06] px-4 py-3 text-sm"
          >
            <IconAlertTriangle className="mt-0.5 size-4 shrink-0 text-amber-400" />
            <div className="min-w-0">
              <p className="font-semibold text-foreground">{one.title}</p>
              <p className="text-muted-foreground">{one.text}</p>
            </div>
          </div>
        ))}

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Figure
          label="On the remote server"
          value={formatSize(sum(mine, (item) => item.bytes))}
          note={`${mine.length} ${mine.length === 1 ? "download" : "downloads"}`}
        />
        <Figure
          label="Leftover or stuck"
          value={formatSize(sum(leftover, (item) => item.frees_bytes))}
          note={`${leftover.length} that can be removed`}
        />
        <Figure
          label="The library uses"
          value={formatSize(sum(by("library"), (item) => item.bytes))}
          note={`${by("library").length} still shared with a season or film`}
        />
        {connectorId === "qbittorrent" ? (
          <Figure
            label="Private, kept"
            value={formatSize(sum(kept, (item) => item.bytes))}
            note={`${kept.length} DragonCP never removes`}
          />
        ) : (
          <Figure
            label="Busy"
            value={formatSize(sum(by("busy"), (item) => item.bytes))}
            note={`${by("busy").length} still arriving or recent`}
          />
        )}
      </div>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm text-muted-foreground">
        <span>
          {data.measured_at
            ? `Remote folders measured ${formatAgo(data.measure_age_seconds) || "just now"}.`
            : "The remote folders have not been measured yet, so nothing is called a leftover."}
        </span>
        <span className="flex-1" />
        <Link
          to="/remote-space"
          search={{ tab: "downloads" }}
          className="inline-flex items-center gap-0.5 rounded font-semibold text-foreground transition-colors hover:text-brand-hover focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          Open Leftover downloads
          <IconChevronRight className="size-4" />
        </Link>
      </div>
    </div>
  );
}
