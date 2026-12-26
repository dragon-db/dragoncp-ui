import { useMemo, useState } from "react";
import { IconArrowBackUp, IconFlask, IconListDetails } from "@tabler/icons-react";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { ActorBadge } from "@/components/activity/actor-badge";
import {
  FilterChips,
  ListPagination,
  ListSearch,
  type FilterChoice,
} from "@/components/layout/list-controls";
import { SectionCard, SectionEmpty } from "@/components/layout/section-card";
import { FactLine, StageStrip } from "@/components/pipeline/pipeline-bits";
import { BackupKindBadge, BackupStateBadge } from "@/components/backups/run-bits";
import { useBackupCatalogue, useBackupCoverage, useBackupRuns } from "@/hooks/useBackups";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { RUN_STATE_FILTERS, stageStrip } from "@/lib/backup-runs";
import {
  LIBRARY_LABELS,
  mediaLine,
  type BackupLibrary,
  type BackupRun,
  type BackupStageDef,
} from "@/lib/backup-types";
import { errorText } from "@/lib/api-error";
import { formatBytes } from "@/lib/explore-format";
import { stamp } from "@/lib/time";
import { cn } from "@/lib/utils";

const ALL_KINDS = "all";

/**
 * Everything the backup engine did, newest first.
 */
export function RunsView({ onOpenRun }: { onOpenRun: (runId: string) => void }) {
  const [stateFilter, setStateFilter] = useState<string>("all");
  const [kind, setKind] = useState<string>(ALL_KINDS);
  const [search, setSearch] = useState("");
  const [limit, setLimit] = useState(25);
  const [offset, setOffset] = useState(0);
  const settledSearch = useDebouncedValue(search.trim());

  const catalogue = useBackupCatalogue();
  const coverage = useBackupCoverage();

  const states = RUN_STATE_FILTERS.find((entry) => entry.value === stateFilter)?.states ?? [];
  const runs = useBackupRuns({
    kind: kind === ALL_KINDS ? undefined : [kind],
    state: states.length ? [...states] : undefined,
    search: settledSearch || undefined,
    limit,
    offset,
  });

  const rows = runs.data?.runs ?? [];
  const total = runs.data?.total ?? 0;

  const chips: FilterChoice[] = useMemo(() => {
    const tallies = (coverage.data?.runs ?? []).filter(
      (tally) => kind === ALL_KINDS || tally.kind === kind
    );
    return RUN_STATE_FILTERS.map((entry) => {
      const wanted: readonly string[] = entry.states;
      return {
        value: entry.value,
        label: entry.label,
        count: coverage.data
          ? tallies
              .filter((tally) => !wanted.length || wanted.includes(tally.state))
              .reduce((sum, tally) => sum + tally.n, 0)
          : undefined,
      };
    });
  }, [coverage.data, kind]);

  const kindItems = useMemo(() => {
    const seen = new Set((coverage.data?.runs ?? []).map((tally) => tally.kind));
    const kinds = (catalogue.data?.kinds ?? coverage.data?.kinds ?? []).filter(
      (entry) => !coverage.data || seen.has(entry.id) || entry.id === kind
    );
    return [
      { value: ALL_KINDS, label: "Every kind of work" },
      ...kinds.map((entry) => ({ value: entry.id, label: entry.label })),
    ];
  }, [catalogue.data, coverage.data, kind]);

  function restart<T>(setter: (value: T) => void) {
    return (value: T) => {
      setter(value);
      setOffset(0);
    };
  }

  const filtered = stateFilter !== "all" || kind !== ALL_KINDS || Boolean(settledSearch);

  return (
    <SectionCard
      label="Runs"
      description="Every keep, restore, undo, delete and index check, newest first. Open any row to see its seven stages and files."
      toolbar={
        <div className="flex w-full flex-col gap-2.5 py-0.5 sm:flex-row sm:flex-wrap sm:items-center">
          <div role="group" aria-label="Run status" className="grid grid-cols-3 gap-1.5 sm:hidden">
            {chips.map((choice) => {
              const active = stateFilter === choice.value;
              return (
                <button
                  key={choice.value}
                  type="button"
                  aria-pressed={active}
                  onClick={() => restart(setStateFilter)(choice.value)}
                  className={cn(
                    "flex min-h-9 items-center justify-center gap-1 rounded-lg border px-2 py-1.5 text-[12px] font-medium whitespace-nowrap transition-colors",
                    active
                      ? "border-brand/45 bg-brand/15 text-brand-foreground"
                      : "border-border bg-well/60 text-foreground-2 hover:bg-elevated hover:text-foreground"
                  )}
                >
                  <span className="truncate">{choice.label}</span>
                  {choice.count !== undefined && (
                    <span className="font-mono text-[11px] tabular-nums opacity-75">
                      {choice.count}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
          <div className="hidden flex-wrap items-center gap-1 sm:flex">
            <FilterChips choices={chips} value={stateFilter} onChange={restart(setStateFilter)} />
          </div>
          <div className="flex w-full flex-col gap-2 sm:ml-auto sm:w-auto sm:flex-row sm:flex-wrap sm:items-center">
            <Select
              items={kindItems}
              value={kind}
              onValueChange={(next) => restart(setKind)(String(next))}
            >
              <SelectTrigger
                aria-label="Kind of work"
                className="h-10 w-full bg-well text-[13.5px] sm:h-9 sm:w-52"
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectGroup>
                  {kindItems.map((item) => (
                    <SelectItem key={item.value} value={item.value} className="text-[13.5px]">
                      {item.label}
                    </SelectItem>
                  ))}
                </SelectGroup>
              </SelectContent>
            </Select>
            <ListSearch
              value={search}
              onChange={restart(setSearch)}
              placeholder="Search title or file"
              className="h-10 sm:h-9 sm:w-64"
            />
          </div>
        </div>
      }
    >
      {runs.isLoading ? (
        <div className="flex flex-col gap-2.5 p-4">
          {Array.from({ length: 5 }).map((_, index) => (
            <Skeleton key={index} className="h-20 w-full rounded-lg" />
          ))}
        </div>
      ) : runs.isError ? (
        <SectionEmpty
          icon={IconListDetails}
          title="Could not load the runs"
          hint={errorText(runs.error, "The server did not answer.")}
        />
      ) : rows.length === 0 ? (
        <SectionEmpty
          icon={IconListDetails}
          title={filtered ? "No run matches" : "Nothing has run yet"}
          hint={
            filtered
              ? "Try another filter or a shorter search."
              : "The first sync that replaces a file, or the first restore, shows up here."
          }
        />
      ) : (
        <ul className={cn("divide-y divide-border/60", runs.isPlaceholderData && "opacity-60")}>
          {rows.map((run) => (
            <RunRow
              key={run.run_id}
              run={run}
              defs={catalogue.data?.stages}
              onOpen={() => onOpenRun(run.run_id)}
            />
          ))}
        </ul>
      )}

      <ListPagination
        offset={offset}
        limit={limit}
        total={total}
        count={rows.length}
        onOffsetChange={setOffset}
        onLimitChange={restart(setLimit)}
        noun="runs"
      />
    </SectionCard>
  );
}

function fileCount(run: BackupRun): string {
  if (!run.expected_files && !run.actual_files) return "no files";
  const done =
    run.expected_files && run.expected_files !== run.actual_files
      ? `${run.actual_files} of ${run.expected_files} files`
      : `${run.actual_files} file${run.actual_files === 1 ? "" : "s"}`;
  const extra = [
    run.failed_files ? `${run.failed_files} failed` : null,
    run.skipped_files ? `${run.skipped_files} left` : null,
  ].filter(Boolean);
  return extra.length ? `${done}, ${extra.join(", ")}` : done;
}

function RunRow({
  run,
  defs,
  onOpen,
}: {
  run: BackupRun;
  defs?: BackupStageDef[];
  onOpen: () => void;
}) {
  const library = run.library
    ? (LIBRARY_LABELS[run.library as BackupLibrary] ?? run.library)
    : null;
  const media = mediaLine({ title: run.title, season_number: run.season_number });
  const undone = Boolean(run.undo?.undone_by);
  const canUndo = run.kind === "restore" && run.undo?.available;

  return (
    <li>
      <button
        type="button"
        onClick={onOpen}
        className="flex w-full flex-col gap-2.5 px-4 py-3.5 text-left transition-colors hover:bg-elevated/60 focus-visible:bg-elevated/60 focus-visible:outline-none"
      >
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5">
          <BackupKindBadge kind={run.kind} label={run.kind_label} />
          <BackupStateBadge state={run.state} label={run.state_label} />
          {run.rehearsal === 1 && run.state !== "rehearsed" && (
            <span className="inline-flex items-center gap-1 text-[12px] font-semibold text-amber-300">
              <IconFlask className="size-3.5" />
              Test mode
            </span>
          )}
          {canUndo && (
            <span className="inline-flex items-center gap-1 text-[12px] font-semibold text-brand-foreground">
              <IconArrowBackUp className="size-3.5" />
              Can be undone
            </span>
          )}
          {undone && (
            <span className="inline-flex items-center gap-1 text-[12px] font-semibold text-foreground-2">
              <IconArrowBackUp className="size-3.5" />
              Undone
            </span>
          )}
          <span className="hidden font-mono text-[12.5px] text-foreground-2 tabular-nums sm:ml-auto sm:inline">
            {stamp(run.created_at)}
          </span>
        </div>

        <div className="min-w-0">
          <div className="text-[14.5px] font-semibold break-words text-foreground">
            {run.label || media || run.kind_label}
          </div>
          {run.outcome_message && (
            <p className="mt-0.5 line-clamp-2 text-[13.5px] text-pretty text-foreground-2">
              {run.outcome_message}
            </p>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5">
          <ActorBadge kind={run.requested_by_kind} name={run.requested_by_name} size="sm" />
          <span className="font-mono text-[12px] text-foreground-2 tabular-nums sm:hidden">
            {stamp(run.created_at)}
          </span>
          <FactLine
            className="text-[12.5px]"
            facts={[
              library,
              run.label ? media || null : null,
              run.kind === "check" ? null : fileCount(run),
              run.bytes_moved ? formatBytes(run.bytes_moved) : null,
            ]}
          />
          <StageStrip
            stages={stageStrip(run, defs)}
            defs={defs}
            className="ml-auto w-28 flex-none sm:w-32"
          />
        </div>
      </button>
    </li>
  );
}
