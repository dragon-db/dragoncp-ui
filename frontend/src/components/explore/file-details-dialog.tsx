import { useState } from "react";
import {
  IconAdjustmentsHorizontal,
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
import type { MediaInfo, MediaProbe, MediaTrack } from "@/lib/media-tools-types";
import { cn } from "@/lib/utils";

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
  onEditTracks,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  mediaType: string;
  /** The series or movie folder. */
  title: string;
  episode: ExploreEpisode | null;
  /** The media server has the file: open Edit tracks on it. */
  onEditTracks?: () => void;
}) {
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
    episode?.remote_path ?? null,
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
    state("remote", remote, episode?.remote_path ?? null),
  ];
  const shown = sides.filter((side) => side.present);
  const isMovie = episode?.episode === null;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex max-h-[90vh] flex-col gap-0 overflow-hidden p-0 sm:max-w-4xl">
        <DialogHeader className="gap-1 border-b border-border px-5 py-4 pr-12">
          <p className="font-mono text-[10px] tracking-[0.14em] text-foreground-3 uppercase">
            What’s inside
          </p>
          <DialogTitle className="font-display text-[17px] leading-tight font-semibold">
            {title}
            {episode && !isMovie && <span className="text-brand-hover"> · {episode.code}</span>}
          </DialogTitle>
          <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
            <DialogDescription className="text-[12.5px]">
              Read from the file itself
              {shown.length === 2 ? " on both servers" : ""}. Nothing is changed.
            </DialogDescription>
            {onEditTracks && (
              <Button
                size="sm"
                variant="outline"
                className="h-7 text-[12px]"
                onClick={onEditTracks}
              >
                <IconAdjustmentsHorizontal className="size-3.5" />
                Edit tracks
              </Button>
            )}
          </div>
        </DialogHeader>

        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
          {episode && (
            <div className="flex flex-col gap-5">
              <Summary episode={episode} local={sides[0]} remote={sides[1]} />
              <CompareGrid sides={shown} />
              <FilePaths sides={shown} episode={episode} />
            </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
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
    title: "The remote copy gains some things and loses others",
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
      ? "Only on the media server: the remote server does not have this file."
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
      <p className="flex items-center gap-2 font-display text-[14.5px] font-semibold text-foreground">
        <meta.Icon className={cn("size-[18px] flex-none", meta.icon)} />
        {meta.title}
      </p>
      {verdict === "same" ? (
        <p className="mt-1 pl-[26px] text-[12.5px] text-muted-foreground">
          Same picture, length, audio and subtitle languages, and a similar bitrate.
          {episode.label === "UPGRADED" &&
            " The files differ in size or name, not in what they hold."}
        </p>
      ) : (
        <ul className="mt-2 flex flex-col gap-1.5 pl-[26px]">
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
    <li className="flex items-start gap-2 text-[12.5px] leading-snug text-foreground-2">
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
    <p className="flex items-center gap-2 rounded-lg border border-border bg-elevated px-4 py-3 text-[12.5px] text-muted-foreground">
      <Icon className={cn("size-4 flex-none", spin && "animate-spin")} />
      {text}
    </p>
  );
}

// ------------------------------------------------------------------ the grid

/**
 * Both copies, line by line. A three-column grid from `sm` up (row name, then
 * one column per server) so the two copies of each line sit side by side; on
 * a phone each line stacks, every value labelled with its server.
 */
function CompareGrid({ sides }: { sides: SideState[] }) {
  const [allSubs, setAllSubs] = useState(false);
  const two = sides.length === 2;
  const other = (side: SideState) => sides.find((s) => s !== side)?.info ?? null;
  const longestSubs = Math.max(
    0,
    ...sides.map((s) => s.info?.tracks.filter((t) => t.type === "subtitles").length ?? 0)
  );

  // Both bars share one scale, so the copy with more data has the longer bar.
  const split = (side: SideState) =>
    side.info ? bitrateSplit(side.info, side.probe?.size ?? null) : null;
  const splits = sides.map(split);
  const scale = Math.max(
    0,
    ...splits.map((s) => Math.max(s?.total ?? 0, (s?.video ?? 0) + (s?.audio ?? 0)))
  );
  const local = sides.find((s) => s.side === "local");
  const remote = sides.find((s) => s.side === "remote");
  const ls = local && split(local);
  const rs = remote && split(remote);
  const change =
    local?.info && remote?.info && ls && rs ? bitrateChange(local.info, ls, remote.info, rs) : null;

  const rows: Array<{ label: string; cell: (side: SideState) => React.ReactNode }> = [
    { label: "Picture", cell: (side) => <PictureCell info={side.info!} /> },
    {
      label: "Bitrate",
      cell: (side) => (
        <BitrateCell
          split={split(side)!}
          scale={scale}
          change={side.side === "remote" ? change : null}
        />
      ),
    },
    {
      label: "Length",
      cell: (side) => <Plain text={formatDuration(side.info!.duration_seconds)} mono />,
    },
    {
      label: "Size",
      cell: (side) => <Plain text={formatBytes(side.probe?.size ?? null)} mono />,
    },
    {
      label: "Audio",
      cell: (side) => <Tracks side={side} other={other(side)} type="audio" limit={null} />,
    },
    {
      label: "Subtitles",
      cell: (side) => (
        <Tracks side={side} other={other(side)} type="subtitles" limit={allSubs ? null : 8} />
      ),
    },
    { label: "Extras", cell: (side) => <ExtrasCell info={side.info!} /> },
  ];

  return (
    <section
      className={cn(
        "grid grid-cols-1 gap-x-5",
        two
          ? "sm:grid-cols-[84px_minmax(0,1fr)_minmax(0,1fr)]"
          : "sm:grid-cols-[84px_minmax(0,1fr)]"
      )}
    >
      <div className="hidden sm:block" />
      {sides.map((side) => (
        <SideHeader key={side.side} side={side} />
      ))}

      {rows.map((row) => (
        <Row key={row.label} label={row.label}>
          {sides.map((side) => (
            <Cell key={side.side} side={side} stacked={two}>
              {side.loading ? (
                <Skeleton className="h-4 w-3/4" />
              ) : side.info ? (
                row.cell(side)
              ) : (
                <Plain text={null} />
              )}
            </Cell>
          ))}
        </Row>
      ))}

      {longestSubs > 8 && (
        <div className="pt-2 sm:col-start-2 sm:col-end-[-1]">
          <button
            type="button"
            onClick={() => setAllSubs((value) => !value)}
            className="text-[12px] font-medium text-brand-hover hover:underline"
          >
            {allSubs ? "Show fewer subtitles" : `Show all ${longestSubs} subtitles`}
          </button>
        </div>
      )}
    </section>
  );
}

function SideHeader({ side }: { side: SideState }) {
  const read = side.probe;
  return (
    <div className="flex min-w-0 flex-col gap-1 border-b border-border pb-2.5 max-sm:pt-3">
      <p
        className={cn(
          "font-mono text-[10px] font-semibold tracking-[0.14em] uppercase",
          side.side === "local" ? "text-brand-hover" : "text-foreground-2"
        )}
      >
        {SIDE_LABEL[side.side]}
        {side.side === "local" && (
          <span className="ml-1.5 font-normal tracking-normal text-foreground-3 normal-case">
            yours
          </span>
        )}
      </p>
      {side.loading ? (
        <p className="flex items-center gap-1.5 text-[11.5px] text-muted-foreground">
          <IconLoader2 className="size-3 animate-spin" />
          Reading on the {SIDE_LABEL[side.side].toLowerCase()}…
        </p>
      ) : side.error ? (
        <div className="flex flex-col items-start gap-1.5">
          <p className="text-[12px] leading-snug text-rose-300">{side.error}</p>
          <Button
            size="sm"
            variant="outline"
            className="h-7 px-2 text-[11.5px]"
            onClick={side.retry}
          >
            <IconRefresh className="size-3.5" />
            Try again
          </Button>
        </div>
      ) : read ? (
        <p className="text-[11.5px] text-foreground-3">
          Read with {read.tool}
          {read.tool_version ? ` ${read.tool_version}` : ""}
          {read.seconds !== null ? ` in ${read.seconds.toFixed(2)} s` : ""}
        </p>
      ) : null}
      {side.info?.errors[0] && (
        <p className="text-[11.5px] leading-snug text-amber-300">
          The reader reported a problem: {side.info.errors[0]}
        </p>
      )}
    </div>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <>
      <p className="border-border pt-3.5 font-mono text-[10px] font-semibold tracking-[0.12em] text-foreground-3 uppercase sm:border-b sm:pb-3">
        {label}
      </p>
      {children}
    </>
  );
}

function Cell({
  side,
  stacked,
  children,
}: {
  side: SideState;
  stacked: boolean;
  children: React.ReactNode;
}) {
  return (
    <div className="min-w-0 border-b border-border/60 py-2 sm:border-border sm:pt-3 sm:pb-3">
      {stacked && (
        <p className="mb-1 font-mono text-[9px] tracking-[0.12em] text-foreground-3 uppercase sm:hidden">
          {SIDE_LABEL[side.side]}
        </p>
      )}
      {children}
    </div>
  );
}

function Plain({ text, mono }: { text: string | null; mono?: boolean }) {
  if (!text) return <p className="text-[12.5px] text-muted-foreground/70">—</p>;
  return <p className={cn("text-[13px] text-foreground", mono && "font-mono")}>{text}</p>;
}

// ------------------------------------------------------------------ cells

function Tag({ children, tone = "muted" }: { children: React.ReactNode; tone?: TagTone }) {
  return (
    <span
      className={cn(
        "inline-flex flex-none items-center rounded border px-1 py-px font-mono text-[9.5px] leading-[13px] whitespace-nowrap",
        TAG_TONE[tone]
      )}
    >
      {children}
    </span>
  );
}

type TagTone = "muted" | "brand" | "hdr" | "new" | "lost";
const TAG_TONE: Record<TagTone, string> = {
  muted: "border-border/80 text-foreground-3",
  brand: "border-brand/40 bg-brand/12 text-brand-foreground",
  hdr: "border-violet-400/40 bg-violet-400/12 text-violet-200",
  new: "border-emerald-500/40 bg-emerald-500/12 text-emerald-300",
  lost: "border-amber-500/40 bg-amber-500/12 text-amber-300",
};

function PictureCell({ info }: { info: MediaInfo }) {
  const video = mainVideo(info);
  if (!video) return <Plain text="No picture track" />;
  const resolution = resolutionLabel(video.width, video.height);
  const detail = [
    video.width && video.height ? `${video.width}×${video.height}` : null,
    video.frame_rate ? `${video.frame_rate} fps` : null,
  ].filter(Boolean);
  return (
    <div className="flex flex-col gap-1">
      <div className="flex flex-wrap items-center gap-1.5">
        {resolution && (
          <span className="font-display text-[15px] leading-none font-semibold text-foreground">
            {resolution}
          </span>
        )}
        {video.hdr && <Tag tone="hdr">{video.hdr}</Tag>}
        {video.format && <Tag>{video.format}</Tag>}
      </div>
      {detail.length > 0 && (
        <p className="font-mono text-[11px] text-foreground-3">{detail.join(" · ")}</p>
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
      dot: "bg-brand",
      strong: true,
    },
    {
      label: split.audioTracks > 1 ? `Audio ×${split.audioTracks}` : "Audio",
      value: split.audio,
      about: split.audioKnown > 0 && split.audioKnown < split.audioTracks,
      dot: "bg-sky-400",
      strong: false,
    },
    { label: "Total", value: split.total, about: false, dot: null, strong: false },
  ];
  const note = split.videoEstimated
    ? "Video worked out from the total: this file does not record it."
    : !split.video && !split.audio && split.total
      ? "This file does not record how its data splits between picture and sound."
      : split.audioKnown > 0 && split.audioKnown < split.audioTracks
        ? `Audio counts the ${split.audioKnown} of ${split.audioTracks} tracks that record a bitrate.`
        : null;

  return (
    <div className="flex flex-col gap-2">
      <dl className="grid grid-cols-3 gap-x-3">
        {figures.map((figure) => (
          <div key={figure.label} className="min-w-0">
            <dt className="flex items-center gap-1.5 font-mono text-[9.5px] tracking-[0.12em] whitespace-nowrap text-foreground-3 uppercase">
              {figure.dot && (
                <span className={cn("size-1.5 flex-none rounded-full", figure.dot)} aria-hidden />
              )}
              {figure.label}
            </dt>
            <dd
              className={cn(
                "mt-1 font-display leading-none whitespace-nowrap tabular-nums",
                figure.strong
                  ? "text-[15px] font-semibold text-foreground"
                  : "text-[14px] font-medium text-foreground-2"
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
      {note && <p className="text-[11px] leading-snug text-foreground-3">{note}</p>}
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
    { key: "video", value: video * fit, className: "bg-brand" },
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
    return <p className="text-[11.5px] text-foreground-3">About the same {what} as yours</p>;
  const tone = bitrateTone(change);
  const Icon = change.change < 0 ? IconArrowDownRight : IconArrowUpRight;
  return (
    <p className={cn("flex items-center gap-1 text-[11.5px] font-medium", CHANGE_TONE[tone])}>
      <Icon className="size-3.5 flex-none" aria-hidden />
      {change.estimated ? "About " : ""}
      {percentChange(change.change)} {what} than yours
      {change.unlike && (
        <span className="font-normal text-foreground-3">
          ·{" "}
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
  side,
  other,
  type,
  limit,
}: {
  side: SideState;
  other: MediaInfo | null;
  type: "audio" | "subtitles";
  limit: number | null;
}) {
  const tracks = side.info!.tracks.filter((track) => track.type === type);
  if (!tracks.length) {
    return <p className="text-[12.5px] text-muted-foreground italic">None</p>;
  }
  const unique = onlyOnOneSide(side.info!, other);
  const visible = limit === null ? tracks : tracks.slice(0, limit);
  return (
    <ul className="flex flex-col gap-1.5">
      {visible.map((track, index) => (
        <TrackLine
          key={`${track.index ?? index}`}
          track={track}
          only={unique.has(trackKey(track)) ? side.side : null}
        />
      ))}
      {visible.length < tracks.length && (
        <li className="text-[11.5px] text-foreground-3">
          and {tracks.length - visible.length} more
        </li>
      )}
    </ul>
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
    <li className="min-w-0">
      <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
        <span
          className={cn(
            "text-[13px] font-medium",
            only === "local"
              ? "text-amber-200"
              : only === "remote"
                ? "text-emerald-200"
                : "text-foreground"
          )}
        >
          {language}
        </span>
        {detail && <span className="font-mono text-[11px] text-foreground-3">{detail}</span>}
        {flags.map((flag) => (
          <Tag key={flag} tone={flag === "Default" ? "brand" : "muted"}>
            {flag}
          </Tag>
        ))}
        {only === "local" && <Tag tone="lost">only here</Tag>}
        {only === "remote" && <Tag tone="new">new</Tag>}
      </div>
      {name && (
        <p className="truncate text-[11px] text-foreground-3" title={name}>
          {name}
        </p>
      )}
    </li>
  );
}

function ExtrasCell({ info }: { info: MediaInfo }) {
  const parts = [
    info.chapters ? `${info.chapters} chapter${info.chapters === 1 ? "" : "s"}` : null,
    info.fonts ? `${info.fonts} font${info.fonts === 1 ? "" : "s"}` : null,
  ].filter(Boolean);
  return <Plain text={parts.length ? parts.join(" · ") : "None"} />;
}

// ------------------------------------------------------------------ files

function FilePaths({ sides, episode }: { sides: SideState[]; episode: ExploreEpisode }) {
  return (
    <section className="flex flex-col gap-1.5 border-t border-border pt-3.5">
      <p className="font-mono text-[10px] font-semibold tracking-[0.12em] text-foreground-3 uppercase">
        Files
      </p>
      {sides.map((side) => (
        <p
          key={side.side}
          className="grid grid-cols-1 gap-x-3 text-[11.5px] sm:grid-cols-[100px_minmax(0,1fr)]"
        >
          <span className="text-foreground-3">{SIDE_LABEL[side.side]}</span>
          <span className="font-mono break-all text-foreground-2">
            {side.side === "local" ? episode.local_path : episode.remote_path}
          </span>
        </p>
      ))}
    </section>
  );
}
