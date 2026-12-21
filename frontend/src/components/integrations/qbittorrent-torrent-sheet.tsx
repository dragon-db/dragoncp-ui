import { useState } from "react";
import { Link } from "@tanstack/react-router";
import { toast } from "sonner";
import {
  IconAlertTriangle,
  IconArrowDown,
  IconArrowUp,
  IconCheck,
  IconChevronRight,
  IconCopy,
  IconFolder,
  IconInfoCircle,
  IconLock,
  IconServer2,
  IconUsers,
  IconWorld,
} from "@tabler/icons-react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ToneChip } from "@/components/integrations/library-bits";
import {
  CrossMark,
  ForcedMark,
  LibraryMark,
  PrivacyBadge,
  StatusChip,
  TorrentActions,
} from "@/components/integrations/qbittorrent-bits";
import {
  FILES_STAY_WORDS,
  LOCK_WORDS,
  VERDICT_META,
  crossCount,
  privacySummary,
  statusLabel,
} from "@/components/integrations/qbittorrent-vocab";
import { useIsMobile } from "@/hooks/use-mobile";
import { useQbitTorrent } from "@/hooks/useQbittorrent";
import { errorText } from "@/lib/api-error";
import type { TrackerHealth } from "@/lib/downloads-types";
import type { QbitSibling, QbitTorrent, QbitTorrentDetails } from "@/lib/qbittorrent-types";
import { ago, dateTime } from "@/lib/time";
import { formatBytes, formatDuration, formatSpeed } from "@/lib/units";
import { cn } from "@/lib/utils";

type TrackerState = TrackerHealth["trackers"][number]["state"];

const TRACKER_WORDS: Record<TrackerState, string> = {
  working: "Working",
  failing: "Error",
  updating: "Updating",
  waiting: "Not contacted",
  off: "Disabled",
};

const TRACKER_TEXT: Record<TrackerState, string> = {
  working: "text-emerald-300",
  failing: "text-rose-300",
  updating: "text-sky-300",
  waiting: "text-muted-foreground",
  off: "text-muted-foreground",
};

const TRACKER_DOT: Record<TrackerState, string> = {
  working: "bg-emerald-400",
  failing: "bg-rose-400",
  updating: "bg-sky-400 animate-pulse",
  waiting: "bg-muted-foreground/50",
  off: "bg-muted-foreground/40",
};

const HEALTH_BADGE: Record<TrackerHealth["state"], { label: string; className: string }> = {
  working: {
    label: "Healthy",
    className: "border-emerald-500/35 bg-emerald-500/12 text-emerald-300",
  },
  unregistered: {
    label: "Unregistered",
    className: "border-rose-500/35 bg-rose-500/12 text-rose-300",
  },
  down: {
    label: "Tracker error",
    className: "border-rose-500/35 bg-rose-500/12 text-rose-300",
  },
  waiting: {
    label: "Pending",
    className: "border-border bg-muted/40 text-muted-foreground",
  },
  none: {
    label: "No trackers",
    className: "border-border bg-muted/40 text-muted-foreground",
  },
};

/**
 * Responsive torrent inspector: wide two-column centered pop-up on desktop,
 * and a bottom sheet on mobile. Uses horizontal space cleanly so details,
 * storage, cross-seeds, and trackers are easy to scan at once.
 */
export function QbitTorrentSheet({
  hash,
  listed,
  onClose,
  onOpen,
  onDelete,
}: {
  hash: string | null;
  /** The torrent as the list has it, shown immediately while details load. */
  listed: QbitTorrent | undefined;
  onClose: () => void;
  onOpen: (hash: string) => void;
  onDelete: (torrent: QbitTorrent) => void;
}) {
  const isMobile = useIsMobile();

  if (isMobile) {
    return (
      <Sheet open={hash != null} onOpenChange={(open) => !open && onClose()}>
        <SheetContent
          side="bottom"
          className="flex max-h-[90dvh] flex-col gap-0 overflow-hidden rounded-t-2xl p-0"
        >
          {hash && (
            <TorrentBody
              key={hash}
              hash={hash}
              listed={listed}
              onOpen={onOpen}
              onDelete={onDelete}
              mobile
            />
          )}
        </SheetContent>
      </Sheet>
    );
  }

  return (
    <Dialog open={hash != null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="flex max-h-[88dvh] w-[min(94vw,64rem)] max-w-none flex-col gap-0 overflow-hidden rounded-2xl border border-border bg-popover p-0 shadow-2xl sm:max-w-5xl">
        {hash && (
          <TorrentBody
            key={hash}
            hash={hash}
            listed={listed}
            onOpen={onOpen}
            onDelete={onDelete}
            mobile={false}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

function CopyButton({ value, label }: { value: string; label: string }) {
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      toast.success(`${label} copied`);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      toast.error(`Could not copy ${label.toLowerCase()}`);
    }
  };

  return (
    <Button
      type="button"
      size="icon-xs"
      variant="ghost"
      onClick={copy}
      className="shrink-0 text-muted-foreground hover:text-foreground"
      title={`Copy ${label.toLowerCase()}`}
      aria-label={`Copy ${label.toLowerCase()}`}
    >
      {copied ? (
        <IconCheck className="size-3.5 text-emerald-400" />
      ) : (
        <IconCopy className="size-3.5" />
      )}
    </Button>
  );
}

function TorrentBody({
  hash,
  listed,
  onOpen,
  onDelete,
  mobile,
}: {
  hash: string;
  listed: QbitTorrent | undefined;
  onOpen: (hash: string) => void;
  onDelete: (torrent: QbitTorrent) => void;
  mobile: boolean;
}) {
  const details = useQbitTorrent(hash);
  const full: QbitTorrentDetails | undefined = details.data;
  const torrent: QbitTorrent | undefined = full ?? listed;
  const Header = mobile ? SheetHeader : DialogHeader;
  const Title = mobile ? SheetTitle : DialogTitle;
  const Description = mobile ? SheetDescription : DialogDescription;

  if (!torrent) {
    return (
      <Header className="gap-2 px-6 pt-5 pr-14 pb-5">
        <Title className="text-[16px] font-semibold">Torrent details</Title>
        <Description render={<div />}>
          {details.isError ? (
            <p className="text-[13px] text-rose-300">
              {errorText(details.error, "Could not load torrent details from qBittorrent.")}
            </p>
          ) : (
            <Skeleton className="h-24 w-full" />
          )}
        </Description>
      </Header>
    );
  }

  const done = torrent.progress >= 1;
  const percent = Math.floor(torrent.progress * 100);
  const hasRatio = torrent.ratio != null && torrent.ratio >= 0;
  const goodRatio = hasRatio && (torrent.ratio ?? 0) >= 1;
  const moving = torrent.up_speed > 0 || torrent.down_speed > 0;
  const verdictMeta = full?.verdict ? VERDICT_META[full.verdict] : undefined;
  // Until the details answer, the list row already says how many there are
  // and why it cannot be deleted, in fewer words.
  const crossed = full ? full.siblings.length : crossCount(torrent);
  const refused = full?.delete_refused || (torrent.lock ? LOCK_WORDS[torrent.lock] : "");
  const filesStay =
    full?.files_stay_why || (torrent.files_stay ? FILES_STAY_WORDS[torrent.files_stay] : "");

  return (
    <>
      {/* Sticky header */}
      <Header className="shrink-0 gap-2 border-b border-border/70 bg-card/90 px-5 pt-5 pr-14 pb-4 sm:px-6">
        <div className="flex flex-wrap items-center gap-2">
          <PrivacyBadge item={torrent} />
          <StatusChip torrent={torrent} size="default" />
          <CrossMark torrent={torrent} />
          {torrent.used_by_library && <LibraryMark />}
          {torrent.forced && <ForcedMark />}
        </div>
        <Title className="text-[16px] leading-snug font-semibold [overflow-wrap:anywhere] select-text">
          {torrent.name}
        </Title>
        <Description className="text-[12.5px] text-muted-foreground">
          {privacySummary(torrent)}
        </Description>
        {!done && (
          <div className="space-y-1.5 pt-1">
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/8">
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
            <div className="flex items-center justify-between font-mono text-[11.5px] text-muted-foreground tabular-nums">
              <span>
                {percent}% · {formatBytes(torrent.left_bytes)} left
              </span>
              {torrent.eta_seconds != null &&
                torrent.eta_seconds > 0 &&
                torrent.status === "downloading" && (
                  <span>ETA {formatDuration(torrent.eta_seconds)}</span>
                )}
            </div>
          </div>
        )}
      </Header>

      {/* Unified horizontal metrics bar */}
      <div className="grid shrink-0 grid-cols-2 border-b border-border/70 bg-well/50 sm:grid-cols-3 lg:grid-cols-6 lg:divide-x lg:divide-border/60">
        <MetricCell label="Size" value={formatBytes(torrent.size_bytes)} />
        <MetricCell
          label="Ratio"
          value={hasRatio ? torrent.ratio!.toFixed(2) : "—"}
          tone={goodRatio ? "ok" : "default"}
        />
        <MetricCell
          label="Uploaded"
          value={torrent.uploaded_bytes != null ? formatBytes(torrent.uploaded_bytes) : "—"}
        />
        <MetricCell label="Seed time" value={formatDuration(torrent.seeding_seconds) || "—"} />
        <div className="border-t border-border/50 px-4 py-3 lg:border-t-0">
          <div className="font-mono text-[9.5px] tracking-[0.08em] text-muted-foreground uppercase">
            Transfer
          </div>
          <div className="mt-0.5 flex flex-wrap items-center gap-x-2 font-mono text-[13px] tabular-nums">
            {moving ? (
              <>
                {torrent.up_speed > 0 && (
                  <span className="inline-flex items-center gap-0.5 font-semibold text-emerald-400">
                    <IconArrowUp className="size-3.5" />
                    {formatSpeed(torrent.up_speed)}
                  </span>
                )}
                {torrent.down_speed > 0 && (
                  <span className="inline-flex items-center gap-0.5 font-semibold text-brand-hover">
                    <IconArrowDown className="size-3.5" />
                    {formatSpeed(torrent.down_speed)}
                  </span>
                )}
              </>
            ) : (
              <span className="text-muted-foreground">Idle</span>
            )}
          </div>
        </div>
        <div className="border-t border-border/50 px-4 py-3 lg:border-t-0">
          <div className="font-mono text-[9.5px] tracking-[0.08em] text-muted-foreground uppercase">
            Swarm
          </div>
          <div className="mt-0.5 inline-flex items-center gap-1.5 font-mono text-[13px] text-muted-foreground tabular-nums">
            {torrent.seeds >= 0 || torrent.peers >= 0 ? (
              <>
                <IconUsers className="size-3.5 shrink-0" />
                <span>
                  <span className="font-semibold text-foreground">
                    {Math.max(0, torrent.seeds)}
                  </span>{" "}
                  / {Math.max(0, torrent.peers)}
                </span>
              </>
            ) : (
              "—"
            )}
          </div>
        </div>
      </div>

      {/* Scrollable two-column body on desktop */}
      <div className="flex-1 overflow-y-auto px-5 py-5 sm:px-6">
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-12 lg:items-start">
          {/* Left column: Details + Storage & cleanup */}
          <div className="space-y-5 lg:col-span-5">
            <Block title="Details">
              <div className="grid grid-cols-2 gap-x-4 gap-y-3 rounded-xl border border-border/70 bg-well/35 p-3.5 text-[12.5px]">
                <MetaField label="Category" value={torrent.category || "None"} />
                <MetaField
                  label="Last active"
                  value={torrent.active_at ? ago(torrent.active_at, { dateAfterDays: 7 }) : "—"}
                  title={torrent.active_at ? dateTime(torrent.active_at) : undefined}
                />
                <MetaField
                  label="Added"
                  value={torrent.added_at ? dateTime(torrent.added_at) : "—"}
                  mono
                />
                <MetaField
                  label="Completed"
                  value={full?.completed_at ? dateTime(full.completed_at) : "—"}
                  mono
                />
                {full && full.tags.length > 0 && (
                  <div className="col-span-2 space-y-1.5">
                    <span className="block font-mono text-[10px] tracking-[0.1em] text-muted-foreground uppercase">
                      Tags
                    </span>
                    <div className="flex flex-wrap gap-1.5">
                      {full.tags.map((tag) => (
                        <span
                          key={tag}
                          className="rounded-md border border-border/70 bg-well/80 px-2 py-0.5 font-mono text-[11px] text-foreground-2"
                        >
                          {tag}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
                <div className="col-span-2 space-y-1 border-t border-border/60 pt-2.5">
                  <span className="block font-mono text-[10px] tracking-[0.1em] text-muted-foreground uppercase">
                    Info hash
                  </span>
                  <div className="flex items-center justify-between gap-2">
                    <code className="min-w-0 truncate font-mono text-[11.5px] text-muted-foreground select-all">
                      {torrent.hash}
                    </code>
                    <CopyButton value={torrent.hash} label="Hash" />
                  </div>
                </div>
              </div>
            </Block>

            {full && (full.save_path || full.verdict_why) && (
              <Block title="Storage & cleanup">
                <div className="space-y-3 rounded-xl border border-border/70 bg-well/35 p-3.5">
                  {full.save_path && (
                    <div className="space-y-1.5">
                      <span className="block font-mono text-[10px] tracking-[0.1em] text-muted-foreground uppercase">
                        Save path
                      </span>
                      <div className="flex items-start justify-between gap-2 rounded-lg border border-border/60 bg-well px-2.5 py-2">
                        <span className="flex min-w-0 items-start gap-1.5 font-mono text-[11.5px] leading-relaxed [overflow-wrap:anywhere] text-foreground-2 select-text">
                          <IconFolder className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />
                          {full.save_path}
                        </span>
                        <CopyButton value={full.save_path} label="Path" />
                      </div>
                    </div>
                  )}

                  {(verdictMeta || full.verdict_why) && (
                    <div className="space-y-1.5">
                      {verdictMeta && (
                        <ToneChip
                          tone={verdictMeta.tone}
                          icon={IconServer2}
                          label={verdictMeta.label}
                          size="sm"
                        />
                      )}
                      {full.verdict_why && (
                        <p className="text-[12px] leading-relaxed text-muted-foreground">
                          {full.verdict_why}
                        </p>
                      )}
                    </div>
                  )}

                  <Link
                    to="/remote-space"
                    search={{ tab: "downloads" }}
                    className="inline-flex items-center gap-0.5 rounded text-[12px] font-medium text-foreground-2 underline-offset-2 transition-colors hover:text-brand-hover hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                  >
                    Manage in Leftover downloads
                    <IconChevronRight className="size-3.5" />
                  </Link>
                </div>
              </Block>
            )}
          </div>

          {/* Right column: Cross-seeds + Trackers */}
          <div className="space-y-5 lg:col-span-7">
            {crossed > 0 && (
              <Block title="Cross-seeds" aside={String(crossed)}>
                {full ? (
                  <>
                    <ul className="divide-y divide-border/70 overflow-hidden rounded-xl border border-border/70 bg-well/35">
                      {full.siblings.map((sibling) => (
                        <Sibling key={sibling.hash} sibling={sibling} onOpen={onOpen} />
                      ))}
                    </ul>
                    <p className="pt-2 text-[11.5px] text-muted-foreground">
                      Deleting one cross-seed keeps the files on disk while another torrent still
                      seeds them.
                    </p>
                  </>
                ) : details.isError ? (
                  <p className="text-[12.5px] text-muted-foreground">
                    The other torrents on these files could not be loaded.
                  </p>
                ) : (
                  <Skeleton className="h-20 w-full rounded-xl" />
                )}
              </Block>
            )}

            <Block
              title="Trackers"
              aside={full?.trackers ? String(full.trackers.count) : undefined}
              right={
                full?.trackers ? (
                  <span
                    className={cn(
                      "rounded-full border px-2 py-0.5 text-[10px] font-semibold",
                      HEALTH_BADGE[full.trackers.state].className
                    )}
                  >
                    {HEALTH_BADGE[full.trackers.state].label}
                  </span>
                ) : undefined
              }
            >
              {details.isLoading ? (
                <Skeleton className="h-28 w-full rounded-xl" />
              ) : details.isError ? (
                <p className="text-[12.5px] text-rose-300">
                  {errorText(details.error, "Could not load trackers.")}
                </p>
              ) : full?.trackers ? (
                <Trackers health={full.trackers} />
              ) : (
                <p className="text-[12.5px] text-muted-foreground">
                  qBittorrent did not return a tracker list for this torrent.
                </p>
              )}
            </Block>
          </div>
        </div>
      </div>

      {/* Sticky horizontal action footer */}
      <div className="shrink-0 border-t border-border/70 bg-well/70 px-5 pt-3.5 pb-[max(0.875rem,env(safe-area-inset-bottom))] sm:px-6">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0 space-y-1">
            {refused ? (
              <p className="flex items-start gap-1.5 text-[12px] text-amber-300/90">
                <IconLock className="mt-0.5 size-3.5 shrink-0" />
                <span>{refused}</span>
              </p>
            ) : filesStay ? (
              <p className="flex items-start gap-1.5 text-[12px] text-muted-foreground">
                <IconInfoCircle className="mt-0.5 size-3.5 shrink-0" />
                <span>{filesStay}</span>
              </p>
            ) : null}
            {full?.rehearsal && (
              <p className="text-[11.5px] text-muted-foreground">
                Test mode: safety checks run normally, nothing is sent to qBittorrent.
              </p>
            )}
          </div>

          <TorrentActions torrent={torrent} onDelete={onDelete} className="shrink-0" />
        </div>
      </div>
    </>
  );
}

function MetricCell({
  label,
  value,
  tone = "default",
}: {
  label: string;
  value: string;
  tone?: "default" | "ok";
}) {
  return (
    <div className="px-4 py-3">
      <div className="font-mono text-[9.5px] tracking-[0.08em] text-muted-foreground uppercase">
        {label}
      </div>
      <div
        className={cn(
          "mt-0.5 font-mono text-[14px] font-semibold tabular-nums",
          tone === "ok" ? "text-emerald-400" : "text-foreground"
        )}
      >
        {value}
      </div>
    </div>
  );
}

function MetaField({
  label,
  value,
  title,
  mono,
}: {
  label: string;
  value: string;
  title?: string;
  mono?: boolean;
}) {
  return (
    <div className="min-w-0">
      <span className="block font-mono text-[10px] tracking-[0.1em] text-muted-foreground uppercase">
        {label}
      </span>
      <span
        title={title}
        className={cn(
          "mt-0.5 block truncate text-foreground-2",
          mono && "font-mono text-[11.5px] tabular-nums"
        )}
      >
        {value}
      </span>
    </div>
  );
}

function Block({
  title,
  aside,
  right,
  children,
}: {
  title: string;
  aside?: string;
  right?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <section>
      <div className="mb-2 flex items-center justify-between gap-2">
        <h3 className="flex items-baseline gap-1.5 font-mono text-[10px] font-semibold tracking-[0.14em] text-muted-foreground uppercase">
          {title}
          {aside && <span className="text-muted-foreground/70 tabular-nums">{aside}</span>}
        </h3>
        {right}
      </div>
      {children}
    </section>
  );
}

/**
 * Tracker list by domain (never announce URLs with passkeys), preceded by a
 * compact DHT / PeX / LSD peer discovery strip.
 */
function Trackers({ health }: { health: TrackerHealth }) {
  const special = health.special ?? [];
  const allOff = special.length > 0 && special.every((row) => row.state === "off");
  const saysPrivate = allOff && special.some((row) => /private/i.test(row.message));
  const hidden = health.count - health.trackers.length;
  const bad = health.state === "unregistered" || health.state === "down";

  return (
    <div className="space-y-3">
      {health.words && (
        <p
          className={cn(
            "flex items-start gap-1.5 text-[12.5px] leading-relaxed [overflow-wrap:anywhere]",
            bad ? "text-rose-300" : "text-muted-foreground"
          )}
        >
          {bad && <IconAlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden />}
          <span>{health.words}</span>
        </p>
      )}

      {special.length > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 rounded-xl border border-border/70 bg-well/45 px-3.5 py-2.5">
          <div className="flex flex-wrap items-center gap-2">
            {special.map((row) => {
              const on = row.state === "working";
              const off = row.state === "off";
              return (
                <span
                  key={row.name}
                  className={cn(
                    "inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 font-mono text-[11px]",
                    on
                      ? "border-sky-500/30 bg-sky-500/10 text-sky-300"
                      : off
                        ? "border-border/70 bg-card/60 text-muted-foreground"
                        : "border-border/70 bg-card/60 text-foreground-2"
                  )}
                >
                  <span className="font-semibold">{row.name}</span>
                  <span className="opacity-80">{off ? "Off" : on ? "On" : "Waiting"}</span>
                </span>
              );
            })}
          </div>
          <p className="text-[11.5px] text-muted-foreground">
            {saysPrivate ? (
              <>
                <IconLock className="mr-1 inline size-3 align-[-1px] text-amber-300" />
                Disabled by private flag
              </>
            ) : allOff ? (
              "Peer discovery off"
            ) : (
              <>
                <IconWorld className="mr-1 inline size-3 align-[-1px] text-sky-300" />
                Public peer discovery
              </>
            )}
          </p>
        </div>
      )}

      {health.trackers.length > 0 && (
        <ul className="max-h-72 divide-y divide-border/70 overflow-y-auto rounded-xl border border-border/70 bg-well/35">
          {health.trackers.map((row, index) => (
            <li
              key={`${row.host}:${index}`}
              className="grid grid-cols-[1fr_auto] items-center gap-x-3 gap-y-1 px-3.5 py-2.5"
            >
              <span className="min-w-0 font-mono text-[12px] [overflow-wrap:anywhere] text-foreground select-text">
                {row.host}
              </span>
              <span
                className={cn(
                  "inline-flex items-center gap-1.5 text-[11.5px] font-medium whitespace-nowrap",
                  TRACKER_TEXT[row.state]
                )}
              >
                <span className={cn("size-1.5 rounded-full", TRACKER_DOT[row.state])} />
                {TRACKER_WORDS[row.state]}
              </span>
              {(row.name || row.message) && (
                <div className="col-span-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11.5px]">
                  {row.name && (
                    <span
                      className={cn(
                        "inline-flex items-center gap-1 rounded border px-1.5 py-px text-[10.5px] font-medium",
                        row.listed === "public"
                          ? "border-sky-500/30 bg-sky-500/10 text-sky-300"
                          : "border-amber-500/30 bg-amber-500/10 text-amber-300"
                      )}
                    >
                      {row.listed === "public" ? (
                        <IconWorld className="size-2.5" />
                      ) : (
                        <IconLock className="size-2.5" />
                      )}
                      {row.name} ·{" "}
                      {row.listed === "semiprivate" ? "semi-private" : row.listed || "listed"}
                    </span>
                  )}
                  {row.message && (
                    <span
                      className={cn(
                        "[overflow-wrap:anywhere]",
                        row.state === "failing" ? "text-rose-300/90" : "text-muted-foreground"
                      )}
                    >
                      {row.message}
                    </span>
                  )}
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
      {hidden > 0 && (
        <p className="text-[11.5px] text-muted-foreground">+{hidden} more trackers not shown.</p>
      )}
    </div>
  );
}

function Sibling({ sibling, onOpen }: { sibling: QbitSibling; onOpen: (hash: string) => void }) {
  const tracker = sibling.tracker_name || sibling.tracker;
  const hasRatio = sibling.ratio != null && sibling.ratio >= 0;

  return (
    <li>
      <button
        type="button"
        onClick={() => onOpen(sibling.hash)}
        className="group flex w-full items-center gap-3 px-3.5 py-3 text-left transition-colors hover:bg-white/[0.03] focus-visible:bg-white/[0.03] focus-visible:outline-none"
      >
        <div className="min-w-0 flex-1 space-y-1.5">
          <div className="flex items-start gap-2">
            <span className="min-w-0 flex-1 text-[13px] leading-snug font-medium [overflow-wrap:anywhere] text-foreground group-hover:text-white">
              {sibling.name}
            </span>
            <PrivacyBadge item={sibling} size="sm" />
          </div>
          <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[11.5px] text-muted-foreground">
            {tracker && <span className="font-medium text-foreground-2">{tracker}</span>}
            <span>{statusLabel(sibling)}</span>
            {hasRatio && (
              <span className="font-mono tabular-nums">ratio {sibling.ratio!.toFixed(2)}</span>
            )}
            <span className="rounded border border-violet-400/25 bg-violet-500/10 px-1.5 py-px text-[10px] font-medium text-violet-200">
              {sibling.how === "links" ? "Hard-linked" : "Same folder"}
            </span>
          </div>
        </div>
        <IconChevronRight className="size-4 shrink-0 text-muted-foreground/60 transition-transform group-hover:translate-x-0.5 group-hover:text-foreground" />
      </button>
    </li>
  );
}
