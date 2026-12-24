import { memo, useCallback, useMemo, useState } from "react";
import { IconChevronRight, IconFolderQuestion, IconListSearch } from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { FilterChips, ListSearch, type FilterChoice } from "@/components/layout/list-controls";
import { SectionCard, SectionEmpty } from "@/components/layout/section-card";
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
  type BackupsOverview,
  type IndexTally,
  type IndexVersion,
  type LinkGroup,
} from "@/lib/backup-types";

const ALL = "all";
/** Small enough to show open: one look instead of a click per title. */
const OPEN_ALL_UNDER = 30;

interface TitleGroup {
  key: string;
  name: string;
  library: IndexVersion["library"];
  versions: IndexVersion[];
  size: number;
  /** Versions in it with no clean place to go back to. */
  review: number;
}

/** Newest version first, so the title that changed last leads the list. */
function byTitle(versions: IndexVersion[]): TitleGroup[] {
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
  return [...groups.values()];
}

function chip(value: string, label: string, tally: IndexTally | undefined): FilterChoice {
  return {
    value,
    label,
    count: tally?.versions,
    note: tally?.size ? formatBytes(tally.size) : undefined,
  };
}

/**
 * Every kept file, and where it belongs in the library.
 *
 * The Library tab answers "what can I put back for this episode". This one
 * answers the opposite: for each thing in Backups, which title, season,
 * episode and path it is, and whether it can still go back there.
 */
export function IndexView({
  overview,
  onOpenVersion,
}: {
  /** The page's summary: the same counts, usually here before the list is. */
  overview: BackupsOverview | undefined;
  onOpenVersion: (version: IndexVersion) => void;
}) {
  // One filter at a time, `group:ok` or `state:<id>`: the counts on the chips
  // cover the whole index, so two at once would promise rows that are not there.
  const [filter, setFilter] = useState<string>(ALL);
  const [library, setLibrary] = useState<string>(ALL);
  const [search, setSearch] = useState("");
  // Only titles a person opened or closed; the rest follow the size of the list.
  const [toggled, setToggled] = useState<Record<string, boolean>>({});
  const settledSearch = useDebouncedValue(search.trim());

  const index = useBackupIndex({
    library: library === ALL ? undefined : library,
    group: filter.startsWith("group:") ? (filter.slice(6) as LinkGroup) : undefined,
    state: filter.startsWith("state:") ? filter.slice(6) : undefined,
    search: settledSearch || undefined,
  });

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
      chip(ALL, "All", everything),
      ...LINK_GROUPS.filter(
        (entry) => byGroup?.[entry.id]?.versions || filter === `group:${entry.id}`
      ).map((entry) => chip(`group:${entry.id}`, entry.label, byGroup?.[entry.id])),
    ],
    [byGroup, everything, filter]
  );

  const stateChips = useMemo(
    () =>
      (index.data?.states.states ?? [])
        .filter((state) => byState?.[state.id]?.versions || filter === `state:${state.id}`)
        .map((state) => chip(`state:${state.id}`, state.label, byState?.[state.id])),
    [index.data?.states, byState, filter]
  );
  const stateItems = [
    { value: ALL, label: "Any place in the library" },
    ...stateChips.map((entry) => ({
      value: entry.value,
      label: `${entry.label} (${entry.count ?? 0}${entry.note ? `, ${entry.note}` : ""})`,
    })),
  ];

  const libraryChips = useMemo(() => {
    const tallies = counts?.by_library;
    const known = Object.entries(LIBRARY_LABELS).map(([id, label]) => ({
      value: id,
      label,
      count:
        tallies?.[id]?.versions ??
        (counts ? 0 : overview?.libraries.find((entry) => entry.library === id)?.capture_count),
    }));
    return [
      { value: ALL, label: "Every library" },
      ...known,
      ...(tallies?.none?.versions || library === "none"
        ? [{ value: "none", label: "No library", count: tallies?.none?.versions ?? 0 }]
        : []),
    ];
  }, [counts, overview?.libraries, library]);

  const groups = useMemo(() => byTitle(index.data?.versions ?? []), [index.data?.versions]);
  const total = index.data?.total ?? 0;
  const shown = index.data?.versions.length ?? 0;
  const openByDefault = shown <= OPEN_ALL_UNDER;
  const filtered = filter !== ALL || library !== ALL || Boolean(settledSearch);

  const toggle = useCallback(
    (key: string, open: boolean) => setToggled((current) => ({ ...current, [key]: open })),
    []
  );

  function clearFilters() {
    setFilter(ALL);
    setLibrary(ALL);
    setSearch("");
  }

  return (
    <div className="flex flex-col gap-4">
      <IndexCheckLine
        check={index.data?.check ?? overview?.links?.check}
        loading={index.isLoading}
      />

      <SectionCard
        label="Index"
        description="Every kept file, and where it belongs in the library."
        toolbar={
          <>
            <div role="group" aria-label="Library" className="flex flex-wrap items-center gap-1">
              <FilterChips choices={libraryChips} value={library} onChange={setLibrary} />
            </div>
            <ListSearch
              value={search}
              onChange={setSearch}
              placeholder="Search title or file"
              className="max-sm:h-11 sm:ml-auto"
            />
            <div
              role="group"
              aria-label="Can it go back"
              className="flex w-full flex-wrap items-center gap-1"
            >
              <FilterChips choices={groupChips} value={filter} onChange={setFilter} />
            </div>
            {/* The full sentences are too long for a thumb-sized chip each. */}
            <div
              role="group"
              aria-label="Where it goes back to"
              className="hidden min-h-7 w-full flex-wrap items-center gap-1 sm:flex"
            >
              <FilterChips choices={stateChips} value={filter} onChange={setFilter} />
            </div>
            <div className="w-full sm:hidden">
              <Select
                items={stateItems}
                value={filter.startsWith("state:") ? filter : ALL}
                onValueChange={(next) => setFilter(String(next))}
              >
                <SelectTrigger
                  aria-label="Where it goes back to"
                  className="w-full text-[13px] data-[size=default]:h-11"
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectGroup>
                    {stateItems.map((item) => (
                      <SelectItem key={item.value} value={item.value}>
                        {item.label}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                </SelectContent>
              </Select>
            </div>
          </>
        }
      >
        {index.isLoading ? (
          <div className="flex flex-col gap-2 p-4">
            {Array.from({ length: 8 }).map((_, row) => (
              <Skeleton key={row} className="h-11 w-full" />
            ))}
          </div>
        ) : !index.data ? (
          <SectionEmpty
            icon={IconListSearch}
            title="Could not load the index"
            hint={errorText(index.error, "The server did not answer.")}
            action={
              <Button variant="outline" onClick={() => index.refetch()} className="max-sm:h-11">
                Try again
              </Button>
            }
          />
        ) : groups.length === 0 ? (
          <SectionEmpty
            icon={IconListSearch}
            title={filtered ? "No version matches" : "Nothing is kept yet"}
            hint={
              filtered
                ? "Try another filter or a shorter search."
                : "Once a sync replaces a file, the old one is listed here."
            }
            action={
              filtered && (
                <Button variant="outline" onClick={clearFilters} className="max-sm:h-11">
                  Show everything
                </Button>
              )
            }
          />
        ) : (
          <div className={cn(index.isPlaceholderData && "opacity-60")}>
            <div className="flex flex-wrap items-center gap-x-2 border-b border-border/70 bg-muted/15 px-4 py-2 text-[11.5px] text-muted-foreground tabular-nums">
              <span>
                {filtered
                  ? `${total} of ${plural(counts?.versions ?? total, "version")}`
                  : plural(total, "version")}{" "}
                in {plural(groups.length, "title")}
              </span>
              <span className="ml-auto">newest first</span>
            </div>
            <ul className="divide-y divide-border/50">
              {groups.map((group) => (
                <TitleBlock
                  key={group.key}
                  group={group}
                  open={toggled[group.key] ?? openByDefault}
                  onToggle={toggle}
                  onOpenVersion={onOpenVersion}
                />
              ))}
            </ul>
            {shown < total && (
              <p className="border-t border-border/70 px-4 py-2.5 text-[12px] text-muted-foreground">
                Only the newest {shown} are listed. Search or filter to see the others.
              </p>
            )}
          </div>
        )}
      </SectionCard>
    </div>
  );
}

const TitleBlock = memo(function TitleBlock({
  group,
  open,
  onToggle,
  onOpenVersion,
}: {
  group: TitleGroup;
  open: boolean;
  onToggle: (key: string, open: boolean) => void;
  onOpenVersion: (version: IndexVersion) => void;
}) {
  return (
    <li>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => onToggle(group.key, !open)}
        className="flex min-h-11 w-full items-start gap-2.5 px-4 py-2.5 text-left transition-colors hover:bg-muted/40 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none focus-visible:ring-inset"
      >
        <IconChevronRight
          className={cn(
            "mt-0.5 size-4 flex-none text-muted-foreground transition-transform",
            open && "rotate-90"
          )}
        />
        <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2.5 gap-y-1">
          <span className="min-w-0 text-[13px] font-medium break-words">{group.name}</span>
          {group.library ? (
            <span className="flex-none rounded-[5px] border border-border bg-black/30 px-1.5 py-0.5 text-[10px] font-semibold tracking-wide text-muted-foreground uppercase">
              {LIBRARY_LABELS[group.library]}
            </span>
          ) : (
            !group.key && <IconFolderQuestion className="size-4 flex-none text-amber-400" />
          )}
          {group.review > 0 && (
            <span className="flex-none text-[11.5px] text-amber-300">
              {group.review} worth a look
            </span>
          )}
        </span>
        <span className="flex flex-none flex-col items-end gap-x-3 pt-0.5 font-mono text-[11px] text-muted-foreground tabular-nums sm:flex-row">
          <span>{plural(group.versions.length, "version")}</span>
          <span className="sm:w-16 sm:text-right">{formatBytes(group.size)}</span>
        </span>
      </button>
      {open && (
        <ul className="divide-y divide-border/40 border-t border-border/40 bg-background/40 sm:pl-6">
          {group.versions.map((version) => (
            <li key={version.capture_id}>
              <VersionLine version={version} onOpen={onOpenVersion} underTitle />
            </li>
          ))}
        </ul>
      )}
    </li>
  );
});
