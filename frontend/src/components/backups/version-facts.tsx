import { useMemo, useState, type ReactNode } from "react";
import {
  IconAlertTriangle,
  IconArrowsDiff,
  IconInfoCircle,
  IconListDetails,
  IconPin,
  IconPinFilled,
  IconRestore,
  IconTrash,
} from "@tabler/icons-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { FullPath } from "@/components/layout/full-path";
import { FactLine } from "@/components/pipeline/pipeline-bits";
import { LinkBadge } from "@/components/backups/index-bits";
import { VersionCompareView } from "@/components/backups/version-compare";
import { EYEBROW, POP, POP_FOOT } from "@/components/backups/pop-class";
import { useBackupCapture } from "@/hooks/useBackups";
import { formatBytes } from "@/lib/explore-format";
import { dateTime, day } from "@/lib/time";
import { cn } from "@/lib/utils";
import {
  LIBRARY_LABELS,
  episodeKey,
  roleWord,
  seasonLabel,
  type IndexFile,
  type IndexVersion,
  type VersionLink,
} from "@/lib/backup-types";

/** What the page needs to know to pin a version. */
export interface PinTarget {
  capture_id: string;
  pinned: boolean | 0 | 1;
}

interface Actions {
  busy: boolean;
  onRestore: (captureId: string) => void;
  onPin: (target: PinTarget) => void;
  /** With the link state on screen: the server holds it back if that has changed. */
  onDelete: (captureId: string, seenState: string) => void;
  onOpenRun: (runId: string) => void;
}

/**
 * Everything the index knows about one kept version — with an in-place
 * "Compare with library" tab so the operator can inspect bitrate, picture,
 * audio and subtitles right here without stacking another pop-up.
 */
export function VersionFactsPop({
  version,
  siblings = [],
  onSelectVersion,
  onClose,
  ...actions
}: {
  version: IndexVersion | null;
  /** Other backups of the same movie or episode, newest first, for in-place switching. */
  siblings?: IndexVersion[];
  onSelectVersion?: (version: IndexVersion) => void;
  onClose: () => void;
} & Actions) {
  const [tab, setTab] = useState<"overview" | "compare">("overview");

  return (
    <Dialog
      open={Boolean(version)}
      onOpenChange={(open) => {
        if (!open) {
          setTab("overview");
          onClose();
        }
      }}
    >
      <DialogContent className={cn(POP, tab === "compare" ? "sm:max-w-5xl" : "sm:max-w-3xl")}>
        {version && (
          <Facts
            key={version.capture_id}
            version={version}
            siblings={siblings}
            onSelectVersion={onSelectVersion}
            tab={tab}
            onTabChange={setTab}
            {...actions}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

function Facts({
  version,
  siblings,
  onSelectVersion,
  tab,
  onTabChange,
  busy,
  onRestore,
  onPin,
  onDelete,
  onOpenRun,
}: {
  version: IndexVersion;
  siblings: IndexVersion[];
  onSelectVersion?: (version: IndexVersion) => void;
  tab: "overview" | "compare";
  onTabChange: (tab: "overview" | "compare") => void;
} & Actions) {
  const fresh = useBackupCapture(version.capture_id);
  const link = fresh.data?.link ?? version.link;
  const pinned = fresh.data ? fresh.data.pinned === 1 : version.pinned;
  const status = (fresh.error as { response?: { status?: number } } | null)?.response?.status;
  const gone = status === 404 || fresh.data?.status === "files_removed";
  const hasVideo = version.files.some((f) => f.is_media);
  const canCompare = !gone && hasVideo;
  const where =
    episodeKey(version.season_number, version.episode_number) ?? seasonLabel(version.season_number);

  const compareOptions = useMemo(() => {
    const list = siblings.filter((item) => item.files.some((file) => file.is_media));
    if (list.length <= 1) return [];
    return list.map((item, idx) => {
      const primary = item.files.find((file) => file.is_media) ?? item.files[0];
      return {
        capture_id: item.capture_id,
        label:
          idx === 0
            ? `Most recent (${day(item.captured_at) || "—"})`
            : dateTime(item.captured_at) || "Older",
        size: item.total_size,
        fileName: primary?.name ?? null,
      };
    });
  }, [siblings]);

  function handleSelectById(captureId: string) {
    if (!onSelectVersion) return;
    const match = siblings.find((item) => item.capture_id === captureId);
    if (match) onSelectVersion(match);
  }

  return (
    <>
      <DialogHeader className="shrink-0 gap-0 border-b border-border bg-sidebar px-5 pt-3.5 pr-12 pb-0">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <DialogTitle className="font-display text-[17px] leading-snug font-semibold break-words">
            {version.display}
          </DialogTitle>
          <FactLine
            className="text-[12.5px]"
            facts={[
              version.library ? LIBRARY_LABELS[version.library] : "No library",
              version.title && !version.display.includes(version.title) ? version.title : null,
              where && !version.display.includes(where) ? where : null,
              formatBytes(version.total_size),
              pinned ? (
                <span className="inline-flex items-center gap-1 text-brand-foreground">
                  <IconPinFilled className="size-3.5" />
                  Pinned
                </span>
              ) : null,
            ]}
          />
        </div>
        <DialogDescription className="sr-only">
          Where this backup belongs in the library, its files, and side-by-side comparison.
        </DialogDescription>

        <div
          className="mt-2.5 flex items-center gap-5"
          role="tablist"
          aria-label="Backup details view"
        >
          {(
            [
              ["overview", "Overview", IconInfoCircle],
              ["compare", "Compare with library", IconArrowsDiff],
            ] as const
          ).map(([id, label, Icon]) => {
            const active = tab === id;
            return (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={active}
                disabled={id === "compare" && !canCompare}
                onClick={() => onTabChange(id)}
                className={cn(
                  "relative inline-flex cursor-pointer items-center gap-1.5 px-0.5 pt-1 pb-2.5 text-[13.5px] font-medium whitespace-nowrap transition-colors disabled:cursor-not-allowed disabled:opacity-40 max-sm:min-h-10",
                  active
                    ? "font-semibold text-brand-foreground after:absolute after:inset-x-0 after:-bottom-px after:h-0.5 after:rounded-t after:bg-brand-gradient-x"
                    : "text-foreground-2 hover:text-foreground"
                )}
              >
                <Icon className={cn("size-4 flex-none", active && "text-brand-hover")} />
                {label}
              </button>
            );
          })}
          {siblings.length > 1 && (
            <span className="mb-2 ml-auto hidden rounded-full border border-border bg-well px-2.5 py-0.5 font-mono text-[11.5px] text-foreground-2 tabular-nums sm:inline-flex">
              {siblings.length} backups
            </span>
          )}
        </div>
      </DialogHeader>

      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
        {tab === "compare" && canCompare ? (
          <VersionCompareView
            captureId={version.capture_id}
            keptMeta={`Kept ${dateTime(version.captured_at) || "—"} · ${version.reason_label}`}
            versions={compareOptions}
            onSelectVersion={onSelectVersion ? handleSelectById : undefined}
          />
        ) : (
          <div className="space-y-4 px-4 py-4 sm:space-y-5 sm:px-5">
            {siblings.length > 1 && onSelectVersion && (
              <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border bg-well/40 px-3.5 py-2.5">
                <span className="text-[12.5px] font-medium text-foreground-2">
                  Backups of this item ({siblings.length}):
                </span>
                <TooltipProvider delay={150}>
                  <div className="flex flex-wrap items-center gap-1.5">
                    {siblings.map((item, idx) => {
                      const active = item.capture_id === version.capture_id;
                      const primary = item.files.find((file) => file.is_media) ?? item.files[0];
                      const btn = (
                        <button
                          type="button"
                          aria-pressed={active}
                          onClick={() => onSelectVersion(item)}
                          className={cn(
                            "inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-[12.5px] font-medium transition-colors",
                            active
                              ? "border-brand/45 bg-brand/15 text-brand-foreground"
                              : "border-border bg-card text-foreground-2 hover:bg-elevated hover:text-foreground"
                          )}
                        >
                          <span>
                            {idx === 0
                              ? `Most recent (${day(item.captured_at) || "—"})`
                              : dateTime(item.captured_at) || "Older"}
                          </span>
                          <span className="font-mono text-[11.5px] tabular-nums opacity-75">
                            {formatBytes(item.total_size)}
                          </span>
                        </button>
                      );
                      if (!primary?.name) return <span key={item.capture_id}>{btn}</span>;
                      return (
                        <Tooltip key={item.capture_id}>
                          <TooltipTrigger render={btn} />
                          <TooltipContent
                            side="bottom"
                            sideOffset={6}
                            className="max-w-md font-mono text-[12px] break-all"
                          >
                            {primary.name}
                          </TooltipContent>
                        </Tooltip>
                      );
                    })}
                  </div>
                </TooltipProvider>
              </div>
            )}
            {gone && (
              <div
                role="alert"
                className="flex items-start gap-2.5 rounded-xl border border-amber-500/35 bg-amber-500/10 px-4 py-3 text-[14px]"
              >
                <IconAlertTriangle className="mt-0.5 size-4 flex-none text-amber-400" />
                <p className="text-pretty text-amber-200">
                  This version is no longer in Backups. It was restored or deleted.
                </p>
              </div>
            )}

            {!gone && (
              <section className="space-y-2 rounded-xl border border-border bg-well/50 px-4 py-3.5">
                <LinkBadge link={link} className="text-[13.5px]" />
                <p className="text-[14px] text-pretty text-foreground">{link.explain}</p>
                {link.flags.map((flag) => (
                  <p
                    key={flag.id}
                    className="flex items-start gap-2 text-[13px] text-pretty text-foreground-2"
                  >
                    <IconInfoCircle className="mt-0.5 size-4 flex-none text-muted-foreground" />
                    {flag.label}
                  </p>
                ))}
              </section>
            )}

            <section className="grid gap-3 sm:grid-cols-2">
              <div className="rounded-xl border border-border bg-well/40 p-3.5">
                {link.target ? (
                  <FullPath
                    label="Restore target"
                    value={link.target}
                    meta={version.library ? `in ${LIBRARY_LABELS[version.library]}` : undefined}
                  />
                ) : (
                  <Fact label="Restore target">No target path known.</Fact>
                )}
              </div>
              <div className="rounded-xl border border-border bg-well/40 p-3.5">
                <LibraryNow version={version} link={link} />
              </div>
            </section>

            <FileTable files={version.files} />

            <section className="grid gap-4 rounded-xl border border-border bg-well/40 p-4 sm:grid-cols-2">
              <FullPath label="Folder in Backups" value={version.capture_path} />
              <Fact label="Kept">
                <span className="font-medium text-foreground">
                  {dateTime(version.captured_at) || "—"}
                </span>
                <span className="mt-0.5 block text-foreground-2">{version.reason_label}</span>
              </Fact>
              <Fact label="Last checked">{dateTime(version.checked_at) || "Not checked yet"}</Fact>
              <Fact label="Source run">
                {version.run_id ? (
                  <button
                    type="button"
                    onClick={() => onOpenRun(version.run_id!)}
                    className="inline-flex items-center gap-1.5 rounded font-medium text-brand-foreground underline underline-offset-2 hover:text-brand-hover focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none max-sm:min-h-10"
                  >
                    <IconListDetails className="size-4" />
                    Open the run that kept it
                  </button>
                ) : (
                  <span className="text-foreground-2">Kept before runs were recorded.</span>
                )}
              </Fact>
            </section>
          </div>
        )}
      </div>

      {!gone && (
        <div className={cn(POP_FOOT, "flex items-center")}>
          {canCompare && tab === "overview" && (
            <Button
              variant="secondary"
              size="sm"
              className="h-9 px-3 text-[13px] max-sm:h-10 max-sm:px-2.5 sm:text-[13.5px]"
              onClick={() => onTabChange("compare")}
            >
              <IconArrowsDiff className="size-4" />
              <span className="sm:hidden">Compare</span>
              <span className="hidden sm:inline">Compare files</span>
            </Button>
          )}
          <Button
            size="sm"
            className="h-9 px-3 text-[13px] max-sm:h-10 max-sm:flex-1 sm:text-[13.5px]"
            disabled={busy || link.restorable === false}
            onClick={() => onRestore(version.capture_id)}
          >
            <IconRestore className="size-4" />
            <span className="sm:hidden">Restore</span>
            <span className="hidden sm:inline">Restore this version</span>
          </Button>
          <Button
            variant="outline"
            size="sm"
            className="h-9 px-3 text-[13px] max-sm:h-10 max-sm:px-2.5 sm:text-[13.5px]"
            disabled={busy}
            onClick={() => onPin({ capture_id: version.capture_id, pinned })}
          >
            {pinned ? (
              <IconPinFilled className="size-4 text-brand-hover" />
            ) : (
              <IconPin className="size-4" />
            )}
            <span className="max-sm:sr-only">{pinned ? "Unpin" : "Pin"}</span>
          </Button>
          <Button
            variant="ghost"
            size="sm"
            className="h-9 px-3 text-[13px] text-rose-300 hover:bg-rose-500/10 hover:text-rose-200 max-sm:h-10 max-sm:px-2.5 sm:ml-auto sm:text-[13.5px]"
            // With the library unreadable nobody can tell whether it still
            // has this file: the backup may be the only copy left.
            disabled={busy || link.group === "unknown"}
            title={
              link.group === "unknown"
                ? "The library cannot be read right now, so this cannot be deleted safely"
                : undefined
            }
            onClick={() => onDelete(version.capture_id, link.state)}
            aria-label="Delete backup"
          >
            <IconTrash className="size-4" />
            <span className="max-sm:sr-only">Delete</span>
          </Button>
        </div>
      )}
    </>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <div className={cn(EYEBROW, "mb-1")}>{label}</div>
      <div className="text-[13.5px] text-pretty text-foreground">{children}</div>
    </div>
  );
}

function LibraryNow({ version, link }: { version: IndexVersion; link: VersionLink }) {
  if (link.current) {
    return (
      <FullPath
        label="Current library file"
        value={link.current.library_path || link.current.name}
        meta={formatBytes(link.current.size)}
        tone="ok"
      />
    );
  }
  const text =
    link.group === "unknown"
      ? "The library cannot be read right now."
      : version.kind === "extras"
        ? "Artwork and info files are not compared."
        : version.kind === "unsorted" || !version.library
          ? "Not known, because no title matches."
          : "None.";
  return <Fact label="Current library file">{text}</Fact>;
}

const FILE_COLUMNS = "sm:grid sm:grid-cols-[minmax(0,1fr)_5.5rem_5rem_5.5rem] sm:gap-x-3";

function FileTable({ files }: { files: IndexFile[] }) {
  return (
    <section className="space-y-2">
      <div className={EYEBROW}>Files · {files.length}</div>
      {files.length === 0 ? (
        <p className="text-[13.5px] text-foreground-2">It holds no file.</p>
      ) : (
        <div className="overflow-hidden rounded-xl border border-border bg-card">
          <div
            aria-hidden
            className={cn(
              "hidden border-b border-border bg-well/60 px-4 py-2.5 text-[12px] font-semibold text-foreground-2",
              FILE_COLUMNS
            )}
          >
            <span>Name and place in the library</span>
            <span>Type</span>
            <span>Episode</span>
            <span className="text-right">Size</span>
          </div>
          <ul className="divide-y divide-border/60">
            {files.map((file) => (
              <FileRow key={file.name} file={file} />
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

function FileRow({ file }: { file: IndexFile }) {
  const where =
    episodeKey(file.season_number, file.episode_number) ?? seasonLabel(file.season_number);
  return (
    <li className={cn("px-4 py-3", FILE_COLUMNS)}>
      <div className="min-w-0">
        <div className="font-mono text-[13px] leading-snug font-semibold break-all text-foreground">
          {file.name}
        </div>
        {file.library_path ? (
          file.library_path.endsWith(`/${file.name}`) ? (
            <div className="mt-1 font-mono text-[12.5px] leading-[1.5] break-all text-foreground-2">
              {file.library_path.slice(0, -file.name.length)}
            </div>
          ) : (
            <FullPath value={file.library_path} className="mt-1" />
          )
        ) : (
          <p className="mt-1 text-[13px] text-foreground-2">No place in the library is known.</p>
        )}
        {file.path_source === "derived" && (
          <p className="mt-1 text-[12.5px] text-pretty text-muted-foreground">
            Worked out from its folder, not written down when it was kept.
          </p>
        )}
      </div>
      <div className="mt-1.5 flex flex-wrap gap-x-3 text-[13px] text-foreground-2 tabular-nums sm:mt-0 sm:contents">
        <span>{roleWord(file.role)}</span>
        <span className="font-mono">{where ?? <span className="max-sm:hidden">—</span>}</span>
        <span className="font-mono sm:text-right">{formatBytes(file.size)}</span>
      </div>
    </li>
  );
}
