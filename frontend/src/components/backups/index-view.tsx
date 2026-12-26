import { memo, useCallback, useMemo, useState } from "react";
import {
  IconChevronRight,
  IconClockHour4,
  IconFolderQuestion,
  IconListSearch,
  IconPinFilled,
  IconSortDescending2,
  IconX,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { ListSearch } from "@/components/layout/list-controls";
import { SectionCard, SectionEmpty } from "@/components/layout/section-card";
import { SelectionBar } from "@/components/backups/delete-dialog";
import { KeepNewestPop } from "@/components/backups/keep-newest";
import { IndexCheckLine } from "@/components/backups/index-check";
import { VersionLine } from "@/components/backups/index-bits";
import { useBackupIndex } from "@/hooks/useBackups";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { errorText } from "@/lib/api-error";
import { formatBytes } from "@/lib/explore-format";
import { plural } from "@/lib/media-index-format";
import { cn } from "@/lib/utils";
import {
  LIBRARY_LABELS,
  LINK_GROUPS,
  type BackupLibrary,
  type BackupsOverview,
  type IndexTally,
  type IndexVersion,
  type LinkGroup,
  type SlotSort,
} from "@/lib/backup-types";
import type { BackupsScope } from "@/routes/_authenticated/backups";

const ALL = "all";
const PINNED = "pinned";
const OPEN_ALL_UNDER = 30;
const ANY_SEASON = "any";
const TICK = "max-sm:after:-inset-2";

export interface FocusTitleRequest {
  library: BackupLibrary;
  title: string;
  seq: number;
}

interface TitleGroup {
  key: string;
  name: string;
  library: IndexVersion["library"];
  versions: IndexVersion[];
  size: number;
  review: number;
}

function byTitle(versions: IndexVersion[], sort: SlotSort): TitleGroup[] {
  const groups = new Map<string, TitleGroup>();
  for (const version of versions) {
    const name = version.title_folder ?? version.title;
    const key = name ? `${version.library}/${name}` : "";
    let group = groups.get(key);
    if (!group) {
      group = {
        key,
        name: name ?? "Not matched to a title",
        library: name ? version.library : null,
        versions: [],
        size: 0,
        review: 0,
      };
      groups.set(key, group);
    }
    group.versions.push(version);
    group.size += version.total_size;
    if (version.link.group === "review") group.review += 1;
  }

  const list = [...groups.values()];
  if (sort === "size") {
    list.sort((a, b) => b.size - a.size);
    for (const group of list) {
      group.versions = [...group.versions].sort((a, b) => b.total_size - a.total_size);
    }
  }
  return list;
}

const GROUP_COUNT_TONE: Record<string, string> = {
  "group:ok": "text-emerald-400",
  "group:review": "text-amber-400",
  "group:reclaim": "text-sky-300",
  "group:unknown": "text-foreground-2",
  [PINNED]: "text-brand-hover",
};

/**
 * Unified Backups browser (merged Library + Index):
 *
 * Every backup grouped by title with library switcher, status & Pinned pills,
 * season filter, Newest/Largest sort, search, multi-select bulk restore/delete,
 * "keep newest" cleanup, and folder-sync check.
 *
 * The server filters, sorts and pages (whole titles at a time); this lists
 * what it sends. `scope` narrows the list to one title, season or episode and
 * lives in the address bar, so Explore can link straight to it.
 */
export function IndexView({
  overview,
  initialFocus,
  scope,
  onScope,
  onOpenVersion,
  onRestoreVersions,
  onDeleteVersions,
}: {
  overview: BackupsOverview | undefined;
  /** Optional initial title filter when jumped to from the Storage largest-titles card. */
  initialFocus?: FocusTitleRequest | null;
  /** One title, season or episode to show only, from the address bar. */
  scope: BackupsScope;
  onScope: (next: BackupsScope) => void;
  onOpenVersion: (version: IndexVersion) => void;
  onRestoreVersions: (captureIds: string[]) => void;
  /** With what the list showed for each one: the server holds back any that changed. */
  onDeleteVersions: (captureIds: string[], seen: Record<string, string>) => void;
}) {
  const [filter, setFilter] = useState<string>(ALL);
  const [pickedLibrary, setPickedLibrary] = useState<string>(initialFocus?.library ?? ALL);
  // A title in scope belongs to one library, so that library is the one
  // shown as chosen. Picking another library leaves the title behind.
  const library = scope.title && scope.library ? scope.library : pickedLibrary;
  const setLibrary = (next: string) => {
    setPickedLibrary(next);
    if (scope.title && scope.library && next !== scope.library) onScope({});
  };
  const [keepNewest, setKeepNewest] = useState<string[] | null>(null);
  const [sort, setSort] = useState<SlotSort>("recent");
  const [search, setSearch] = useState(initialFocus?.title ?? "");
  const [toggled, setToggled] = useState<Record<string, boolean>>(() =>
    initialFocus ? { [`${initialFocus.library}/${initialFocus.title}`]: true } : {}
  );
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const settledSearch = useDebouncedValue(search.trim());

  const index = useBackupIndex(
    {
      library: library === ALL ? undefined : library,
      group: filter.startsWith("group:") ? (filter.slice(6) as LinkGroup) : undefined,
      state: filter.startsWith("state:") ? filter.slice(6) : undefined,
      pinned: filter === PINNED,
      search: settledSearch || undefined,
      title: scope.title,
      season: scope.season,
      episode: scope.episode,
    },
    sort
  );

  const counts = index.data?.counts;
  const byGroup = counts?.by_group ?? overview?.links?.by_group;
  const byState = counts?.by_state ?? overview?.links?.by_state;
  const everything = useMemo<IndexTally | undefined>(
    () =>
      counts
        ? { versions: counts.versions, size: counts.size }
        : overview
          ? { versions: overview.totals.capture_count, size: overview.totals.total_size }
          : undefined,
    [counts, overview]
  );

  const groupChips = useMemo(
    () => [
      { value: ALL, label: "All", hint: "Show all backups", tally: everything },
      ...LINK_GROUPS.filter(
        (entry) => byGroup?.[entry.id]?.versions || filter === `group:${entry.id}`
      ).map((entry) => ({
        value: `group:${entry.id}`,
        label: entry.label,
        hint: entry.hint,
        tally: byGroup?.[entry.id],
      })),
      {
        value: PINNED,
        label: "Pinned",
        hint: "Excluded from auto-delete",
        tally: counts?.pinned ?? { versions: overview?.totals.pinned_count ?? 0, size: 0 },
      },
    ],
    [byGroup, counts?.pinned, everything, filter, overview?.totals.pinned_count]
  );

  const stateItems = useMemo(() => {
    const entries = (index.data?.states.states ?? []).filter(
      (state) => byState?.[state.id]?.versions || filter === `state:${state.id}`
    );
    return [
      { value: ALL, label: "Any restore status" },
      ...entries.map((state) => {
        const tally = byState?.[state.id];
        const detail = tally
          ? ` (${tally.versions}${tally.size ? ` · ${formatBytes(tally.size)}` : ""})`
          : "";
        return { value: `state:${state.id}`, label: `${state.label}${detail}` };
      }),
    ];
  }, [index.data?.states, byState, filter]);

  const libraryChoices = useMemo(() => {
    const tallies = counts?.by_library;
    const known = Object.entries(LIBRARY_LABELS).map(([id, label]) => ({
      value: id,
      label,
      short: id === "shows" ? "Shows" : label,
      count:
        tallies?.[id]?.versions ??
        (counts ? 0 : overview?.libraries.find((entry) => entry.library === id)?.capture_count),
    }));
    return [
      { value: ALL, label: "All", short: "All", count: undefined as number | undefined },
      ...known,
      ...(tallies?.none?.versions || library === "none"
        ? [
            {
              value: "none",
              label: "No library",
              short: "Other",
              count: tallies?.none?.versions ?? 0,
            },
          ]
        : []),
    ];
  }, [counts, overview?.libraries, library]);

  const versions = useMemo(() => index.data?.versions ?? [], [index.data?.versions]);
  const groups = useMemo(() => byTitle(versions, sort), [versions, sort]);
  const total = index.data?.total ?? 0;
  const titlesTotal = index.data?.titles_total ?? groups.length;
  const shown = versions.length;
  const openByDefault = shown <= OPEN_ALL_UNDER;
  const scoped = Boolean(scope.title || scope.episode) || scope.season !== undefined;
  const filtered = filter !== ALL || library !== ALL || Boolean(settledSearch) || scoped;

  // The seasons on offer are what the other filters leave. A season is worth
  // choosing once the list is down to one title.
  const seasonItems = useMemo(() => {
    const seasons = Object.entries(index.data?.counts.by_season ?? {})
      .map(([season, tally]) => ({ season: Number(season), tally }))
      .sort((a, b) => a.season - b.season);
    return [
      { value: ANY_SEASON, label: "Any season" },
      ...seasons.map(({ season, tally }) => ({
        value: String(season),
        label: `${season === 0 ? "Specials" : `Season ${season}`} (${tally.versions})`,
      })),
    ];
  }, [index.data?.counts.by_season]);
  const showSeasons =
    scope.season !== undefined ||
    (seasonItems.length > 2 && (Boolean(scope.title) || titlesTotal === 1));

  // Only keep picked ids that exist in the currently visible result set.
  const visibleMap = useMemo(
    () => new Map(versions.map((version) => [version.capture_id, version])),
    [versions]
  );
  const activePicked = useMemo(
    () => [...picked].filter((id) => visibleMap.has(id)),
    [picked, visibleMap]
  );
  const restorablePicked = useMemo(
    () => activePicked.filter((id) => visibleMap.get(id)?.link.restorable !== false),
    [activePicked, visibleMap]
  );

  const toggle = useCallback(
    (key: string, open: boolean) => setToggled((current) => ({ ...current, [key]: open })),
    []
  );

  const toggleOne = useCallback((captureId: string) => {
    setPicked((current) => {
      const next = new Set(current);
      if (!next.delete(captureId)) next.add(captureId);
      return next;
    });
  }, []);

  const toggleGroup = useCallback((ids: string[]) => {
    setPicked((current) => {
      const next = new Set(current);
      const allSelected = ids.every((id) => next.has(id));
      for (const id of ids) {
        if (allSelected) next.delete(id);
        else next.add(id);
      }
      return next;
    });
  }, []);

  function clearFilters() {
    setFilter(ALL);
    setPickedLibrary(ALL);
    setSearch("");
    setPicked(new Set());
    if (scoped) onScope({});
  }

  const scopeChips = [
    scope.title ? { key: "title", label: scope.title, clear: () => onScope({}) } : null,
    scope.season !== undefined
      ? {
          key: "season",
          label: scope.season === 0 ? "Specials" : `Season ${scope.season}`,
          clear: () => onScope({ ...scope, season: undefined, episode: undefined }),
        }
      : null,
    scope.episode
      ? {
          key: "episode",
          label:
            scope.episode === "movie"
              ? "The movie"
              : scope.episode === "extras"
                ? "Artwork and info files"
                : scope.episode,
          clear: () => onScope({ ...scope, episode: undefined }),
        }
      : null,
  ].filter((chip) => chip !== null);

  return (
    <div className={cn("flex flex-col gap-4", activePicked.length > 0 && "pb-20 lg:pb-0")}>
      <IndexCheckLine
        check={index.data?.check ?? overview?.links?.check}
        loading={index.isLoading}
      />

      <SectionCard
        label="Backups"
        description="Every backup grouped by title, with its restore status. Open any row to compare, restore, pin or delete."
        toolbar={
          <div className="flex w-full flex-col gap-2.5 py-0.5 sm:gap-3">
            {/* Row 1: Library segmented switch + detailed state Select + Search + Sort */}
            <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center sm:gap-2.5">
              <div
                role="group"
                aria-label="Library"
                className={cn(
                  "grid h-11 w-full items-center divide-x divide-border overflow-hidden rounded-lg border border-border bg-well sm:inline-flex sm:h-9 sm:w-auto",
                  libraryChoices.length >= 5 ? "grid-cols-5" : "grid-cols-4"
                )}
              >
                {libraryChoices.map((choice) => {
                  const active = library === choice.value;
                  return (
                    <button
                      key={choice.value}
                      type="button"
                      aria-pressed={active}
                      onClick={() => setLibrary(choice.value)}
                      className={cn(
                        "flex h-full flex-col items-center justify-center gap-0 px-1 text-[12px] leading-tight font-medium transition-colors sm:flex-row sm:gap-1.5 sm:px-3 sm:text-[13.5px]",
                        active
                          ? "bg-brand/15 text-brand-foreground"
                          : "text-foreground-2 hover:bg-elevated hover:text-foreground"
                      )}
                    >
                      <span className="sm:hidden">{choice.short}</span>
                      <span className="hidden sm:inline">{choice.label}</span>
                      {choice.count !== undefined && (
                        <span
                          className={cn(
                            "font-mono text-[11px] tabular-nums sm:text-[12px]",
                            active ? "text-brand-foreground/80" : "text-muted-foreground"
                          )}
                        >
                          {choice.count}
                        </span>
                      )}
                    </button>
                  );
                })}
              </div>

              {stateItems.length > 1 && (
                <Select
                  items={stateItems}
                  value={filter.startsWith("state:") ? filter : ALL}
                  onValueChange={(next) => setFilter(String(next))}
                >
                  <SelectTrigger
                    aria-label="Filter by restore status"
                    className="h-10 w-full bg-well text-[13.5px] sm:h-9 sm:w-60"
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectGroup>
                      {stateItems.map((item) => (
                        <SelectItem key={item.value} value={item.value} className="text-[13.5px]">
                          {item.label}
                        </SelectItem>
                      ))}
                    </SelectGroup>
                  </SelectContent>
                </Select>
              )}

              {showSeasons && (
                <Select
                  items={seasonItems}
                  value={scope.season === undefined ? ANY_SEASON : String(scope.season)}
                  onValueChange={(next) =>
                    onScope({
                      ...scope,
                      season: next === ANY_SEASON ? undefined : Number(next),
                      episode: undefined,
                    })
                  }
                >
                  <SelectTrigger
                    aria-label="Filter by season"
                    className="h-10 w-full bg-well text-[13.5px] sm:h-9 sm:w-44"
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectGroup>
                      {seasonItems.map((item) => (
                        <SelectItem key={item.value} value={item.value} className="text-[13.5px]">
                          {item.label}
                        </SelectItem>
                      ))}
                    </SelectGroup>
                  </SelectContent>
                </Select>
              )}

              <div className="flex w-full items-center gap-2 sm:ml-auto sm:w-auto">
                <ListSearch
                  value={search}
                  onChange={setSearch}
                  placeholder="Search title or file"
                  className="h-10 min-w-0 flex-1 sm:h-9 sm:w-64 sm:flex-none"
                />

                <div
                  role="group"
                  aria-label="Sort order"
                  className="inline-flex h-10 flex-none items-center divide-x divide-border overflow-hidden rounded-lg border border-border bg-well sm:h-9"
                >
                  {(
                    [
                      { id: "recent", label: "Newest", Icon: IconClockHour4 },
                      { id: "size", label: "Largest", Icon: IconSortDescending2 },
                    ] as const
                  ).map((option) => {
                    const active = sort === option.id;
                    return (
                      <button
                        key={option.id}
                        type="button"
                        aria-pressed={active}
                        onClick={() => setSort(option.id)}
                        title={
                          option.id === "size"
                            ? "Largest first — find what takes the most space"
                            : "Most recently backed up first"
                        }
                        className={cn(
                          "inline-flex h-full items-center gap-1.5 px-2.5 text-[13px] font-medium transition-colors sm:px-3 sm:text-[13.5px]",
                          active
                            ? "bg-brand/15 text-brand-foreground"
                            : "text-foreground-2 hover:bg-elevated hover:text-foreground"
                        )}
                      >
                        <option.Icon className="size-4" />
                        <span className="hidden md:inline">{option.label}</span>
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>

            {scopeChips.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 text-[13px]">
                <span className="text-foreground-2">Showing only</span>
                {scopeChips.map((chip) => (
                  <button
                    key={chip.key}
                    type="button"
                    onClick={chip.clear}
                    title="Show everything again"
                    className="inline-flex min-h-9 max-w-full items-center gap-1.5 rounded-full border border-brand/45 bg-brand/15 py-1 pr-2 pl-3 font-medium text-brand-foreground transition-colors hover:bg-brand/25 sm:min-h-0"
                  >
                    <span className="truncate">{chip.label}</span>
                    <IconX className="size-3.5 flex-none" />
                  </button>
                ))}
              </div>
            )}

            {/* Row 2: Compact 2-col status grid on phones, inline pills on desktop */}
            <div
              role="group"
              aria-label="Status"
              className="grid grid-cols-2 gap-1.5 sm:flex sm:flex-wrap sm:items-center sm:gap-2"
            >
              {groupChips.map((entry) => {
                const active = filter === entry.value;
                return (
                  <button
                    key={entry.value}
                    type="button"
                    aria-pressed={active}
                    title={entry.hint}
                    onClick={() => setFilter(entry.value)}
                    className={cn(
                      "flex min-h-10 flex-col items-start justify-center rounded-lg border px-2.5 py-1.5 text-left text-[12.5px] leading-tight font-semibold transition-colors sm:inline-flex sm:min-h-0 sm:flex-row sm:items-center sm:gap-1.5 sm:rounded-full sm:px-3 sm:py-1.5 sm:text-[13px]",
                      active
                        ? "border-brand/45 bg-brand/15 text-brand-foreground"
                        : "border-border bg-well/60 text-foreground-2 hover:bg-elevated hover:text-foreground"
                    )}
                  >
                    <span className="inline-flex items-center gap-1">
                      {entry.value === PINNED && <IconPinFilled className="size-3.5" />}
                      <span>{entry.label}</span>
                    </span>
                    {entry.tally?.versions !== undefined && (
                      <span
                        className={cn(
                          "font-mono text-[11.5px] tabular-nums sm:text-[12px]",
                          active
                            ? "text-brand-foreground/85"
                            : (GROUP_COUNT_TONE[entry.value] ?? "text-muted-foreground")
                        )}
                      >
                        {entry.tally.versions}
                        {entry.tally.size > 0 && (
                          <span className="text-muted-foreground">
                            {" · "}
                            {formatBytes(entry.tally.size)}
                          </span>
                        )}
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
          </div>
        }
      >
        {index.isLoading ? (
          <div className="flex flex-col gap-2.5 p-4">
            {Array.from({ length: 8 }).map((_, row) => (
              <Skeleton key={row} className="h-12 w-full rounded-lg" />
            ))}
          </div>
        ) : !index.data ? (
          <SectionEmpty
            icon={IconListSearch}
            title="Could not load the backups"
            hint={errorText(index.error, "The server did not answer.")}
            action={
              <Button variant="outline" onClick={() => index.refetch()} className="h-9 max-sm:h-11">
                Try again
              </Button>
            }
          />
        ) : groups.length === 0 ? (
          <SectionEmpty
            icon={IconListSearch}
            title={filtered ? "No backup matches" : "Nothing is backed up yet"}
            hint={
              filtered
                ? "Try another filter or a shorter search."
                : "Once a sync replaces a file, the old one appears here."
            }
            action={
              filtered && (
                <Button variant="outline" onClick={clearFilters} className="h-9 max-sm:h-11">
                  Show everything
                </Button>
              )
            }
          />
        ) : (
          <div className={cn(index.isPlaceholderData && "opacity-60")}>
            <div className="flex flex-wrap items-center gap-x-2 border-b border-border bg-well/60 px-4 py-2.5 text-[13px] text-foreground-2 tabular-nums">
              <span>
                {filtered
                  ? `${total} of ${plural(counts?.versions ?? total, "backup")}`
                  : plural(total, "backup")}{" "}
                in {plural(titlesTotal, "title")}
              </span>
              <span className="ml-auto text-muted-foreground">
                {sort === "size" ? "Largest first" : "Newest first"}
              </span>
            </div>
            <ul className="divide-y divide-border/60">
              {groups.map((group) => (
                <TitleBlock
                  key={group.key}
                  group={group}
                  open={toggled[group.key] ?? openByDefault}
                  picked={picked}
                  onToggle={toggle}
                  onToggleOne={toggleOne}
                  onToggleGroup={toggleGroup}
                  onOpenVersion={onOpenVersion}
                />
              ))}
            </ul>
            {index.hasMore && (
              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-3 text-[13px] text-foreground-2">
                <span>
                  Showing {groups.length} of {plural(titlesTotal, "title")} ({shown} of{" "}
                  {plural(total, "backup")}).
                </span>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={index.fetchingMore}
                  onClick={() => void index.fetchMore()}
                  className="h-9 text-[13px] max-sm:h-11"
                >
                  {index.fetchingMore ? "Loading…" : "Show more titles"}
                </Button>
              </div>
            )}
          </div>
        )}

        <SelectionBar
          count={activePicked.length}
          noun="backup"
          onRestore={
            restorablePicked.length > 0 ? () => onRestoreVersions(restorablePicked) : undefined
          }
          restoreLabel={
            restorablePicked.length === 1 ? "Restore 1" : `Restore ${restorablePicked.length}`
          }
          onDelete={() =>
            onDeleteVersions(
              activePicked,
              Object.fromEntries(
                activePicked.map((id) => [id, visibleMap.get(id)?.link.state ?? ""])
              )
            )
          }
          onKeepNewest={activePicked.length > 1 ? () => setKeepNewest(activePicked) : undefined}
          onClear={() => setPicked(new Set())}
        />
      </SectionCard>

      <KeepNewestPop
        captureIds={keepNewest}
        onClose={() => setKeepNewest(null)}
        onDone={() => setPicked(new Set())}
      />
    </div>
  );
}

const TitleBlock = memo(function TitleBlock({
  group,
  open,
  picked,
  onToggle,
  onToggleOne,
  onToggleGroup,
  onOpenVersion,
}: {
  group: TitleGroup;
  open: boolean;
  picked: Set<string>;
  onToggle: (key: string, open: boolean) => void;
  onToggleOne: (captureId: string) => void;
  onToggleGroup: (captureIds: string[]) => void;
  onOpenVersion: (version: IndexVersion) => void;
}) {
  const ids = useMemo(() => group.versions.map((v) => v.capture_id), [group.versions]);
  const selectedInGroup = ids.filter((id) => picked.has(id)).length;
  const allSelected = ids.length > 0 && selectedInGroup === ids.length;
  const someSelected = selectedInGroup > 0 && !allSelected;

  return (
    <li>
      <div
        className={cn(
          "flex items-center transition-colors",
          selectedInGroup > 0 ? "bg-brand/[0.06]" : "hover:bg-elevated/60"
        )}
      >
        <div className="flex items-center py-3 pr-1 pl-3.5 sm:pl-4">
          <Checkbox
            checked={allSelected}
            indeterminate={someSelected}
            onCheckedChange={() => onToggleGroup(ids)}
            aria-label={`Select all backups of ${group.name}`}
            className={TICK}
          />
        </div>
        <button
          type="button"
          aria-expanded={open}
          onClick={() => onToggle(group.key, !open)}
          className="flex min-h-12 min-w-0 flex-1 items-center gap-2.5 py-3 pr-4 pl-2 text-left focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none focus-visible:ring-inset sm:gap-3"
        >
          <IconChevronRight
            className={cn(
              "size-4 flex-none text-muted-foreground transition-transform",
              open && "rotate-90 text-foreground"
            )}
          />
          <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2.5 gap-y-1">
            <span className="min-w-0 text-[15px] font-semibold break-words text-foreground">
              {group.name}
            </span>
            {group.library ? (
              <span className="flex-none rounded-md border border-border bg-well px-2 py-0.5 text-[11.5px] font-semibold text-foreground-2">
                {LIBRARY_LABELS[group.library]}
              </span>
            ) : (
              !group.key && <IconFolderQuestion className="size-4 flex-none text-amber-400" />
            )}
            {group.review > 0 && (
              <span className="flex-none rounded-full border border-amber-500/35 bg-amber-500/12 px-2 py-0.5 text-[12px] font-semibold text-amber-300">
                {group.review} needs review
              </span>
            )}
          </span>
          <span className="flex flex-none flex-col items-end gap-x-4 font-mono text-[13px] text-foreground-2 tabular-nums sm:flex-row">
            <span>{plural(group.versions.length, "backup")}</span>
            <span className="sm:w-20 sm:text-right">{formatBytes(group.size)}</span>
          </span>
        </button>
      </div>
      {open && (
        <ul className="divide-y divide-border/50 border-t border-border/60 bg-background/50 sm:pl-6">
          {group.versions.map((version) => {
            const checked = picked.has(version.capture_id);
            return (
              <li
                key={version.capture_id}
                className={cn("flex items-stretch transition-colors", checked && "bg-brand/[0.07]")}
              >
                <div className="flex items-start pt-4 pl-3.5 sm:pl-4 lg:items-center lg:pt-0">
                  <Checkbox
                    checked={checked}
                    onCheckedChange={() => onToggleOne(version.capture_id)}
                    aria-label={`Select ${version.display}`}
                    className={TICK}
                  />
                </div>
                <VersionLine version={version} onOpen={onOpenVersion} underTitle />
              </li>
            );
          })}
        </ul>
      )}
    </li>
  );
});
