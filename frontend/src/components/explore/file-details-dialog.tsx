import { useState } from "react";
import {
  IconAdjustmentsHorizontal,
  IconBadgeCc,
  IconChevronDown,
  IconClock,
  IconDatabase,
  IconDownload,
  IconFileInfo,
  IconGauge,
  IconMovie,
  IconPaperclip,
  IconVolume,
  IconAlertTriangle,
  IconArrowDownRight,
  IconArrowUpRight,
  IconArrowsDiff,
  IconCircleCheck,
  IconCircleArrowUp,
  IconInfoCircle,
  IconLoader2,
  IconMinus,
  IconPlus,
  IconPoint,
  IconRefresh,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { useFileHistory } from "@/hooks/useMediaFiles";
import { useFileDetails } from "@/hooks/useMediaTools";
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
  type Difference,
  type Verdict,
} from "@/lib/media-details";
import type { ExploreEpisode } from "@/lib/explore-types";
import type { FileEvent } from "@/lib/media-file-types";
import { EVENT_LABEL, whenText } from "@/lib/media-index-format";
import type { MediaInfo, MediaProbe, MediaTrack } from "@/lib/media-tools-types";
import { LocationIcon } from "./explore-bits";
import { cn } from "@/lib/utils";
import "./file-details.css";

/**
 * What one file holds, read from the file itself on both servers.
 *
 * Built to be read at a glance: the verdict first ("the remote copy loses
 * something"), then the sentences behind it, then both copies line by line —
 * picture, bitrate, length, size, audio, subtitles — with every language that
 * only one side has picked out. Read only on both servers; each side is read
 * once and kept, so opening the same file again asks nothing.
 */

type Side = "local" | "remote";

const SIDE_LABEL: Record<Side, string> = { local: "Media server", remote: "Remote server" };

interface SideState {
  side: Side;
  present: boolean;
  loading: boolean;
  error: string | null;
  probe: MediaProbe | null;
  info: MediaInfo | null;
  retry: () => void;
}

export function FileDetailsDialog({
  open,
  onOpenChange,
  mediaType,
  title,
  episode,
  localView = false,
  onEditTracks,
  onFreshCopy,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  mediaType: string;
  /** The series or movie folder. */
  title: string;
  episode: ExploreEpisode | null;
  /** Local inspects one file and cannot infer whether a remote copy exists. */
  localView?: boolean;
  /** The media server has the file: open Edit tracks on it. */
  onEditTracks?: () => void;
  /**
   * Both servers have the file: fetch the remote copy on purpose, over the one
   * here. Opens the usual Replace review, where the copy here goes to Backups.
   */
  onFreshCopy?: () => void;
}) {
  const [tab, setTab] = useState<"inside" | "history">("inside");
  const history = useFileHistory(mediaType, episode?.local_path ?? null, open && tab === "history");
  const local = useFileDetails(
    "local",
    mediaType,
    episode?.local_path ?? null,
    { size: episode?.local_size ?? null, mtime: episode?.local_mtime ?? null },
    open
  );
  const remote = useFileDetails(
    "remote",
    mediaType,
    localView ? null : (episode?.remote_path ?? null),
    { size: episode?.remote_size ?? null, mtime: episode?.remote_mtime ?? null },
    open
  );

  const state = (side: Side, query: typeof local, path: string | null): SideState => {
    const probe = query.data ?? null;
    return {
      side,
      present: Boolean(path),
      loading: query.isFetching && !probe,
      error: query.isError
        ? errorText(
            query.error,
            `Could not read the file on the ${SIDE_LABEL[side].toLowerCase()}.`
          )
        : probe && !probe.ok
          ? (probe.error ?? `${probe.tool} could not read the file.`)
          : null,
      probe,
      info: probe?.ok ? probe.info : null,
      retry: () => void query.refetch(),
    };
  };
  const sides = [
    state("local", local, episode?.local_path ?? null),
    state("remote", remote, localView ? null : (episode?.remote_path ?? null)),
  ];
  const shown = sides.filter((side) => side.present);
  const isMovie = episode?.episode === null;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className={cn(
          "ex-dialog inside flex max-h-[90dvh] flex-col gap-0 overflow-hidden p-0",
          shown.length === 2 ? "sm:max-w-5xl" : "sm:max-w-2xl"
        )}
      >
        <DialogHeader className="shrink-0 gap-1.5 border-b border-border bg-sidebar px-4 py-3">
          <div className="flex items-center gap-1" role="tablist" aria-label="File details">
            {(
              [
                ["inside", "What’s inside"],
                ["history", "History"],
              ] as const
            ).map(([id, label]) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={tab === id}
                // History is of the copy on the media server.
                disabled={id === "history" && !episode?.local_path}
                onClick={() => setTab(id)}
                className={cn(
                  "rounded-md px-2 py-1 text-[0.8125rem] transition-colors disabled:opacity-40",
                  tab === id
                    ? "bg-elevated font-medium text-foreground"
                    : "text-foreground-2 hover:text-foreground"
                )}
              >
                {label}
              </button>
            ))}
          </div>
          <DialogTitle className="line-clamp-2 text-left leading-tight" title={title}>
            {episode && !isMovie && (
              <span className="mr-2 inline-flex align-middle">
                <Tag tone="brand">{episode.code}</Tag>
              </span>
            )}
            {title}
          </DialogTitle>
          <DialogDescription className="sr-only">
            Read-only media details from {shown.length === 2 ? "both copies" : "the file"}.
          </DialogDescription>
        </DialogHeader>
        <div className="min-h-0 overflow-y-auto">
          {episode && tab === "history" && (
            <HistoryPane
              loading={history.isPending}
              error={
                history.isError
                  ? errorText(history.error, "Could not load this file’s history.")
                  : null
              }
              known={Boolean(history.data?.file)}
              events={history.data?.events ?? []}
              edited={Boolean(episode.local_edited)}
              onFreshCopy={
                onFreshCopy && episode.local_path && episode.remote_path ? onFreshCopy : undefined
              }
            />
          )}
          {episode && tab === "inside" && (
            <>
              {!localView && (
                <div className="p-3">
                  <Summary episode={episode} local={sides[0]} remote={sides[1]} />
                </div>
              )}
              <CompareGrid
                key={episode.local_path ?? episode.remote_path}
                sides={shown}
                onEditTracks={onEditTracks}
              />
              <FilePaths sides={shown} episode={episode} />
            </>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}

// ------------------------------------------------------------------ history

/**
 * What happened to the copy on the media server, newest first: arrived,
 * replaced, upgraded, tracks edited, renamed, restored. The same lines the
 * Media index shows; here they are one click from the file.
 */
function HistoryPane({
  loading,
  error,
  known,
  events,
  edited,
  onFreshCopy,
}: {
  loading: boolean;
  error: string | null;
  known: boolean;
  events: FileEvent[];
  edited: boolean;
  onFreshCopy?: () => void;
}) {
  return (
    <div className="flex flex-col gap-3 p-4">
      {onFreshCopy && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-border bg-well px-3 py-2.5">
          <p className="min-w-0 flex-1 text-[0.8125rem] text-foreground-2">
            {edited
              ? "The tracks of this file were edited here. The remote server still has it as it was."
              : "The remote server has a copy of this file."}{" "}
            A fresh copy replaces the one here, which is kept in Backups.
          </p>
          <Button
            size="sm"
            variant="outline"
            className="h-7 text-[0.8125rem]"
            onClick={onFreshCopy}
          >
            <IconDownload className="size-3.5" />
            Get a fresh copy
          </Button>
        </div>
      )}
      {loading ? (
        <div className="flex flex-col gap-2">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-2/3" />
        </div>
      ) : error ? (
        <Note Icon={IconAlertTriangle} text={error} />
      ) : !known || !events.length ? (
        <Note
          Icon={IconInfoCircle}
          text="Nothing is recorded for this file yet. History starts when a sync, an edit, a rename or a restore touches it, or when Check files reads the library (Library → Media index). Test mode records nothing."
        />
      ) : (
        <ol className="flex flex-col">
          {events.map((event) => (
            <HistoryLine key={event.id} event={event} />
          ))}
        </ol>
      )}
    </div>
  );
}

function HistoryLine({ event }: { event: FileEvent }) {
  const moved = event.path_before && event.path_after && event.path_before !== event.path_after;
  const resized =
    event.size_before != null && event.size_after != null && event.size_before !== event.size_after;
  const lostEdit = Boolean(event.detail?.edit_replaced);
  return (
    <li className="flex flex-col gap-0.5 border-t border-border py-2.5 first:border-t-0 first:pt-0">
      <span className="flex flex-wrap items-baseline gap-x-2">
        <b className="text-[0.875rem] font-semibold text-foreground">
          {EVENT_LABEL[event.kind] ?? event.kind}
        </b>
        <span className="text-xs text-muted-foreground">
          {whenText(event.at)}
          {event.actor_name ? `, by ${event.actor_name}` : ""}
        </span>
      </span>
      {event.summary && <p className="text-[0.8125rem] text-foreground-2">{event.summary}</p>}
      {lostEdit && (
        <p className="text-[0.8125rem] text-amber-300/90">
          The copy it replaced had edited tracks. That copy is in Backups; the edit can be made
          again with Edit tracks → Re-apply last edit.
        </p>
      )}
      {moved && (
        <p className="font-mono text-[11px] break-all text-muted-foreground">
          was {event.path_before}
        </p>
      )}
      {resized && (
        <p className="text-xs text-muted-foreground">
          Size {formatBytes(event.size_before)} to {formatBytes(event.size_after)}
        </p>
      )}
      {(event.transfer_id || event.backup_capture_id || event.edit_job_id) && (
        <span className="mt-0.5 flex flex-wrap gap-1.5">
          {event.transfer_id && <Tag>Transfer {event.transfer_id}</Tag>}
          {event.backup_capture_id && <Tag>Kept in Backups</Tag>}
          {event.edit_job_id && <Tag>Edit {event.edit_job_id}</Tag>}
        </span>
      )}
    </li>
  );
}

// ------------------------------------------------------------------ verdict

const VERDICT: Record<
  Verdict,
  { title: string; Icon: typeof IconCircleCheck; box: string; icon: string }
> = {
  same: {
    title: "Same on both servers",
    Icon: IconCircleCheck,
    box: "border-emerald-500/30 bg-emerald-500/8",
    icon: "text-emerald-300",
  },
  better: {
    title: "The remote copy is better",
    Icon: IconCircleArrowUp,
    box: "border-emerald-500/30 bg-emerald-500/8",
    icon: "text-emerald-300",
  },
  worse: {
    title: "The remote copy loses something",
    Icon: IconAlertTriangle,
    box: "border-amber-500/35 bg-amber-500/8",
    icon: "text-amber-300",
  },
  mixed: {
    title: "Remote gains and losses",
    Icon: IconArrowsDiff,
    box: "border-amber-500/35 bg-amber-500/8",
    icon: "text-amber-300",
  },
  minor: {
    title: "Small differences",
    Icon: IconInfoCircle,
    box: "border-border bg-elevated",
    icon: "text-muted-foreground",
  },
};

const ORDER: Record<Difference["tone"], number> = { worse: 0, better: 1, neutral: 2 };

function Summary({
  episode,
  local,
  remote,
}: {
  episode: ExploreEpisode;
  local: SideState;
  remote: SideState;
}) {
  if (!local.present || !remote.present) {
    const text = !remote.present
      ? "Only on the media server."
      : "Not on the media server yet. This is what a download would bring.";
    return <Note Icon={IconInfoCircle} text={text} />;
  }
  if (local.loading || remote.loading) {
    return <Note Icon={IconLoader2} spin text="Reading both copies…" />;
  }
  if (!local.info || !remote.info) {
    return (
      <Note
        Icon={IconInfoCircle}
        text="The two copies cannot be compared until both have been read."
      />
    );
  }

  const differences = compareCopies(
    local.info,
    remote.info,
    local.probe?.size ?? null,
    remote.probe?.size ?? null
  ).sort((a, b) => ORDER[a.tone] - ORDER[b.tone]);
  const verdict = verdictOf(differences);
  const meta = VERDICT[verdict];
  return (
    <section className={cn("rounded-lg border px-4 py-3", meta.box)}>
      <p className="flex items-center gap-2 font-display text-[0.9375rem] font-medium text-foreground">
        <meta.Icon className={cn("size-[18px] flex-none", meta.icon)} />
        {meta.title}
      </p>
      {verdict === "same" ? (
        <p className="mt-1 pl-[26px] text-[0.8125rem] text-muted-foreground">
          Same picture, length, audio and subtitle languages, and a similar bitrate.
          {episode.label === "UPGRADED" &&
            " The files differ in size or name, not in what they hold."}
        </p>
      ) : (
        <ul className="mt-2 flex flex-col gap-1 sm:pl-[26px]">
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
        : { Icon: IconPoint, tone: "text-muted-foreground" };
  return (
    <li className="flex items-start gap-2 text-[0.8125rem] leading-snug text-foreground-2">
      <Icon className={cn("mt-[2px] size-3.5 flex-none", tone)} aria-hidden />
      <span>
        <span className="sr-only">
          {difference.tone === "better" ? "Gain: " : difference.tone === "worse" ? "Loss: " : ""}
        </span>
        {difference.text}
      </span>
    </li>
  );
}

function Note({ Icon, text, spin }: { Icon: typeof IconInfoCircle; text: string; spin?: boolean }) {
  return (
    <p className="flex items-center gap-2 rounded-lg border border-border bg-elevated px-4 py-3 text-[0.8125rem] text-muted-foreground">
      <Icon className={cn("size-4 flex-none", spin && "animate-spin")} />
      {text}
    </p>
  );
}

// ------------------------------------------------------------------ the grid

function CompareGrid({ sides, onEditTracks }: { sides: SideState[]; onEditTracks?: () => void }) {
  const [allSubs, setAllSubs] = useState(false);
  const [first, second] = sides;
  const splits = sides.map(({ info, probe }) => info && bitrateSplit(info, probe?.size ?? null));
  const scale = Math.max(
    0,
    ...splits.map((s) => Math.max(s?.total ?? 0, (s?.video ?? 0) + (s?.audio ?? 0)))
  );
  const change =
    first?.info && second?.info && splits[0] && splits[1]
      ? bitrateChange(first.info, splits[0], second.info, splits[1])
      : null;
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
        <BitrateCell split={splits[i]!} scale={scale} change={i === 1 ? change : null} />
      ),
    },
    { label: "Audio", Icon: IconVolume, color: "text-sky-300", type: "audio" },
    { label: "Subtitles", Icon: IconBadgeCc, color: "text-teal-300", type: "subtitles" },
    {
      label: "Extras",
      Icon: IconPaperclip,
      color: "text-foreground-2",
      cell: (info: MediaInfo) => <ExtrasCell info={info} />,
    },
  ] as const;
  return (
    <section className="inside-grid" data-pair={sides.length === 2}>
      <div className="inside-row inside-sources">
        <div className="inside-label">Source</div>
        {sides.map(({ side }) => (
          <div key={side} className="flex items-center gap-2">
            <LocationIcon remote={side === "remote"} />
            {SIDE_LABEL[side]}
            {side === "local" && onEditTracks && (
              <Button
                size="sm"
                variant="ghost"
                className="inside-edit ml-auto gap-1.5"
                onClick={onEditTracks}
              >
                <IconAdjustmentsHorizontal aria-hidden />
                Edit tracks
              </Button>
            )}
          </div>
        ))}
      </div>
      <div className="inside-row">
        <div className="inside-label">
          <IconFileInfo aria-hidden />
          File
        </div>
        {sides.map((side) => (
          <SideHeader key={side.side} side={side} />
        ))}
      </div>
      {sides.some((s) => s.info) &&
        rows.map((row) => {
          const { label, Icon, color } = row;
          return (
            <div className="inside-row" key={label}>
              <h3 className={cn("inside-label", color)}>
                <Icon aria-hidden />
                {label}
              </h3>
              {"type" in row ? (
                <Tracks
                  sides={sides}
                  type={row.type}
                  all={allSubs}
                  onToggle={() => setAllSubs((v) => !v)}
                />
              ) : (
                sides.map(({ side, info, loading }, i) => (
                  <div key={side}>
                    {sides.length === 2 && <span className="sr-only">{SIDE_LABEL[side]}</span>}
                    {info ? row.cell(info, i) : <Unavailable loading={loading} />}
                  </div>
                ))
              )}
            </div>
          );
        })}
    </section>
  );
}

function Unavailable({ loading }: { loading: boolean }) {
  return loading ? <Skeleton className="h-4 w-3/4" /> : <span aria-label="Unavailable">—</span>;
}

function SideHeader({ side }: { side: SideState }) {
  const { info, probe, loading, error } = side;
  return (
    <div className="flex flex-col gap-1.5">
      {loading ? (
        <p className="flex items-center gap-2 text-foreground-2">
          <IconLoader2 className="size-4 animate-spin" />
          Reading…
        </p>
      ) : error ? (
        <div role="alert" className="flex flex-col items-start gap-2 text-rose-300">
          {error}
          <Button size="sm" variant="outline" onClick={side.retry}>
            <IconRefresh />
            Try again
          </Button>
        </div>
      ) : info ? (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
          {info.container && <Tag>{info.container}</Tag>}
          <span className="inside-stat">
            <IconClock aria-hidden />
            <span className="sr-only">Duration</span>
            {formatDuration(info.duration_seconds) ?? "—"}
          </span>
          <span className="inside-stat">
            <IconDatabase aria-hidden />
            <span className="sr-only">File size</span>
            {formatBytes(probe?.size ?? null)}
          </span>
        </div>
      ) : (
        <p>File details unavailable</p>
      )}
      {info?.errors[0] && <p className="text-amber-300">Reader error · {info.errors[0]}</p>}
    </div>
  );
}

// ------------------------------------------------------------------ cells

function Tag({ children, tone = "muted" }: { children: React.ReactNode; tone?: TagTone }) {
  return (
    <span
      className={cn(
        "inline-flex max-w-full items-center rounded border px-1.5 py-px text-[0.8125rem] leading-tight",
        TAG_TONE[tone]
      )}
    >
      {children}
    </span>
  );
}

type TagTone = "muted" | "brand" | "hdr" | "new" | "lost" | "caption";
const TAG_TONE: Record<TagTone, string> = {
  muted: "border-border bg-white/5 text-foreground-2",
  brand: "border-fuchsia-400/35 bg-fuchsia-400/10 text-fuchsia-200",
  caption: "border-teal-400/30 bg-teal-400/10 text-teal-200",
  hdr: "border-violet-400/40 bg-violet-400/12 text-violet-200",
  new: "border-emerald-500/40 bg-emerald-500/12 text-emerald-300",
  lost: "border-amber-500/40 bg-amber-500/12 text-amber-300",
};

function PictureCell({ info }: { info: MediaInfo }) {
  const video = mainVideo(info);
  if (!video) return <p>No picture track</p>;
  const resolution = resolutionLabel(video.width, video.height);
  const detail = [
    video.width && video.height ? `${video.width}×${video.height}` : null,
    video.frame_rate ? `${video.frame_rate}\u00a0fps` : null,
  ].filter(Boolean);
  return (
    <div className="flex flex-col gap-1">
      <div className="flex flex-wrap items-center gap-1.5">
        {resolution && (
          <span className="font-display text-lg leading-tight text-foreground">{resolution}</span>
        )}
        {video.hdr && <Tag tone="hdr">{video.hdr}</Tag>}
        {video.format && (
          <span className="inside-format">
            <Tag>{video.format}</Tag>
          </span>
        )}
      </div>
      {detail.length > 0 && (
        <p className="text-[0.8125rem] text-foreground-2">{detail.join(" · ")}</p>
      )}
    </div>
  );
}

/**
 * How much data the copy spends on picture and sound: three figures in the
 * same place on both sides, so the eye goes straight across, and a bar on a
 * scale shared by both copies, so the one with more data is visibly longer.
 * On the remote side, one line says how its picture compares with yours.
 */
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
        ? `Audio counts the ${split.audioKnown} of ${split.audioTracks} tracks that record a bitrate.`
        : null;

  return (
    <div className="flex flex-col gap-2">
      <dl className="inside-rates">
        {figures.map((figure) => (
          <div key={figure.label} className="min-w-0">
            <dt className="flex items-center gap-1.5 text-[0.8125rem] text-foreground-2">
              {figure.dot && (
                <span className={cn("size-1.5 flex-none rounded-full", figure.dot)} aria-hidden />
              )}
              {figure.label}
            </dt>
            <dd
              className={cn(
                "mt-1 tabular-nums",
                figure.strong ? "text-sm text-foreground" : "text-sm text-foreground-2"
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
      {note && <p className="text-[0.8125rem] leading-snug text-foreground-3">{note}</p>}
    </div>
  );
}

function SplitBar({ split, scale }: { split: BitrateSplit; scale: number }) {
  if (!scale || !split.total) return null;
  const video = split.video ?? 0;
  const audio = split.audio ?? 0;
  // Track statistics are counted apart from the file size and can overshoot it a little.
  const fit = video + audio > split.total ? split.total / (video + audio) : 1;
  const rest = Math.max(0, split.total - (video + audio) * fit);
  const parts = [
    { key: "video", value: video * fit, className: "bg-violet-400" },
    { key: "audio", value: audio * fit, className: "bg-sky-400" },
    { key: "rest", value: rest, className: "bg-foreground-3/50" },
  ].filter((part) => part.value > 0);
  return (
    <div
      className="flex h-1.5 w-full gap-px overflow-hidden rounded-full bg-foreground/[0.06]"
      title="Purple: video · Blue: audio · Grey: subtitles and everything else"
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
  neutral: "text-foreground-3",
};

/** "▼ 36% lower video bitrate than yours", or "about the same as yours". */
function ChangeLine({ change }: { change: BitrateChange }) {
  const what = change.measure === "video" ? "video bitrate" : "overall bitrate";
  if (Math.abs(change.change) < 0.05)
    return <p className="text-[0.8125rem] text-foreground-3">About the same {what} as yours</p>;
  const tone = bitrateTone(change);
  const Icon = change.change < 0 ? IconArrowDownRight : IconArrowUpRight;
  return (
    <p className={cn("text-[0.8125rem] font-medium", CHANGE_TONE[tone])}>
      <Icon className="mr-1 inline size-3.5" aria-hidden />
      {change.estimated ? "About " : ""}
      {percentChange(change.change)} {what} than yours
      {change.unlike && (
        <span className="font-normal text-foreground-3">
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

/** Pair by language, keeping repeated tracks in their order within each language. */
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
    unique: info ? onlyOnOneSide(info, sides[1 - i]?.info) : new Set<string>(),
  }));
  const rows = new Map<string, MediaTrack[]>();
  columns.forEach(({ tracks }, i) => {
    const seen = new Map<string, number>();
    for (const track of tracks) {
      const language = trackKey(track);
      const n = seen.get(language) ?? 0;
      seen.set(language, n + 1);
      const key = language + "-" + n;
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
        <div key={sides[i].side} className="text-[0.8125rem] text-foreground-2">
          {sides.length === 2 && <span className="sr-only">{SIDE_LABEL[sides[i].side]}</span>}
          {!sides[i].info ? (
            <Unavailable loading={sides[i].loading} />
          ) : tracks.length === 0 ? (
            "None"
          ) : (
            tracks.length + (tracks.length === 1 ? " track" : " tracks")
          )}
        </div>
      ))}
      {visible.map(([key, row]) =>
        sides.map(({ side }, i) => {
          const track = row[i];
          return (
            <div key={side + key} className="inside-track">
              {sides.length === 2 && <span className="sr-only">{SIDE_LABEL[side]}</span>}
              {track ? (
                <TrackLine
                  track={track}
                  only={columns[i].unique.has(trackKey(track)) ? side : null}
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
          className="col-span-full min-h-9 justify-self-start text-violet-300 hover:underline"
          aria-expanded={all}
          onClick={onToggle}
        >
          {all ? "Show fewer subtitles" : "Show all subtitles"}{" "}
          <IconChevronDown aria-hidden className={cn("inline size-4", all && "rotate-180")} />
        </button>
      )}
    </div>
  );
}

/**
 * One audio or subtitle track: its language first, because that is what a
 * person is looking for, then how it sounds or what it is, then its flags.
 *
 * A language only this side has is tagged: on the media server "only here"
 * (taking the remote copy would lose it), on the remote server "new".
 */
function TrackLine({ track, only }: { track: MediaTrack; only: Side | null }) {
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
  // A name that only repeats the language says nothing new.
  const name =
    track.name && track.name.trim().toLowerCase() !== language.toLowerCase() ? track.name : null;

  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
        <span
          className={cn(
            "text-sm font-medium",
            only === "local"
              ? "text-amber-200"
              : only === "remote"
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
        {only === "local" && <Tag tone="lost">Only here</Tag>}
        {only === "remote" && <Tag tone="new">New</Tag>}
        {detail && (
          <span className="inside-codec text-[0.8125rem] text-foreground-2">{detail}</span>
        )}
      </div>
      {name && (
        <p className="text-[0.8125rem] text-foreground-2" title={name}>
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
  return <p>{parts.length ? parts.join(" · ") : "None"}</p>;
}

// ------------------------------------------------------------------ files

function FilePaths({ sides, episode }: { sides: SideState[]; episode: ExploreEpisode }) {
  return (
    <details className="group border-t border-border bg-sidebar text-[0.8125rem]">
      <summary className="flex min-h-11 cursor-pointer list-none items-center gap-2 px-4 text-foreground-2 hover:text-foreground">
        <IconFileInfo className="size-4" aria-hidden />
        File paths and reader details
        <IconChevronDown aria-hidden className="ml-auto size-4 group-open:rotate-180" />
      </summary>
      {sides.map(({ side, probe }) => (
        <div key={side} className="px-4 pb-4">
          <p className="flex items-center gap-2">
            <LocationIcon remote={side === "remote"} />
            {SIDE_LABEL[side]}
          </p>
          <p className="my-1 font-mono select-text">
            {side === "local" ? episode.local_path : episode.remote_path}
          </p>
          {probe && (
            <p className="text-foreground-2">
              {probe.tool} {probe.tool_version}
              {probe.seconds != null && " · " + probe.seconds.toFixed(2) + " s"}
            </p>
          )}
        </div>
      ))}
    </details>
  );
}
