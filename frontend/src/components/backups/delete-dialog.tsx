import { IconFlask, IconPinFilled, IconRestore, IconStack2, IconTrash } from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { formatBytes } from "@/lib/explore-format";
import { FullPath } from "@/components/layout/full-path";
import type { DeleteCandidate, DeletePreview } from "@/lib/backup-types";
import { dateTime } from "@/lib/time";

/**
 * The confirmation for reclaiming space.
 *
 * Deleting a version has no undo, so the count, size and exact paths on disk
 * are always shown before anything happens.
 */

const LISTED = 100;

function CandidateRow({ candidate }: { candidate: DeleteCandidate }) {
  const files = candidate.files ?? [];
  const media = files.filter((file) => file.is_media);
  const sidecars = files.length - media.length;

  return (
    <li className="border-b border-border/60 px-4 py-3.5 last:border-b-0">
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
        <span className="min-w-0 text-[14px] font-semibold break-words text-foreground">
          {candidate.display}
        </span>
        {candidate.pinned && (
          <span className="inline-flex items-center gap-1 rounded-full border border-brand/40 bg-brand/15 px-2 py-0.5 text-[11.5px] font-semibold text-brand-foreground">
            <IconPinFilled className="size-3" />
            Pinned
          </span>
        )}
        <span className="ml-auto flex-none font-mono text-[13px] text-foreground-2 tabular-nums">
          {formatBytes(candidate.total_size)}
        </span>
      </div>
      <div className="mt-0.5 text-[13px] text-foreground-2">
        Kept {dateTime(candidate.captured_at) || "—"}
      </div>

      <div className="mt-2.5 space-y-2.5 rounded-lg border border-border/70 bg-well/60 p-3">
        {media.map((file) => (
          <FullPath
            key={file.relative_path}
            label="Deleting from the backup disk"
            value={
              file.backup_path ??
              `${candidate.capture_dir ?? candidate.capture_path}/${file.relative_path}`
            }
            meta={formatBytes(file.file_size)}
            tone="danger"
          />
        ))}
        {media.map(
          (file) =>
            file.original_path && (
              <FullPath
                key={`${file.relative_path}-origin`}
                label="Was taken from"
                value={file.original_path}
              />
            )
        )}
        {!media.length && (
          <FullPath
            label="Deleting from the backup disk"
            value={candidate.capture_dir ?? candidate.capture_path}
            tone="danger"
          />
        )}
        {sidecars > 0 && (
          <p className="text-[13px] text-foreground-2">
            and {sidecars} sidecar file{sidecars === 1 ? "" : "s"} in the same folder
          </p>
        )}
      </div>
    </li>
  );
}

type DeleteDialogProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  preview: DeletePreview | null;
  loading: boolean;
  submitting: boolean;
  scope: string;
  testMode: boolean;
  onConfirm: () => void;
};

export function DeleteDialog({ open, onOpenChange, ...body }: DeleteDialogProps) {
  return (
    <AlertDialog open={open} onOpenChange={onOpenChange}>
      <AlertDialogContent className="flex max-h-[90dvh] flex-col gap-0 overflow-hidden bg-card p-0 text-sm data-[size=default]:max-w-[calc(100vw-2rem)] max-sm:top-auto max-sm:bottom-0 max-sm:left-0 max-sm:translate-x-0 max-sm:translate-y-0 max-sm:rounded-b-none max-sm:data-[size=default]:max-w-full data-[size=default]:sm:max-w-2xl">
        <DeleteDialogBody {...body} />
      </AlertDialogContent>
    </AlertDialog>
  );
}

function DeleteDialogBody({
  preview,
  loading,
  submitting,
  scope,
  testMode,
  onConfirm,
}: Omit<DeleteDialogProps, "open" | "onOpenChange">) {
  const nothingToDo = !loading && !preview?.count;
  const shown = (preview?.captures ?? []).slice(0, LISTED);
  const beyondListed = (preview?.count ?? 0) - shown.length;
  const beyondDetailed = shown.length - (preview?.detailed ?? shown.length);

  return (
    <>
      <AlertDialogHeader className="shrink-0 place-items-start gap-1.5 border-b border-border bg-sidebar px-5 pt-5 pb-4 text-left max-sm:px-4 max-sm:pt-4 max-sm:pb-3">
        <AlertDialogTitle className="font-display text-lg font-semibold">
          Delete {scope}?
        </AlertDialogTitle>
        <AlertDialogDescription className="text-[14px] text-pretty text-foreground-2">
          {loading
            ? "Calculating files to remove…"
            : nothingToDo
              ? "Nothing would be removed."
              : testMode
                ? `Test mode: rehearses removing ${preview?.count ?? 0} backup(s) (${formatBytes(preview?.total_size)}). Nothing is deleted.`
                : `Permanently deletes ${preview?.count ?? 0} backup(s) from the backup disk, freeing ${formatBytes(preview?.total_size)}. Library files are untouched. This cannot be undone.`}
        </AlertDialogDescription>
      </AlertDialogHeader>

      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto overscroll-contain px-5 py-4 max-sm:px-4 max-sm:py-3.5">
        {testMode && !nothingToDo && !loading && (
          <div className="flex items-start gap-2.5 rounded-lg border border-amber-500/35 bg-amber-500/10 px-3.5 py-2.5 text-[13px] text-amber-200">
            <IconFlask className="mt-0.5 size-4 flex-none text-amber-400" />
            <span className="text-pretty">
              Test mode: backups stay on disk and the rehearsal is recorded as a run.
            </span>
          </div>
        )}

        {loading ? (
          <div className="space-y-2.5">
            {[0, 1, 2].map((row) => (
              <Skeleton key={row} className="h-20 w-full rounded-lg" />
            ))}
          </div>
        ) : (
          <>
            {(preview?.skipped_pinned ?? 0) > 0 && (
              <div className="flex items-start gap-2.5 rounded-lg border border-brand/35 bg-brand/10 px-3.5 py-2.5 text-[13px] text-brand-foreground">
                <IconPinFilled className="mt-0.5 size-4 flex-none text-brand-hover" />
                <span>
                  {preview!.skipped_pinned} pinned backup(s) will be skipped. Unpin them first to
                  delete.
                </span>
              </div>
            )}

            {shown.length > 0 && (
              <ul className="divide-y divide-border/60 rounded-xl border border-border bg-background/50">
                {shown.map((candidate) => (
                  <CandidateRow key={candidate.capture_id} candidate={candidate} />
                ))}
              </ul>
            )}

            {beyondListed > 0 && (
              <p className="text-[13px] text-foreground-2">
                …and {beyondListed} more backup(s) not listed, included in the total above.
              </p>
            )}
            {beyondDetailed > 0 && (
              <p className="text-[13px] text-foreground-2">
                File paths shown for the first {preview?.detailed} backup(s).
              </p>
            )}
          </>
        )}
      </div>

      <AlertDialogFooter className="mx-0 mb-0 shrink-0 gap-2 rounded-none border-t border-border bg-sidebar/80 px-5 py-3.5 max-sm:flex-row max-sm:items-center max-sm:px-4 max-sm:py-3">
        <AlertDialogCancel
          disabled={submitting}
          className="h-9 text-[13.5px] max-sm:h-11 max-sm:flex-1"
        >
          Cancel
        </AlertDialogCancel>
        <Button
          variant={testMode ? "default" : "destructive"}
          disabled={loading || submitting || nothingToDo}
          onClick={onConfirm}
          className="h-9 text-[13.5px] max-sm:h-11 max-sm:flex-1"
        >
          <IconTrash className="size-4" />
          {submitting
            ? testMode
              ? "Rehearsing…"
              : "Deleting…"
            : testMode
              ? "Rehearse delete"
              : `Delete ${formatBytes(preview?.total_size)}`}
        </Button>
      </AlertDialogFooter>
    </>
  );
}

/** The strip that appears once anything is ticked. */
export function SelectionBar({
  count,
  noun,
  onDelete,
  onClear,
  onRestore,
  onKeepNewest,
  restoreLabel,
  restoring = false,
  docked = true,
}: {
  count: number;
  noun: string;
  onDelete: () => void;
  onClear: () => void;
  onRestore?: () => void;
  /** Opens "keep the newest N, delete older" for what is ticked. */
  onKeepNewest?: () => void;
  restoreLabel?: string;
  restoring?: boolean;
  docked?: boolean;
}) {
  if (count === 0) return null;
  return (
    <div
      className={
        docked
          ? "fixed inset-x-0 bottom-[calc(3.75rem+env(safe-area-inset-bottom))] z-40 flex flex-wrap items-center gap-2.5 border-y border-border bg-elevated/95 px-4 py-3 shadow-lg backdrop-blur-md lg:sticky lg:inset-x-auto lg:bottom-0 lg:z-20 lg:border-y-0 lg:border-t lg:shadow-none"
          : "sticky bottom-0 z-20 flex flex-wrap items-center gap-2.5 border-t border-border bg-elevated/95 px-5 py-3 backdrop-blur-md"
      }
    >
      <span className="text-[14px] font-semibold text-foreground">
        {count} {noun}
        {count === 1 ? "" : "s"} selected
      </span>
      <div className="ml-auto flex flex-wrap items-center gap-2">
        <Button
          variant="ghost"
          size="sm"
          onClick={onClear}
          className="h-9 text-[13.5px] max-sm:h-11"
        >
          Clear
        </Button>
        {onRestore && (
          <Button
            size="sm"
            onClick={onRestore}
            disabled={restoring}
            className="h-9 text-[13.5px] max-sm:h-11"
          >
            <IconRestore className="size-4" />
            {restoreLabel ?? `Restore ${count}`}
          </Button>
        )}
        {onKeepNewest && (
          <Button
            variant="outline"
            size="sm"
            onClick={onKeepNewest}
            title="Of each movie or episode ticked, keep the newest and delete the older ones"
            className="h-9 text-[13.5px] max-sm:h-11"
          >
            <IconStack2 className="size-4" />
            Keep newest…
          </Button>
        )}
        <Button
          variant="destructive"
          size="sm"
          onClick={onDelete}
          className="h-9 text-[13.5px] max-sm:h-11"
        >
          <IconTrash className="size-4" />
          Delete {count}
          <span className="max-sm:hidden">
            {" "}
            {noun}
            {count === 1 ? "" : "s"}
          </span>
        </Button>
      </div>
    </div>
  );
}
