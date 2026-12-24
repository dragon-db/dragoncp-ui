import { useState } from "react";
import { Link } from "@tanstack/react-router";
import {
  IconArchive,
  IconArrowsDiff,
  IconHistory,
  IconInbox,
  IconPinFilled,
  IconRestore,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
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
import {
  useBackupRuns,
  useBackupSlot,
  useBackupsForMedia,
  useCompareVersion,
} from "@/hooks/useBackups";
import { errorText } from "@/lib/api-error";
import { formatBytes } from "@/lib/explore-format";
import { lastRestore, type KeptScope } from "@/lib/kept-versions";
import {
  channelsLabel,
  formatDuration,
  languageLabel,
  mainVideo,
  resolutionLabel,
} from "@/lib/media-details";
import { parseFilename } from "@/lib/media-filename";
import { dateTime } from "@/lib/time";
import { cn } from "@/lib/utils";
import type { CurrentOccupant, MediaVersion, MediaVersions } from "@/lib/backup-types";
import type { MediaInfo } from "@/lib/media-tools-types";

/**
 * Kept versions, where the file is.
 *
 * Explore lists what the library holds. This adds the other half: a small
 * marker on a file that has earlier versions in Backups, and a pop-up that
 * puts those versions next to the file that is there now, so the choice to
 * restore one is made looking at both.
 */

/** The marker on a row: how many earlier versions of this file are kept. */
export function KeptMarker({
  count,
  what,
  onOpen,
}: {
  count: number;
  /** The file or title, for the label a screen reader hears. */
  what: string;
  onOpen: () => void;
}) {
  if (count <= 0) return null;
  const words = `${count} kept version${count === 1 ? "" : "s"}`;
  return (
    <button
      type="button"
      title={`${words}. Open to compare or restore.`}
      aria-label={`${words} of ${what}. Open to compare or restore.`}
      // The row underneath ticks itself on a click; the marker only opens.
      onClick={(event) => {
        event.stopPropagation();
        onOpen();
      }}
      onKeyDown={(event) => event.stopPropagation()}
      className="relative inline-flex flex-none items-center gap-1 rounded border border-brand/40 bg-brand/12 px-1.5 py-px font-mono text-[0.8125rem] whitespace-nowrap text-brand-foreground transition-colors after:absolute after:-inset-2 hover:bg-brand/25 focus-visible:ring-2 focus-visible:ring-ring/60 focus-visible:outline-none"
    >
      <IconHistory className="size-3" />
      {count}
    </button>
  );
}

/** One line for a side panel: how much is kept for the open title, and the way in. */
export function KeptSummary({
  data,
  loading,
  onOpen,
}: {
  data?: MediaVersions;
  /** Still being fetched, which is not the same as "there are none". */
  loading?: boolean;
  onOpen: () => void;
}) {
  const total = data?.total ?? 0;
  return (
    <section className="flex flex-col gap-2">
      <div className="flex items-center gap-2 text-[0.8125rem] font-medium text-foreground-2">
        <IconArchive className="size-3.5" />
        Kept versions
        {loading ? (
          <span className="rounded-full bg-elevated px-1.5 text-[0.8125rem] text-foreground-3">
            …
          </span>
        ) : (
          total > 0 && (
            <span className="rounded-full bg-brand/15 px-1.5 text-[0.8125rem] text-brand-foreground">
              {total}
            </span>
          )
        )}
      </div>
      {loading ? (
        <p className="text-[0.8125rem] text-muted-foreground">Checking what was kept here…</p>
      ) : total === 0 ? (
        <p className="text-[0.8125rem] text-pretty text-muted-foreground">
          Nothing here was replaced, edited or deleted, so there is nothing to put back.
        </p>
      ) : (
        <>
          <p className="text-[0.8125rem] text-pretty text-muted-foreground">
            {total} earlier version{total === 1 ? "" : "s"} of files in this title,{" "}
            {formatBytes(data?.total_size)} in Backups.
          </p>
          <Button variant="outline" size="sm" onClick={onOpen} className="w-full max-sm:h-11">
            <IconHistory className="mr-1.5 size-3.5" />
            Compare or restore
          </Button>
        </>
      )}
    </section>
  );
}

/** The pop-up: the file that is there now, and every version kept for it. */
export function KeptVersionsPop({
  scope,
  onClose,
}: {
  scope: KeptScope | null;
  onClose: () => void;
}) {
  const [restoreIds, setRestoreIds] = useState<string[] | null>(null);
  const [runId, setRunId] = useState<string | null>(null);

  return (
    <>
      <Dialog open={Boolean(scope)} onOpenChange={(open) => !open && onClose()}>
        <DialogContent className={cn(POP, "sm:max-w-2xl")}>
          {scope && (
            <KeptBody
              key={`${scope.mediaType}/${scope.folder}/${scope.key ?? ""}`}
              scope={scope}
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
  onRestore,
  onOpenRun,
}: {
  scope: KeptScope;
  onRestore: (captureIds: string[]) => void;
  onOpenRun: (runId: string) => void;
}) {
  const query = useBackupsForMedia(scope.mediaType, scope.folder);
  const data = query.data;
  const [picked, setPicked] = useState<Set<string>>(new Set());

  const versions = (data?.versions ?? []).filter(
    (version) => scope.key === null || version.wheres.includes(scope.key)
  );
  const slotKey = scope.key ? (data?.episodes[scope.key]?.slot_key ?? null) : null;
  const slot = useBackupSlot(slotKey);
  const current = slot.data?.current ?? null;

  // "The last restore" of this file: found in the engine's runs of the title.
  const restores = useBackupRuns(
    { kind: ["restore"], library: data?.library, title: data?.folder, limit: 20 },
    Boolean(data)
  );
  const last = data ? lastRestore(restores.data?.runs, scope.key) : null;

  // Ticks for versions that are gone (restored, deleted) do not count.
  const live = versions.filter((version) => picked.has(version.capture_id));
  const size = versions.reduce((sum, version) => sum + (version.total_size || 0), 0);

  // Ticks exist only when the whole title is showing: several episodes can go
  // back as one run, but only one version of each fits in the library. So a
  // tick takes the place of any other tick on the same episode.
  const several = scope.key === null;

  function toggle(version: MediaVersion) {
    setPicked((current) => {
      const next = new Set(current);
      if (next.delete(version.capture_id)) return next;
      for (const other of versions) {
        if (other.wheres.some((where) => version.wheres.includes(where)))
          next.delete(other.capture_id);
      }
      next.add(version.capture_id);
      return next;
    });
  }

  /** The newest version of every episode: "put the whole title back as it was". */
  function tickNewest() {
    const next = new Set<string>();
    const seen = new Set<string>();
    for (const version of versions) {
      if (version.wheres.some((where) => seen.has(where)) || version.status === "files_removed")
        continue;
      version.wheres.forEach((where) => seen.add(where));
      next.add(version.capture_id);
    }
    setPicked(next);
  }

  // One heading per episode when the whole title is showing.
  const groups: Array<[string, MediaVersion[]]> = [];
  for (const version of versions) {
    const where = version.wheres.join("+");
    const group = groups.find(([key]) => key === where);
    if (group) group[1].push(version);
    else groups.push([where, [version]]);
  }

  return (
    <>
      <DialogHeader className="gap-1.5 px-5 pt-5 pr-12 pb-3">
        <DialogTitle className="text-base break-words">Kept versions · {scope.label}</DialogTitle>
        <DialogDescription className="text-[12.5px] text-pretty">
          {query.isLoading
            ? "Checking what was kept…"
            : versions.length
              ? `${versions.length} earlier version${versions.length === 1 ? "" : "s"}, ${formatBytes(size)} in Backups. Restoring one swaps it with the file in the library, and that file is kept.`
              : "Nothing is kept here."}
        </DialogDescription>
      </DialogHeader>

      <div className="min-h-0 flex-1 overflow-y-auto border-t border-border/70">
        {last?.undo?.available && (
          <div className="border-b border-border/70 px-5 py-3">
            <UndoBlock runId={last.run_id} state={last.undo} onOpenRun={onOpenRun} quietWhenGone />
          </div>
        )}

        {scope.key && scope.key !== "extras" && (
          <NowBlock current={current} loading={Boolean(slotKey) && slot.isLoading} />
        )}

        {query.isLoading ? (
          <div className="space-y-2 p-4">
            {[0, 1].map((row) => (
              <Skeleton key={row} className="h-24 w-full" />
            ))}
          </div>
        ) : query.isError ? (
          <p className="px-5 py-6 text-[12.5px] text-rose-300">
            {errorText(query.error, "Could not read the kept versions.")}
          </p>
        ) : versions.length === 0 ? (
          <div className="flex flex-col items-center gap-2 px-5 py-10 text-center">
            <IconInbox className="size-7 text-muted-foreground/70" />
            <p className="text-sm font-medium">No version is kept here any more</p>
            <p className="max-w-sm text-xs text-pretty text-muted-foreground">
              It was restored or deleted. The Backups page lists every run.
            </p>
          </div>
        ) : (
          groups.map(([where, list]) => (
            <section key={where}>
              {scope.key === null && (
                <div className="flex items-center gap-2 border-b border-border/70 bg-muted/15 px-5 py-2">
                  <span className={EYEBROW}>
                    {WHERE_LABEL[where] ?? list[0].wheres.join(" and ")}
                  </span>
                  <span className="font-mono text-[10.5px] text-muted-foreground tabular-nums">
                    {list.length}
                  </span>
                </div>
              )}
              <ul>
                {list.map((version, index) => (
                  <KeptRow
                    key={version.capture_id}
                    version={version}
                    newest={index === 0}
                    current={scope.key ? current : null}
                    comparable={Boolean(scope.key) && scope.key !== "extras"}
                    isMovie={scope.mediaType === "movies"}
                    picked={picked.has(version.capture_id)}
                    onToggle={several ? () => toggle(version) : undefined}
                    onRestore={() => onRestore([version.capture_id])}
                  />
                ))}
              </ul>
            </section>
          ))
        )}
      </div>

      <DialogFooter className={cn(POP_FOOT, "sm:items-center")}>
        <Link
          to="/backups"
          className="mr-auto text-[12px] text-muted-foreground underline underline-offset-2 hover:text-foreground max-sm:py-2"
        >
          Pin or delete on the Backups page
        </Link>
        {several && groups.length > 1 && live.length === 0 && (
          <Button variant="outline" onClick={tickNewest} className="max-sm:h-11">
            Tick the newest of each
          </Button>
        )}
        {several && live.length > 0 && (
          <>
            <Button variant="ghost" onClick={() => setPicked(new Set())} className="max-sm:h-11">
              Clear
            </Button>
            <Button
              onClick={() => onRestore(live.map((version) => version.capture_id))}
              className="max-sm:h-11"
            >
              <IconRestore className="size-4" />
              {live.length > 1 ? `Restore ${live.length} as one` : "Restore the ticked one"}
            </Button>
          </>
        )}
      </DialogFooter>
    </>
  );
}

/** What the library holds for this file right now. */
function NowBlock({ current, loading }: { current: CurrentOccupant | null; loading: boolean }) {
  if (loading) {
    return (
      <div className="border-b border-border px-5 py-3.5">
        <Skeleton className="h-10 w-full" />
      </div>
    );
  }
  if (!current) {
    return (
      <div className="border-b border-border px-5 py-3.5">
        <div className={cn(EYEBROW, "mb-1.5")}>In the library now</div>
        <p className="flex items-start gap-2 text-[12.5px] text-pretty text-muted-foreground">
          <IconInbox className="mt-px size-4 flex-none" />
          Nothing. Restoring a version puts the file back, and swaps nothing out.
        </p>
      </div>
    );
  }
  return (
    <div className="border-b border-border bg-emerald-500/[0.05] px-5 py-3.5">
      <div className="mb-1.5 flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="font-mono text-[9.5px] tracking-[0.14em] text-emerald-400 uppercase">
          In the library now
        </span>
        <span className="font-mono text-[10.5px] text-muted-foreground tabular-nums">
          {formatBytes(current.size)}
        </span>
        {current.mtime != null && (
          <span className="font-mono text-[10.5px] text-muted-foreground">
            {dateTime(current.mtime)}
          </span>
        )}
      </div>
      <code className="font-mono text-[12px] leading-[1.5] font-semibold break-all whitespace-pre-wrap text-emerald-200">
        {current.name}
      </code>
    </div>
  );
}

function baseName(path: string): string {
  const parts = path.split("/");
  return parts[parts.length - 1] || path;
}

/** "1.2 GB bigger than the file there now", or the same said the other way. */
function sizeGap(size: number, current: number): string {
  const gap = size - current;
  if (gap === 0) return "Same size as the file there now";
  return `${formatBytes(Math.abs(gap))} ${gap > 0 ? "bigger" : "smaller"} than the file there now`;
}

function KeptRow({
  version,
  newest,
  current,
  comparable,
  isMovie,
  picked,
  onToggle,
  onRestore,
}: {
  version: MediaVersion;
  newest: boolean;
  current: CurrentOccupant | null;
  /** One file's versions are showing, so there is a file to compare with. */
  comparable: boolean;
  isMovie: boolean;
  picked: boolean;
  /** Absent when one file's versions are showing: only one of them can go back. */
  onToggle?: () => void;
  onRestore: () => void;
}) {
  const [comparing, setComparing] = useState(false);
  const files = version.files ?? [];
  const main = files.find((file) => file.is_media) ?? files[0];
  const others = files.length - (main ? 1 : 0);
  const gone = version.status === "files_removed";

  return (
    <li
      className={cn(
        "border-b border-border/60 px-5 py-3.5 last:border-b-0",
        picked && "bg-brand/[0.06]"
      )}
    >
      <div className="flex items-start gap-2.5">
        {onToggle && (
          <Checkbox
            checked={picked}
            disabled={gone}
            onCheckedChange={onToggle}
            aria-label={`Tick the version kept ${dateTime(version.captured_at) || "—"} to restore it with others`}
            className="mt-0.5 flex-none"
          />
        )}
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span
              className={cn(
                "rounded px-1.5 py-px font-mono text-[9.5px] font-bold tracking-[0.05em] uppercase",
                newest ? "bg-brand/15 text-brand-foreground" : "bg-black/30 text-muted-foreground"
              )}
            >
              {newest ? "Most recent" : "Older"}
            </span>
            <span className="text-[12.5px] font-medium">
              Kept {dateTime(version.captured_at) || "—"}
            </span>
            <span className="font-mono text-[10.5px] text-muted-foreground tabular-nums">
              {formatBytes(version.total_size)}
            </span>
            {version.pinned === 1 && (
              <span className="inline-flex items-center gap-1 rounded-full border border-brand/40 bg-brand/15 px-2 py-px text-[9.5px] font-bold tracking-[0.05em] text-brand-foreground uppercase">
                <IconPinFilled className="size-2.5" />
                Pinned
              </span>
            )}
          </div>
          <p className="mt-0.5 text-[11.5px] text-muted-foreground">{version.reason_label}</p>
          {main && (
            <p className="mt-1.5 font-mono text-[12px] leading-snug font-semibold break-all">
              {baseName(main.relative_path)}
            </p>
          )}
          {others > 0 && (
            <p className="mt-0.5 text-[11.5px] text-muted-foreground">
              and {others} more file{others === 1 ? "" : "s"} kept with it
            </p>
          )}
          {comparable && current && main && (
            <p className="mt-1 text-[11.5px] text-muted-foreground">
              {sizeGap(main.file_size, current.size)}
            </p>
          )}
          {gone && (
            <p className="mt-1 text-[11.5px] text-rose-300">
              Its files are no longer in Backups. Only the record is left.
            </p>
          )}

          {comparing && main && (
            <CompareTable
              captureId={version.capture_id}
              isMovie={isMovie}
              now={current}
              kept={{
                name: baseName(main.relative_path),
                size: main.file_size,
                mtime: main.modified_time,
              }}
            />
          )}

          <div className="mt-2.5 flex flex-wrap items-center gap-2">
            <Button size="sm" className="h-8 max-sm:h-11" disabled={gone} onClick={onRestore}>
              <IconRestore className="size-4" />
              Restore
            </Button>
            {comparable && main && (
              <Button
                size="sm"
                variant="outline"
                className="h-8 max-sm:h-11"
                aria-expanded={comparing}
                onClick={() => setComparing((value) => !value)}
              >
                <IconArrowsDiff className="size-4" />
                {comparing ? "Hide the comparison" : "Compare"}
              </Button>
            )}
          </div>
        </div>
      </div>
    </li>
  );
}

interface Side {
  name: string;
  size: number;
  mtime?: number | null;
}

/** A file's video in a few words: format, picture size, HDR. */
function videoLine(info: MediaInfo | null | undefined): string {
  const video = info ? mainVideo(info) : null;
  if (!video) return "—";
  return (
    [video.format ?? video.codec, resolutionLabel(video.width, video.height), video.hdr]
      .filter(Boolean)
      .join(" · ") || "—"
  );
}

/** Every track of one kind, one per line: language, format, channels or name. */
function trackLines(info: MediaInfo | null | undefined, type: "audio" | "subtitles"): string {
  const tracks = (info?.tracks ?? []).filter((track) => track.type === type);
  if (tracks.length === 0) return "none";
  return tracks
    .map((track) =>
      [
        languageLabel(track),
        track.format ?? track.codec,
        type === "audio" ? channelsLabel(track.channels) : null,
        track.forced ? "forced" : null,
        track.hearing_impaired ? "SDH" : null,
        track.commentary ? "commentary" : null,
      ]
        .filter(Boolean)
        .join(" ")
    )
    .join("\n");
}

/** The two files, fact by fact. A row whose two sides differ is marked. */
function CompareTable({
  captureId,
  now,
  kept,
  isMovie,
}: {
  captureId: string;
  now: Side | null;
  kept: Side;
  isMovie: boolean;
}) {
  // The tracks are read from both files on the media server, only once the
  // comparison is open. The name and size rows do not wait for it.
  const read = useCompareVersion(captureId, Boolean(now));
  if (!now) {
    return (
      <p className="mt-2 rounded-lg border border-border bg-card px-3 py-2 text-[12px] text-pretty text-muted-foreground">
        Nothing is in the library in its place, so there is nothing to compare with.
      </p>
    );
  }
  const format = (side: Side) => parseFilename(side.name, isMovie).format.join(" · ") || "—";
  const rows: Array<[string, string, string]> = [
    ["File name", now.name, kept.name],
    ["Size", formatBytes(now.size), formatBytes(kept.size)],
    ["Format", format(now), format(kept)],
    [
      "File date",
      now.mtime != null ? dateTime(now.mtime) || "—" : "—",
      kept.mtime != null ? dateTime(kept.mtime) || "—" : "—",
    ],
  ];
  const nowInfo = read.data?.current?.info;
  const keptInfo = read.data?.kept?.info;
  if (nowInfo && keptInfo) {
    rows.push(
      [
        "Length",
        formatDuration(nowInfo.duration_seconds) ?? "—",
        formatDuration(keptInfo.duration_seconds) ?? "—",
      ],
      ["Video", videoLine(nowInfo), videoLine(keptInfo)],
      ["Audio", trackLines(nowInfo, "audio"), trackLines(keptInfo, "audio")],
      ["Subtitles", trackLines(nowInfo, "subtitles"), trackLines(keptInfo, "subtitles")]
    );
  }
  const readNote = read.isLoading
    ? "Reading the tracks of both files…"
    : read.isError
      ? `The tracks could not be read: ${errorText(read.error, "the media tools did not answer")}`
      : read.data && !(nowInfo && keptInfo)
        ? `The tracks could not be read: ${read.data.kept?.error ?? read.data.current?.error ?? "no reader could open the file"}`
        : null;
  return (
    <div className="mt-2 overflow-hidden rounded-lg border border-border bg-card">
      <div className="grid grid-cols-2 border-b border-border/70 bg-muted/20 text-[9.5px] font-bold tracking-[0.1em] uppercase">
        <span className="px-3 py-1.5 text-emerald-400">In the library now</span>
        <span className="border-l border-border/70 px-3 py-1.5 text-brand-foreground">
          This version
        </span>
      </div>
      {rows.map(([label, left, right]) => {
        const differs = left !== right;
        return (
          <div key={label} className="border-b border-border/50 last:border-b-0">
            <div className="flex items-center gap-2 px-3 pt-1.5">
              <span className={EYEBROW}>{label}</span>
              {!differs && <span className="text-[10.5px] text-muted-foreground">same</span>}
            </div>
            <div className="grid grid-cols-2">
              <span className="px-3 pt-0.5 pb-1.5 font-mono text-[11.5px] break-all whitespace-pre-line">
                {left}
              </span>
              <span
                className={cn(
                  "border-l border-border/70 px-3 pt-0.5 pb-1.5 font-mono text-[11.5px] break-all whitespace-pre-line",
                  differs && "text-amber-200"
                )}
              >
                {right}
              </span>
            </div>
          </div>
        );
      })}
      {readNote && (
        <p
          className={cn(
            "border-t border-border/50 px-3 py-1.5 text-[11.5px] text-pretty",
            read.isLoading ? "text-muted-foreground" : "text-amber-200"
          )}
        >
          {readNote}
        </p>
      )}
    </div>
  );
}
