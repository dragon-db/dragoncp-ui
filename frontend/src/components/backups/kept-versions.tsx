import { useMemo, useState } from "react";
import { Link } from "@tanstack/react-router";
import {
  IconArchive,
  IconArrowLeft,
  IconHistory,
  IconInbox,
  IconRestore,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { EYEBROW, POP, POP_FOOT } from "@/components/backups/pop-class";
import { RestorePop } from "@/components/backups/restore-dialog";
import { RunPop } from "@/components/backups/run-pop";
import { UndoBlock } from "@/components/backups/undo-block";
import { LibraryNowBanner, VersionCard } from "@/components/backups/version-card";
import { VersionCompareView } from "@/components/backups/version-compare";
import { useBackupRuns, useBackupSlot, useBackupsForMedia } from "@/hooks/useBackups";
import { errorText } from "@/lib/api-error";
import { formatBytes } from "@/lib/explore-format";
import { backupsLink, lastRestore, type KeptScope } from "@/lib/kept-versions";
import { dateTime, day } from "@/lib/time";
import { cn } from "@/lib/utils";
import type { MediaVersion, MediaVersions } from "@/lib/backup-types";

/**
 * Kept versions inside Explore.
 *
 * Uses the same LibraryNowBanner, VersionCard and VersionCompareView as the
 * Backups page so inspecting bitrate, picture, audio and subtitles works
 * identically in both places.
 */

/** The marker on a row: how many earlier versions of this file are kept. */
export function KeptMarker({
  count,
  what,
  onOpen,
}: {
  count: number;
  what: string;
  onOpen: () => void;
}) {
  if (count <= 0) return null;
  const words = `${count} backup version${count === 1 ? "" : "s"}`;
  return (
    <button
      type="button"
      title={`${words}. Open to compare or restore.`}
      aria-label={`${words} of ${what}. Open to compare or restore.`}
      onClick={(event) => {
        event.stopPropagation();
        onOpen();
      }}
      onKeyDown={(event) => event.stopPropagation()}
      className="relative inline-flex flex-none items-center gap-1 rounded-md border border-brand/40 bg-brand/15 px-2 py-0.5 font-mono text-[12.5px] font-medium whitespace-nowrap text-brand-foreground transition-colors after:absolute after:-inset-2 hover:bg-brand/25 focus-visible:ring-2 focus-visible:ring-ring/60 focus-visible:outline-none"
    >
      <IconHistory className="size-3.5" />
      {count}
    </button>
  );
}

/** One block for Explore's inspector: how much is backed up for the open title, and the way in. */
export function KeptSummary({
  data,
  loading,
  onOpen,
}: {
  data?: MediaVersions;
  loading?: boolean;
  onOpen: () => void;
}) {
  const total = data?.total ?? 0;
  return (
    <section className="flex flex-col gap-2">
      <div className="flex items-center gap-2 text-[13.5px] font-semibold text-foreground-2">
        <IconArchive className="size-4" />
        Backups
        {loading ? (
          <span className="rounded-full bg-elevated px-2 py-0.5 text-[12px] text-foreground-2">
            …
          </span>
        ) : (
          total > 0 && (
            <span className="rounded-full bg-brand/15 px-2 py-0.5 font-mono text-[12px] font-semibold text-brand-foreground tabular-nums">
              {total}
            </span>
          )
        )}
      </div>
      {loading ? (
        <p className="text-[13px] text-foreground-2">Checking backups…</p>
      ) : total === 0 ? (
        <p className="text-[13px] text-pretty text-foreground-2">
          No backups saved for this title yet.
        </p>
      ) : (
        <>
          <p className="text-[13px] text-pretty text-foreground-2">
            {total} backup version{total === 1 ? "" : "s"} · {formatBytes(data?.total_size)}
          </p>
          <Button
            variant="outline"
            size="sm"
            onClick={onOpen}
            className="h-9 w-full text-[13.5px] max-sm:h-11"
          >
            <IconHistory className="mr-1.5 size-4" />
            View backups
          </Button>
        </>
      )}
    </section>
  );
}

/** The pop-up: the library's current file, every kept version, and in-place side-by-side compare. */
export function KeptVersionsPop({
  scope,
  onClose,
}: {
  scope: KeptScope | null;
  onClose: () => void;
}) {
  const [restoreIds, setRestoreIds] = useState<string[] | null>(null);
  const [runId, setRunId] = useState<string | null>(null);
  const [compareId, setCompareId] = useState<string | null>(null);

  return (
    <>
      <Dialog
        open={Boolean(scope)}
        onOpenChange={(open) => {
          if (!open) {
            setCompareId(null);
            onClose();
          }
        }}
      >
        <DialogContent className={cn(POP, compareId ? "sm:max-w-5xl" : "sm:max-w-2xl")}>
          {scope && (
            <KeptBody
              key={`${scope.mediaType}/${scope.folder}/${scope.key ?? ""}`}
              scope={scope}
              compareId={compareId}
              onCompare={setCompareId}
              onRestore={setRestoreIds}
              onOpenRun={setRunId}
            />
          )}
        </DialogContent>
      </Dialog>
      <RestorePop
        captureIds={restoreIds}
        onClose={() => setRestoreIds(null)}
        onOpenRun={(id) => {
          setRestoreIds(null);
          setRunId(id);
        }}
      />
      <RunPop runId={runId} onClose={() => setRunId(null)} onOpenRun={setRunId} />
    </>
  );
}

const WHERE_LABEL: Record<string, string> = {
  movie: "The movie",
  extras: "Artwork and info files",
};

function KeptBody({
  scope,
  compareId,
  onCompare,
  onRestore,
  onOpenRun,
}: {
  scope: KeptScope;
  compareId: string | null;
  onCompare: (captureId: string | null) => void;
  onRestore: (captureIds: string[]) => void;
  onOpenRun: (runId: string) => void;
}) {
  const query = useBackupsForMedia(scope.mediaType, scope.folder);
  const data = query.data;
  const [picked, setPicked] = useState<Set<string>>(new Set());

  const versions = useMemo(
    () =>
      (data?.versions ?? []).filter(
        (version) => scope.key === null || version.wheres.includes(scope.key)
      ),
    [data?.versions, scope.key]
  );
  const slotKey = scope.key ? (data?.episodes[scope.key]?.slot_key ?? null) : null;
  const slot = useBackupSlot(slotKey);
  const current = slot.data?.current ?? null;

  const restores = useBackupRuns(
    { kind: ["restore"], library: data?.library, title: data?.folder, limit: 20 },
    Boolean(data)
  );
  const last = data ? lastRestore(restores.data?.runs, scope.key) : null;

  const live = versions.filter((version) => picked.has(version.capture_id));
  const size = versions.reduce((sum, version) => sum + (version.total_size || 0), 0);
  const several = scope.key === null;

  function toggle(version: MediaVersion) {
    setPicked((currentPicked) => {
      const next = new Set(currentPicked);
      if (next.delete(version.capture_id)) return next;
      for (const other of versions) {
        if (other.wheres.some((where) => version.wheres.includes(where))) {
          next.delete(other.capture_id);
        }
      }
      next.add(version.capture_id);
      return next;
    });
  }

  function tickNewest() {
    const next = new Set<string>();
    const seen = new Set<string>();
    for (const version of versions) {
      if (version.wheres.some((where) => seen.has(where)) || version.status === "files_removed") {
        continue;
      }
      version.wheres.forEach((where) => seen.add(where));
      next.add(version.capture_id);
    }
    setPicked(next);
  }

  const groups: Array<[string, MediaVersion[]]> = [];
  for (const version of versions) {
    const where = version.wheres.join("+");
    const group = groups.find(([key]) => key === where);
    if (group) group[1].push(version);
    else groups.push([where, [version]]);
  }

  const compared = compareId ? (versions.find((v) => v.capture_id === compareId) ?? null) : null;
  // Offer a version switcher for sibling versions of the same episode/movie.
  const compareSiblings = useMemo(() => {
    if (!compared) return [];
    const whereKey = compared.wheres.join("+");
    return versions
      .filter(
        (v) =>
          v.wheres.join("+") === whereKey &&
          v.status !== "files_removed" &&
          (v.files ?? []).some((f) => f.is_media)
      )
      .map((v, idx) => {
        const primary = (v.files ?? []).find((f) => f.is_media) ?? v.files?.[0];
        const raw = primary?.relative_path ?? "";
        const fileName = raw ? raw.split("/").pop() || raw : null;
        return {
          capture_id: v.capture_id,
          label:
            idx === 0
              ? `Most recent (${day(v.captured_at) || "—"})`
              : dateTime(v.captured_at) || "Older",
          size: v.total_size,
          fileName,
        };
      });
  }, [compared, versions]);

  return (
    <>
      <DialogHeader className="shrink-0 gap-1 border-b border-border bg-sidebar px-4 pt-3 pr-11 pb-2.5 sm:px-5 sm:pt-4 sm:pr-12 sm:pb-3">
        {compareId && (
          <div className="flex items-center gap-2">
            <Button
              variant="ghost"
              size="sm"
              className="-ml-2 h-7 px-2 text-[12.5px] text-foreground-2 hover:text-foreground sm:h-8 sm:text-[13px]"
              onClick={() => onCompare(null)}
            >
              <IconArrowLeft className="size-3.5 sm:size-4" />
              All backups ({versions.length})
            </Button>
          </div>
        )}
        <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-0.5">
          <DialogTitle className="font-display text-[16.5px] leading-snug font-semibold break-words sm:text-lg">
            {compareId
              ? compared && several
                ? compared.display
                : scope.label
              : `Backups · ${scope.label}`}
          </DialogTitle>
          {!compareId && (
            <span className="font-mono text-[12.5px] text-foreground-2 tabular-nums">
              {query.isLoading
                ? "Checking…"
                : versions.length
                  ? `${versions.length} backup${versions.length === 1 ? "" : "s"} · ${formatBytes(size)}`
                  : "None"}
            </span>
          )}
        </div>
        <DialogDescription className="sr-only">
          {compareId
            ? "Side-by-side comparison of the library copy and the backup version."
            : "Backups stored for this item. Restoring swaps it with the library file."}
        </DialogDescription>
      </DialogHeader>

      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
        {compareId ? (
          <VersionCompareView
            captureId={compareId}
            keptMeta={
              compared
                ? `Kept ${dateTime(compared.captured_at) || "—"} · ${compared.reason_label}`
                : null
            }
            versions={compareSiblings}
            onSelectVersion={(id) => onCompare(id)}
          />
        ) : (
          <>
            {last?.undo?.available && (
              <div className="border-b border-border px-5 py-3.5">
                <UndoBlock
                  runId={last.run_id}
                  state={last.undo}
                  onOpenRun={onOpenRun}
                  quietWhenGone
                />
              </div>
            )}

            {scope.key && scope.key !== "extras" && (
              <LibraryNowBanner current={current} loading={Boolean(slotKey) && slot.isLoading} />
            )}

            {query.isLoading ? (
              <div className="space-y-3 p-5">
                {[0, 1].map((row) => (
                  <Skeleton key={row} className="h-28 w-full rounded-xl" />
                ))}
              </div>
            ) : query.isError ? (
              <p className="px-5 py-6 text-[14px] text-rose-300">
                {errorText(query.error, "Could not read the kept versions.")}
              </p>
            ) : versions.length === 0 ? (
              <div className="flex flex-col items-center gap-2 px-5 py-12 text-center">
                <IconInbox className="size-8 text-muted-foreground/70" />
                <p className="text-[15px] font-semibold text-foreground">
                  No version is kept here any more
                </p>
                <p className="max-w-sm text-[13.5px] text-pretty text-foreground-2">
                  It was restored or deleted. The Backups page lists every run.
                </p>
              </div>
            ) : (
              groups.map(([where, list]) => (
                <section key={where}>
                  {scope.key === null && (
                    <div className="flex items-center gap-2 border-b border-border bg-sidebar/50 px-5 py-2.5">
                      <span className={EYEBROW}>
                        {WHERE_LABEL[where] ?? list[0].wheres.join(" and ")}
                      </span>
                      <span className="rounded bg-elevated px-1.5 py-0.5 font-mono text-[12px] text-foreground-2 tabular-nums">
                        {list.length}
                      </span>
                    </div>
                  )}
                  <ul>
                    {list.map((version, index) => (
                      <VersionCard
                        key={version.capture_id}
                        capture={version}
                        newest={index === 0}
                        current={scope.key ? current : null}
                        selected={picked.has(version.capture_id)}
                        onToggle={several ? () => toggle(version) : undefined}
                        checkboxLabel={`Tick the version kept ${dateTime(version.captured_at) || "—"} to restore it with others`}
                        onCompare={
                          version.where !== "extras"
                            ? () => onCompare(version.capture_id)
                            : undefined
                        }
                        onRestore={() => onRestore([version.capture_id])}
                        onOpenRun={onOpenRun}
                      />
                    ))}
                  </ul>
                </section>
              ))
            )}
          </>
        )}
      </div>

      <DialogFooter className={cn(POP_FOOT, "sm:items-center")}>
        {compareId && compared ? (
          <>
            <Button
              variant="outline"
              size="sm"
              className="hidden h-9 text-[13.5px] sm:mr-auto sm:inline-flex"
              onClick={() => onCompare(null)}
            >
              <IconArrowLeft className="size-4" />
              Back to backups
            </Button>
            <Button
              size="sm"
              className="h-9 text-[13.5px] max-sm:h-11 max-sm:flex-1"
              disabled={compared.status === "files_removed"}
              onClick={() => onRestore([compared.capture_id])}
            >
              <IconRestore className="size-4" />
              Restore this version
            </Button>
          </>
        ) : (
          <>
            <Link
              to="/backups"
              search={backupsLink(scope, data?.library)}
              className="mr-auto text-[13.5px] font-medium text-foreground-2 underline underline-offset-3 hover:text-foreground max-sm:py-2"
            >
              Pin or delete on the Backups page
            </Link>
            {several && groups.length > 1 && live.length === 0 && (
              <Button
                variant="outline"
                size="sm"
                onClick={tickNewest}
                className="h-9 text-[13.5px] max-sm:h-11"
              >
                Tick the newest of each
              </Button>
            )}
            {several && live.length > 0 && (
              <>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => setPicked(new Set())}
                  className="h-9 text-[13.5px] max-sm:h-11"
                >
                  Clear
                </Button>
                <Button
                  size="sm"
                  onClick={() => onRestore(live.map((version) => version.capture_id))}
                  className="h-9 text-[13.5px] max-sm:h-11"
                >
                  <IconRestore className="size-4" />
                  {live.length > 1 ? `Restore ${live.length} as one` : "Restore the ticked one"}
                </Button>
              </>
            )}
          </>
        )}
      </DialogFooter>
    </>
  );
}
