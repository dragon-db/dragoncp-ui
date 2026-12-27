import { useState } from "react";
import {
  IconAlertTriangle,
  IconArchive,
  IconArrowDownRight,
  IconArrowUpRight,
  IconArrowsDiff,
  IconBadgeCc,
  IconChevronDown,
  IconCircleArrowUp,
  IconCircleCheck,
  IconClock,
  IconDatabase,
  IconDeviceDesktop,
  IconFileInfo,
  IconGauge,
  IconInfoCircle,
  IconLoader2,
  IconMinus,
  IconMovie,
  IconPaperclip,
  IconPlus,
  IconPoint,
  IconRefresh,
  IconVolume,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { useCompareVersion } from "@/hooks/useBackups";
import { errorText } from "@/lib/api-error";
import { formatBytes } from "@/lib/explore-format";
import {
  bitrateChange,
  bitrateSplit,
  bitrateTone,
  channelsLabel,
  compareCopies,
  formatBitrate,
  formatDuration,
  languageLabel,
  mainVideo,
  onlyOnOneSide,
  percentChange,
  resolutionLabel,
  trackKey,
  verdictOf,
  type BitrateChange,
  type BitrateSplit,
  type CompareLabels,
  type Difference,
  type Verdict,
} from "@/lib/media-details";
import type { MediaInfo, MediaRead, MediaTrack } from "@/lib/media-tools-types";
import { cn } from "@/lib/utils";
import "@/components/explore/file-details.css";

/**
 * Side-by-side file facts comparison for Backups: what the library holds now vs
 * a kept version.
 *
 * Modelled directly on Explore's FileDetailsDialog ("What's inside"): verdict
 * first, then Picture, Bitrate (with a shared-scale split bar), Audio,
 * Subtitles and Extras, aligned row by row so differences jump out at a glance.
 * Shared across the Backups page (Library, Index, Review) and Explore.
 */

type SideId = "current" | "kept";

interface SideState {
  id: SideId;
  label: string;
  fileName: string | null;
  loading: boolean;
  error: string | null;
  read: (MediaRead & { size: number | null }) | null;
  info: MediaInfo | null;
  size: number | null;
}

export interface CompareVersionOption {
  capture_id: string;
  label: string;
  size?: number;
  /** Exact filename shown on hover so the operator can tell releases apart. */
  fileName?: string | null;
}

const BACKUP_LABELS: CompareLabels = {
  base: "the library copy",
  other: "the backup",
  otherCap: "The backup",
};

const VERDICT: Record<
  Verdict,
  { title: string; Icon: typeof IconCircleCheck; box: string; icon: string }
> = {
  same: {
    title: "Same as the library copy",
    Icon: IconCircleCheck,
    box: "border-emerald-500/30 bg-emerald-500/10",
    icon: "text-emerald-300",
  },
  better: {
    title: "This backup is better",
    Icon: IconCircleArrowUp,
    box: "border-emerald-500/30 bg-emerald-500/10",
    icon: "text-emerald-300",
  },
  worse: {
    title: "Restoring this loses something",
    Icon: IconAlertTriangle,
    box: "border-amber-500/35 bg-amber-500/10",
    icon: "text-amber-300",
  },
  mixed: {
    title: "Gains and losses if restored",
    Icon: IconArrowsDiff,
    box: "border-amber-500/35 bg-amber-500/10",
    icon: "text-amber-300",
  },
  minor: {
    title: "Small differences",
    Icon: IconInfoCircle,
    box: "border-border bg-elevated",
    icon: "text-foreground-2",
  },
};

const ORDER: Record<Difference["tone"], number> = { worse: 0, better: 1, neutral: 2 };

function baseName(path: string | null | undefined): string | null {
  if (!path) return null;
  const parts = path.split("/");
  return parts[parts.length - 1] || path;
}

function sizeDeltaTag(keptSize: number | null, currentSize: number | null) {
  if (keptSize == null || currentSize == null) return null;
  const diff = keptSize - currentSize;
  if (diff === 0) return { text: "Same size", tone: "muted" as const };
  const sign = diff > 0 ? "+" : "−";
  return {
    text: `${sign}${formatBytes(Math.abs(diff))}`,
    tone: diff > 0 ? ("new" as const) : ("lost" as const),
  };
}

export function VersionCompareView({
  captureId,
  keptMeta,
  versions,
  onSelectVersion,
}: {
  captureId: string;
  /** Short subtitle under "Kept version" (e.g. date kept). */
  keptMeta?: string | null;
  /** When a slot has several kept versions, let the operator flip between them in place. */
  versions?: CompareVersionOption[];
  onSelectVersion?: (captureId: string) => void;
}) {
  const query = useCompareVersion(captureId, true);
  const data = query.data;
  const loading = query.isFetching && !data;

  const hasCurrent = loading ? true : Boolean(data?.current);

  const currentSide: SideState = {
    id: "current",
    label: "In the library now",
    fileName: baseName(data?.current_file),
    loading,
    error: query.isError
      ? errorText(query.error, "Could not read the file in the library.")
      : data?.current && !data.current.ok
        ? (data.current.error ?? `${data.current.tool} could not read the library file.`)
        : null,
    read: data?.current ?? null,
    info: data?.current?.ok ? data.current.info : null,
    size: data?.current?.size ?? null,
  };

  const keptSide: SideState = {
    id: "kept",
    label: "Backup version",
    fileName: baseName(data?.file),
    loading,
    error: query.isError
      ? errorText(query.error, "Could not read the backup version.")
      : data?.kept && !data.kept.ok
        ? (data.kept.error ?? `${data.kept.tool} could not read the backup file.`)
        : null,
    read: data?.kept ?? null,
    info: data?.kept?.ok ? data.kept.info : null,
    size: data?.kept?.size ?? null,
  };

  const sides = hasCurrent ? [currentSide, keptSide] : [keptSide];

  return (
    // Never put `.ex-dialog.inside` on this inner container: `file-details.css`
    // sets `overflow: hidden` and `explore.css` sets `overscroll-behavior: contain`
    // on `.ex-dialog`, which traps wheel scrolling before it reaches the dialog's
    // scroll container.
    <div className="flex flex-col text-sm">
      {versions && versions.length > 1 && onSelectVersion && (
        <div className="flex items-center gap-2 border-b border-border bg-sidebar/60 px-3.5 py-2 sm:flex-wrap sm:px-4 sm:py-2.5">
          <span className="flex-none text-[12.5px] font-medium text-foreground-2 sm:text-[13px]">
            <span className="sm:hidden">Backup:</span>
            <span className="hidden sm:inline">Comparing backup:</span>
          </span>
          <TooltipProvider delay={150}>
            <div className="flex min-w-0 flex-1 items-center gap-1.5 overflow-x-auto [scrollbar-width:none] sm:flex-wrap sm:overflow-visible [&::-webkit-scrollbar]:hidden">
              {versions.map((v) => {
                const active = v.capture_id === captureId;
                const pill = (
                  <button
                    type="button"
                    aria-pressed={active}
                    onClick={() => onSelectVersion(v.capture_id)}
                    className={cn(
                      "inline-flex flex-none items-center gap-1.5 rounded-md border px-2.5 py-1 text-[12.5px] font-medium whitespace-nowrap transition-colors sm:text-[13px]",
                      active
                        ? "border-brand/45 bg-brand/15 text-brand-foreground"
                        : "border-border bg-well/60 text-foreground-2 hover:bg-elevated hover:text-foreground"
                    )}
                  >
                    <span>{v.label}</span>
                    {v.size != null && (
                      <span className="font-mono text-[12px] tabular-nums opacity-75">
                        {formatBytes(v.size)}
                      </span>
                    )}
                  </button>
                );
                if (!v.fileName) return <span key={v.capture_id}>{pill}</span>;
                return (
                  <Tooltip key={v.capture_id}>
                    <TooltipTrigger render={pill} />
                    <TooltipContent
                      side="bottom"
                      sideOffset={6}
                      className="max-w-md font-mono text-[12px] break-all"
                    >
                      {v.fileName}
                    </TooltipContent>
                  </Tooltip>
                );
              })}
            </div>
          </TooltipProvider>
        </div>
      )}

      <div className="p-3 sm:p-4">
        <CompareSummary
          loading={loading}
          queryError={query.isError ? errorText(query.error, "Could not read the files.") : null}
          onRetry={() => void query.refetch()}
          hasCurrent={hasCurrent}
          note={data?.note}
          current={currentSide}
          kept={keptSide}
        />
      </div>

      <CompareGrid
        key={captureId}
        sides={sides}
        keptMeta={keptMeta}
        onRetry={() => void query.refetch()}
      />

      <ComparePaths sides={sides} />
    </div>
  );
}

function CompareSummary({
  loading,
  queryError,
  onRetry,
  hasCurrent,
  note,
  current,
  kept,
}: {
  loading: boolean;
  queryError: string | null;
  onRetry: () => void;
  hasCurrent: boolean;
  /** Why there is no library file to compare with, or that there is more than one. */
  note?: string | null;
  current: SideState;
  kept: SideState;
}) {
  if (loading) {
    return (
      <div className="flex items-center gap-2.5 rounded-lg border border-border bg-elevated px-4 py-3 text-[13.5px] text-foreground-2">
        <IconLoader2 className="size-4 flex-none animate-spin text-brand-hover" />
        Reading picture, bitrate, audio and subtitle tracks from both files…
      </div>
    );
  }
  if (queryError) {
    return (
      <div
        role="alert"
        className="flex flex-wrap items-center gap-3 rounded-lg border border-rose-500/35 bg-rose-500/10 px-4 py-3 text-[13.5px] text-rose-200"
      >
        <IconAlertTriangle className="size-4 flex-none text-rose-300" />
        <span className="min-w-0 flex-1">{queryError}</span>
        <Button size="sm" variant="outline" onClick={onRetry}>
          <IconRefresh className="size-4" />
          Try again
        </Button>
      </div>
    );
  }
  if (!hasCurrent) {
    return (
      <div className="flex items-center gap-2.5 rounded-lg border border-border bg-elevated px-4 py-3 text-[13.5px] text-foreground-2">
        <IconInfoCircle className="size-4 flex-none text-foreground-2" />
        {note ?? "Nothing is in the library in its place right now."} Showing what this backup
        holds.
      </div>
    );
  }
  if (!current.info || !kept.info) {
    return (
      <div className="flex items-center gap-2.5 rounded-lg border border-border bg-elevated px-4 py-3 text-[13.5px] text-foreground-2">
        <IconInfoCircle className="size-4 flex-none text-foreground-2" />
        The two copies cannot be compared until both files can be read.
      </div>
    );
  }

  const differences = compareCopies(
    current.info,
    kept.info,
    current.size,
    kept.size,
    BACKUP_LABELS
  ).sort((a, b) => ORDER[a.tone] - ORDER[b.tone]);
  const verdict = verdictOf(differences);
  const meta = VERDICT[verdict];

  return (
    <section className={cn("rounded-lg border px-4 py-3.5", meta.box)}>
      <p className="flex items-center gap-2 font-display text-[15px] font-semibold text-foreground">
        <meta.Icon className={cn("size-[18px] flex-none", meta.icon)} />
        {meta.title}
      </p>
      {note && <p className="mt-1 pl-[26px] text-[13.5px] text-foreground-2">{note}</p>}
      {verdict === "same" ? (
        <p className="mt-1 pl-[26px] text-[13.5px] text-foreground-2">
          Same picture, length, audio and subtitle languages, and a similar bitrate.
        </p>
      ) : (
        <ul className="mt-2 flex flex-col gap-1.5 sm:pl-[26px]">
          {differences.map((difference) => (
            <DifferenceLine key={difference.text} difference={difference} />
          ))}
        </ul>
      )}
    </section>
  );
}

function DifferenceLine({ difference }: { difference: Difference }) {
  const { Icon, tone } =
    difference.tone === "better"
      ? { Icon: IconPlus, tone: "text-emerald-300" }
      : difference.tone === "worse"
        ? { Icon: IconMinus, tone: "text-amber-300" }
        : { Icon: IconPoint, tone: "text-foreground-2" };
  return (
    <li className="flex items-start gap-2 text-[13.5px] leading-snug text-foreground/90">
      <Icon className={cn("mt-[3px] size-3.5 flex-none", tone)} aria-hidden />
      <span>{difference.text}</span>
    </li>
  );
}

function CompareGrid({
  sides,
  keptMeta,
  onRetry,
}: {
  sides: SideState[];
  keptMeta?: string | null;
  onRetry: () => void;
}) {
  const [allSubs, setAllSubs] = useState(false);
  const isPair = sides.length === 2;
  const [first, second] = sides;

  const splits = sides.map(({ info, size }) => (info ? bitrateSplit(info, size) : null));
  const scale = Math.max(
    0,
    ...splits.map((s) => Math.max(s?.total ?? 0, (s?.video ?? 0) + (s?.audio ?? 0)))
  );
  const change =
    isPair && first?.info && second?.info && splits[0] && splits[1]
      ? bitrateChange(first.info, splits[0], second.info, splits[1])
      : null;

  const sizeDelta = isPair ? sizeDeltaTag(second?.size ?? null, first?.size ?? null) : null;

  const rows = [
    {
      label: "Picture",
      Icon: IconMovie,
      color: "text-violet-300",
      cell: (info: MediaInfo) => <PictureCell info={info} />,
    },
    {
      label: "Bitrate",
      Icon: IconGauge,
      color: "text-indigo-300",
      cell: (_: MediaInfo, i: number) => (
        <BitrateCell split={splits[i]!} scale={scale} change={isPair && i === 1 ? change : null} />
      ),
    },
    { label: "Audio", Icon: IconVolume, color: "text-sky-300", type: "audio" as const },
    { label: "Subtitles", Icon: IconBadgeCc, color: "text-teal-300", type: "subtitles" as const },
    {
      label: "Extras",
      Icon: IconPaperclip,
      color: "text-foreground-2",
      cell: (info: MediaInfo) => <ExtrasCell info={info} />,
    },
  ];

  return (
    <section className="inside-grid" data-pair={isPair}>
      <div className="inside-row inside-sources">
        <div className="inside-label" aria-hidden />
        {sides.map((side) => (
          <div key={side.id} className="flex min-w-0 flex-col gap-0.5">
            <div className="flex items-center gap-2 font-medium text-foreground">
              {side.id === "current" ? (
                <IconDeviceDesktop className="size-4 flex-none text-emerald-400" aria-hidden />
              ) : (
                <IconArchive className="size-4 flex-none text-brand-hover" aria-hidden />
              )}
              <span>{side.label}</span>
            </div>
            {side.id === "kept" && keptMeta && (
              <span className="text-[12.5px] font-normal text-foreground-2">{keptMeta}</span>
            )}
          </div>
        ))}
      </div>

      <div className="inside-row">
        <div className="inside-label">
          <IconFileInfo aria-hidden />
          File
        </div>
        {sides.map((side, i) => (
          <FileSummaryCell
            key={side.id}
            side={side}
            delta={isPair && i === 1 ? sizeDelta : null}
            onRetry={onRetry}
          />
        ))}
      </div>

      {sides.some((s) => s.info || s.loading) &&
        rows.map((row) => {
          const { label, Icon, color } = row;
          return (
            <div className="inside-row" key={label}>
              <h3 className={cn("inside-label font-medium", color)}>
                <Icon aria-hidden />
                {label}
              </h3>
              {"type" in row && row.type ? (
                <Tracks
                  sides={sides}
                  type={row.type}
                  all={allSubs}
                  onToggle={() => setAllSubs((v) => !v)}
                />
              ) : (
                sides.map(({ id, info, loading }, i) => (
                  <div key={id}>
                    {info ? (
                      row.cell!(info, i)
                    ) : loading ? (
                      <Skeleton className="h-5 w-3/4" />
                    ) : (
                      <span className="text-foreground-2">—</span>
                    )}
                  </div>
                ))
              )}
            </div>
          );
        })}
    </section>
  );
}

function FileSummaryCell({
  side,
  delta,
  onRetry,
}: {
  side: SideState;
  delta: { text: string; tone: TagTone } | null;
  onRetry: () => void;
}) {
  if (side.loading) {
    return (
      <div className="flex flex-col gap-2">
        <Skeleton className="h-5 w-48" />
        <Skeleton className="h-4 w-full" />
      </div>
    );
  }
  if (side.error) {
    return (
      <div role="alert" className="flex flex-col items-start gap-2 text-[13.5px] text-rose-300">
        <span>{side.error}</span>
        <Button size="sm" variant="outline" onClick={onRetry}>
          <IconRefresh className="size-4" />
          Try again
        </Button>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-2">
      {side.info ? (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[14px]">
          {side.info.container && <Tag>{side.info.container}</Tag>}
          <span className="inside-stat">
            <IconClock aria-hidden />
            {formatDuration(side.info.duration_seconds) ?? "—"}
          </span>
          <span className="inside-stat font-mono tabular-nums">
            <IconDatabase aria-hidden />
            {formatBytes(side.size)}
          </span>
          {delta && <Tag tone={delta.tone}>{delta.text}</Tag>}
        </div>
      ) : (
        <p className="text-foreground-2">File details unavailable</p>
      )}
      {side.fileName && (
        <p
          className="font-mono text-[12.5px] leading-snug break-all text-foreground-2"
          title={side.fileName}
        >
          {side.fileName}
        </p>
      )}
      {side.info?.errors[0] && (
        <p className="text-[13px] text-amber-300">Reader error · {side.info.errors[0]}</p>
      )}
    </div>
  );
}

type TagTone = "muted" | "brand" | "hdr" | "new" | "lost" | "caption";
const TAG_TONE: Record<TagTone, string> = {
  muted: "border-border bg-white/5 text-foreground-2",
  brand: "border-brand/40 bg-brand/15 text-brand-foreground",
  caption: "border-teal-400/30 bg-teal-400/10 text-teal-200",
  hdr: "border-violet-400/40 bg-violet-400/12 text-violet-200",
  new: "border-emerald-500/40 bg-emerald-500/12 text-emerald-300",
  lost: "border-amber-500/40 bg-amber-500/12 text-amber-300",
};

function Tag({ children, tone = "muted" }: { children: React.ReactNode; tone?: TagTone }) {
  return (
    <span
      className={cn(
        "inline-flex max-w-full items-center rounded border px-1.5 py-0.5 text-[12.5px] leading-tight font-medium",
        TAG_TONE[tone]
      )}
    >
      {children}
    </span>
  );
}

function PictureCell({ info }: { info: MediaInfo }) {
  const video = mainVideo(info);
  if (!video) return <p className="text-foreground-2">No picture track</p>;
  const resolution = resolutionLabel(video.width, video.height);
  const fps = video.frame_rate ? `${Number(video.frame_rate.toFixed(3))}\u00a0fps` : null;
  const detail = [
    video.width && video.height ? `${video.width}×${video.height}` : null,
    fps,
  ].filter(Boolean);
  return (
    <div className="flex flex-col gap-1">
      <div className="flex flex-wrap items-center gap-1.5">
        {resolution && (
          <span className="font-display text-lg leading-tight font-semibold text-foreground">
            {resolution}
          </span>
        )}
        {video.hdr && <Tag tone="hdr">{video.hdr}</Tag>}
        {video.format && (
          <span className="inside-format">
            <Tag>{video.format}</Tag>
          </span>
        )}
      </div>
      {detail.length > 0 && (
        <p className="font-mono text-[13px] text-foreground-2 tabular-nums">{detail.join(" · ")}</p>
      )}
    </div>
  );
}

function BitrateCell({
  split,
  scale,
  change,
}: {
  split: BitrateSplit;
  scale: number;
  change: BitrateChange | null;
}) {
  const figures = [
    {
      label: "Video",
      value: split.video,
      about: split.videoEstimated,
      dot: "bg-violet-400",
      strong: true,
    },
    {
      label: "Audio",
      value: split.audio,
      about: split.audioKnown > 0 && split.audioKnown < split.audioTracks,
      dot: "bg-sky-400",
      strong: false,
    },
    { label: "Total", value: split.total, about: false, dot: null, strong: false },
  ];
  const note = split.videoEstimated
    ? "≈ Video estimated from total minus audio."
    : !split.video && !split.audio && split.total
      ? "Only the total bitrate is available."
      : split.audioKnown > 0 && split.audioKnown < split.audioTracks
        ? `Audio counts ${split.audioKnown} of ${split.audioTracks} tracks that record a bitrate.`
        : null;

  return (
    <div className="flex flex-col gap-2">
      <dl className="inside-rates">
        {figures.map((figure) => (
          <div key={figure.label} className="min-w-0">
            <dt className="flex items-center gap-1.5 text-[13px] text-foreground-2">
              {figure.dot && (
                <span className={cn("size-2 flex-none rounded-full", figure.dot)} aria-hidden />
              )}
              {figure.label}
            </dt>
            <dd
              className={cn(
                "mt-0.5 font-mono text-[14px] tabular-nums",
                figure.strong ? "font-semibold text-foreground" : "text-foreground-2"
              )}
            >
              {figure.value ? (
                <>
                  {figure.about && <span className="text-foreground-3">≈</span>}
                  {formatBitrate(figure.value)}
                </>
              ) : (
                <span className="text-muted-foreground/70">—</span>
              )}
            </dd>
          </div>
        ))}
      </dl>
      <SplitBar split={split} scale={scale} />
      {change && <ChangeLine change={change} />}
      {note && <p className="text-[13px] leading-snug text-foreground-2">{note}</p>}
    </div>
  );
}

function SplitBar({ split, scale }: { split: BitrateSplit; scale: number }) {
  if (!scale || !split.total) return null;
  const video = split.video ?? 0;
  const audio = split.audio ?? 0;
  const fit = video + audio > split.total ? split.total / (video + audio) : 1;
  const rest = Math.max(0, split.total - (video + audio) * fit);
  const parts = [
    { key: "video", value: video * fit, className: "bg-violet-400" },
    { key: "audio", value: audio * fit, className: "bg-sky-400" },
    { key: "rest", value: rest, className: "bg-foreground-2/40" },
  ].filter((part) => part.value > 0);
  return (
    <div
      className="flex h-2 w-full gap-px overflow-hidden rounded-full bg-white/8"
      title="Purple: video · Blue: audio · Grey: subtitles and container overhead"
      aria-hidden
    >
      {parts.map((part) => (
        <div
          key={part.key}
          className={cn(
            "h-full flex-none first:rounded-l-full last:rounded-r-full",
            part.className
          )}
          style={{ width: `${(part.value / scale) * 100}%` }}
        />
      ))}
    </div>
  );
}

const CHANGE_TONE: Record<Difference["tone"], string> = {
  better: "text-emerald-300",
  worse: "text-amber-300",
  neutral: "text-foreground-2",
};

function ChangeLine({ change }: { change: BitrateChange }) {
  const what = change.measure === "video" ? "video bitrate" : "overall bitrate";
  if (Math.abs(change.change) < 0.05) {
    return (
      <p className="text-[13px] text-foreground-2">About the same {what} as the library copy</p>
    );
  }
  const tone = bitrateTone(change);
  const Icon = change.change < 0 ? IconArrowDownRight : IconArrowUpRight;
  return (
    <p className={cn("text-[13px] font-medium", CHANGE_TONE[tone])}>
      <Icon className="mr-1 inline size-4" aria-hidden />
      {change.estimated ? "About " : ""}
      {percentChange(change.change)} {what} than the library copy
      {change.unlike && (
        <span className="font-normal text-foreground-2">
          {" · "}
          {change.unlike === "resolution"
            ? "different resolution"
            : change.unlike === "format"
              ? "different video format"
              : "different audio tracks"}
        </span>
      )}
    </p>
  );
}

function Tracks({
  sides,
  type,
  all,
  onToggle,
}: {
  sides: SideState[];
  type: "audio" | "subtitles";
  all: boolean;
  onToggle: () => void;
}) {
  const columns = sides.map(({ info }, i) => ({
    tracks: info?.tracks.filter((t) => t.type === type) ?? [],
    unique:
      sides.length === 2 && info ? onlyOnOneSide(info, sides[1 - i]?.info) : new Set<string>(),
  }));
  const rows = new Map<string, MediaTrack[]>();
  columns.forEach(({ tracks }, i) => {
    const seen = new Map<string, number>();
    for (const track of tracks) {
      const language = trackKey(track);
      const n = seen.get(language) ?? 0;
      seen.set(language, n + 1);
      const key = `${language}-${n}`;
      const row = rows.get(key) ?? [];
      row[i] = track;
      rows.set(key, row);
    }
  });
  const fold = type === "subtitles" && rows.size > 8;
  const visible = Array.from(rows).slice(0, fold && !all ? 8 : undefined);

  return (
    <div className="inside-tracks">
      {columns.map(({ tracks }, i) => (
        <div key={sides[i].id} className="text-[13px] text-foreground-2">
          {!sides[i].info ? (
            sides[i].loading ? (
              <Skeleton className="h-4 w-24" />
            ) : (
              <span>—</span>
            )
          ) : tracks.length === 0 ? (
            "None"
          ) : (
            `${tracks.length} ${tracks.length === 1 ? "track" : "tracks"}`
          )}
        </div>
      ))}
      {visible.map(([key, row]) =>
        sides.map(({ id }, i) => {
          const track = row[i];
          return (
            <div key={id + key} className="inside-track">
              {track ? (
                <TrackLine
                  track={track}
                  only={columns[i].unique.has(trackKey(track)) ? id : null}
                />
              ) : (
                <span className="text-foreground-2">—</span>
              )}
            </div>
          );
        })
      )}
      {fold && (
        <button
          type="button"
          className="col-span-full mt-1 min-h-9 justify-self-start text-[13.5px] font-medium text-brand-foreground hover:underline"
          aria-expanded={all}
          onClick={onToggle}
        >
          {all ? "Show fewer subtitles" : `Show all ${rows.size} subtitles`}{" "}
          <IconChevronDown aria-hidden className={cn("inline size-4", all && "rotate-180")} />
        </button>
      )}
    </div>
  );
}

function TrackLine({ track, only }: { track: MediaTrack; only: SideId | null }) {
  const language = languageLabel(track);
  const detail = [
    track.type === "audio" ? channelsLabel(track.channels) : null,
    track.format,
    track.type === "audio" ? formatBitrate(track.bitrate) : null,
  ]
    .filter(Boolean)
    .join(" · ");
  const flags = [
    track.default && "Default",
    track.forced && "Forced",
    track.hearing_impaired && "SDH",
    track.visual_impaired && "Audio description",
    track.commentary && "Commentary",
    track.original && "Original",
  ].filter(Boolean) as string[];
  const name =
    track.name && track.name.trim().toLowerCase() !== language.toLowerCase() ? track.name : null;

  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
        <span
          className={cn(
            "text-[14px] font-medium",
            only === "current"
              ? "text-amber-200"
              : only === "kept"
                ? "text-emerald-200"
                : "text-foreground"
          )}
        >
          {language}
        </span>

        {flags.map((flag) => (
          <Tag
            key={flag}
            tone={
              flag === "Default"
                ? "brand"
                : flag === "Forced" || flag === "SDH"
                  ? "caption"
                  : "muted"
            }
          >
            {flag}
          </Tag>
        ))}
        {only === "current" && <Tag tone="lost">Missing in backup</Tag>}
        {only === "kept" && <Tag tone="new">Added in backup</Tag>}
        {detail && (
          <span className="inside-codec font-mono text-[13px] text-foreground-2">{detail}</span>
        )}
      </div>
      {name && (
        <p className="mt-0.5 text-[13px] text-foreground-2" title={name}>
          {name}
        </p>
      )}
    </div>
  );
}

function ExtrasCell({ info }: { info: MediaInfo }) {
  const parts = [
    info.chapters ? `${info.chapters} chapter${info.chapters === 1 ? "" : "s"}` : null,
    info.fonts ? `${info.fonts} font${info.fonts === 1 ? "" : "s"}` : null,
  ].filter(Boolean);
  return <p className="text-[14px]">{parts.length ? parts.join(" · ") : "None"}</p>;
}

function ComparePaths({ sides }: { sides: SideState[] }) {
  if (!sides.some((s) => s.read || s.fileName)) return null;
  return (
    <details className="group border-t border-border bg-sidebar/60 text-[13px]">
      <summary className="flex min-h-11 cursor-pointer list-none items-center gap-2 px-4 font-medium text-foreground-2 hover:text-foreground">
        <IconFileInfo className="size-4" aria-hidden />
        File names and reader details
        <IconChevronDown aria-hidden className="ml-auto size-4 group-open:rotate-180" />
      </summary>
      <div className="space-y-3 px-4 pb-4">
        {sides.map((side) => (
          <div key={side.id} className="space-y-0.5">
            <p className="font-medium text-foreground">{side.label}</p>
            {side.fileName && (
              <p className="font-mono text-[12.5px] break-all text-foreground-2 select-text">
                {side.fileName}
              </p>
            )}
            {side.read && (
              <p className="text-[12.5px] text-muted-foreground">
                {side.read.tool} {side.read.tool_version}
                {side.read.seconds != null && ` · ${side.read.seconds.toFixed(2)} s`}
              </p>
            )}
          </div>
        ))}
      </div>
    </details>
  );
}
