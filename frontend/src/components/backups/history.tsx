import { useState } from "react";
import {
  IconArchive,
  IconChevronDown,
  IconChevronRight,
  IconHistory,
  IconRobot,
  IconTrash,
} from "@tabler/icons-react";
import { Skeleton } from "@/components/ui/skeleton";
import { ListPagination } from "@/components/layout/list-controls";
import { SectionCard, SectionEmpty } from "@/components/layout/section-card";
import { ActorBadge } from "@/components/activity/actor-badge";
import { FullName, FullPath } from "@/components/layout/full-path";
import { cn } from "@/lib/utils";
import { formatBytes } from "@/lib/explore-format";
import { useBackupHistory } from "@/hooks/useBackups";
import type { ActivityEntry } from "@/lib/api";
import {
  HISTORY_ACTION_LABELS,
  HISTORY_DESTRUCTIVE,
  REASON_LABELS,
  type HistoryDetail,
  type HistoryItem,
  type HistoryLens,
} from "@/lib/backup-types";
import { dateTime } from "@/lib/time";

const LENSES: { value: HistoryLens; label: string; short: string }[] = [
  { value: "all", label: "Everything", short: "All" },
  { value: "removed", label: "Deleted", short: "Deleted" },
  { value: "kept", label: "Kept", short: "Kept" },
  { value: "restored", label: "Restored", short: "Restored" },
];

export function BackupHistory({ onOpenRun }: { onOpenRun?: (runId: string) => void }) {
  const [lens, setLens] = useState<HistoryLens>("all");
  const [limit, setLimit] = useState(25);
  const [offset, setOffset] = useState(0);

  const history = useBackupHistory(lens, limit, offset);
  const entries = history.data?.entries ?? [];
  const total = history.data?.total ?? 0;

  function pick(next: string) {
    setLens(next as HistoryLens);
    setOffset(0);
  }

  return (
    <SectionCard
      label="History"
      description="Every version created, restored or deleted — including versions auto-delete removed."
      actions={
        total > 0 ? (
          <span className="font-mono text-[12.5px] text-foreground-2 tabular-nums">
            {total} entr{total === 1 ? "y" : "ies"}
          </span>
        ) : undefined
      }
      toolbar={
        <div
          role="group"
          aria-label="History filter"
          className="grid h-10 w-full grid-cols-4 items-center divide-x divide-border overflow-hidden rounded-lg border border-border bg-well sm:inline-flex sm:h-9 sm:w-auto"
        >
          {LENSES.map((option) => {
            const active = lens === option.value;
            return (
              <button
                key={option.value}
                type="button"
                aria-pressed={active}
                onClick={() => pick(option.value)}
                className={cn(
                  "flex h-full items-center justify-center px-2 text-[13px] font-medium whitespace-nowrap transition-colors sm:px-3.5 sm:text-[13.5px]",
                  active
                    ? "bg-brand/15 text-brand-foreground"
                    : "text-foreground-2 hover:bg-elevated hover:text-foreground"
                )}
              >
                <span className="sm:hidden">{option.short}</span>
                <span className="hidden sm:inline">{option.label}</span>
              </button>
            );
          })}
        </div>
      }
    >
      {history.isLoading ? (
        <div className="space-y-2.5 p-4">
          {[0, 1, 2, 3].map((row) => (
            <Skeleton key={row} className="h-16 w-full rounded-lg" />
          ))}
        </div>
      ) : history.isError ? (
        <SectionEmpty
          icon={IconHistory}
          title="The history could not be read"
          hint="The activity trail did not answer. Everything on the Backups tab is unaffected."
        />
      ) : !entries.length ? (
        <SectionEmpty
          icon={IconHistory}
          title={lens === "all" ? "Nothing recorded yet" : "Nothing matches this filter"}
          hint={
            lens === "all"
              ? "Entries appear as soon as a sync replaces a file, or anything is restored or deleted."
              : "Try Everything to see the whole trail."
          }
        />
      ) : (
        <>
          <ul className="divide-y divide-border/60">
            {entries.map((entry) => (
              <HistoryRow key={entry.id} entry={entry} onOpenRun={onOpenRun} />
            ))}
          </ul>
          <ListPagination
            offset={offset}
            limit={limit}
            total={total}
            count={entries.length}
            onOffsetChange={setOffset}
            onLimitChange={(next) => {
              setLimit(next);
              setOffset(0);
            }}
            noun="entries"
          />
        </>
      )}
    </SectionCard>
  );
}

function HistoryRow({
  entry,
  onOpenRun,
}: {
  entry: ActivityEntry;
  onOpenRun?: (runId: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const detail = (entry.detail ?? {}) as HistoryDetail;
  const items = detail.items ?? [];
  const destructive = HISTORY_DESTRUCTIVE.has(entry.action);
  const automatic = Boolean(detail.automatic) && entry.actor_kind !== "admin";
  const label = HISTORY_ACTION_LABELS[entry.action] ?? entry.action.replace("backup.", "");

  const size =
    detail.reclaimed_bytes !== undefined
      ? detail.reclaimed_bytes
      : detail.kept_bytes !== undefined
        ? detail.kept_bytes
        : undefined;
  const count = detail.deleted_count ?? detail.created_count ?? items.length;

  return (
    <li className={cn(destructive && "bg-rose-500/[0.04]")}>
      <button
        type="button"
        onClick={() => setOpen((current) => !current)}
        disabled={!items.length}
        className={cn(
          "flex w-full items-start gap-3 px-4 py-3.5 text-left transition-colors",
          items.length ? "hover:bg-elevated/60" : "cursor-default"
        )}
      >
        <span className="mt-0.5 flex-none">
          {items.length ? (
            open ? (
              <IconChevronDown className="size-4 text-foreground-2" />
            ) : (
              <IconChevronRight className="size-4 text-foreground-2" />
            )
          ) : (
            <span className="block size-4" />
          )}
        </span>

        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5">
            <span
              className={cn(
                "rounded-md border px-2 py-0.5 font-mono text-[11.5px] font-bold tracking-wide uppercase",
                destructive
                  ? "border-rose-500/35 bg-rose-500/15 text-rose-300"
                  : entry.action === "backup.restore" || entry.action === "backup.undo"
                    ? "border-emerald-500/35 bg-emerald-500/15 text-emerald-300"
                    : "border-border bg-well text-foreground-2"
              )}
            >
              {label}
            </span>
            {automatic && destructive && (
              <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/40 bg-amber-500/12 px-2.5 py-0.5 text-[11.5px] font-bold tracking-wide text-amber-300 uppercase">
                <IconRobot className="size-3.5" />
                Auto-delete
              </span>
            )}
            <ActorBadge kind={entry.actor_kind} name={entry.actor_name} size="sm" />
            <span className="font-mono text-[12.5px] text-foreground-2 tabular-nums">
              {dateTime(entry.occurred_at) || "—"}
            </span>
            {entry.outcome !== "ok" && (
              <span className="rounded-md bg-rose-500/15 px-2 py-0.5 text-[11.5px] font-bold text-rose-300 uppercase">
                {entry.outcome}
              </span>
            )}
          </div>

          <p className="mt-1.5 text-[14px] text-pretty text-foreground">{entry.summary}</p>

          {(count > 0 || size !== undefined) && (
            <div className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[13px] text-foreground-2">
              {count > 0 && (
                <span>
                  {count} version{count === 1 ? "" : "s"}
                </span>
              )}
              {size !== undefined && size > 0 && <span>· {formatBytes(size)}</span>}
              {detail.skipped_pinned ? <span>· {detail.skipped_pinned} pinned kept</span> : null}
              {detail.keep !== undefined && <span>· rule: keep {detail.keep}</span>}
              {items.length > 0 && !open && (
                <span className="font-medium text-brand-foreground">· show files</span>
              )}
            </div>
          )}
        </div>
      </button>

      {onOpenRun && typeof detail.backup_run === "string" && detail.backup_run && (
        <div className="-mt-1.5 pb-3 pl-11">
          <button
            type="button"
            onClick={() => onOpenRun(detail.backup_run!)}
            className="text-[13px] font-medium text-brand-foreground underline underline-offset-2 hover:text-brand-hover max-sm:py-1.5"
          >
            See the run
          </button>
        </div>
      )}

      {open && items.length > 0 && (
        <div className="space-y-2.5 border-t border-border/60 bg-background/50 px-4 py-3.5">
          {items.map((item) => (
            <HistoryItemCard key={item.capture_id} item={item} destructive={destructive} />
          ))}
          {(detail.omitted ?? 0) > 0 && (
            <p className="text-[13px] text-foreground-2">
              …and {detail.omitted} more, not itemised. The counts and sizes above cover all of
              them.
            </p>
          )}
        </div>
      )}
    </li>
  );
}

function HistoryItemCard({ item, destructive }: { item: HistoryItem; destructive: boolean }) {
  const reason = item.reason ? (REASON_LABELS[item.reason] ?? item.reason) : null;
  const files = item.files ?? [];

  return (
    <div className="rounded-xl border border-border bg-card px-4 py-3">
      <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-1">
        {destructive ? (
          <IconTrash className="size-4 flex-none translate-y-0.5 text-rose-400" />
        ) : (
          <IconArchive className="size-4 flex-none translate-y-0.5 text-brand-hover" />
        )}
        <FullName value={item.display} />
        <span className="font-mono text-[12.5px] text-foreground-2 tabular-nums">
          {formatBytes(item.total_size)}
        </span>
        {item.captured_at && (
          <span className="text-[12.5px] text-foreground-2">
            kept {dateTime(item.captured_at) || "—"}
          </span>
        )}
        {reason && <span className="text-[12.5px] text-muted-foreground">· {reason}</span>}
        {item.pinned && (
          <span className="rounded-full border border-brand/40 bg-brand/15 px-2 py-0.5 text-[11px] font-bold text-brand-foreground uppercase">
            Pinned
          </span>
        )}
      </div>

      <div className="mt-2.5 space-y-2.5">
        {files.map((file) => (
          <div key={file.relative_path} className="space-y-2 rounded-lg bg-well/50 p-3">
            <FullPath
              label="In the library"
              value={file.original_path}
              meta={formatBytes(file.file_size)}
            />
            <FullPath label="Backup copy" value={file.backup_path} />
          </div>
        ))}
        {files.length === 0 && item.capture_dir && (
          <FullPath label="Backup folder" value={item.capture_dir} />
        )}
        {(item.files_omitted ?? 0) > 0 && (
          <p className="text-[13px] text-foreground-2">
            …and {item.files_omitted} more file{item.files_omitted === 1 ? "" : "s"} in this
            version.
          </p>
        )}
      </div>
    </div>
  );
}
