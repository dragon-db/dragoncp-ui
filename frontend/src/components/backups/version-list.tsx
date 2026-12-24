import { useState } from "react";
import {
  IconArchive,
  IconChevronDown,
  IconChevronRight,
  IconInbox,
  IconPin,
  IconPinFilled,
  IconRestore,
  IconTrash,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";
import { formatBytes } from "@/lib/explore-format";
import { reasonLabel, type Capture, type CurrentOccupant } from "@/lib/backup-types";
import { SectionEmpty } from "@/components/layout/section-card";
import { FullPath } from "@/components/layout/full-path";
import { BackupKindBadge, BackupStateBadge } from "@/components/backups/run-bits";
import { useBackupCapture } from "@/hooks/useBackups";
import { dateTime, stamp } from "@/lib/time";

/**
 * One item's version history.
 *
 * Read top to bottom it answers three questions in order: what is in the
 * library right now, what could go back in its place, and why each of those
 * exists. The library's copy is stated first and set apart, because it is the
 * file every restore below would swap out — listing it among the versions made
 * the one file you cannot restore look like one you could.
 *
 * Versions are a sequence in time, so they are labelled by recency rather than
 * numbered: "Most recent" and then dates. `v1` for the newest read backwards to
 * everyone who saw it.
 */

/** The quality tag media servers put in the filename, when there is one. */
function qualityTag(name: string): string | null {
  const match = name.match(/\[([^\]]*(?:1080|2160|720|480|Bluray|WEBDL|WEBRip|HDTV)[^\]]*)\]/i);
  return match ? match[1] : null;
}

function QualityChip({ name }: { name: string }) {
  const tag = qualityTag(name);
  if (!tag) return null;
  return (
    <span className="flex-none rounded bg-black/30 px-1.5 py-px font-mono text-[9.5px] text-muted-foreground">
      {tag}
    </span>
  );
}

/**
 * The folder a path sits in, or "" when it has none.
 *
 * Used to decide whether a path is worth spelling out. The panel states the
 * library folder once at its head, so repeating it under every file below adds
 * a line of identical characters and buries the filename — the one part that
 * actually differs between two versions of the same episode.
 */
function directoryOf(path: string | null | undefined): string {
  if (!path) return "";
  const cut = path.lastIndexOf("/");
  return cut < 0 ? "" : path.slice(0, cut);
}

/**
 * What the library holds right now.
 *
 * Given its own block at the head of the panel rather than a row in the list:
 * it is the subject of the whole screen, and it is what a restore below swaps
 * out and keeps as a new version.
 *
 * Shows the filename, not the full path: the panel header directly above it
 * already states the folder, and printing the same directory twice in adjacent
 * blocks reads as two different locations at a glance.
 */
export function CurrentRow({ current }: { current: CurrentOccupant | null }) {
  if (!current) {
    return (
      <div className="border-b border-border px-4 py-3.5">
        <div className="mb-1.5 font-mono text-[9.5px] tracking-[0.14em] text-muted-foreground uppercase">
          In the library now
        </div>
        <div className="flex items-start gap-2 text-[12.5px] text-muted-foreground">
          <IconInbox className="mt-px size-4 flex-none" />
          <p className="text-pretty">
            Nothing. Restoring a version here puts the file back, and swaps nothing out.
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="border-b border-border bg-emerald-500/[0.05] px-4 py-3.5">
      <div className="mb-1.5 flex flex-wrap items-center gap-2">
        <span className="font-mono text-[9.5px] tracking-[0.14em] text-emerald-400 uppercase">
          In the library now
        </span>
        <span className="font-mono text-[10.5px] text-muted-foreground tabular-nums">
          {formatBytes(current.size)}
        </span>
        <QualityChip name={current.name} />
      </div>
      <code className="font-mono text-[12px] leading-[1.5] font-semibold break-all whitespace-pre-wrap text-emerald-200">
        {current.name}
      </code>
    </div>
  );
}

function VersionFile({
  name,
  fullPath,
  libraryDir,
  size,
  media,
}: {
  name: string;
  fullPath: string | null;
  /** The folder the panel header already states, so it is not repeated here. */
  libraryDir: string;
  size: number;
  media: boolean;
}) {
  // Only worth printing when it is news. A version taken from the same folder
  // the header names adds nothing; one taken from somewhere else — a title that
  // has since been reorganised — is exactly what an operator needs to see.
  const elsewhere = Boolean(fullPath) && directoryOf(fullPath) !== libraryDir;

  return (
    <div className="min-w-0 rounded-md bg-black/20 px-2.5 py-2">
      <div className="mb-1 flex flex-wrap items-center gap-x-2 gap-y-1">
        <span
          className={cn(
            "min-w-0 font-mono text-[12px] leading-snug font-semibold break-all",
            media ? "text-foreground" : "text-muted-foreground"
          )}
        >
          {name}
        </span>
        <span className="flex-none font-mono text-[10.5px] text-muted-foreground tabular-nums">
          {formatBytes(size)}
        </span>
        {media && <QualityChip name={name} />}
      </div>
      {elsewhere && <FullPath value={fullPath} label="Taken from" />}
    </div>
  );
}

export function VersionRow({
  capture,
  index,
  busy,
  selected,
  libraryDir = "",
  onToggle,
  onRestore,
  onPin,
  onDelete,
  onOpenRun,
}: {
  capture: Capture;
  index: number;
  busy: boolean;
  selected: boolean;
  /** The folder stated in the panel header, so files below need not repeat it. */
  libraryDir?: string;
  onToggle: (capture: Capture) => void;
  onRestore: (capture: Capture) => void;
  onPin: (capture: Capture) => void;
  onDelete: (capture: Capture) => void;
  onOpenRun?: (runId: string) => void;
}) {
  const files = capture.files ?? [];
  const media = files.filter((file) => file.is_media);
  const sidecars = files.filter((file) => !file.is_media);
  const reason = reasonLabel(capture);
  const newest = index === 0;
  const swappedOut = capture.reason === "restore_swap";

  return (
    <li
      className={cn(
        "border-b border-border/60 px-4 py-3.5 last:border-b-0",
        selected && "bg-brand/[0.06]"
      )}
    >
      <div className="flex items-start gap-2.5">
        {/*
          Base UI's checkbox forwards its click to a hidden input rendered as a
          SIBLING of the box, so nesting it inside another interactive element
          toggles the row straight back. It stays outside the buttons below.
        */}
        <Checkbox
          checked={selected}
          onCheckedChange={() => onToggle(capture)}
          aria-label={`Select the version kept ${dateTime(capture.captured_at) || "—"} for deletion`}
          className="mt-0.5 flex-none"
        />

        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            {newest ? (
              <span className="rounded bg-brand/15 px-1.5 py-px font-mono text-[9.5px] font-bold tracking-[0.05em] text-brand-foreground uppercase">
                Most recent
              </span>
            ) : (
              <span className="rounded bg-black/30 px-1.5 py-px font-mono text-[9.5px] font-bold tracking-[0.05em] text-muted-foreground uppercase">
                Older
              </span>
            )}
            <span className="text-[12.5px] font-medium">
              {dateTime(capture.captured_at) || "—"}
            </span>
            <span className="font-mono text-[10.5px] text-muted-foreground tabular-nums">
              {formatBytes(capture.total_size)}
            </span>
            {capture.pinned === 1 && (
              <span className="inline-flex items-center gap-1 rounded-full border border-brand/40 bg-brand/15 px-2 py-px text-[9.5px] font-bold tracking-[0.05em] text-brand-foreground uppercase">
                <IconPinFilled className="size-2.5" />
                Pinned
              </span>
            )}
          </div>
          <p className="mt-0.5 text-[11.5px] text-muted-foreground">
            {reason}
            {capture.origin_label && capture.origin_label !== reason
              ? ` · ${capture.origin_label}`
              : ""}
          </p>
          {/*
            The way back from a restore is its Undo, on the restore's run. This
            version is what that restore swapped out, so the row says so and
            leads there instead of leaving the operator to guess.
          */}
          {swappedOut && (
            <p className="mt-0.5 text-[11.5px] text-pretty text-amber-300/90">
              This is the file a restore swapped out.{" "}
              {capture.run_id && onOpenRun ? (
                <button
                  type="button"
                  className="underline underline-offset-2 hover:text-amber-200"
                  onClick={() => onOpenRun(capture.run_id!)}
                >
                  Open that restore to undo it
                </button>
              ) : (
                "Undo that restore from its run, or restore this version."
              )}
            </p>
          )}
        </div>
      </div>

      <div className="mt-2.5 space-y-1.5 pl-7">
        {media.map((file) => (
          <VersionFile
            key={file.relative_path}
            name={file.relative_path}
            fullPath={file.original_path}
            libraryDir={libraryDir}
            size={file.file_size}
            media
          />
        ))}
        {sidecars.map((file) => (
          <VersionFile
            key={file.relative_path}
            name={file.relative_path}
            fullPath={file.original_path}
            libraryDir={libraryDir}
            size={file.file_size}
            media={false}
          />
        ))}
      </div>

      <VersionRuns captureId={capture.capture_id} onOpenRun={onOpenRun} />

      {/*
        Labelled, not icon-only. These three do very different things — one
        swaps a file in the library, one is permanent, one only sets a flag —
        and three unlabelled glyphs in a row asked the operator to remember
        which was which.
      */}
      <div className="mt-3 flex flex-wrap items-center gap-2 pl-7">
        <Button size="sm" className="h-8" disabled={busy} onClick={() => onRestore(capture)}>
          <IconRestore className="size-4" />
          Restore this version
        </Button>
        <Button
          size="sm"
          variant="outline"
          className="h-8"
          disabled={busy}
          onClick={() => onPin(capture)}
        >
          {capture.pinned ? <IconPinFilled className="size-4" /> : <IconPin className="size-4" />}
          {capture.pinned ? "Unpin" : "Pin"}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          className="ml-auto h-8 text-rose-300 hover:bg-rose-500/10 hover:text-rose-200"
          disabled={busy}
          onClick={() => onDelete(capture)}
        >
          <IconTrash className="size-4" />
          Delete
        </Button>
      </div>
    </li>
  );
}

/**
 * The runs that touched one version: the one that kept it, and any restore or
 * undo since. Asked for only when opened, so a long list of versions does not
 * fetch a history nobody reads.
 */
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
    <div className="mt-2 pl-7">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
        className="flex items-center gap-1 text-[11.5px] text-muted-foreground hover:text-foreground max-sm:min-h-9"
      >
        <Chevron className="size-3.5" />
        What happened to this version
      </button>
      {open && (
        <div className="mt-1.5">
          {detail.isLoading ? (
            <Skeleton className="h-10 w-full" />
          ) : detail.isError ? (
            <p className="text-[11.5px] text-rose-300">Could not load its runs.</p>
          ) : runs.length === 0 ? (
            <p className="text-[11.5px] text-pretty text-muted-foreground">
              No run is on record. It was kept before runs were recorded.
            </p>
          ) : (
            <ul className="divide-y divide-border/50 rounded-lg border border-border/70">
              {runs.map((run) => (
                <li key={run.run_id}>
                  <button
                    type="button"
                    disabled={!onOpenRun}
                    onClick={() => onOpenRun?.(run.run_id)}
                    className="flex w-full flex-col gap-1 px-2.5 py-2 text-left enabled:hover:bg-muted/40"
                  >
                    <span className="flex flex-wrap items-center gap-1.5">
                      <BackupKindBadge kind={run.kind} label={run.kind_label} />
                      <BackupStateBadge state={run.state} label={run.state_label} />
                      <span className="ml-auto font-mono text-[10.5px] text-muted-foreground tabular-nums">
                        {stamp(run.created_at)}
                      </span>
                    </span>
                    {(run.message || run.label) && (
                      <span className="line-clamp-2 text-[11.5px] text-pretty text-muted-foreground">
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

export function VersionList({
  captures,
  current,
  loading,
  busyId,
  selected,
  onToggle,
  onRestore,
  onPin,
  onDelete,
  onOpenRun,
}: {
  captures: Capture[];
  current: CurrentOccupant | null;
  loading: boolean;
  busyId: string | null;
  selected: Set<string>;
  onToggle: (capture: Capture) => void;
  onRestore: (capture: Capture) => void;
  onPin: (capture: Capture) => void;
  onDelete: (capture: Capture) => void;
  onOpenRun?: (runId: string) => void;
}) {
  // Stated once at the head of the panel; every file below shows its name only,
  // unless it sits somewhere else, which is the case worth reading.
  const libraryDir = current?.directory || directoryOf(current?.path);

  if (loading) {
    return (
      <div className="space-y-2 p-4">
        {[0, 1, 2].map((row) => (
          <Skeleton key={row} className="h-24 w-full" />
        ))}
      </div>
    );
  }

  return (
    <div>
      <CurrentRow current={current} />

      {!captures.length ? (
        <SectionEmpty
          icon={IconArchive}
          title="No earlier versions kept"
          hint="A version appears here the first time a sync replaces this file."
        />
      ) : (
        <>
          <div className="flex items-center gap-2 border-b border-border/70 bg-muted/15 px-4 py-2">
            <span className="font-mono text-[9.5px] tracking-[0.14em] text-muted-foreground uppercase">
              Earlier versions
            </span>
            <span className="font-mono text-[10.5px] text-muted-foreground tabular-nums">
              {captures.length}
            </span>
            <span className="ml-auto text-[11px] text-muted-foreground">newest first</span>
          </div>
          <ul>
            {captures.map((capture, index) => (
              <VersionRow
                key={capture.capture_id}
                capture={capture}
                index={index}
                busy={busyId === capture.capture_id}
                selected={selected.has(capture.capture_id)}
                libraryDir={libraryDir}
                onToggle={onToggle}
                onRestore={onRestore}
                onPin={onPin}
                onDelete={onDelete}
                onOpenRun={onOpenRun}
              />
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
