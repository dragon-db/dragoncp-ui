import type { ReactNode } from "react";
import {
  IconAlertTriangle,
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
import { FullPath } from "@/components/layout/full-path";
import { FactLine } from "@/components/pipeline/pipeline-bits";
import { LinkBadge } from "@/components/backups/index-bits";
import { EYEBROW, POP } from "@/components/backups/pop-class";
import { useBackupCapture } from "@/hooks/useBackups";
import { formatBytes } from "@/lib/explore-format";
import { dateTime } from "@/lib/time";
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
  onDelete: (captureId: string) => void;
  onOpenRun: (runId: string) => void;
}

/**
 * Everything the index knows about one kept version, in a pop-up: where it
 * goes back to, what the library holds there now, and each file with the
 * season, episode and path it belongs to. Restore, pin and delete are the
 * page's own; nothing is done from here that the Library tab does differently.
 */
export function VersionFactsPop({
  version,
  onClose,
  ...actions
}: { version: IndexVersion | null; onClose: () => void } & Actions) {
  return (
    <Dialog open={Boolean(version)} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className={cn(POP, "sm:max-w-3xl")}>
        {version && <Facts key={version.capture_id} version={version} {...actions} />}
      </DialogContent>
    </Dialog>
  );
}

function Facts({
  version,
  busy,
  onRestore,
  onPin,
  onDelete,
  onOpenRun,
}: { version: IndexVersion } & Actions) {
  // The list row opened this. Read again so a pin, a restore or a delete made
  // from here shows here.
  const fresh = useBackupCapture(version.capture_id);
  const link = fresh.data?.link ?? version.link;
  const pinned = fresh.data ? fresh.data.pinned === 1 : version.pinned;
  const status = (fresh.error as { response?: { status?: number } } | null)?.response?.status;
  const gone = status === 404 || fresh.data?.status === "files_removed";
  const where =
    episodeKey(version.season_number, version.episode_number) ?? seasonLabel(version.season_number);

  return (
    <>
      <DialogHeader className="gap-1.5 border-b border-border/70 px-5 pt-5 pr-12 pb-3">
        <DialogTitle className="text-base leading-snug break-words">{version.display}</DialogTitle>
        <DialogDescription className="sr-only">
          Where this kept version belongs in the library, and every file it holds.
        </DialogDescription>
        <FactLine
          facts={[
            version.library ? LIBRARY_LABELS[version.library] : "No library",
            // The name above usually says both already.
            version.title && !version.display.includes(version.title) ? version.title : null,
            where && !version.display.includes(where) ? where : null,
            formatBytes(version.total_size),
            pinned ? (
              <span className="inline-flex items-center gap-1 text-brand-foreground">
                <IconPinFilled className="size-3" />
                Pinned
              </span>
            ) : null,
          ]}
        />
      </DialogHeader>

      <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-5 py-4">
        {gone && (
          <div
            role="alert"
            className="flex items-start gap-2.5 rounded-xl border border-amber-500/35 bg-amber-500/[0.08] px-4 py-3 text-[13px]"
          >
            <IconAlertTriangle className="mt-0.5 size-4 flex-none text-amber-400" />
            <p className="text-pretty">
              This version is no longer in Backups. It was restored or deleted. The Runs tab says
              which.
            </p>
          </div>
        )}

        {!gone && (
          <section className="space-y-2">
            <LinkBadge link={link} className="text-[12.5px]" />
            <p className="text-[13px] text-pretty">{link.explain}</p>
            {link.flags.map((flag) => (
              <p
                key={flag.id}
                className="flex items-start gap-2 text-[12.5px] text-pretty text-muted-foreground"
              >
                <IconInfoCircle className="mt-0.5 size-3.5 flex-none" />
                {flag.label}
              </p>
            ))}
          </section>
        )}

        <section className="grid gap-4 sm:grid-cols-2">
          {link.target ? (
            <FullPath
              label="Goes back to"
              value={link.target}
              meta={version.library ? `in ${LIBRARY_LABELS[version.library]}` : undefined}
            />
          ) : (
            <Fact label="Goes back to">No place is known for it.</Fact>
          )}
          <LibraryNow version={version} link={link} />
        </section>

        <FileTable files={version.files} />

        <section className="grid gap-4 sm:grid-cols-2">
          <FullPath label="Folder in Backups" value={version.capture_path} />
          <Fact label="Kept">
            {dateTime(version.captured_at) || "—"}
            <span className="block text-muted-foreground">{version.reason_label}</span>
          </Fact>
          <Fact label="Last checked">{dateTime(version.checked_at) || "Not checked yet"}</Fact>
          <Fact label="Made by">
            {version.run_id ? (
              <button
                type="button"
                onClick={() => onOpenRun(version.run_id!)}
                className="inline-flex items-center gap-1.5 rounded text-brand-foreground/90 underline underline-offset-2 hover:text-brand-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none max-sm:min-h-10"
              >
                <IconListDetails className="size-3.5" />
                Open the run that kept it
              </button>
            ) : (
              "No run is on record. It was kept before runs were recorded."
            )}
          </Fact>
        </section>
      </div>

      {!gone && (
        <div className="flex flex-wrap items-center gap-2 border-t border-border/70 px-5 py-3.5">
          <Button
            className="max-sm:h-11"
            disabled={busy || link.restorable === false}
            onClick={() => onRestore(version.capture_id)}
          >
            <IconRestore className="size-4" />
            <span className="sm:hidden">Restore</span>
            <span className="hidden sm:inline">Restore this version</span>
          </Button>
          <Button
            variant="outline"
            className="max-sm:h-11"
            disabled={busy}
            onClick={() => onPin({ capture_id: version.capture_id, pinned })}
          >
            {pinned ? <IconPinFilled className="size-4" /> : <IconPin className="size-4" />}
            {pinned ? "Unpin" : "Pin"}
          </Button>
          <Button
            variant="ghost"
            className="ml-auto text-rose-300 hover:bg-rose-500/10 hover:text-rose-200 max-sm:h-11"
            disabled={busy}
            onClick={() => onDelete(version.capture_id)}
          >
            <IconTrash className="size-4" />
            Delete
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
      <div className="text-[12.5px] text-pretty">{children}</div>
    </div>
  );
}

/** What the library holds for it. "Nothing" only when the library was looked at. */
function LibraryNow({ version, link }: { version: IndexVersion; link: VersionLink }) {
  if (link.current) {
    return (
      <FullPath
        label="The library holds now"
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
          : "Nothing.";
  return <Fact label="The library holds now">{text}</Fact>;
}

const FILE_COLUMNS = "sm:grid sm:grid-cols-[minmax(0,1fr)_5rem_4.5rem_4.5rem] sm:gap-x-3";

function FileTable({ files }: { files: IndexFile[] }) {
  return (
    <section className="space-y-2">
      <div className={EYEBROW}>Files · {files.length}</div>
      {files.length === 0 ? (
        <p className="text-[12px] text-muted-foreground">It holds no file.</p>
      ) : (
        <div className="overflow-hidden rounded-xl border border-border bg-card">
          <div
            aria-hidden
            className={cn(
              "hidden border-b border-border/70 bg-muted/15 px-3.5 py-2 text-[11px] text-muted-foreground",
              FILE_COLUMNS
            )}
          >
            <span>Name and place in the library</span>
            <span>What it is</span>
            <span>Episode</span>
            <span className="text-right">Size</span>
          </div>
          <ul className="divide-y divide-border/50">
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
    <li className={cn("px-3.5 py-2.5", FILE_COLUMNS)}>
      <div className="min-w-0">
        <div className="font-mono text-[12px] leading-snug font-semibold break-all">
          {file.name}
        </div>
        {file.library_path ? (
          // The usual case is the same name in the title's folder, and then the
          // folder alone says it. A different name is worth the whole path.
          file.library_path.endsWith(`/${file.name}`) ? (
            <div className="mt-1 font-mono text-[11.5px] leading-[1.5] break-all text-muted-foreground">
              {file.library_path.slice(0, -file.name.length)}
            </div>
          ) : (
            <FullPath value={file.library_path} className="mt-1" />
          )
        ) : (
          <p className="mt-1 text-[11.5px] text-muted-foreground">
            No place in the library is known.
          </p>
        )}
        {file.path_source === "derived" && (
          <p className="mt-1 text-[11.5px] text-pretty text-muted-foreground">
            Worked out from its folder, not written down when it was kept.
          </p>
        )}
      </div>
      <div className="mt-1.5 flex flex-wrap gap-x-3 text-[11.5px] text-muted-foreground tabular-nums sm:mt-0 sm:contents">
        <span>{roleWord(file.role)}</span>
        <span>{where ?? <span className="max-sm:hidden">—</span>}</span>
        <span className="font-mono text-[11px] sm:text-right">{formatBytes(file.size)}</span>
      </div>
    </li>
  );
}
