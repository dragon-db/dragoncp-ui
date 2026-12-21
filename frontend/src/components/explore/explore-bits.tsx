import {
  IconAlertTriangle,
  IconCheck,
  IconCircleArrowUp,
  IconCircleHalf2,
  IconCloud,
  IconCloudOff,
  IconCloudQuestion,
  IconDownload,
  IconFolderExclamation,
  IconTool,
} from "@tabler/icons-react";
import { EPISODE_CODE } from "@/lib/media-filename";
import { cn } from "@/lib/utils";
import type { ExploreCounts, ExploreLabel, ExploreStatus } from "@/lib/explore-types";
import type { TitleSource } from "@/lib/rename-types";

/**
 * The shared vocabulary. Every badge and count on the Explore page comes from
 * a comparison label, so they are defined once here rather than per component.
 *
 * `NO_INFO` reads "Not on remote", not "Not checked". The comparison did run —
 * it found the remote holds no episodes for this title, either because the
 * folder is not there or because it is there and empty. "Not checked" said the
 * opposite of what happened and sent people looking for a button to press.
 */

export type ExploreIssue = "partial" | "missing" | "repair" | "upgrade" | "titles";

interface Marker {
  label: string;
  issue?: ExploreIssue;
  tone?: string;
  Icon?: typeof IconCheck;
}

const STATUS_META: Record<ExploreStatus, Marker & { Icon: typeof IconCheck }> = {
  SYNCED: {
    label: "Synced",
    tone: "border-emerald-500/35 bg-emerald-500/12 text-emerald-300",
    Icon: IconCheck,
  },
  NEEDS_REPAIR: { label: "Needs repair", issue: "repair", Icon: IconTool },
  OUT_OF_SYNC: { label: "Out of sync", issue: "missing", Icon: IconAlertTriangle },
  PARTIAL_SYNC: { label: "Partial", issue: "partial", Icon: IconCircleHalf2 },
  NO_INFO: {
    label: "Not on remote",
    tone: "border-transparent bg-transparent text-muted-foreground",
    Icon: IconCloudOff,
  },
};

export function LocationIcon({ remote }: { remote: boolean }) {
  return remote ? (
    <IconCloud aria-hidden className="size-[18px] flex-none fill-sky-400/15 text-sky-300" />
  ) : (
    <svg
      aria-hidden
      className="size-[18px] flex-none fill-emerald-400/15 text-emerald-300"
      viewBox="0 0 24 24"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M2 13 5.5 5.2A2 2 0 0 1 7.3 4h9.4a2 2 0 0 1 1.8 1.2L22 13v5a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2z" />
      <path d="M2 13h20M6 16.5h.01M10 16.5h.01" />
    </svg>
  );
}

/** Keep each server in the same position even when a copy is missing. */
export function CopyLocations({
  local,
  remote,
  nested = false,
}: {
  local: boolean;
  remote: boolean | null;
  nested?: boolean;
}) {
  const presence =
    remote === null
      ? "Local file. No recent comparison for this file on the remote server."
      : local && remote
        ? "On both local and remote servers"
        : local
          ? "Local only"
          : "Remote only";
  const label = nested ? `${presence}. The local copy is inside a nested folder.` : presence;
  return (
    <div className="ex-copies" role="img" aria-label={label} title={label}>
      {local ? <LocationIcon remote={false} /> : <span aria-hidden>—</span>}
      {remote === null ? (
        <IconCloudQuestion aria-hidden className="text-foreground-2" />
      ) : remote ? (
        <LocationIcon remote />
      ) : (
        <span aria-hidden>—</span>
      )}
    </div>
  );
}

/** One shape for every tag on a row, so a status and the tags beside it line up. */
const TAG_SHAPE = cn(
  "inline-flex flex-none items-center gap-[5px] rounded border px-1.5 py-px",
  "text-[0.8125rem] font-normal whitespace-nowrap"
);

/** The filename, with `S01E02` in the accent colour so it can be found fast. */
export function CodeInName({ name }: { name: string }) {
  const match = name.match(EPISODE_CODE);
  if (!match || match.index === undefined) return <>{name}</>;
  return (
    <>
      {name.slice(0, match.index)}
      <span className="ex-episode-code">{match[0]}</span>
      {name.slice(match.index + match[0].length)}
    </>
  );
}

export function TitleSourceTag({
  source,
  full = false,
}: {
  source: TitleSource | null;
  full?: boolean;
}) {
  if (!source) return null;
  return (
    <span
      className={cn(
        TAG_SHAPE,
        source === "tmdb"
          ? "border-cyan-400/40 bg-cyan-400/10 text-cyan-200"
          : "border-blue-400/45 bg-blue-400/15 text-blue-200"
      )}
    >
      {full && "Title from "}
      {source === "tmdb" ? "TMDB" : "Sonarr"}
    </span>
  );
}

export function StatusBadge({ status, className }: { status: ExploreStatus; className?: string }) {
  const meta = STATUS_META[status] ?? STATUS_META.NO_INFO;
  const { Icon } = meta;
  return (
    <span
      title={meta.label}
      data-issue={meta.issue}
      className={cn(
        TAG_SHAPE,
        "ex-state",
        meta.tone,
        status === "NO_INFO" && "ex-unavailable",
        className
      )}
    >
      <Icon aria-hidden className="size-3.5" />
      <span>{meta.label}</span>
    </span>
  );
}

const LABEL_META: Record<ExploreLabel, Marker> = {
  IN_SYNC: { ...STATUS_META.SYNCED, label: "In sync" },
  NESTED: { label: "Nested", issue: "repair", Icon: IconFolderExclamation },
  MISSING: { label: "Download", issue: "missing", Icon: IconDownload },
  UPGRADED: { label: "Upgrade", issue: "upgrade", Icon: IconCircleArrowUp },
  LOCAL_ONLY: { label: "Kept here", tone: "border-transparent text-muted-foreground bg-muted/60" },
};

/**
 * Beside a title's status: at least one of its files has a newer version on
 * the remote. Its own tag rather than a fifth status, because a series can be
 * missing one episode and have an upgrade for another — "Partial" alone could
 * not say which.
 */
export function UpgradeTag({ count, className }: { count: number; className?: string }) {
  if (count <= 0) return null;
  return (
    <span
      title={`${count} file${count === 1 ? " has" : "s have"} a different, usually newer, version on the remote server`}
      data-issue="upgrade"
      className={cn(TAG_SHAPE, className)}
    >
      <IconCircleArrowUp className="size-3" />
      Upgrade
    </span>
  );
}

/**
 * Beside a title's or season's status: some of its local files sit in a
 * nested folder. Hidden when the status already says "Needs repair", so the
 * row does not say the same thing twice.
 */
export function NestedTag({
  count,
  status,
  title,
  className,
}: {
  count?: number;
  status?: ExploreStatus;
  title?: string;
  className?: string;
}) {
  if (!count || status === "NEEDS_REPAIR") return null;
  return (
    <span
      title={
        title ??
        `${count} file${count === 1 ? " is" : "s are"} inside a nested folder, where the media server cannot see ${count === 1 ? "it" : "them"}. Repair moves ${count === 1 ? "it" : "them"} into place.`
      }
      data-issue="repair"
      className={cn(TAG_SHAPE, className)}
    >
      <IconFolderExclamation className="size-3" />
      Nested
    </span>
  );
}

/** The count inside TBA is how many episodes already have a title ready. */
export function TitlesTag({
  count,
  ready = 0,
  title,
  className,
}: {
  count: number;
  ready?: number;
  title?: string;
  className?: string;
}) {
  if (count <= 0 && ready <= 0) return null;
  const files = Math.max(count, ready);
  const still = `${files} episode${files === 1 ? " is" : "s are"} still named TBA`;
  return (
    <span
      title={
        title ??
        (ready > 0
          ? `${still}. ${ready} can get ${ready === 1 ? "its" : "their"} real title now.`
          : still)
      }
      data-issue="titles"
      className={cn(TAG_SHAPE, ready > 0 && "pr-[3px]", className)}
    >
      TBA
      {ready > 0 && <span className="ex-ready">{ready} ready</span>}
    </span>
  );
}

export function EpisodeLabel({ label, title }: { label: ExploreLabel; title?: string }) {
  const { Icon, issue, tone, label: text } = LABEL_META[label] ?? LABEL_META.IN_SYNC;
  return (
    <span title={title} data-issue={issue} className={cn(TAG_SHAPE, "ex-state", tone)}>
      {Icon && <Icon aria-hidden className="size-3.5" />}
      {text}
    </span>
  );
}

/**
 * The counts that matter, in the order you scan them. Zero values are dropped —
 * a season with nothing missing should not display "0 missing".
 */
export function CountChips({ counts, className }: { counts: ExploreCounts; className?: string }) {
  const chips: Array<{ n: number; label: string; issue?: ExploreIssue }> = [
    { n: counts.missing, label: "missing", issue: "missing" },
    { n: counts.upgraded, label: "upgraded", issue: "upgrade" },
    { n: counts.nested_files ?? 0, label: "nested", issue: "repair" },
    { n: counts.local_only, label: "kept here" },
    { n: counts.in_sync, label: "in sync" },
  ];
  const present = chips.filter((chip) => chip.n > 0);

  if (!present.length) return null;

  return (
    <span className={cn("flex items-center gap-2 font-mono text-[0.8125rem]", className)}>
      {present.map((chip) => (
        <span key={chip.label} data-issue={chip.issue} className="text-muted-foreground">
          {chip.n} {chip.label}
        </span>
      ))}
    </span>
  );
}
