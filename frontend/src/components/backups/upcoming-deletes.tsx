import { useState } from "react";
import {
  IconAdjustmentsHorizontal,
  IconChevronDown,
  IconChevronUp,
  IconClockHour4,
  IconPin,
  IconShieldCheck,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";
import { formatBytes } from "@/lib/explore-format";
import { dateTime, day } from "@/lib/time";
import { formatTimeUntil, msUntilEligible, primaryFileName } from "@/lib/backup-upcoming";
import { useAutoDeleteQueue } from "@/hooks/useBackups";
import { LIBRARY_LABELS, type IndexVersion, type RetentionRule } from "@/lib/backup-types";
import type { PinTarget } from "@/components/backups/version-facts";

const HORIZONS = [
  {
    days: 0,
    label: "Due now",
    short: "Now",
    hint: "Backups already past the grace period and eligible on the next auto-delete run",
  },
  { days: 3, label: "3d", short: "3d", hint: "Backups becoming eligible within the next 3 days" },
  { days: 7, label: "7d", short: "7d", hint: "Backups becoming eligible within the next 7 days" },
  {
    days: 14,
    label: "14d",
    short: "14d",
    hint: "Backups becoming eligible within the next 14 days",
  },
  {
    days: 30,
    label: "30d",
    short: "30d",
    hint: "Backups becoming eligible within the next 30 days",
  },
] as const;

const PREVIEW_LIMIT = 5;

function formatGrace(hours: number): string {
  if (!hours) return "no grace period";
  if (hours % 24 === 0) {
    const days = hours / 24;
    return `${days}d grace`;
  }
  return `${hours}h grace`;
}

function summarizePolicy(rule: RetentionRule, testMode: boolean): string {
  const parts = [
    `Keep newest ${rule.keep}`,
    formatGrace(rule.grace_hours),
    rule.max_age_days > 0 ? `max age ${rule.max_age_days}d` : null,
    rule.max_gb > 0 ? `cap ${rule.max_gb} GB` : null,
    rule.daily ? "runs after syncs + daily" : "runs after syncs only",
    testMode ? "paused in test mode" : null,
  ].filter(Boolean);
  return `Policy: ${parts.join(" · ")}`;
}

/**
 * Top-of-page preview of backups currently eligible (or becoming eligible
 * within the chosen look-ahead window) under the active auto-delete policy,
 * with a 1-click Pin button on every row.
 *
 * The list is the rule's own answer, asked from the server. The page does not
 * work out what is due: only the engine knows what each folder holds, which
 * Undo still needs a version and every episode a file covers.
 */
export function UpcomingDeletes({
  rule,
  testMode,
  busyId,
  onPin,
  onOpenVersion,
  onOpenSettings,
}: {
  rule: RetentionRule;
  testMode: boolean;
  busyId: string | null;
  onPin: (target: PinTarget) => void;
  onOpenVersion: (version: IndexVersion) => void;
  onOpenSettings: () => void;
}) {
  const [horizonDays, setHorizonDays] = useState<number>(7);
  const [expanded, setExpanded] = useState<boolean>(true);
  const [showAll, setShowAll] = useState<boolean>(false);

  const queue = useAutoDeleteQueue(horizonDays, rule.enabled);
  const summary = queue.data;

  if (!rule.enabled) return null;

  if (queue.isLoading && !summary) {
    return <Skeleton className="h-16 w-full rounded-xl" />;
  }
  if (queue.isError && !summary) {
    return (
      <section
        aria-label="Auto-delete queue"
        className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border bg-card px-4 py-3 text-[13.5px] text-foreground-2"
      >
        <span>The auto-delete queue could not be read just now.</span>
        <Button variant="outline" size="sm" onClick={() => void queue.refetch()}>
          Try again
        </Button>
      </section>
    );
  }

  const items = summary?.items ?? [];
  const totalCount = items.length;
  const dueNowCount = summary?.due_now_count ?? 0;
  const soonCount = summary?.soon_count ?? 0;
  const totalSize = summary?.total_size ?? 0;
  const hasItems = totalCount > 0;
  const visible = showAll ? items : items.slice(0, PREVIEW_LIMIT);

  const windowPhrase = horizonDays === 0 ? "right now" : `in the next ${horizonDays} days`;
  const policyLine = summarizePolicy(rule, testMode);

  return (
    <section
      aria-label="Auto-delete queue"
      className={cn(
        "overflow-hidden rounded-xl border transition-colors",
        hasItems ? "border-amber-500/30 bg-amber-500/[0.05]" : "border-border bg-card"
      )}
    >
      <div className="flex flex-col gap-2.5 px-3.5 py-3 sm:flex-row sm:flex-wrap sm:items-center sm:gap-x-3 sm:px-4">
        <div className="flex min-w-0 flex-1 items-start gap-2.5">
          {hasItems ? (
            <IconClockHour4 className="mt-0.5 size-5 flex-none text-amber-400" />
          ) : (
            <IconShieldCheck className="mt-0.5 size-5 flex-none text-emerald-400" />
          )}
          <div className="min-w-0 flex-1">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                  <h2
                    className={cn(
                      "text-[14px] leading-snug font-semibold sm:text-[14.5px]",
                      hasItems ? "text-amber-200" : "text-foreground"
                    )}
                  >
                    {hasItems
                      ? `Auto-delete queue: ${totalCount} backup${totalCount === 1 ? "" : "s"} (${formatBytes(totalSize)})`
                      : `Auto-delete queue: none eligible ${windowPhrase}`}
                  </h2>
                  {hasItems && (
                    <span className="text-[12.5px] text-foreground-2 sm:text-[13px]">
                      {dueNowCount > 0 && soonCount > 0
                        ? `${dueNowCount} due now · ${soonCount} more within ${horizonDays}d`
                        : dueNowCount > 0
                          ? `${dueNowCount} due now`
                          : `Eligible within ${horizonDays}d`}
                    </span>
                  )}
                </div>
                <p className="mt-0.5 text-[12.5px] leading-snug text-foreground-2 sm:text-[13px]">
                  {policyLine}
                </p>
              </div>
              <Button
                variant="outline"
                size="sm"
                className="h-8 flex-none px-2.5 text-[12.5px] sm:hidden"
                onClick={onOpenSettings}
              >
                <IconAdjustmentsHorizontal className="size-3.5" />
                Edit rule
              </Button>
            </div>
          </div>
        </div>

        <div className="flex w-full items-center gap-2 sm:w-auto sm:flex-wrap">
          <span className="hidden text-[12px] font-medium whitespace-nowrap text-muted-foreground lg:inline">
            Preview:
          </span>
          <div
            role="group"
            aria-label="Auto-delete preview window"
            className="grid h-10 w-full min-w-0 flex-1 grid-cols-5 items-center divide-x divide-border overflow-hidden rounded-lg border border-border bg-well sm:inline-flex sm:h-8 sm:w-auto sm:flex-none"
          >
            {HORIZONS.map((option) => {
              const active = horizonDays === option.days;
              return (
                <button
                  key={option.days}
                  type="button"
                  aria-pressed={active}
                  title={option.hint}
                  onClick={() => {
                    setHorizonDays(option.days);
                    setShowAll(false);
                  }}
                  className={cn(
                    "flex h-full items-center justify-center px-1.5 text-[12.5px] font-medium whitespace-nowrap transition-colors sm:px-2.5",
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

          <Button
            variant="outline"
            size="sm"
            className="hidden h-8 text-[12.5px] sm:inline-flex"
            onClick={onOpenSettings}
          >
            <IconAdjustmentsHorizontal className="size-3.5" />
            Edit rule
          </Button>

          {hasItems && (
            <Button
              variant="ghost"
              size="sm"
              className="h-10 flex-none px-2.5 text-[12.5px] text-foreground-2 hover:text-foreground sm:h-8"
              onClick={() => setExpanded((open) => !open)}
              aria-expanded={expanded}
            >
              {expanded ? (
                <>
                  Hide
                  <IconChevronUp className="size-4" />
                </>
              ) : (
                <>
                  Show ({totalCount})
                  <IconChevronDown className="size-4" />
                </>
              )}
            </Button>
          )}
        </div>
      </div>

      {hasItems && expanded && (
        <div className="border-t border-amber-500/20 bg-card/85">
          <ul className="divide-y divide-border/60">
            {visible.map((entry) => {
              const v = entry.version;
              const busy = busyId === v.capture_id;
              const fileName = primaryFileName(v);
              const msUntil = msUntilEligible(entry);
              return (
                <li
                  key={v.capture_id}
                  className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2.5 transition-colors hover:bg-elevated/50 sm:flex-nowrap"
                >
                  <button
                    type="button"
                    onClick={() => onOpenVersion(v)}
                    className="min-w-0 flex-1 text-left"
                  >
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                      <span className="truncate text-[14px] font-semibold text-foreground">
                        {v.display}
                      </span>
                      {v.library && (
                        <span className="rounded bg-elevated px-1.5 py-0.5 text-[11px] font-medium text-foreground-2">
                          {LIBRARY_LABELS[v.library]}
                        </span>
                      )}
                    </div>
                    {fileName && (
                      <div
                        className="mt-0.5 truncate font-mono text-[12.5px] text-foreground/85"
                        title={fileName}
                      >
                        {fileName}
                      </div>
                    )}
                    <div className="mt-0.5 flex flex-wrap items-center gap-x-2 text-[12.5px] text-foreground-2">
                      <span>{entry.why}</span>
                      <span className="opacity-45">·</span>
                      <span>Backed up {day(v.captured_at) || "—"}</span>
                    </div>
                  </button>

                  <div className="flex w-full items-center justify-between gap-2.5 sm:w-auto sm:flex-none sm:justify-end">
                    <span
                      title={
                        entry.due_now
                          ? "Past grace period — eligible on the next auto-delete run"
                          : `Becomes eligible on ${dateTime(entry.eligible_at) || "—"}`
                      }
                      className={cn(
                        "inline-flex items-center rounded-full border px-2.5 py-0.5 text-[12px] font-medium whitespace-nowrap tabular-nums",
                        entry.due_now
                          ? "border-amber-500/40 bg-amber-500/15 text-amber-200"
                          : "border-border bg-well text-foreground-2"
                      )}
                    >
                      {formatTimeUntil(msUntil)}
                    </span>

                    <span className="w-16 text-right font-mono text-[12.5px] text-foreground-2 tabular-nums">
                      {formatBytes(v.total_size)}
                    </span>

                    <Button
                      variant="outline"
                      size="sm"
                      disabled={busy}
                      onClick={() => onPin(v)}
                      title="Pin this backup to exclude it from auto-delete"
                      className="h-8 gap-1.5 text-[12.5px] max-sm:h-10"
                    >
                      <IconPin className="size-3.5" />
                      {busy ? "Pinning…" : "Pin"}
                    </Button>
                  </div>
                </li>
              );
            })}
          </ul>

          {totalCount > PREVIEW_LIMIT && (
            <div className="flex items-center justify-between border-t border-border/60 bg-well/40 px-4 py-2 text-[12.5px] text-foreground-2">
              <span>
                Showing {visible.length} of {totalCount} queued backups
              </span>
              <Button
                variant="ghost"
                size="sm"
                className="h-7 px-2 text-[12.5px] text-brand-hover hover:text-brand-foreground"
                onClick={() => setShowAll((all) => !all)}
              >
                {showAll ? "Show fewer" : `Show all ${totalCount}`}
              </Button>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
