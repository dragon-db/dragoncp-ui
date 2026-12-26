import { useState } from "react";
import {
  IconArrowsDiff,
  IconChevronDown,
  IconChevronRight,
  IconDeviceDesktop,
  IconInbox,
  IconPin,
  IconPinFilled,
  IconRestore,
  IconTrash,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Skeleton } from "@/components/ui/skeleton";
import { FullPath } from "@/components/layout/full-path";
import { BackupKindBadge, BackupStateBadge } from "@/components/backups/run-bits";
import { useBackupCapture } from "@/hooks/useBackups";
import { formatBytes } from "@/lib/explore-format";
import { dateTime, stamp } from "@/lib/time";
import { cn } from "@/lib/utils";
import { reasonLabel, type Capture, type CurrentOccupant } from "@/lib/backup-types";

/**
 * Shared visual blocks for "what is in the library now" and "each kept version".
 *
 * Used identically on the Backups page (Library pop-up) and in Explore (Kept
 * versions pop-up), so a kept version always reads, compares and restores the
 * same way wherever the operator opens it.
 */

function directoryOf(path: string | null | undefined): string {
  if (!path) return "";
  const cut = path.lastIndexOf("/");
  return cut < 0 ? "" : path.slice(0, cut);
}

function baseName(path: string): string {
  const parts = path.split("/");
  return parts[parts.length - 1] || path;
}

function sizeDeltaLabel(keptSize: number, currentSize: number): { text: string; tone: string } {
  const diff = keptSize - currentSize;
  if (diff === 0) return { text: "Same size as library", tone: "text-foreground-2" };
  return {
    text: `${diff > 0 ? "+" : "−"}${formatBytes(Math.abs(diff))} vs library`,
    tone: diff > 0 ? "text-emerald-300" : "text-amber-300",
  };
}

/** What the library holds right now — framed distinctly at the top of a version list. */
export function LibraryNowBanner({
  current,
  loading = false,
}: {
  current: CurrentOccupant | null;
  loading?: boolean;
}) {
  if (loading) {
    return (
      <div className="border-b border-border bg-sidebar/50 px-5 py-4">
        <Skeleton className="h-12 w-full" />
      </div>
    );
  }

  if (!current) {
    return (
      <div className="border-b border-border bg-sidebar/40 px-5 py-4">
        <div className="flex items-center gap-2 text-[12px] font-semibold tracking-wider text-foreground-2 uppercase">
          <IconInbox className="size-4 text-muted-foreground" />
          In the library now
        </div>
        <p className="mt-1.5 text-[13.5px] text-pretty text-foreground-2">
          Nothing is in the library for this item right now. Restoring a version puts it back
          without swapping anything out.
        </p>
      </div>
    );
  }

  return (
    <div className="border-b border-border bg-emerald-500/[0.06] px-4 py-3.5 sm:px-5 sm:py-4">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="inline-flex items-center gap-1.5 text-[12px] font-semibold tracking-wider text-emerald-400 uppercase">
          <IconDeviceDesktop className="size-4" />
          In the library now
        </span>
        <span className="font-mono text-[13px] font-medium text-foreground-2 tabular-nums">
          {formatBytes(current.size)}
        </span>
        {current.mtime != null && (
          <span className="text-[13px] text-foreground-2">{dateTime(current.mtime)}</span>
        )}
      </div>
      <div className="mt-2 rounded-lg border border-emerald-500/20 bg-well/70 px-3.5 py-2.5">
        <code className="font-mono text-[13.5px] leading-relaxed font-semibold break-all whitespace-pre-wrap text-emerald-200">
          {current.name}
        </code>
      </div>
    </div>
  );
}

/** One kept version card: recency, metadata, files, and clear Compare / Restore / Pin / Delete actions. */
export function VersionCard({
  capture,
  newest,
  current,
  libraryDir = "",
  busy = false,
  selected = false,
  onToggle,
  onCompare,
  onRestore,
  onPin,
  onDelete,
  onOpenRun,
  showRuns = false,
  checkboxLabel,
}: {
  capture: Capture;
  newest: boolean;
  current?: CurrentOccupant | null;
  libraryDir?: string;
  busy?: boolean;
  selected?: boolean;
  onToggle?: () => void;
  /** Opens the rich side-by-side file compare (bitrate, picture, audio, subtitles). */
  onCompare?: () => void;
  onRestore: () => void;
  onPin?: () => void;
  onDelete?: () => void;
  onOpenRun?: (runId: string) => void;
  showRuns?: boolean;
  checkboxLabel?: string;
}) {
  const files = capture.files ?? [];
  const media = files.filter((file) => file.is_media);
  const sidecars = files.filter((file) => !file.is_media);
  const primary = media[0] ?? files[0] ?? null;
  const reason = reasonLabel(capture);
  const gone = capture.status === "files_removed";
  const swappedOut = capture.reason === "restore_swap";
  const delta = current && primary ? sizeDeltaLabel(primary.file_size, current.size) : null;

  return (
    <li
      className={cn(
        "border-b border-border/70 px-4 py-3.5 transition-colors last:border-b-0 sm:px-5 sm:py-4",
        selected && "bg-brand/[0.07]"
      )}
    >
      <div className="flex items-start gap-3">
        {onToggle && (
          <div className="pt-0.5">
            <Checkbox
              checked={selected}
              disabled={gone}
              onCheckedChange={onToggle}
              aria-label={
                checkboxLabel ?? `Select version kept ${dateTime(capture.captured_at) || "—"}`
              }
            />
          </div>
        )}

        <div className="min-w-0 flex-1 space-y-2.5">
          {/* Header row: recency, date, size, pinned */}
          <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5">
            <span
              className={cn(
                "inline-flex items-center rounded-md border px-2 py-0.5 text-[12px] font-semibold",
                newest
                  ? "border-brand/35 bg-brand/15 text-brand-foreground"
                  : "border-border bg-well text-foreground-2"
              )}
            >
              {newest ? "Most recent" : "Older"}
            </span>
            <span className="text-[14px] font-semibold text-foreground">
              {dateTime(capture.captured_at) || "—"}
            </span>
            <span className="font-mono text-[13px] text-foreground-2 tabular-nums">
              {formatBytes(capture.total_size)}
            </span>
            {delta && (
              <span className={cn("text-[13px] font-medium", delta.tone)}>{delta.text}</span>
            )}
            {capture.pinned === 1 && (
              <span className="inline-flex items-center gap-1 rounded-full border border-brand/40 bg-brand/15 px-2.5 py-0.5 text-[12px] font-semibold text-brand-foreground">
                <IconPinFilled className="size-3" />
                Pinned
              </span>
            )}
          </div>

          <p className="text-[13px] text-foreground-2">
            {reason}
            {capture.origin_label && capture.origin_label !== reason
              ? ` · ${capture.origin_label}`
              : ""}
          </p>

          {swappedOut && (
            <p className="text-[13px] text-pretty text-amber-300">
              Swapped out by a restore.{" "}
              {capture.run_id && onOpenRun ? (
                <button
                  type="button"
                  className="font-medium underline underline-offset-2 hover:text-amber-200"
                  onClick={() => onOpenRun(capture.run_id!)}
                >
                  Open that restore to undo it
                </button>
              ) : (
                "Undo that restore from its run, or restore this version."
              )}
            </p>
          )}

          {gone && (
            <p className="text-[13px] text-rose-300">
              Its files are no longer in Backups. Only the record is left.
            </p>
          )}

          {/* File list */}
          {files.length > 0 && (
            <div className="space-y-1.5">
              {media.map((file) => {
                const elsewhere =
                  Boolean(file.original_path) &&
                  Boolean(libraryDir) &&
                  directoryOf(file.original_path) !== libraryDir;
                return (
                  <div
                    key={file.relative_path}
                    className="rounded-lg border border-border/80 bg-well/70 px-3.5 py-2.5"
                  >
                    <div className="flex items-baseline justify-between gap-3">
                      <span className="min-w-0 flex-1 font-mono text-[13px] leading-snug font-semibold break-all text-foreground">
                        {baseName(file.relative_path)}
                      </span>
                      {files.length > 1 && (
                        <span className="flex-none font-mono text-[12.5px] whitespace-nowrap text-foreground-2 tabular-nums">
                          {formatBytes(file.file_size)}
                        </span>
                      )}
                    </div>
                    {elsewhere && (
                      <FullPath value={file.original_path} label="Taken from" className="mt-2" />
                    )}
                  </div>
                );
              })}
              {sidecars.length > 0 && (
                <div className="rounded-lg border border-border/60 bg-well/40 px-3.5 py-2 text-[13px] text-foreground-2">
                  {sidecars.length === 1 ? (
                    <span className="font-mono text-[12.5px] break-all">
                      + {baseName(sidecars[0].relative_path)} ({formatBytes(sidecars[0].file_size)})
                    </span>
                  ) : (
                    <span>
                      + {sidecars.length} extra files kept with it (
                      {formatBytes(sidecars.reduce((s, f) => s + f.file_size, 0))})
                    </span>
                  )}
                </div>
              )}
            </div>
          )}

          {showRuns && <VersionRuns captureId={capture.capture_id} onOpenRun={onOpenRun} />}

          {/* Action bar: symmetric 2-column grid on phones, inline row on desktop */}
          <div className="grid grid-cols-2 gap-2 pt-1 sm:flex sm:flex-wrap sm:items-center">
            {onCompare && media.length > 0 && !gone && (
              <Button
                size="sm"
                variant="secondary"
                className="h-9 px-3 text-[13.5px] max-sm:h-10"
                disabled={busy}
                onClick={onCompare}
              >
                <IconArrowsDiff className="size-4" />
                {current ? "Compare" : "File facts"}
              </Button>
            )}
            <Button
              size="sm"
              variant={newest ? "default" : "outline"}
              className="h-9 px-3 text-[13.5px] max-sm:h-10"
              disabled={busy || gone}
              onClick={onRestore}
            >
              <IconRestore className="size-4" />
              Restore
            </Button>
            {onPin && (
              <Button
                size="sm"
                variant="outline"
                className="h-9 px-3 text-[13.5px] max-sm:h-10"
                disabled={busy || gone}
                onClick={onPin}
              >
                {capture.pinned ? (
                  <IconPinFilled className="size-4 text-brand-hover" />
                ) : (
                  <IconPin className="size-4" />
                )}
                {capture.pinned ? "Unpin" : "Pin"}
              </Button>
            )}
            {onDelete && (
              <Button
                size="sm"
                variant="ghost"
                className="h-9 border border-rose-500/20 px-3 text-[13.5px] text-rose-300 hover:bg-rose-500/10 hover:text-rose-200 max-sm:h-10 sm:ml-auto sm:border-transparent"
                disabled={busy}
                onClick={onDelete}
              >
                <IconTrash className="size-4" />
                Delete
              </Button>
            )}
          </div>
        </div>
      </div>
    </li>
  );
}

function VersionRuns({
  captureId,
  onOpenRun,
}: {
  captureId: string;
  onOpenRun?: (runId: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const detail = useBackupCapture(open ? captureId : null);
  const runs = detail.data?.runs ?? [];
  const Chevron = open ? IconChevronDown : IconChevronRight;

  return (
    <div>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
        className="inline-flex items-center gap-1.5 text-[13px] font-medium text-foreground-2 hover:text-foreground max-sm:min-h-10"
      >
        <Chevron className="size-4" />
        What happened to this version
      </button>
      {open && (
        <div className="mt-2">
          {detail.isLoading ? (
            <Skeleton className="h-12 w-full" />
          ) : detail.isError ? (
            <p className="text-[13px] text-rose-300">Could not load its runs.</p>
          ) : runs.length === 0 ? (
            <p className="text-[13px] text-pretty text-foreground-2">
              No run is on record. It was kept before runs were recorded.
            </p>
          ) : (
            <ul className="divide-y divide-border/60 rounded-lg border border-border bg-well/40">
              {runs.map((run) => (
                <li key={run.run_id}>
                  <button
                    type="button"
                    disabled={!onOpenRun}
                    onClick={() => onOpenRun?.(run.run_id)}
                    className="flex w-full flex-col gap-1 px-3 py-2.5 text-left transition-colors enabled:hover:bg-elevated/60"
                  >
                    <span className="flex flex-wrap items-center gap-2">
                      <BackupKindBadge kind={run.kind} label={run.kind_label} />
                      <BackupStateBadge state={run.state} label={run.state_label} />
                      <span className="ml-auto font-mono text-[12px] text-foreground-2 tabular-nums">
                        {stamp(run.created_at)}
                      </span>
                    </span>
                    {(run.message || run.label) && (
                      <span className="line-clamp-2 text-[13px] text-pretty text-foreground-2">
                        {run.message || run.label}
                      </span>
                    )}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
