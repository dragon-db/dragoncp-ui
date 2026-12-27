import { IconChevronRight, IconFolder, IconMovie, IconStack2 } from "@tabler/icons-react";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";
import { ExpandAll } from "./view-switch";
import { revealRow } from "./reveal-row";
import { NestedTag, StatusBadge, TitlesTag, UpgradeTag } from "./explore-bits";
import { formatAge, formatBytes } from "@/lib/explore-format";
import { folderHere } from "@/lib/explore-rows";
import type { ExploreSeriesSummary, ExploreSeason } from "@/lib/explore-types";
import { namedFor, titleCounts, type NamedTba, type TitleStatus } from "@/lib/rename-types";
import { MenuTarget, type MenuSpec } from "./row-menu";

interface LibraryTreeProps {
  className?: string;
  /** Movies have no season layer, so their rows are leaves. */
  flat?: boolean;
  series: ExploreSeriesSummary[];
  total: number;
  loading: boolean;
  focused: boolean;
  expanded: Set<string>;
  selectedSeries: string | null;
  selectedSeason: string | null;
  onToggle: (name: string) => void;
  onSelectSeries: (name: string) => void;
  onSelectSeason: (series: string, season: string) => void;
  onCollapseAll: () => void;
  emptyMessage: React.ReactNode;
  /** The last title check per series, for the TBA tags. */
  titles?: Record<string, TitleStatus>;
  /** Episodes still named TBA per series, by the file records. */
  named?: Record<string, NamedTba> | null;
  /** When the library was last walked: the count's source without `named`. */
  walkedAt?: string | null;
  /** What a right click on a title, or on a season under it, opens. */
  seriesMenu: (series: ExploreSeriesSummary) => MenuSpec | null;
  seasonMenu: (series: ExploreSeriesSummary, season: ExploreSeason) => MenuSpec | null;
}

/**
 * What to count on a row.
 *
 * Normally that is what the remote holds, because the remote is what the local
 * copy is measured against. When the remote holds nothing, counting it says
 * "0 eps · —" about a series you have twenty-two episodes of — so those rows
 * report your own copy instead, and say so.
 */
function tally(
  counts: { remote_total: number; local_only: number },
  bytes: {
    remote_bytes: number;
    local_bytes: number;
  },
  unit: string
) {
  if (counts.remote_total > 0) {
    return { count: `${counts.remote_total} ${unit}`, size: bytes.remote_bytes };
  }
  if (counts.local_only > 0) {
    return { count: `${counts.local_only} local`, size: bytes.local_bytes };
  }
  return { count: `0 ${unit}`, size: bytes.remote_bytes };
}

/** The same facts form a table across the library and two lines in the
 * navigator. Each branch connects its folder to the season icons. */
function RemoteRow({
  item,
  flat = false,
  selected,
  onSelect,
  tba,
  menu,
}: {
  item: ExploreSeriesSummary | ExploreSeason;
  flat?: boolean;
  selected: boolean;
  onSelect: () => void;
  tba: ReturnType<typeof titleCounts>;
  /** A season row answers a right click itself; a title's whole line does. */
  menu?: () => MenuSpec | null;
}) {
  const series = "season_count" in item;
  const Icon = flat ? IconMovie : series ? IconFolder : IconStack2;
  const summary = tally(item.counts, item, flat ? "files" : "eps");
  const age = formatAge(item.remote_mtime);
  const nested = series ? item.misplaced_count : item.misplaced.length;
  const row = {
    type: "button",
    ref: selected ? revealRow : undefined,
    className: cn(
      "ex-remote-row",
      !series && "explore-row",
      menu && "data-[menu-open]:bg-elevated"
    ),
    "aria-current": selected ? "true" : undefined,
    onClick: onSelect,
  } as const;
  const inside = (
    <>
      <Icon className="ex-node-icon" aria-hidden />
      <span className="ex-remote-name">{item.name}</span>
      <span className="ex-remote-info">
        <span className="ex-remote-count">
          {series && !flat && (
            <>
              {item.season_count} season{item.season_count === 1 ? "" : "s"} ·{" "}
            </>
          )}
          {summary.count}
        </span>
        {age !== "—" && <span className="ex-remote-age">{age}</span>}
        {item.counts.missing > 0 && (
          <span className="ex-missing">{item.counts.missing} missing</span>
        )}
        <NestedTag count={nested} status={item.status} />
        <TitlesTag count={tba.count} ready={tba.ready} />
        <UpgradeTag count={item.counts.upgraded} />
      </span>
      <span className="ex-remote-size">{formatBytes(summary.size)}</span>
      <StatusBadge status={item.status} className="ex-remote-state" />
    </>
  );
  if (!menu) return <button {...row}>{inside}</button>;
  return (
    <MenuTarget menu={menu} render={<button {...row} />}>
      {inside}
    </MenuTarget>
  );
}

export function LibraryTree({
  className,
  flat = false,
  series,
  total,
  loading,
  focused,
  expanded,
  selectedSeries,
  selectedSeason,
  onToggle,
  onSelectSeries,
  onSelectSeason,
  onCollapseAll,
  emptyMessage,
  titles,
  named,
  walkedAt,
  seriesMenu,
  seasonMenu,
}: LibraryTreeProps) {
  return (
    <aside
      className={cn(
        "flex min-w-0 flex-col border-r border-border bg-sidebar",
        "ex-tree ex-remote explore-thread",
        className
      )}
    >
      <div className="ex-treehead" data-focused={focused}>
        <span>Remote titles</span>
        <span className="ex-total">
          {series.length === total ? total : `${series.length} / ${total}`}
        </span>
        {!flat && series.length > 0 && (
          <ExpandAll open={expanded.size > 0} onToggle={onCollapseAll} />
        )}
        <div className="ex-columns" aria-hidden="true">
          <span>Details</span>
          <span>Size</span>
          <span>Sync</span>
        </div>
      </div>

      <ScrollArea className="min-h-0 flex-1">
        <div className="ex-remote-list">
          {loading ? (
            <div className="flex flex-col gap-1.5 p-1">
              {[1, 2, 3, 4, 5, 6].map((n) => (
                <Skeleton key={n} className="h-11 w-full" />
              ))}
            </div>
          ) : series.length === 0 ? (
            <div className="ex-empty">{emptyMessage}</div>
          ) : (
            series.map((entry) => {
              const isOpen = !flat && expanded.has(entry.name);
              const inBranch = selectedSeries === entry.name;
              const seriesSelected = inBranch && (!selectedSeason || flat || !isOpen);
              const seasons = entry.seasons ?? [];
              const seriesNamed = namedFor(named, folderHere(entry));
              const tba = titleCounts(
                entry.placeholders,
                titles?.[folderHere(entry)],
                walkedAt,
                undefined,
                seriesNamed
              );

              return (
                <div
                  key={entry.name}
                  className="explore-group"
                  data-open={isOpen}
                  data-active={inBranch}
                >
                  <MenuTarget
                    menu={() => seriesMenu(entry)}
                    render={
                      <div className="explore-row ex-series-line data-[menu-open]:bg-elevated" />
                    }
                  >
                    {!flat && (
                      <button
                        type="button"
                        aria-label={isOpen ? `Collapse ${entry.name}` : `Expand ${entry.name}`}
                        aria-expanded={isOpen}
                        onClick={() => onToggle(entry.name)}
                        className="ex-expand"
                      >
                        <IconChevronRight className={cn("size-4", isOpen && "rotate-90")} />
                      </button>
                    )}
                    <RemoteRow
                      item={entry}
                      flat={flat}
                      tba={tba}
                      selected={seriesSelected}
                      onSelect={() => onSelectSeries(entry.name)}
                    />
                  </MenuTarget>
                  {isOpen && (
                    <div className="ex-branch">
                      <button
                        type="button"
                        className="explore-thread-hit"
                        aria-label={`Collapse ${entry.name}`}
                        onClick={() => onToggle(entry.name)}
                      />
                      {seasons.length === 0 ? (
                        <p className="py-2 text-[0.8125rem] text-muted-foreground">No seasons</p>
                      ) : (
                        seasons.map((season) => (
                          <div className="explore-kid" key={season.name}>
                            <RemoteRow
                              item={season}
                              tba={titleCounts(
                                season.placeholders,
                                titles?.[folderHere(entry)],
                                walkedAt,
                                season.local_folder ?? season.name,
                                seriesNamed
                              )}
                              selected={inBranch && selectedSeason === season.name}
                              onSelect={() => onSelectSeason(entry.name, season.name)}
                              menu={() => seasonMenu(entry, season)}
                            />
                          </div>
                        ))
                      )}
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      </ScrollArea>
    </aside>
  );
}
