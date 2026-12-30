import {
  IconArrowsDiff,
  IconList,
  IconEye,
  IconInfoCircle,
  IconPlayerPlay,
  IconStack2,
} from "@tabler/icons-react";
import { Checkbox } from "@/components/ui/checkbox";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";
import {
  CodeInName,
  CopyLocations,
  EpisodeLabel,
  NestedTag,
  StatusBadge,
  TitlesTag,
  TitleSourceTag,
  UpgradeTag,
} from "./explore-bits";
import { clock, dateTime, day } from "@/lib/time";
import { formatBytes } from "@/lib/explore-format";
import { parseFilename } from "@/lib/media-filename";
import type { ExploreEpisode, ExploreSeason } from "@/lib/explore-types";
import type { TitleProposal } from "@/lib/rename-types";
import { MenuScrollArea, MenuTarget, type MenuSpec } from "./row-menu";
import { KeptMarker } from "@/components/backups/kept-versions";

/**
 * What is inside the selected node: seasons when a series is selected, episodes
 * when a season is.
 *
 * The Items column hides itself when the rows are files — a file has no child
 * items, and the width is better spent on the name. Rows keep their episode
 * order; sorting by title would put S02E11 before S02E01.
 */

export type ViewMode = "list" | "compare";
export function ViewModes({
  view,
  onChange,
}: {
  view: ViewMode;
  onChange: (value: ViewMode) => void;
}) {
  return (
    <div className="ex-modes" role="group" aria-label="View">
      {(
        [
          ["list", IconList, "List"],
          ["compare", IconArrowsDiff, "Compare"],
        ] as const
      ).map(([value, Icon, label]) => (
        <button
          key={value}
          type="button"
          aria-pressed={view === value}
          onClick={() => onChange(value)}
          className="flex items-center gap-1 text-muted-foreground hover:text-foreground"
        >
          <Icon className="size-3.5" aria-hidden />
          <span>{label}</span>
        </button>
      ))}
    </div>
  );
}

/**
 * The leading gutter that holds the tick box.
 *
 * On a phone the full-width version wastes about a fifth of the row on empty
 * space before the file name, so it narrows below `sm`. `overflow-visible`
 * lets the tick box's oversized touch area spill out of the cell instead of
 * being clipped back to sixteen pixels.
 */
const SELECT_COL = "w-8 overflow-visible pl-2 sm:w-9 sm:pl-3";
/** The name sits flush against that gutter on a phone, indented on a desktop. */
const NAME_COL = "pl-0 sm:pl-3";
/**
 * The file-name cell, which is the one place a row is allowed to grow.
 *
 * Every other cell is a fixed-height single line. This one carries names that
 * run past a hundred characters — and, in the richer views, the two sides of
 * the comparison — so it drops the table's `whitespace-nowrap` and its fixed
 * height and lets the row take the space it needs.
 */
const NAME_CELL = "h-auto min-h-[38px] overflow-visible py-2 whitespace-normal";

/**
 * The trailing gutter holding "What's inside". Narrow, and the button inside
 * it is quiet until the row is pointed at, so it never competes with the Sync
 * label; on a touch screen there is no hover, so it stays visible there.
 */
const DETAILS_COL = "w-8 overflow-visible pr-1 pl-0 sm:w-9 sm:pr-2";

/**
 * Opens what the file holds — picture, audio and subtitles, read on both
 * servers. Stops the click so it does not also tick the row.
 */
function DetailsButton({ code, onClick }: { code: string; onClick: () => void }) {
  return (
    <button
      type="button"
      title="What’s inside: picture, audio and subtitles on both servers"
      aria-label={`What’s inside ${code}`}
      onClick={(event) => {
        event.stopPropagation();
        onClick();
      }}
      className={cn(
        "grid size-7 place-items-center rounded-md text-muted-foreground transition-opacity",
        "hover:bg-accent hover:text-foreground focus-visible:opacity-100",
        "pointer-fine:opacity-75 pointer-fine:group-hover/row:opacity-100"
      )}
    >
      <IconInfoCircle className="size-4" />
    </button>
  );
}

/**
 * Base UI puts the tick box's hidden `input` beside it rather than inside it,
 * and forwards the click there. That click reaches the row and undoes the tick,
 * so the guard has to wrap both elements — putting it on the tick box alone
 * looks right and does nothing.
 */
export function TickCell({
  checked,
  indeterminate,
  label,
  onToggle,
}: {
  checked: boolean;
  indeterminate?: boolean;
  label: string;
  onToggle: () => void;
}) {
  return (
    <Td className={SELECT_COL}>
      <div className="flex items-center py-2.5 pr-2" onClick={(event) => event.stopPropagation()}>
        <Checkbox
          checked={checked}
          indeterminate={indeterminate}
          aria-label={label}
          onCheckedChange={onToggle}
        />
      </div>
    </Td>
  );
}

// Give each row one primary reason so the counts always add up.
// A nested local copy can have the same name, time and size as its remote copy.
function comparisonReason(row: ExploreEpisode | ExploreSeason) {
  if ("local_folder" in row) {
    if (!row.local_folder) return localItems(row) ? "loose in the show folder" : "remote only";
    if (!row.remote_folder) return "local only";
    if (row.status === "NEEDS_REPAIR") return "with nested files";
    if (row.local_folder !== row.remote_folder) return "folder name change";
    if (localItems(row) !== row.counts.remote_total) return "item count change";
    if (row.local_bytes !== row.remote_bytes) return "size change";
    if (row.status !== "SYNCED") return "content change";
  } else {
    if (!row.local_name) return "remote only";
    if (!row.remote_name) return "local only";
    if (row.label === "NESTED" || row.local_nested) return "nested locally";
    if (row.local_size !== row.remote_size) return "size change";
    if (row.local_name !== row.remote_name) return "name change";
    if (datesDiffer(row)) return "date change";
  }
  return "match";
}

function ComparisonHeading({ rows }: { rows: ExploreEpisode[] | ExploreSeason[] }) {
  const reasons = new Map<string, number>();
  for (const row of rows) {
    const reason = comparisonReason(row);
    reasons.set(reason, (reasons.get(reason) ?? 0) + 1);
  }
  const local = rows.length - (reasons.get("remote only") ?? 0);
  const remote = rows.length - (reasons.get("local only") ?? 0);
  return (
    <span className="ex-compare-heading" role="status">
      <span className="sr-only">Name comparison</span>
      <span className="text-emerald-300">Local {local}</span>
      <span className="text-sky-300">Remote {remote}</span>
      {Array.from(reasons, ([reason, count]) => (
        <span key={reason} className={reason === "match" ? "text-emerald-300" : "text-amber-300"}>
          {reason === "match"
            ? count === rows.length && count > 1
              ? `All ${count} match`
              : `${count} match${count === 1 ? "" : "es"}`
            : `${count} ${reason}${count > 1 && reason.endsWith("change") ? "s" : ""}`}
        </span>
      ))}
    </span>
  );
}

/** Use the same local-first order for every difference, even after a name wraps. */
function ComparisonValue({
  local,
  remote,
  names = false,
  titles,
}: {
  local: string | null;
  remote: string | null;
  names?: boolean;
  titles?: [string, string];
}) {
  if (local === null || remote === null || local === remote) {
    return <>{local ?? remote ?? "—"}</>;
  }
  return (
    <span className="ex-pair">
      {[local, remote].map((value, index) => {
        const side = index === 0 ? "Local" : "Remote";
        return (
          <span key={side} title={titles ? `${side} · ${titles[index]}` : side}>
            <span
              className={cn(
                names ? "ex-copy-label" : "ex-side",
                index === 0 ? "text-emerald-300" : "text-sky-300"
              )}
            >
              {names ? (
                side
              ) : (
                <>
                  <span aria-hidden>{side[0]}</span>
                  <span className="sr-only">{side}</span>
                </>
              )}
            </span>
            <span>{value}</span>
          </span>
        );
      })}
    </span>
  );
}

function CompareSize({ local, remote }: { local: number | null; remote: number | null }) {
  // Rounded sizes can hide a real difference between two releases.
  const size = (bytes: number | null) =>
    bytes == null ? null : bytes === 0 ? "0 B" : formatBytes(bytes);
  if (local !== null && remote !== null && local !== remote && size(local) === size(remote)) {
    const larger = remote > local ? "Remote" : "Local";
    return (
      <span title={`Local: ${local} B · Remote: ${remote} B`}>
        {size(local)}
        <span className="ex-size-delta">
          <span className={remote > local ? "text-sky-300" : "text-emerald-300"}>{larger}</span>
          <span className="sr-only"> larger by </span>+{size(Math.abs(remote - local))}
        </span>
      </span>
    );
  }
  return <ComparisonValue local={size(local)} remote={size(remote)} />;
}

function datesDiffer({ local_mtime: local, remote_mtime: remote }: ExploreEpisode) {
  return Boolean(local && remote && Math.floor(local) !== Math.floor(remote));
}

function CompareDate({ episode }: { episode: ExploreEpisode }) {
  const { local_mtime: local, remote_mtime: remote } = episode;
  if (!local || !remote || !datesDiffer(episode)) {
    const time = local || remote;
    return <span title={dateTime(time)}>{relativeDate(time)}</span>;
  }
  const sameDay = day(local) === day(remote);
  const format = (time: number) =>
    sameDay ? clock(time, { seconds: true }) : day(time, { year: "auto" });
  return (
    <ComparisonValue
      local={format(local)}
      remote={format(remote)}
      titles={[dateTime(local), dateTime(remote)]}
    />
  );
}

/** Where a resolution sits relative to the others. Unknown sorts lowest. */
const RESOLUTION_RANK: Record<string, number> = {
  "480p": 1,
  "576p": 2,
  "720p": 3,
  "1080p": 4,
  "1440p": 5,
  "2160p": 6,
};

/**
 * How good the source is, roughly.
 *
 * "Roughly" is the honest word: a good web release beats a bad disc rip, and no
 * ordering of these tags is true in every case. It is used only to say which
 * way a swap goes, never to recommend one.
 */
const SOURCE_RANK: Record<string, number> = {
  hdtv: 1,
  webrip: 2,
  webdl: 3,
  "web-dl": 3,
  bluray: 4,
  blurayremux: 5,
  remux: 5,
};

interface Grade {
  resolution: string | null;
  source: string | null;
  codec: string | null;
  group: string | null;
}

/** What a filename says about the file's quality. Nulls where it says nothing. */
function grade(name: string | null, isMovie: boolean): Grade | null {
  if (!name) return null;
  const parsed = parseFilename(name, isMovie);
  const quality = parsed.quality ?? "";
  const resolution = quality.match(/\d{3,4}p/i)?.[0]?.toLowerCase() ?? null;
  // The word joined to the resolution: `WEBDL-1080p` -> `webdl`. Deliberately
  // not anchored to the start — a quality tag can carry other words in front of
  // it (`Dual-Audio WEBDL-1080p`), and anchoring dropped the source on every
  // one of those. A bare `1080p` states no source at all.
  //
  // Hyphens are allowed inside the token so `WEB-DL-1080p` yields `web-dl`,
  // which SOURCE_RANK knows about — without them that entry was unreachable.
  // Greedy matching backtracks to the last hyphen before the resolution, so
  // `Dual-Audio WEBDL-1080p` still gives `webdl` rather than the whole phrase.
  const sourceRaw = quality.match(/([A-Za-z][A-Za-z-]*)-\d{3,4}p/)?.[1] ?? null;
  return {
    resolution,
    source: sourceRaw ? sourceRaw.toLowerCase().replace(/\s/g, "") : null,
    codec: parsed.codec,
    group: parsed.group,
  };
}

function rankOf(table: Record<string, number>, key: string | null): number | null {
  if (!key) return null;
  return table[key] ?? null;
}

/**
 * What the two copies are, and which way a sync would move the quality.
 *
 * This answers the question the Sync column raises and never explains. A row
 * labelled "Upgraded" says the remote is different, not whether it is 2160p
 * replacing 1080p or the same 1080p from another group at twice the size — and
 * those are opposite decisions.
 *
 * Everything here is read out of the filename, so where the name says nothing
 * this says nothing rather than guessing.
 */
function QualityBlock({ episode }: { episode: ExploreEpisode }) {
  const isMovie = episode.episode === null;
  const local = grade(episode.local_name, isMovie);
  const remote = grade(episode.remote_name, isMovie);

  const resDelta = compareRank(RESOLUTION_RANK, local?.resolution, remote?.resolution);
  const srcDelta = compareRank(SOURCE_RANK, local?.source, remote?.source);
  const sizeDelta =
    local && remote && episode.local_size !== null && episode.remote_size !== null
      ? episode.remote_size - episode.local_size
      : null;

  return (
    <div className="mt-1.5 space-y-1 border-l border-border/70 pl-2.5">
      <GradeRow side="Local" grade={local} size={episode.local_size} />
      <GradeRow side="Remote" grade={remote} size={episode.remote_size} />
      <Verdict
        local={local}
        remote={remote}
        resDelta={resDelta}
        srcDelta={srcDelta}
        sizeDelta={sizeDelta}
      />
    </div>
  );
}

/** -1 worse, 0 same, 1 better, null when either side cannot be read. */
function compareRank(
  table: Record<string, number>,
  localKey: string | null | undefined,
  remoteKey: string | null | undefined
): number | null {
  const a = rankOf(table, localKey ?? null);
  const b = rankOf(table, remoteKey ?? null);
  if (a === null || b === null) return null;
  return Math.sign(b - a);
}

function GradeRow({
  side,
  grade: value,
  size,
}: {
  side: "Local" | "Remote";
  grade: Grade | null;
  size: number | null;
}) {
  return (
    <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1">
      <span
        className={cn(
          "w-14 flex-none text-[0.8125rem] font-medium",
          side === "Local" ? "text-foreground" : "text-foreground-2"
        )}
      >
        {side}
      </span>
      {!value ? (
        <span className="text-[0.8125rem] text-muted-foreground/70 italic">not on this side</span>
      ) : (
        <>
          <Chip value={value.resolution?.toUpperCase()} strong />
          <Chip value={value.source?.toUpperCase()} />
          <Chip value={value.codec?.toUpperCase()} />
          {value.group && (
            <span className="font-mono text-[0.8125rem] text-foreground-3">{value.group}</span>
          )}
          {!value.resolution && !value.source && !value.codec && (
            <span className="text-[0.8125rem] text-muted-foreground/70 italic">
              the filename does not say
            </span>
          )}
          <span className="ml-auto flex-none font-mono text-[0.8125rem] text-foreground-3 tabular-nums">
            {formatBytes(size ?? 0)}
          </span>
        </>
      )}
    </div>
  );
}

function Chip({ value, strong }: { value?: string | null; strong?: boolean }) {
  if (!value) return null;
  return (
    <span
      className={cn(
        "flex-none rounded border px-1 py-px font-mono text-[0.8125rem] leading-[13px]",
        strong
          ? "border-brand/40 bg-brand/10 text-brand-foreground"
          : "border-border/70 text-foreground-3"
      )}
    >
      {value}
    </span>
  );
}

/** One sentence on what a sync would actually change here. */
function Verdict({
  local,
  remote,
  resDelta,
  srcDelta,
  sizeDelta,
}: {
  local: Grade | null;
  remote: Grade | null;
  resDelta: number | null;
  srcDelta: number | null;
  sizeDelta: number | null;
}) {
  if (!local || !remote) return null;

  let text: string;
  let tone = "text-muted-foreground";

  if (resDelta === null && srcDelta === null) {
    text = "The filenames do not say enough to compare quality.";
  } else if (resDelta && resDelta > 0) {
    text = `Higher resolution: ${remote.resolution?.toUpperCase()} replaces ${local.resolution?.toUpperCase()}.`;
    tone = "text-emerald-300";
  } else if (resDelta && resDelta < 0) {
    text = `Lower resolution: ${remote.resolution?.toUpperCase()} replaces ${local.resolution?.toUpperCase()}.`;
    tone = "text-amber-300";
  } else if (srcDelta && srcDelta > 0) {
    text = `Better source: ${remote.source?.toUpperCase()} replaces ${local.source?.toUpperCase()}.`;
    tone = "text-emerald-300";
  } else if (srcDelta && srcDelta < 0) {
    text = `Weaker source: ${remote.source?.toUpperCase()} replaces ${local.source?.toUpperCase()}.`;
    tone = "text-amber-300";
  } else if (local.group && remote.group && local.group !== remote.group) {
    text = `Same resolution and source, a different release (${remote.group}).`;
  } else {
    text = "Same quality on both sides.";
  }

  const size =
    sizeDelta === null || sizeDelta === 0
      ? null
      : `${sizeDelta > 0 ? "+" : "−"}${formatBytes(Math.abs(sizeDelta))} on disk`;

  return (
    <p className={cn("pt-0.5 text-[0.8125rem]", tone)}>
      {text}
      {size && <span className="ml-1.5 font-mono text-foreground-3">{size}</span>}
    </p>
  );
}

function localItems({ counts }: ExploreSeason) {
  return counts.in_sync + (counts.nested ?? 0) + counts.upgraded + counts.local_only;
}

function SeasonComparison({ season }: { season: ExploreSeason }) {
  const { counts, remote_folder: remote } = season;
  // Loose episodes are here without a season folder.
  const local = season.local_folder !== null || localItems(season) > 0;
  return (
    <>
      <Td>
        <ComparisonValue
          local={local ? String(localItems(season)) : null}
          remote={remote ? String(counts.remote_total) : null}
        />
      </Td>
      <Td>
        <CompareSize
          local={local ? season.local_bytes : null}
          remote={remote ? season.remote_bytes : null}
        />
      </Td>
      <Td>
        <span title={dateTime(season.remote_mtime)}>{relativeDate(season.remote_mtime)}</span>
      </Td>
    </>
  );
}

function relativeDate(unixSeconds: number | null): string {
  if (!unixSeconds) return "—";
  const days = Math.floor((Date.now() / 1000 - unixSeconds) / 86400);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  if (days < 7) return `${days} days ago`;
  if (days < 30) {
    const weeks = Math.floor(days / 7);
    return weeks === 1 ? "1 week ago" : `${weeks} weeks ago`;
  }
  if (days < 365) {
    const months = Math.floor(days / 30);
    return months === 1 ? "1 month ago" : `${months} months ago`;
  }
  const years = Math.floor(days / 365);
  return years === 1 ? "1 year ago" : `${years} years ago`;
}

interface SeasonRowsProps {
  seasons: ExploreSeason[];
  selected: Set<string>;
  view: ViewMode;
  cursor: number;
  focused: boolean;
  onOpen: (season: string) => void;
  onSync: (season: string) => void;
  onToggle: (season: string) => void;
  onToggleAll: () => void;
  /** TBA files and ready titles per season folder, from the last title check. */
  seasonTitles?: Record<string, { count: number; ready: number }>;
  /** What a right click on a season opens. */
  menuFor?: (season: ExploreSeason) => MenuSpec | null;
}

export function SeasonRows({
  seasons,
  selected,
  view,
  cursor,
  focused,
  onOpen,
  onSync,
  onToggle,
  onToggleAll,
  seasonTitles,
  menuFor,
}: SeasonRowsProps) {
  const allSelected = seasons.length > 0 && seasons.every((s) => selected.has(s.name));
  const someSelected = !allSelected && seasons.some((s) => selected.has(s.name));

  return (
    <table
      className={cn(
        "ex-seasons w-full table-fixed border-collapse",
        view === "compare" && "ex-compare"
      )}
    >
      <thead>
        <tr>
          <Th className={SELECT_COL}>
            <Checkbox
              checked={allSelected}
              indeterminate={someSelected}
              onCheckedChange={onToggleAll}
              aria-label="Select every season"
            />
          </Th>
          <Th className={NAME_COL}>
            {view === "compare" ? <ComparisonHeading rows={seasons} /> : "Name"}
          </Th>
          <Th className="w-[60px]">Items</Th>
          <Th className="hidden w-[98px] sm:table-cell">Size</Th>
          <Th className="hidden w-[96px] md:table-cell">
            {view === "compare" ? "Remote modified" : "Modified"}
          </Th>
          <Th className="w-[142px]">Sync</Th>
          <Th className="hidden w-[76px] sm:table-cell" />
        </tr>
      </thead>
      <tbody>
        {seasons.map((season, index) => {
          const isSelected = selected.has(season.name);
          return (
            <Row
              key={season.name}
              cursor={focused && index === cursor}
              selected={isSelected}
              view={view}
              onClick={() => onOpen(season.name)}
              menu={menuFor && (() => menuFor(season))}
            >
              <TickCell
                checked={isSelected}
                label={`Select ${season.name}`}
                onToggle={() => onToggle(season.name)}
              />
              <Td className={cn(NAME_COL, view === "compare" && NAME_CELL)}>
                <div className={view === "compare" ? "ex-compare-title" : "ex-file"}>
                  <IconStack2
                    className={cn(
                      "size-4 flex-none",
                      isSelected ? "text-brand-hover" : "text-muted-foreground"
                    )}
                  />
                  {view === "compare" ? (
                    <ComparisonValue
                      names
                      local={season.local_folder}
                      remote={season.remote_folder}
                    />
                  ) : (
                    <span className="min-w-0 font-medium text-foreground">{season.name}</span>
                  )}
                  <NestedTag count={season.misplaced.length} status={season.status} />
                  <TitlesTag
                    count={seasonTitles?.[season.name]?.count ?? season.placeholders ?? 0}
                    ready={seasonTitles?.[season.name]?.ready ?? 0}
                  />
                  <UpgradeTag count={season.counts.upgraded} />
                </div>
              </Td>
              {view === "compare" ? (
                <SeasonComparison season={season} />
              ) : (
                <>
                  <Td className="font-mono text-[0.8125rem] text-foreground-3">
                    {season.counts.remote_total || season.counts.local_only || 0}
                  </Td>
                  <Td className="hidden font-mono text-[0.8125rem] text-foreground-3 sm:table-cell">
                    {formatBytes(
                      season.counts.remote_total > 0 ? season.remote_bytes : season.local_bytes
                    )}
                  </Td>
                  <Td className="hidden text-[0.8125rem] text-foreground-3 md:table-cell">
                    {relativeDate(season.remote_mtime)}
                  </Td>
                </>
              )}
              <Td>
                <StatusBadge status={season.status} />
              </Td>
              <Td className="hidden sm:table-cell">
                <RowActions
                  onSync={(event) => {
                    event.stopPropagation();
                    onSync(season.name);
                  }}
                />
              </Td>
            </Row>
          );
        })}
      </tbody>
    </table>
  );
}

interface EpisodeRowsProps {
  episodes: ExploreEpisode[];
  selected: Set<string>;
  view: ViewMode;
  cursor: number;
  focused: boolean;
  onToggle: (code: string, index: number, shiftKey: boolean) => void;
  onToggleAll: () => void;
  /** What the last title check proposed, by the file's name here. */
  titles?: Record<string, TitleProposal>;
  /** Open what the file holds, read on both servers. */
  onDetails: (episode: ExploreEpisode) => void;
  /** What a right click on a file opens. */
  menuFor?: (episode: ExploreEpisode) => MenuSpec | null;
  /** How many earlier versions of a file are kept in Backups. */
  keptFor?: (episode: ExploreEpisode) => number;
  /** Open those versions next to the file. */
  onKept?: (episode: ExploreEpisode) => void;
}

export function EpisodeRows({
  episodes,
  selected,
  view,
  cursor,
  focused,
  onToggle,
  onToggleAll,
  titles,
  onDetails,
  menuFor,
  keptFor,
  onKept,
}: EpisodeRowsProps) {
  // Every file can be ticked, whether or not it is already in sync. A matching
  // file is still something you may want to rehearse, or fetch again because
  // your copy is damaged — the row saying "In sync" is the answer to that
  // question, not a reason to take the control away.
  const allSelected = episodes.length > 0 && episodes.every((e) => selected.has(e.code));
  const someSelected = !allSelected && episodes.some((e) => selected.has(e.code));

  return (
    <table
      className={cn(
        "ex-episodes w-full table-fixed border-collapse",
        view === "compare" && "ex-compare"
      )}
    >
      <thead>
        <tr>
          <Th className={SELECT_COL}>
            {/* partial selection renders as a dash, never as a tick */}
            <Checkbox
              checked={allSelected}
              indeterminate={someSelected}
              onCheckedChange={onToggleAll}
              aria-label="Select every file"
            />
          </Th>
          <Th className={NAME_COL}>
            {view === "compare" ? <ComparisonHeading rows={episodes} /> : "Name"}
          </Th>
          <Th className="hidden w-[98px] sm:table-cell">Size</Th>
          <Th className="hidden w-[96px] md:table-cell">Modified</Th>
          {view === "compare" && <Th>Copies</Th>}
          <Th className="w-[142px]">Sync</Th>
          <Th className={DETAILS_COL}>
            <span className="sr-only">What’s inside</span>
          </Th>
        </tr>
      </thead>
      <tbody>
        {episodes.map((episode, index) => {
          const isSelected = selected.has(episode.code);
          const actionable = episode.label !== "IN_SYNC";
          const proposal = episode.local_name ? titles?.[episode.local_name] : undefined;
          const hasTitleIssue = episode.local_placeholder || proposal;
          const compare = view === "compare";
          return (
            <Row
              key={`${episode.code}-${index}`}
              cursor={focused && index === cursor}
              selected={isSelected}
              view={view}
              muted={!actionable && !isSelected}
              onClick={(event) =>
                onToggle(episode.code, index, (event as React.MouseEvent).shiftKey)
              }
              menu={menuFor && (() => menuFor(episode))}
            >
              <TickCell
                checked={isSelected}
                label={`Select ${episode.code}`}
                onToggle={() => onToggle(episode.code, index, false)}
              />
              <Td className={cn(NAME_COL, NAME_CELL)}>
                <div className={view === "compare" ? "ex-compare-title" : "ex-file"}>
                  {compare ? (
                    episode.episode !== null &&
                    episode.code && <span className="ex-episode-code">{episode.code}</span>
                  ) : (
                    <span className="min-w-0 text-foreground">
                      <CodeInName name={episode.remote_name ?? episode.local_name ?? ""} />
                    </span>
                  )}
                  {hasTitleIssue && (
                    <TitlesTag count={1} title={!proposal ? "Title not checked yet" : undefined} />
                  )}
                  {episode.renamed && (
                    <span className="flex-none font-mono text-[0.8125rem] text-muted-foreground">
                      renamed
                    </span>
                  )}
                  {keptFor && onKept && (
                    <KeptMarker
                      count={keptFor(episode)}
                      what={episode.code || episode.local_name || "this file"}
                      onOpen={() => onKept(episode)}
                    />
                  )}
                  {episode.local_edited && (
                    <span
                      title="Its tracks were edited here: names tidied or subtitles removed"
                      className="flex-none font-mono text-[0.8125rem] text-sky-300/90"
                    >
                      tracks edited
                    </span>
                  )}
                  {/* An upgrade or a local-only file can be stranded too; the
                      Sync column already says so for a NESTED one. */}
                  {episode.local_nested && episode.label !== "NESTED" && (
                    <NestedTag count={1} title={nestedWhere(episode.local_path)} />
                  )}
                </div>
                {compare && (
                  <div className="ex-compare-filename">
                    <ComparisonValue
                      names
                      local={episode.local_name}
                      remote={episode.remote_name}
                    />
                  </div>
                )}
                {proposal && <NewTitleLine proposal={proposal} />}
                {compare &&
                  episode.local_name &&
                  episode.remote_name &&
                  (episode.local_size !== episode.remote_size ||
                    episode.local_name !== episode.remote_name) && (
                    <details
                      className="mt-1 cursor-auto text-[0.8125rem]"
                      onClick={(event) => event.stopPropagation()}
                    >
                      <summary className="w-fit cursor-pointer text-foreground-2 hover:text-foreground">
                        Quality from filenames
                      </summary>
                      <QualityBlock episode={episode} />
                    </details>
                  )}
              </Td>
              {compare ? (
                <>
                  <Td>
                    <CompareSize local={episode.local_size} remote={episode.remote_size} />
                  </Td>
                  <Td>
                    <CompareDate episode={episode} />
                  </Td>
                  <Td className="ex-locations">
                    <CopyLocations
                      local={!!episode.local_name}
                      remote={!!episode.remote_name}
                      nested={episode.local_nested || episode.label === "NESTED"}
                    />
                  </Td>
                </>
              ) : (
                <>
                  <Td className="hidden font-mono text-[0.8125rem] text-foreground-3 sm:table-cell">
                    {formatBytes(episode.remote_size ?? episode.local_size)}
                  </Td>
                  <Td className="hidden text-[0.8125rem] text-foreground-3 md:table-cell">
                    {relativeDate(episode.remote_mtime ?? episode.local_mtime)}
                  </Td>
                </>
              )}
              <Td>
                <EpisodeLabel
                  label={episode.label}
                  title={
                    episode.label === "NESTED"
                      ? nestedWhere(episode.local_path)
                      : episode.label === "LOCAL_ONLY"
                        ? "On the media server only. The remote server does not hold it, and no sync removes it."
                        : undefined
                  }
                />
              </Td>
              <Td className={DETAILS_COL}>
                <DetailsButton code={episode.code} onClick={() => onDetails(episode)} />
              </Td>
            </Row>
          );
        })}
      </tbody>
    </table>
  );
}

/**
 * Under a file still named TBA: the name it would get, or why it has none yet.
 * From the last title check, so showing it asks Sonarr nothing.
 */
function NewTitleLine({ proposal }: { proposal: TitleProposal }) {
  const newName = proposal.state === "ready" ? proposal.new_name : null;
  const skipped = proposal.state === "skipped";
  return (
    <p className="mt-1 flex min-w-0 items-start gap-1.5 text-[0.8125rem]">
      {newName ? (
        <>
          <span className="flex-none text-emerald-400">→</span>
          <span className="min-w-0 break-words text-emerald-200" title={newName}>
            {newName}
          </span>
          <TitleSourceTag source={proposal.source} />
        </>
      ) : (
        <span className={skipped ? "text-amber-300" : "text-violet-200"}>
          {skipped ? "Can’t rename — " : "Waiting for a title — "}
          {proposal.reason}
        </span>
      )}
    </p>
  );
}

function nestedWhere(path: string | null): string {
  return `Here inside an extra folder, where the media server cannot see it${
    path ? `: ${path}` : ""
  }. Repair moves it into the season folder.`;
}

export function TableShell({
  notices,
  loading,
  empty,
  menu,
  children,
}: {
  loading: boolean;
  notices?: React.ReactNode;
  empty: string | null;
  /** What a right click on the space around the rows opens. */
  menu?: () => MenuSpec | null;
  children: React.ReactNode;
}) {
  const body = (
    <>
      {notices}
      {loading ? (
        <div className="flex flex-col gap-1.5 p-3">
          {[1, 2, 3, 4, 5, 6, 7].map((n) => (
            <Skeleton key={n} className="h-9 w-full" />
          ))}
        </div>
      ) : empty ? (
        <p className="px-4 py-14 text-center text-sm text-muted-foreground">{empty}</p>
      ) : (
        children
      )}
    </>
  );
  return (
    <MenuScrollArea menu={menu} className="ex-table min-h-0 flex-1">
      {body}
    </MenuScrollArea>
  );
}

export function Row({
  children,
  onClick,
  cursor,
  selected,
  muted,
  view,
  menu,
}: {
  children: React.ReactNode;
  onClick?: (event: React.MouseEvent) => void;
  cursor?: boolean;
  selected?: boolean;
  muted?: boolean;
  view: ViewMode;
  /** What a right click on the row opens. */
  menu?: () => MenuSpec | null;
}) {
  const className = cn(
    "group/row border-b border-border/60",
    // A file that is already in sync reads as quieter, but it still answers
    // a tap — it opens what can be done with it rather than doing nothing.
    muted && "opacity-90",
    onClick && "cursor-pointer hover:bg-elevated",
    selected && "bg-brand/10 hover:bg-brand/15",
    cursor && "shadow-[inset_0_0_0_1px_var(--brand)]",
    // The row a menu is open for stays marked while the pointer is on the menu.
    !selected && "data-[menu-open]:bg-elevated"
  );
  if (!menu) {
    return (
      <tr onClick={onClick} data-view={view} className={className}>
        {children}
      </tr>
    );
  }
  return (
    <MenuTarget
      menu={menu}
      render={<tr onClick={onClick} data-view={view} className={className} />}
    >
      {children}
    </MenuTarget>
  );
}

function RowActions({ onSync }: { onSync: (event: React.MouseEvent) => void }) {
  return (
    <div className="flex justify-end gap-0.5 opacity-75 group-hover/row:opacity-100">
      <button
        type="button"
        title="Review and sync"
        onClick={onSync}
        className="grid size-6 place-items-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground"
      >
        <IconPlayerPlay className="size-3.5" />
      </button>
      <button
        type="button"
        title="Open"
        className="grid size-6 place-items-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground"
      >
        <IconEye className="size-3.5" />
      </button>
    </div>
  );
}

export function Th({ className, children }: { className?: string; children?: React.ReactNode }) {
  return (
    <th
      className={cn(
        "sticky top-0 z-2 h-[30px] border-b border-border bg-background pr-[11px] pl-3 text-left",
        "font-mono text-[0.8125rem] font-medium tracking-[0.1em] whitespace-nowrap text-foreground-3 uppercase",
        className
      )}
    >
      {children}
    </th>
  );
}

export function Td({ className, children }: { className?: string; children?: React.ReactNode }) {
  return (
    <td
      className={cn(
        "overflow-hidden pr-[11px] pl-3 text-[0.8125rem] whitespace-nowrap text-foreground-2",
        // Fixed height in List, where every row is one line and a uniform rhythm
        // is the point. The richer views carry two sides in the name cell, so
        // the row is sized by its content and the other cells align to the top
        // rather than floating in the middle of a tall row.
        "h-[38px] group-data-[view=compare]/row:h-auto",
        "group-data-[view=compare]/row:align-top",
        className
      )}
    >
      {children}
    </td>
  );
}
